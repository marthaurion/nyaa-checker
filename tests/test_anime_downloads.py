"""Handing releases to qBittorrent: .torrent files are fetched one at a time and
only episodes qBittorrent took are recorded."""
import argparse
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import requests
from qbittorrentapi.exceptions import Conflict409Error

from nyaa_checker.anime import cli, sources
from nyaa_checker.anime.db import AnimeDB
from nyaa_checker.shared.config import ANIME_DEFAULTS
from nyaa_checker.shared.torrentHandler import QBHandler

TORRENT = b"d8:announce3:foo4:infod4:name1:xee"


def response(status=200, content=TORRENT, headers=None):
    r = requests.Response()
    r.status_code, r._content = status, content
    r.headers.update(headers or {})
    return r


class FetchTorrentTest(unittest.TestCase):
    def fetch(self, *results):
        session = mock.Mock()
        session.get.side_effect = results
        with mock.patch.object(sources.time, "sleep") as sleep:
            try:
                return sources.fetchTorrent(session, "u"), [c.args[0] for c in sleep.call_args_list]
            finally:
                self.calls = session.get.call_count

    def test_retries_dropped_connection_and_429(self):
        got, waits = self.fetch(requests.ConnectionError(), response(429, headers={"Retry-After": "30"}), response())
        self.assertEqual(got, TORRENT)
        self.assertEqual(waits, [5, 30])

    def test_block_is_not_retried(self):
        with self.assertRaises(requests.HTTPError):
            self.fetch(response(403))
        self.assertEqual(self.calls, 1)

    def test_gives_up_and_refuses_html(self):
        with self.assertRaises(requests.ConnectionError):
            self.fetch(*[requests.ConnectionError()] * 3)
        self.assertEqual(self.calls, 3)
        with self.assertRaises(requests.RequestException):
            self.fetch(response(content=b"<html>"))


class AddTorrentFileTest(unittest.TestCase):
    def handler(self, **kw):
        h = QBHandler.__new__(QBHandler)
        h.qb, h.savePath = mock.Mock(**kw), "x"
        return h

    def test_already_there_counts_as_added(self):
        h = self.handler()
        h.qb.torrents_add.side_effect = Conflict409Error()
        h.qb.torrents_info.return_value = ["it"]
        self.assertTrue(h.addTorrentFile(TORRENT, "t", "abc"))
        h.qb.torrents_info.return_value = []
        with self.assertLogs(level="ERROR"):
            self.assertFalse(h.addTorrentFile(TORRENT, "t", "abc"))


class CheckTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        release = lambda ep: sources.NyaaRelease(str(ep), f"[SubsPlease] Show One - {ep:02} (720p) [AAAAAAAA].mkv",
                                                 f"link{ep}", datetime(2026, 11, 1, tzinfo=timezone.utc), 5, True, False)
        self.qb = mock.Mock()
        self.qb.addTorrentFile.return_value = True
        for p in (mock.patch("nyaa_checker.anime.sync.isConfigured", return_value=False),
                  mock.patch.object(cli, "getAnimeConfig", return_value={**ANIME_DEFAULTS, "savePath": tmp.name}),
                  mock.patch.object(cli, "QBHandler", return_value=self.qb),
                  mock.patch("nyaa_checker.anime.downloader.fetchNyaa",
                             return_value=[release(ep) for ep in (1, 2, 3)]),
                  mock.patch("time.sleep"), mock.patch("builtins.print")):
            p.start()
            self.addCleanup(p.stop)
        db = AnimeDB()
        db.upsertShow({"id": 1, "title": {"romaji": "Show One"}, "season": "FALL", "seasonYear": 2026,
                       "startDate": {"year": 2026, "month": 10, "day": 1}, "status": "FINISHED", "format": "TV",
                       "episodes": 3, "popularity": 5000})
        db.follow(1, offset=0)
        db.close()

    def check(self, fetch):
        with mock.patch.object(cli, "fetchTorrent", side_effect=fetch), self.assertLogs(level="INFO") as logs:
            cli.cmdCheck(argparse.Namespace(dry_run=False, full=True))
        db = AnimeDB()
        try:
            return db.downloadedEpisodes(1), "\n".join(logs.output)
        finally:
            db.close()

    def test_failed_episode_is_tried_again(self):
        have, log = self.check([TORRENT, requests.ConnectionError("dropped"), TORRENT])
        self.assertEqual(have, {1, 3})
        self.assertIn("1 failed", log)
        have, log = self.check([TORRENT])
        self.assertEqual(have, {1, 2, 3})
        self.assertNotIn("failed", log)

    def test_rejected_by_qbittorrent_is_not_recorded(self):
        self.qb.addTorrentFile.side_effect = [True, False, True]
        self.assertEqual(self.check([TORRENT] * 3)[0], {1, 3})

    def test_block_stops_the_run(self):
        have, _ = self.check([TORRENT, requests.HTTPError(response=response(403))])
        self.assertEqual(have, {1})


if __name__ == "__main__":
    unittest.main()
