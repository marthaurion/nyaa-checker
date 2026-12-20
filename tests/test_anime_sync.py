"""Turso sync and the web page, with a plain SQLite file standing in for Turso
(the same execute/commit calls as libsql's replica connection).

    python -m unittest discover tests
"""
import os
import sqlite3
import tempfile
import threading
import unittest
import http.cookiejar
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from nyaa_checker.anime import sync, web
from nyaa_checker.anime.auth import Auth, AuthConfigError
from nyaa_checker.anime.db import AnimeDB


class FakeRemote(sqlite3.Connection):
    """libsql's replica connection, minus the network: its file is "Turso"."""

    def sync(self):
        pass


def media(aid: int, title: str, season: str = "FALL", year: int = 2026) -> dict:
    return {"id": aid, "title": {"romaji": title}, "startDate": {"year": year, "month": 10, "day": 1},
            "season": season, "seasonYear": year,
            "status": "RELEASING" if season == "FALL" else "NOT_YET_RELEASED", "format": "TV",
            "popularity": 5000}


class SyncTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.remotePath = self.root / "turso.db"
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        for p in (mock.patch.object(sync, "isConfigured", return_value=True),
                  mock.patch.object(sync, "_replica", side_effect=self.openRemote),
                  mock.patch.object(sync, "REPLICA_PATH", self.remotePath)):
            p.start()
            self.addCleanup(p.stop)
        # The PC fills Turso, as `turso-upload` would.
        with self.machine("pc") as db:
            db.upsertShow(media(1, "Show One"))
            db.upsertShow(media(2, "Show Two"))
            db.upsertShow(media(3, "Next Season Show", "WINTER", 2027))
            db.commit()
            self.assertEqual(sync.upload(db.conn), 0)

    def openRemote(self):
        return sqlite3.connect(self.remotePath, factory=FakeRemote)

    @contextmanager
    def machine(self, name: str):
        """Run as one computer: its own folder (db/anime.db, db/turso/...)."""
        folder = self.root / name
        folder.mkdir(exist_ok=True)
        os.chdir(folder)
        with mock.patch.object(sync, "_lock", sync._Lock(sync.LOCK_PATH)):
            db = AnimeDB()
            try:
                yield db
            finally:
                db.close()

    def remoteFollow(self, aid: int):
        remote = self.openRemote()
        try:
            return remote.execute("SELECT unfollowed_at, ep_offset FROM follows WHERE anilist_id = ?",
                                  (aid,)).fetchone()
        finally:
            remote.close()

    def remoteCompleted(self, aid: int):
        remote = self.openRemote()
        try:
            return remote.execute("SELECT completed_at FROM follows WHERE anilist_id = ?", (aid,)).fetchone()[0]
        finally:
            remote.close()

    def test_follow_on_one_computer_reaches_the_other(self):
        with self.machine("web") as db:
            self.assertTrue(db.syncStart(hold=False))
            db.follow(1, 3, "custom", None)
            db.syncFinish()
        with self.machine("pc") as db:
            db.syncStart()
            db.syncFinish()
            self.assertEqual(db.followedIDs(), {1})
            self.assertEqual(db.followRow(1)["from_episode"], 3)
            self.assertEqual(db.followRow(1)["search"], "custom")

    def test_unfollow_travels_and_newer_wins(self):
        with self.machine("pc") as db:
            db.syncStart()
            db.follow(1)
            db.syncFinish()
        # The laptop, offline, edits the follow; the web page unfollows later.
        with self.machine("laptop") as db:
            db.syncStart()
            db.syncFinish()
            with mock.patch.object(sync, "_replica", side_effect=sync.SyncError("offline")):
                db.follow(1, 5)
                db.conn.execute("UPDATE follows SET updated_at = '2000-01-01 00:00:00' WHERE anilist_id = 1")
                db.syncFinish()
            self.assertGreater(sync.pending(db.conn), 0)
        with self.machine("web") as db:
            db.syncStart(hold=False)
            self.assertTrue(db.unfollow(1))
            db.syncFinish()
        self.assertIsNotNone(self.remoteFollow(1)[0])
        # Back online: the laptop's older edit doesn't undo the unfollow.
        with self.machine("laptop") as db:
            self.assertTrue(db.syncStart())
            db.syncFinish()
            self.assertEqual(db.followedIDs(), set())
            self.assertEqual(sync.pending(db.conn), 0)

    def test_looked_up_offset_does_not_beat_an_unfollow(self):
        with self.machine("pc") as db:
            db.syncStart()
            db.follow(1)
            db.syncFinish()
            db.syncStart()  # `check` starts...
            with self.machine("web") as web_db:  # ...the web page unfollows meanwhile...
                web_db.syncStart(hold=False)
                web_db.unfollow(1)
                web_db.syncFinish()
            os.chdir(self.root / "pc")
            db.setOffset(1, 12)  # ...and check looks up the offset.
            db.syncFinish()
        self.assertIsNotNone(self.remoteFollow(1)[0])

    def test_downloads_from_both_computers_add_up(self):
        for name, ep in (("pc", 1), ("laptop", 2)):
            with self.machine(name) as db:
                db.syncStart()
                db.follow(1)
                db.markDownloaded(1, ep, f"[SubsPlease] Show One - 0{ep}", f"guid{ep}", "720p", "SubsPlease")
                db.syncFinish()
        with self.machine("pc") as db:
            db.syncStart()
            db.syncFinish()
            self.assertEqual(db.downloadedEpisodes(1), {1, 2})

    def test_unreachable_keeps_changes_for_later(self):
        with self.machine("pc") as db:
            with mock.patch.object(sync, "_replica", side_effect=sync.SyncError("couldn't reach Turso")):
                self.assertFalse(db.syncStart())
                db.follow(2)
                db.syncFinish()
                self.assertEqual(db.followedIDs(), {2})
            self.assertTrue(db.syncStart())  # sends first, then takes Turso's copy in
            db.syncFinish()
            self.assertEqual(db.followedIDs(), {2})
        self.assertIsNone(self.remoteFollow(2)[0])

    def test_backup_once_a_day(self):
        with self.machine("pc") as db:
            db.syncStart(hold=False)
            db.syncStart(hold=False)
        self.assertEqual(len(list((self.root / "pc" / "db" / "backups").glob("anime_*.db"))), 1)

    @mock.patch("nyaa_checker.anime.web._seasons",
                return_value={"/": ("FALL", 2026), "/next": ("WINTER", 2027)})
    def test_web_page_follow_and_unfollow(self, _seasons):
        with self.machine("web"):
            server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            base = f"http://127.0.0.1:{server.server_address[1]}"
            web._lastSync = 0.0

            page = urllib.request.urlopen(base + "/").read().decode()
            self.assertIn("Show One", page)
            self.assertNotIn("Next Season Show", page)
            self.assertIn('action="/follow"', page)
            self.assertIn('href="/next"', page)
            self.assertIn('rel="icon" type="image/png" href="/icon.png"', page)
            icon = urllib.request.urlopen(base + "/favicon.ico")
            self.assertEqual(icon.headers["Content-Type"], "image/png")
            self.assertEqual(icon.read(4)[1:], b'PNG')

            data = urllib.parse.urlencode({"id": 1, "from": "4", "search": "", "offset": ""}).encode()
            page = urllib.request.urlopen(base + "/follow", data=data).read().decode()
            self.assertIn("Unfollow", page)
            self.assertEqual(self.remoteFollow(1), (None, None))

            # The next season's page, and following from it comes back to it.
            page = urllib.request.urlopen(base + "/next").read().decode()
            self.assertIn("Next Season Show", page)
            self.assertNotIn("Show One", page)
            data = urllib.parse.urlencode({"id": 3, "back": "/next"}).encode()
            resp = urllib.request.urlopen(base + "/follow", data=data)
            self.assertEqual(urllib.parse.urlsplit(resp.url).path, "/next")
            self.assertEqual(self.remoteFollow(3), (None, None))
            # A next-season follow stays on its own season's page.
            page = urllib.request.urlopen(base + "/").read().decode()
            self.assertNotIn("Next Season Show", page)

            # Completed: listed apart, with Resume; check no longer sees it.
            data = urllib.parse.urlencode({"id": 1}).encode()
            page = urllib.request.urlopen(base + "/complete", data=data).read().decode()
            self.assertIn("Completed <span", page)
            self.assertIn('action="/resume"', page)
            self.assertIsNotNone(self.remoteCompleted(1))
            data = urllib.parse.urlencode({"id": 1}).encode()
            page = urllib.request.urlopen(base + "/resume", data=data).read().decode()
            self.assertNotIn('action="/resume"', page)
            self.assertIsNone(self.remoteCompleted(1))

            # Refresh now starts one refresh at a time.
            with mock.patch.object(web.subprocess, "Popen") as popen:
                popen.return_value.poll.return_value = None  # still running
                popen.return_value.wait.return_value = 0
                for _ in range(2):
                    data = urllib.parse.urlencode({"back": "/next"}).encode()
                    page = urllib.request.urlopen(base + "/refresh", data=data).read().decode()
                self.assertEqual(popen.call_count, 1)
                self.assertIn("refresh", popen.call_args.args[0])
                self.assertIn("--next", popen.call_args.args[0])
                self.assertIn("Refreshing…", page)
            web._refreshProc = None

            data = urllib.parse.urlencode({"id": 1}).encode()
            urllib.request.urlopen(base + "/unfollow", data=data).read()
            self.assertIsNotNone(self.remoteFollow(1)[0])

            req = urllib.request.Request(base + "/follow", data=urllib.parse.urlencode({"id": 1}).encode(),
                                         headers={"Origin": "https://evil.example"})
            with self.assertRaises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(req)
            self.assertEqual(err.exception.code, 403)

    def startServer(self) -> str:
        server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def test_web_login(self):
        password = "correct horse battery"
        with mock.patch.object(web, "_auth", Auth({"ANIME_WEB_PASSWORD": password})), self.machine("web"):
            base = self.startServer()
            browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

            def post(path, **fields):
                return browser.open(base + path, data=urllib.parse.urlencode(fields).encode())

            # Logged out: pages and changes go to the login page; the icon doesn't.
            resp = browser.open(base + "/next")
            self.assertEqual(urllib.parse.urlsplit(resp.url).path, "/login")
            # "no-referrer" would make browsers send "Origin: null" on form posts.
            self.assertEqual(resp.headers["Referrer-Policy"], "same-origin")
            self.assertIn('type="password"', resp.read().decode())
            self.assertEqual(post("/follow", id=1).url.split("?")[0], base + "/login")
            self.assertIsNone(self.remoteFollow(1))
            self.assertEqual(browser.open(base + "/icon.png").status, 200)

            with self.assertRaises(urllib.error.HTTPError) as err:
                post("/login", password="nope", next="/next")
            self.assertEqual(err.exception.code, 401)

            # Logging in goes back to where you were, and changes work.
            resp = post("/login", password=password, next="/next")
            self.assertEqual(urllib.parse.urlsplit(resp.url).path, "/next")
            self.assertIn("Next Season Show", resp.read().decode())
            post("/follow", id=1)
            self.assertEqual(self.remoteFollow(1), (None, None))

    def test_web_logout(self):
        auth = Auth({"ANIME_WEB_PASSWORD": "correct horse battery"})
        with mock.patch.object(web, "_auth", auth), self.machine("web"):
            base = self.startServer()
            browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            login = urllib.parse.urlencode({"password": auth.password}).encode()
            self.assertIn("Log out", browser.open(base + "/login", data=login).read().decode())
            self.assertEqual(browser.open(base + "/logout", data=b"").url, base + "/login")
            self.assertIn("/login", browser.open(base + "/").url)

    def test_shared_login(self):
        env = {"SITE_DOMAIN": "example.com", "SITE_PASSWORD": "the shared password", "SITE_SECRET": "s" * 64}
        auth = Auth({"ANIME_WEB_PASSWORD": "correct horse battery", **env})
        self.assertEqual(auth.cookie, "site_session")
        self.assertEqual(auth.tryLogin("a", "correct horse battery"), "wrong")
        self.assertEqual(auth.tryLogin("a", "the shared password"), "ok")
        # Each service has its own password, but their cookies work for each other.
        self.assertTrue(Auth(env).validSession(auth.newSession()))

    def test_login_attempts_are_limited(self):
        auth = Auth({"ANIME_WEB_PASSWORD": "correct horse battery"})
        results = [auth.tryLogin("1.2.3.4", "wrong", now=1000.0 + i) for i in range(6)]
        self.assertEqual(results, ["wrong"] * 5 + ["locked"])
        self.assertEqual(auth.tryLogin("1.2.3.4", "correct horse battery", now=1010.0), "locked")
        self.assertEqual(auth.tryLogin("5.6.7.8", "correct horse battery", now=1010.0), "ok")
        self.assertEqual(auth.tryLogin("1.2.3.4", "correct horse battery", now=1000.0 + 16 * 60), "ok")

    def test_sessions(self):
        auth = Auth({"ANIME_WEB_PASSWORD": "correct horse battery", "ANIME_WEB_SECRET": "s" * 64})
        cookie = auth.newSession()
        self.assertTrue(auth.validSession(cookie))
        self.assertFalse(auth.validSession(cookie[:-1] + ("0" if cookie[-1] != "0" else "1")))
        # Same secret after a restart: still logged in. A new password logs everyone out.
        self.assertTrue(Auth({"ANIME_WEB_PASSWORD": "correct horse battery",
                              "ANIME_WEB_SECRET": "s" * 64}).validSession(cookie))
        self.assertFalse(Auth({"ANIME_WEB_PASSWORD": "another password!",
                               "ANIME_WEB_SECRET": "s" * 64}).validSession(cookie))
        with self.assertRaises(AuthConfigError):
            Auth({"ANIME_WEB_PASSWORD": "change-me"})


if __name__ == "__main__":
    unittest.main()
