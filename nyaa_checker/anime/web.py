"""The catalog as a web page with Follow/Unfollow buttons (`main.py anime serve`).

Meant for an always-on server behind Cloudflare Tunnel + Access (see
deploy/DEPLOY.md), sharing db/anime.db with the main PC through Turso:

- Viewing the page takes in Turso's copy first (at most every SYNC_EVERY
  seconds), so it shows what the main PC downloaded.
- Follow/Unfollow change the local database and send the change to Turso
  straight away; the main PC's next `anime check` picks it up.
- The current season is at /, the next one at /next (fetched by every
  refresh started from here, which runs `anime refresh --next`).
- "Refresh now" runs that refresh in the background; with --refresh-hours it
  also runs that often, so the catalogue stays current without the main PC.

It has no login of its own: Cloudflare Access is the gate. Only serve it on
127.0.0.1 or a Docker network that nothing else can reach.
"""
import logging
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from ..shared.config import getAnimeConfig
from . import sync
from .cli import bucketFor, currentSeason, nextSeason, reportRows
from .db import AnimeDB
from .report import ICON_FILE, WebPage, renderReport

SYNC_EVERY = 30  # seconds between taking in Turso's copy when the page is viewed
PAGES = ("/", "/next")
REFRESH_COMMAND = ["main.py", "anime", "refresh", "--next"]

_dbLock = threading.Lock()  # one request at a time touches the database and the sync state
_lastSync = 0.0
_syncFailed = False


def _syncIn(db: AnimeDB) -> None:
    global _lastSync, _syncFailed
    if sync.isConfigured() and time.monotonic() - _lastSync > SYNC_EVERY:
        _syncFailed = not db.syncStart(hold=False)
        _lastSync = time.monotonic()


def _seasons() -> dict[str, tuple[str, int]]:
    season, year = currentSeason()
    return {"/": (season, year), "/next": nextSeason(season, year)}


def renderPage(path: str = "/") -> str:
    cfg = getAnimeConfig()
    seasons = _seasons()
    season, year = seasons[path]
    with _dbLock:
        db = AnimeDB()
        try:
            _syncIn(db)
            follows = {r["anilist_id"]: r for r in db.follows()}
            followed = set(follows)
            counts = {aid: len(db.downloadedEpisodes(aid)) for aid in followed}
            if path == "/":
                rows = reportRows(db, season, year, followed)
            else:  # only that season's shows (followed ones go under Following)
                rows = [r for r in db.shows() if r["season"] == season and r["year"] == year]
            waiting = sync.pending(db.conn)
            refreshedAt = _lastRefreshISO(db)
        finally:
            db.close()
    busy = refreshing()
    notes = []
    if busy:
        notes.append("Refreshing the catalog; reload in a few minutes to see the results.")
    if not sync.isConfigured():
        notes.append("Turso isn't set up, so follows made here stay on this computer.")
    elif _syncFailed and not busy:  # a refresh holds the sync lock while it runs
        notes.append("Couldn't sync with Turso just now (see the log); showing the last copy.")
    if waiting and sync.isConfigured():
        notes.append(f"{waiting} change(s) not sent to Turso yet; they go up with the next sync.")
    if not rows:
        notes.append(f"No {season.title()} {year} shows yet: a refresh fetches them.")
    tabs = tuple((f"{s.title()} {y}", p) for p, (s, y) in seasons.items())
    return renderReport(rows, followed, counts, bucketFor(cfg, followed), f"{season.title()} {year}",
                        web=WebPage(follows, " ".join(notes), tabs, path, busy, refreshedAt))


def _int(value: str | None) -> int | None:
    value = (value or "").strip()
    return int(value) if value else None


def applyChange(action: str, form: dict[str, str]) -> int:
    """Follow or unfollow from a submitted form. Returns the show's id."""
    aid = _int(form.get("id"))
    if aid is None:
        raise ValueError("no show id")
    with _dbLock:
        db = AnimeDB()
        try:
            if db.show(aid) is None:
                raise ValueError(f"no show with id {aid}")
            if action == "follow":
                db.follow(aid, max(1, _int(form.get("from")) or 1),
                          (form.get("search") or "").strip() or None, _int(form.get("offset")))
                logging.info(f"web: followed {aid}")
            else:
                db.unfollow(aid)
                logging.info(f"web: unfollowed {aid}")
            db.syncFinish()
        finally:
            db.close()
    return aid


