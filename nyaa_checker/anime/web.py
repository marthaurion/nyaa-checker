"""The catalog as a web page with Follow/Unfollow buttons (`main.py anime serve`).

Meant for an always-on server behind Cloudflare Tunnel + Access (see
deploy/DEPLOY.md), sharing db/anime.db with the main PC through Turso:

- Viewing the page takes in Turso's copy first (at most every SYNC_EVERY
  seconds), so it shows what the main PC downloaded.
- Follow/Unfollow change the local database and send the change to Turso
  straight away; the main PC's next `anime check` picks it up.
- With --refresh-hours, `anime refresh` runs in the background that often, so
  the catalogue stays current without the main PC.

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
from .cli import bucketFor, currentSeason, reportRows
from .db import AnimeDB
from .report import WebPage, renderReport

SYNC_EVERY = 30  # seconds between taking in Turso's copy when the page is viewed

_dbLock = threading.Lock()  # one request at a time touches the database and the sync state
_lastSync = 0.0
_syncFailed = False


def _syncIn(db: AnimeDB) -> None:
    global _lastSync, _syncFailed
    if sync.isConfigured() and time.monotonic() - _lastSync > SYNC_EVERY:
        _syncFailed = not db.syncStart(hold=False)
        _lastSync = time.monotonic()


def renderPage() -> str:
    cfg = getAnimeConfig()
    season, year = currentSeason()
    with _dbLock:
        db = AnimeDB()
        try:
            _syncIn(db)
            follows = {r["anilist_id"]: r for r in db.follows()}
            followed = set(follows)
            counts = {aid: len(db.downloadedEpisodes(aid)) for aid in followed}
            rows = reportRows(db, season, year, followed)
            waiting = sync.pending(db.conn)
        finally:
            db.close()
    notes = []
    if not sync.isConfigured():
        notes.append("Turso isn't set up, so follows made here stay on this computer.")
    elif _syncFailed:
        notes.append("Couldn't sync with Turso just now (see the log); showing the last copy.")
    if waiting:
        notes.append(f"{waiting} change(s) not sent to Turso yet; they go up with the next sync.")
    if not rows:
        notes.append("No shows yet: the first refresh fills the catalogue.")
    return renderReport(rows, followed, counts, bucketFor(cfg, followed), f"{season.title()} {year}",
                        web=WebPage(follows, " ".join(notes)))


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
        if urlsplit(self.path).path != "/":
            self._send(HTTPStatus.NOT_FOUND, "Not found")
            return
        try:
            self._send(HTTPStatus.OK, renderPage())
        except Exception:
            logging.exception("web: couldn't render the page")
            self._send(HTTPStatus.INTERNAL_SERVER_ERROR, "Something went wrong; see logs/anime.log.")

    do_HEAD = do_GET

    def do_POST(self) -> None:
        action = urlsplit(self.path).path.strip("/")
        if action not in ("follow", "unfollow"):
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
        try:
            aid = applyChange(action, form)
        except ValueError as e:
            self._send(HTTPStatus.BAD_REQUEST, f"Bad request: {e}")
            return
        except Exception:
            logging.exception(f"web: {action} failed")
            self._send(HTTPStatus.INTERNAL_SERVER_ERROR, "Something went wrong; see logs/anime.log.")
            return
        self._send(HTTPStatus.SEE_OTHER, headers={"Location": f"/#a{aid}"})

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - BaseHTTPRequestHandler's name
        logging.info("web: " + format % args)


# ---------------------------------------------------------------- background refresh
def _lastRefresh() -> float:
    """When the catalogue was last refreshed here or anywhere else (shows'
    updated_at arrives through Turso), as a Unix time."""
    db = AnimeDB()
    try:
        (latest,) = db.conn.execute("SELECT max(updated_at) FROM shows").fetchone()
    finally:
        db.close()
    if not latest:
        return 0
    return datetime.fromisoformat(latest).replace(tzinfo=timezone.utc).timestamp()


def _refreshLoop(hours: float) -> None:
    lastTry = 0.0
    while True:
        wait = hours * 3600 - (time.time() - max(_lastRefresh(), lastTry))
        if wait > 0:
            time.sleep(min(wait, 600))
            continue
        lastTry = time.time()
        logging.info("web: running refresh")
        result = subprocess.run([sys.executable, "main.py", "anime", "refresh"],
                                stdout=subprocess.DEVNULL, check=False)
        logging.log(logging.INFO if result.returncode == 0 else logging.WARNING,
                    f"web: refresh finished (exit code {result.returncode})")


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
