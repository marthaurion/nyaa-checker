"""Light-novel tracker: scrape nyaa.si's English-translated LN category, match
publisher tags and hand new magnets to qBittorrent."""
import argparse
import logging
import time
from collections import Counter
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from ..shared.config import getNyaaStartPage
from ..shared.logs import LOG_DIR, setupLogging
from ..shared.torrentHandler import QBHandler
from .follows import Matcher, describe, loadFollows, notANovel, tags
from .tracker import LNTracker

# -------------------
# CONFIG
# -------------------
SEARCH_URL = "https://nyaa.si/"
CATEGORY = "3_1"  # English-Translated Light Novels

KEYWORDS = ["[Yen Press]", "[J-Novel Club]", "[Seven Seas]", "[Kobo]", "[Kindle]", "[Kadokawa]", "[Cross Infinite World]", "[Airship]"]
KEYWORDS_LOWER = [k.lower() for k in KEYWORDS]

MAX_PAGES = 30
KEEP_DAYS = 365
REQUEST_DELAY = 1.5  # seconds between page fetches, to be polite to nyaa
USER_AGENT = "nyaa-checker/1.0 (personal light-novel downloader)"


def scrapeSinglePage(session: requests.Session, page: int) -> list[tuple[str, str, str]] | None:
    """Return a list of (torrentID, title, magnet) tuples for a page.

    Returns None on a fetch error (caller should stop), or [] when the page
    genuinely has no rows left.
    """
    url = SEARCH_URL + f"?c={CATEGORY}&p={page}"
    logging.info(f"Scraping page {page}: {url}")
    try:
        resp = session.get(url, timeout=15)
        resp.raise_for_status()
    except requests.RequestException as e:
        logging.error(f"Failed to fetch page {page}: {e}")
        return None

    soup = BeautifulSoup(resp.text, "html.parser")
    rows = soup.select("table.torrent-list tbody tr")

    results = []
    for row in rows:
        # Title is in column 2
        titleElem = row.select_one("td:nth-of-type(2) a:not(.comments)")
        if not titleElem:
            continue
        title = str(titleElem.text).strip()
        torrentID = str(titleElem["href"]).removeprefix("/view/")

        # Magnet link is in column 3
        magnetElem = row.select_one("td:nth-of-type(3) a[href^='magnet:']")
        if not magnetElem:
            continue
        magnet = str(magnetElem["href"])

        results.append((torrentID, title, magnet))

    return results


CHECKED_LOG = LOG_DIR / "ln_checked.log"


class CheckedLog:
    """logs/ln_checked.log: every title looked at this run and what happened to
    it. Each run starts a fresh file and keeps the previous one as .1."""

    def __init__(self, path: Path = CHECKED_LOG):
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size:
            path.replace(path.with_name(path.name + ".1"))
        self.file = open(path, "w", encoding="utf-8")

    def write(self, outcome: str, title: str, torrentID: str, note: str = "") -> None:
        link = SEARCH_URL + f"view/{torrentID}" if torrentID else ""
        self.file.write(f"{outcome:<12} {title}  {link}{'  -- ' + note if note else ''}\n")

    def close(self) -> None:
        self.file.close()


def scrapePages(max_pages: int = MAX_PAGES, keep_days: int = KEEP_DAYS, dry_run: bool = False) -> None:
    qb = None if dry_run else QBHandler()
    tracker = LNTracker()
    if not dry_run:
        tracker.prune(keep_days)

    follows = loadFollows()
    matcher = Matcher(follows) if follows else None

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    startPage = getNyaaStartPage()

    added = skipped = skippedFollowed = 0
    skippedTags: Counter[str] = Counter()
    checked = CheckedLog()
    try:
        for page in range(startPage, max_pages + 1):
            if page > startPage:
                time.sleep(REQUEST_DELAY)

            print(f"Scraping page {page}/{max_pages}...")
            results = scrapeSinglePage(session, page)
            if results is None:
                logging.warning(f"Stopping early at page {page} due to a fetch error")
                break
            if not results:
                logging.info(f"No more results at page {page}, stopping")
                break

            for torrentID, title, magnet in results:
                if not any(kw in title.lower() for kw in KEYWORDS_LOWER):
                    skipped += 1
                    skippedTags.update(tags(title) or ["(no tag)"])
                    match = matcher.match(title) if matcher else None
                    if match is None:
                        checked.write("skipped", title, torrentID)
                        continue
                    kind = notANovel(title)
                    if kind:
                        checked.write("skipped", title, torrentID,
                                      f"you follow {match.series.name}, but this looks like {kind}")
                        continue
                    skippedFollowed += 1
                    note = f"you follow {match.series.name}; {describe(match)}"
                    checked.write("SKIPPED", title, torrentID, note)
                    # Report each one once, and not when you already own every volume in it.
                    if (match.missing or not match.volumes) and torrentID and not tracker.wasReported(torrentID):
                        logging.warning(f"Skipped by the publisher filter: {title} "
                                        f"({SEARCH_URL}view/{torrentID}) -- {note}")
                        if not dry_run:
                            tracker.markReported(torrentID, title)
                    continue
                if not torrentID or not tracker.isNew(torrentID):
                    checked.write("have", title, torrentID)
                    continue

                if dry_run:
                    added += 1
                    checked.write("would queue", title, torrentID)
                elif qb is not None and qb.addToQB(magnet, title):
                    tracker.markSeen(torrentID, title)
                    added += 1
                    checked.write("queued", title, torrentID)
                    logging.info(f"Queued: {title} ({torrentID})")
                else:
                    checked.write("failed", title, torrentID)
    finally:
        checked.close()
        tracker.close()

    done = f"Done. {'Would add' if dry_run else 'Added'} {added} new torrent(s)."
    print(done)
    logging.info(done)
    if skipped:
        top = ", ".join(f"{t} {n}" for t, n in skippedTags.most_common(8))
        summary = (f"Skipped {skipped} title(s) without a publisher tag from KEYWORDS"
                   + (f", {skippedFollowed} from series you follow" if matcher else "")
                   + f". Most common tags: {top}. Every title checked is in {CHECKED_LOG}.")
        print(summary)
        logging.info(summary)
    if matcher is None:
        logging.info('Not checking skipped titles against the series you follow: add "ln" -> "follows" '
                     "to config.json to turn that on")


# -------------------
# CLI
# -------------------
def addArguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--pages",
        type=int,
        default=MAX_PAGES,
        help=f"Max pages to crawl (default: {MAX_PAGES})",
    )
    parser.add_argument(
        "--keep-days",
        type=int,
        default=KEEP_DAYS,
        help=f"Prune database entries older than this many days (default: {KEEP_DAYS})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Check and report without sending anything to qBittorrent",
    )
    parser.set_defaults(run=run)


def run(args: argparse.Namespace) -> None:
    setupLogging("output.log", rotateEachRun=True)
    scrapePages(max_pages=args.pages, keep_days=args.keep_days, dry_run=getattr(args, "dry_run", False))
