"""Light-novel tracker: scrape nyaa.si's English-translated LN category, match
publisher tags and hand new magnets to qBittorrent."""
import argparse
import logging
import time

import requests
from bs4 import BeautifulSoup

from ..shared.config import getNyaaStartPage
from ..shared.logs import setupLogging
from ..shared.torrentHandler import QBHandler
from .tracker import LNTracker

# -------------------
# CONFIG
# -------------------
SEARCH_URL = "https://nyaa.si/"
CATEGORY = "3_1"  # English-Translated Light Novels

KEYWORDS = ["[Yen Press]", "[J-Novel Club]", "[Seven Seas]", "[Kobo]", "[Kindle]", "[Kadokawa]", "[Cross Infinite World]"]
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


def scrapePages(max_pages: int = MAX_PAGES, keep_days: int = KEEP_DAYS) -> None:
    qb = QBHandler()
    tracker = LNTracker()
    tracker.prune(keep_days)

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    startPage = getNyaaStartPage()

    added = 0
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
                    continue
                if not torrentID or not tracker.isNew(torrentID):
                    continue

                if qb.addToQB(magnet, title):
                    tracker.markSeen(torrentID, title)
                    added += 1
                    logging.info(f"Queued: {title} ({torrentID})")
    finally:
        tracker.close()

    print(f"Done. Added {added} new torrent(s).")
    logging.info(f"Done. Added {added} new torrent(s).")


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
    parser.set_defaults(run=run)


def run(args: argparse.Namespace) -> None:
    setupLogging("output.log", rotateEachRun=True)
    scrapePages(max_pages=args.pages, keep_days=args.keep_days)
