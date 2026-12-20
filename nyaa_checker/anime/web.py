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

With ANIME_WEB_PASSWORD set, it has a login page like gundam-tcg's and
manga-queue's (see auth.py). Without one it only serves on 127.0.0.1.
"""
import logging
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

from ..shared.config import getAnimeConfig
from . import sync
from .auth import SESSION_DAYS, Auth, AuthConfigError, safeNext
from .cli import bucketFor, currentSeason, nextSeason, reportRows
from .db import AnimeDB
from .report import ICON_FILE, WebPage, renderLogin, renderReport
from .site_login import SiteLoginError

SYNC_EVERY = 30  # seconds between taking in Turso's copy when the page is viewed
PAGES = ("/", "/next")
REFRESH_COMMAND = ["main.py", "anime", "refresh", "--next"]

_auth = Auth({})  # replaced from the environment by serve()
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
            follows = {r["anilist_id"]: r for r in db.follows(includeCompleted=True)}
            completed = {aid for aid, r in follows.items() if r["completed_at"]}
            followed = set(follows) - completed
            counts = {aid: len(db.downloadedEpisodes(aid)) for aid in follows}
            rows = reportRows(db, season, year, followed, completed, current=(path == "/"))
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
    return renderReport(rows, followed | completed, counts, bucketFor(cfg, followed, completed),
                        f"{season.title()} {year}",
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
            elif action == "complete":
                db.complete(aid)
            elif action == "resume":
                db.resume(aid)
            else:
                db.unfollow(aid)
            logging.info(f"web: {action} {aid}")
            db.syncFinish()
        finally:
            db.close()
    return aid


class Handler(BaseHTTPRequestHandler):
    server_version = "AnimeCatalog"

    def _send(self, status: HTTPStatus, body: str | bytes = "", headers: dict[str, str] | None = None,
              contentType: str = "text/html; charset=utf-8") -> None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", contentType)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        # Not "no-referrer": with it, browsers send "Origin: null" on this
        # page's own form posts, and the cross-site check refuses them.
        self.send_header("Referrer-Policy", "same-origin")
        headers = {"Cache-Control": "no-store", **(headers or {})}
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _redirect(self, location: str, cookie: str | None = None) -> None:
        headers = {"Location": location}
        if cookie is not None:
            headers["Set-Cookie"] = cookie
        self._send(HTTPStatus.SEE_OTHER, headers=headers)

    def _loggedIn(self) -> bool:
        try:
            morsel = SimpleCookie(self.headers.get("Cookie") or "").get(_auth.cookie)
        except CookieError:
            morsel = None
        return _auth.loggedIn(morsel.value if morsel else None)

    def _cookie(self, value: str, maxAge: int) -> str:
        return (f"{_auth.cookie}={value}; Max-Age={maxAge}; Path=/; HttpOnly; SameSite=Lax"
                + (f"; Domain={_auth.site.domain}" if _auth.site else "")
                + ("; Secure" if _auth.secureCookie else ""))

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        path = url.path
        if path in ("/icon.png", "/favicon.ico"):
            self._send(HTTPStatus.OK, ICON_FILE.read_bytes(), contentType="image/png",
                       headers={"Cache-Control": "public, max-age=604800"})
            return
        if path == "/login":
            nxt = safeNext(parse_qs(url.query).get("next", ["/"])[0])
            if self._loggedIn():
                self._redirect(nxt)
            else:
                self._send(HTTPStatus.OK, renderLogin(nxt))
            return
        if path not in PAGES:
            self._send(HTTPStatus.NOT_FOUND, "Not found")
            return
        if not self._loggedIn():
            self._redirect(f"/login?next={quote(path)}")
            return
        try:
            self._send(HTTPStatus.OK, renderPage(path))
        except Exception:
            logging.exception("web: couldn't render the page")
            self._send(HTTPStatus.INTERNAL_SERVER_ERROR, "Something went wrong; see logs/anime.log.")

    do_HEAD = do_GET

    def do_POST(self) -> None:
        # Read before any refusal: closing with the body unread resets the
        # connection, and the browser may never see the answer.
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(min(length, 10_000)).decode("utf-8", "replace")
        action = urlsplit(self.path).path.strip("/")
        if action not in ("follow", "unfollow", "complete", "resume", "refresh", "login", "logout"):
            self._send(HTTPStatus.NOT_FOUND, "Not found")
            return
        # Forms posted from another site are refused.
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
            self._send(HTTPStatus.FORBIDDEN, "Cross-site request refused")
            return
        form = {k: v[0] for k, v in parse_qs(raw).items()}

        if action == "login":
            self._login(form)
            return
        if action == "logout":
            self._redirect("/login", cookie=self._cookie("", 0))
            return
        back = form.get("back") if form.get("back") in PAGES else "/"
        if not self._loggedIn():
            self._redirect(f"/login?next={quote(back)}")
            return
        if action == "refresh":
            startRefresh()
            self._redirect(back)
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
        self._redirect(f"{back}#a{aid}")

    def _login(self, form: dict[str, str]) -> None:
        nxt = safeNext(form.get("next"))
        if not _auth.enabled:
            self._redirect(nxt)
            return
        # Behind the tunnel every request comes from cloudflared; Cloudflare sets the visitor's IP.
        client = self.headers.get("CF-Connecting-IP") or self.client_address[0]
        result = _auth.tryLogin(client, form.get("password", ""))
        if result == "ok":
            logging.info(f"web: logged in from {client}")
            self._redirect(nxt, cookie=self._cookie(_auth.newSession(), SESSION_DAYS * 86400))
        elif result == "locked":
            logging.warning(f"web: too many failed logins from {client}")
            self._send(HTTPStatus.TOO_MANY_REQUESTS, renderLogin(nxt, "Too many tries. Wait a few minutes."))
        else:
            logging.info(f"web: wrong password from {client}")
            self._send(HTTPStatus.UNAUTHORIZED, renderLogin(nxt, "Wrong password."))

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
    global _auth
    try:
        _auth = Auth()
    except (AuthConfigError, SiteLoginError) as e:
        sys.exit(str(e))
    if not _auth.enabled and host not in ("127.0.0.1", "localhost", "::1"):
        sys.exit(f"Set ANIME_WEB_PASSWORD to serve on {host}: without it there's no login "
                 "(only allowed on 127.0.0.1).")
    if _auth.enabled and _auth.randomSecret:
        logging.warning("No ANIME_WEB_SECRET: logins won't survive a restart.")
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
