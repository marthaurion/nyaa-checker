import time
import logging
import argparse
from pathlib import Path
from logging.handlers import RotatingFileHandler

import requests
from bs4 import BeautifulSoup

from nyaa_checker.lnTracker import LNTracker
from nyaa_checker.torrentHandler import QBHandler
from nyaa_checker.helpers import getNyaaStartPage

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


def setupLogging() -> None:
    """Verbose INFO log to file; console only shows warnings and errors.
    Routine progress is printed directly (see scrapePages). Each run starts a
    fresh log; the previous run is kept as output.log.1."""
    logPath = Path("logs") / "output.log"
    logPath.parent.mkdir(parents=True, exist_ok=True)

    # maxBytes=0 disables size-based rotation; we roll over once per run instead.
    fileHandler = RotatingFileHandler(logPath, maxBytes=0, backupCount=1, encoding="utf-8")
    if logPath.exists() and logPath.stat().st_size > 0:
        fileHandler.doRollover()
    fileHandler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    fileHandler.setLevel(logging.INFO)

    consoleHandler = logging.StreamHandler()
    consoleHandler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    consoleHandler.setLevel(logging.WARNING)

    logging.basicConfig(level=logging.INFO, handlers=[fileHandler, consoleHandler])


# -------------------
# CLI Entry
# -------------------
def main() -> None:
    parser = argparse.ArgumentParser(description="Light Novel Downloader for Nyaa")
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
    args = parser.parse_args()

    setupLogging()
    scrapePages(max_pages=args.pages, keep_days=args.keep_days)


if __name__ == "__main__":
    main()