class Handler(BaseHTTPRequestHandler):
    server_version = "AnimeCatalog"

    def _send(self, status: HTTPStatus, body: str = "", headers: dict[str, str] | None = None) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path in ("/icon.png", "/favicon.ico"):
            data = ICON_FILE.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=604800")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
            return
        if path not in PAGES:
            self._send(HTTPStatus.NOT_FOUND, "Not found")
            return
        try:
            self._send(HTTPStatus.OK, renderPage(path))
        except Exception:
            logging.exception("web: couldn't render the page")
            self._send(HTTPStatus.INTERNAL_SERVER_ERROR, "Something went wrong; see logs/anime.log.")

    do_HEAD = do_GET

    def do_POST(self) -> None:
        action = urlsplit(self.path).path.strip("/")
        if action not in ("follow", "unfollow", "refresh"):
            self._send(HTTPStatus.NOT_FOUND, "Not found")
            return
        # Forms posted from another site are refused (Access's cookie would
        # otherwise ride along).
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
            self._send(HTTPStatus.FORBIDDEN, "Cross-site request refused")
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(min(length, 10_000)).decode("utf-8", "replace")
        form = {k: v[0] for k, v in parse_qs(raw).items()}
        back = form.get("back") if form.get("back") in PAGES else "/"
        if action == "refresh":
            startRefresh()
            self._send(HTTPStatus.SEE_OTHER, headers={"Location": back})
            return
        try:
            aid = applyChange(action, form)
        except ValueError as e:
            self._send(HTTPStatus.BAD_REQUEST, f"Bad request: {e}")
            return
        except Exception:
            logging.exception(f"web: {action} failed")
            self._send(HTTPStatus.INTERNAL_SERVER_ERROR, "Something went wrong; see logs/anime.log.")
            return
        self._send(HTTPStatus.SEE_OTHER, headers={"Location": f"{back}#a{aid}"})

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - BaseHTTPRequestHandler's name
        logging.info("web: " + format % args)


# ---------------------------------------------------------------- refresh
_refreshLock = threading.Lock()
_refreshProc: subprocess.Popen | None = None


def refreshing() -> bool:
    return _refreshProc is not None and _refreshProc.poll() is None


def startRefresh() -> bool:
    """Run `anime refresh --next` in the background, unless one is running.
    It's a separate process, which syncs with Turso itself."""
    global _refreshProc
    with _refreshLock:
        if refreshing():
            return False
        logging.info("web: refresh started")
        proc = subprocess.Popen([sys.executable, *REFRESH_COMMAND], stdout=subprocess.DEVNULL)
        _refreshProc = proc

    def report() -> None:
        code = proc.wait()
        logging.log(logging.INFO if code == 0 else logging.WARNING, f"web: refresh finished (exit code {code})")
    threading.Thread(target=report, daemon=True).start()
    return True


def _lastRefreshISO(db: AnimeDB) -> str | None:
    """When the catalogue was last refreshed, here or anywhere else (shows'
    updated_at arrives through Turso)."""
    (latest,) = db.conn.execute("SELECT max(updated_at) FROM shows").fetchone()
    return latest.replace(" ", "T") + "Z" if latest else None


def _refreshLoop(hours: float) -> None:
    lastTry = 0.0
    while True:
        db = AnimeDB()
        try:
            latest = _lastRefreshISO(db)
        finally:
            db.close()
        last = datetime.fromisoformat(latest.rstrip("Z")).replace(tzinfo=timezone.utc).timestamp() if latest else 0
        wait = hours * 3600 - (time.time() - max(last, lastTry))
        if wait <= 0 and not refreshing():
            lastTry = time.time()
            startRefresh()
        time.sleep(min(max(wait, 60), 600))


def serve(host: str, port: int, refreshHours: float) -> None:
    if refreshHours > 0:
        threading.Thread(target=_refreshLoop, args=(refreshHours,), daemon=True).start()
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Serving the catalog on http://{host}:{port}" + (
        f" (refresh every {refreshHours:g}h)" if refreshHours > 0 else ""), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
