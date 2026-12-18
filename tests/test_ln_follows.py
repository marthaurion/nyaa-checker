"""Checking titles the LN publisher filter skips against the series you follow."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nyaa_checker.ln import scraper
from nyaa_checker.ln.follows import Matcher, Series, describe, notANovel, parseSnapshot, volumes


def series(name, english=None, owned=()):
    return Series(name, english or name, frozenset(float(v) for v in owned))


FOLLOWS = [
    series("Apothecary Diaries", "The Apothecary Diaries", range(1, 16)),
    series("Tale of the Secret Saint", "A Tale of the Secret Saint", range(1, 9)),
    series("Average Loli", "Didn't I Say to Make My Abilities Average in the Next Life?!", range(1, 19)),
    series("Overlord", owned=range(1, 16)),
    series("Keiken", "You Were Experienced, I Was Not: Our Dating Story", [1, 2, 3]),
    series("Banished", "Banished from the Hero\ufffds Party, I Decided to Live a Quiet Life in the Countryside", [1]),
]


class VolumesTest(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(volumes("X v01-03 [Yen Press]"), [1, 2, 3])
        self.assertEqual(volumes("X - Volume 02 Part 1 [J-Novel Club]"), [2])
        self.assertEqual(volumes("X Vol. 9 [Seven Seas] [Kobo]"), [9])
        self.assertEqual(volumes("X v06.5 [Yen Press]"), [6.5])
        self.assertEqual(volumes("The Apothecary Diaries 01-15 [CleanBookGuy]"), list(map(float, range(1, 16))))
        self.assertEqual(volumes("X - Side Stories [J-Novel Club]"), [])
        self.assertEqual(volumes("86--EIGHTY-SIX v01-14 [Yen Press]"), list(map(float, range(1, 15))))


class MatcherTest(unittest.TestCase):
    def setUp(self):
        self.m = Matcher(FOLLOWS)

    def name(self, title):
        found = self.m.match(title)
        return found.series.name if found else None

    def test_english_title_with_punctuation_and_article(self):
        self.assertEqual(self.name("Apothecary Diaries v16 [Premium]"), "Apothecary Diaries")
        self.assertEqual(self.name("Didn't I Say to Make My Abilities Average in the Next Life - Volume 19"),
                         "Average Loli")

    def test_mangled_apostrophe(self):
        self.assertEqual(self.name("Banished from the Hero's Party, I Decided to Live a Quiet Life in the "
                                   "Countryside v02 [Group]"), "Banished")

    def test_title_shorter_than_english_title(self):
        self.assertEqual(self.name("You Were Experienced, I Was Not v04 [Group]"), "Keiken")

    def test_romaji_slash_english(self):
        self.assertEqual(self.name("Keiken Zumi na Kimi to / You Were Experienced, I Was Not - Our Dating Story "
                                   "v04 [Premium]"), "Keiken")

    def test_one_word_name_matches_only_exactly(self):
        self.assertEqual(self.name("Overlord v17 [Group]"), "Overlord")
        self.assertIsNone(self.name("Overlord Princess Diaries v01 [Group]"))

    def test_unrelated_titles(self):
        self.assertIsNone(self.name("That Time I Got Reincarnated as a Slime v22 [Yen Press]"))
        self.assertIsNone(self.name("Tale of the Wizrain Kingdom v01 [Yen Press]"))

    def test_owned_and_missing(self):
        self.assertEqual(describe(self.m.match("The Apothecary Diaries v15-17 [Group]")), "not owned: v16-17")
        self.assertEqual(describe(self.m.match("The Apothecary Diaries v15 [Group]")), "all owned")
        self.assertEqual(describe(self.m.match("The Apothecary Diaries Side Stories [Group]")),
                         "volume not recognised")

    def test_side_series_counts_as_not_owned(self):
        found = self.m.match("A Tale of the Secret Saint ZERO v01-03 [Seven Seas]")
        self.assertTrue(found.sideSeries)
        self.assertIn("side series", describe(found))
        self.assertEqual(found.missing, [1, 2, 3])


class NotANovelTest(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(notANovel("Days with My Stepsister v01-04 [Audiobook] [Yen Audio]"), "audiobook")
        self.assertEqual(notANovel("The Eminence in Shadow v01-15 (2021-2026) (Digital) (1r0n, Ushi)"), "manga")
        self.assertEqual(notANovel("The Angel Next Door Spoils Me Rotten 001-029 as v01-07 (Oak)"), "manga")
        self.assertEqual(notANovel("[aumakua] Kumo desu ga nani ka 81-2"), "chapters")
        self.assertIsNone(notANovel("Didn't I Say to Make My Abilities Average in the Next Life! v01-v21 [Airship]"))
        self.assertIsNone(notANovel("The Apothecary Diaries 01-15 [J-Novel Club] [CleanBookGuy]"))


class SnapshotTest(unittest.TestCase):
    def test_parse_and_drop_pending_completed(self):
        body = json.dumps({"schema": 1, "series": [
            {"name": "A", "english_title": "Alpha", "owned": [1.0, 2.0]},
            {"name": "B", "english_title": "", "owned": []},
            {"name": "C", "english_title": "Gamma", "owned": []}]})
        got = parseSnapshot(body, {"C": "Dropped"})
        self.assertEqual([(s.name, s.english_title, s.owned) for s in got],
                         [("A", "Alpha", frozenset({1.0, 2.0})), ("B", "B", frozenset())])


PAGE = [
    ("1", "The Apothecary Diaries v16 [Premium Group]", "magnet:?a"),     # followed, filtered, not owned
    ("2", "The Apothecary Diaries v15 [Premium Group]", "magnet:?b"),     # followed, filtered, owned
    ("3", "Some Other Series v01 [Premium Group]", "magnet:?c"),          # filtered, not followed
    ("5", "The Apothecary Diaries v16-17 [Audiobook] [Yen Audio]", "magnet:?e"),  # followed, but audio
    ("4", "Overlord v17 [Yen Press] [Stick]", "magnet:?d"),               # passes the filter
]


class ScrapeReportTest(unittest.TestCase):
    """scrapePages writes every title to logs/ln_checked.log and warns, once, about
    filtered releases of followed series."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.old = os.getcwd()
        os.chdir(self.dir.name)
        pages = {1: PAGE, 2: []}
        self.patches = [
            mock.patch.object(scraper, "scrapeSinglePage", lambda session, page: pages.get(page, [])),
            mock.patch.object(scraper, "loadFollows", lambda: FOLLOWS),
            mock.patch.object(scraper, "getNyaaStartPage", lambda: 1),
            mock.patch.object(scraper.time, "sleep", lambda s: None),
            mock.patch("builtins.print", lambda *a, **k: None),
        ]
        for p in self.patches:
            p.start()
        self.qb = mock.MagicMock()
        self.qb.addToQB.return_value = True
        self.patches.append(mock.patch.object(scraper, "QBHandler", lambda: self.qb))
        self.patches[-1].start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        os.chdir(self.old)
        self.dir.cleanup()

    def run_once(self, dry_run=False):
        with self.assertLogs(level="INFO") as logs:
            scraper.scrapePages(max_pages=3, dry_run=dry_run)
        warnings = [r.getMessage() for r in logs.records if r.levelname == "WARNING"]
        return warnings, Path("logs/ln_checked.log").read_text(encoding="utf-8")

    def test_reports_once_and_logs_everything(self):
        warnings, checked = self.run_once()
        self.assertEqual(len(warnings), 1)
        self.assertIn("The Apothecary Diaries v16", warnings[0])
        self.assertIn("not owned: v16", warnings[0])
        self.assertIn("https://nyaa.si/view/1", warnings[0])
        lines = checked.splitlines()
        self.assertEqual(len(lines), 5)
        self.assertTrue(lines[0].startswith("SKIPPED") and "not owned: v16" in lines[0])
        self.assertTrue(lines[1].startswith("SKIPPED") and "all owned" in lines[1])
        self.assertTrue(lines[2].startswith("skipped "))
        self.assertTrue(lines[3].startswith("skipped ") and "looks like audiobook" in lines[3])
        self.assertTrue(lines[4].startswith("queued "))
        self.qb.addToQB.assert_called_once()

        # Next run: nothing new to warn about, the queued one is already here.
        warnings, checked = self.run_once()
        self.assertEqual(warnings, [])
        self.assertTrue(checked.splitlines()[4].startswith("have "))
        self.assertTrue(Path("logs/ln_checked.log.1").exists())

    def test_dry_run_sends_nothing_and_remembers_nothing(self):
        warnings, checked = self.run_once(dry_run=True)
        self.assertEqual(len(warnings), 1)
        self.assertTrue(checked.splitlines()[4].startswith("would queue"))
        self.qb.addToQB.assert_not_called()
        warnings, _ = self.run_once(dry_run=True)
        self.assertEqual(len(warnings), 1)


if __name__ == "__main__":
    unittest.main()
