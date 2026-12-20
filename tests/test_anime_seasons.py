"""Which season pages a show is on, and marking followed shows completed."""
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from nyaa_checker.anime import cli
from nyaa_checker.anime.cli import airsIn, bucketFor, reportRows, startsAfter
from nyaa_checker.anime.db import AnimeDB


def ts(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp())


def show(**kw):
    row = {"anilist_id": 1, "season": "FALL", "year": 2026, "start_date": "2026-10-06", "status": "RELEASING",
           "episodes": 12, "next_episode": 12, "next_airing_at": ts("2026-12-22")}
    row.update(kw)
    return row


class AirsInTest(unittest.TestCase):
    def test_one_cour_stays_in_its_season(self):
        self.assertTrue(airsIn(show(), "FALL", 2026))
        self.assertFalse(airsIn(show(), "WINTER", 2027))

    def test_two_cour_runs_into_the_next_season(self):  # Nia Liston: 25 episodes, on episode 12
        nia = show(episodes=25)
        self.assertTrue(airsIn(nia, "FALL", 2026))
        self.assertTrue(airsIn(nia, "WINTER", 2027))
        self.assertFalse(airsIn(nia, "SPRING", 2027))

    def test_unknown_length_counts_as_one_cour(self):
        self.assertFalse(airsIn(show(episodes=None), "WINTER", 2027))
        # ...unless its schedule already runs past that
        self.assertTrue(airsIn(show(episodes=None, next_airing_at=ts("2027-01-05")), "WINTER", 2027))

    def test_finished_and_next_season_shows(self):
        self.assertFalse(airsIn(show(status="FINISHED", next_airing_at=None), "WINTER", 2027))
        winter = show(season="WINTER", year=2027, start_date="2027-01-08", status="NOT_YET_RELEASED",
                      episodes=None, next_episode=1, next_airing_at=ts("2027-01-08"))
        self.assertFalse(airsIn(winter, "FALL", 2026))
        self.assertTrue(airsIn(winter, "WINTER", 2027))
        self.assertTrue(startsAfter(winter, "FALL", 2026))
        self.assertFalse(startsAfter(show(), "FALL", 2026))


def media(aid, season="FALL", year=2026, start=(2026, 10, 6), status="RELEASING", episodes=12, nextEp=12,
          nextAir="2026-12-22"):
    return {"id": aid, "title": {"romaji": f"Show {aid}"}, "season": season, "seasonYear": year,
            "startDate": dict(zip(("year", "month", "day"), start)), "status": status, "format": "TV",
            "episodes": episodes, "popularity": 5000,
            "nextAiringEpisode": {"episode": nextEp, "airingAt": ts(nextAir)} if nextEp else None}


class PagesAndCompletedTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(tmp.name)
        p = mock.patch("nyaa_checker.anime.sync.isConfigured", return_value=False)
        p.start()
        self.addCleanup(p.stop)
        self.db = AnimeDB(Path("anime.db"))
        self.addCleanup(self.db.close)
        self.db.upsertShow(media(1))                                    # fall, one cour
        self.db.upsertShow(media(2, episodes=25))                       # fall, two cours
        self.db.upsertShow(media(3, "WINTER", 2027, (2027, 1, 8), "NOT_YET_RELEASED", None, 1, "2027-01-08"))
        self.db.upsertShow(media(4, "SUMMER", 2026, (2026, 7, 3), "FINISHED", 12, None))  # an old follow
        self.db.commit()
        for aid in (1, 2, 3, 4):
            self.db.follow(aid)
        # upsertShow's nextAiringEpisode shape may differ; set the airing data directly.
        for aid, nextEp, air in ((1, 12, "2026-12-22"), (2, 12, "2026-12-22"), (3, 1, "2027-01-08")):
            self.db.conn.execute("UPDATE shows SET next_episode=?, next_airing_at=? WHERE anilist_id=?",
                                 (nextEp, ts(air), aid))
        self.db.commit()

    def page(self, season, year, current):
        followed, completed = self.db.followedIDs(), self.db.completedIDs()
        bucket = bucketFor({"subsPleaseGraceDays": 7, "minPopularity": 0}, followed, completed)
        return {r["anilist_id"]: bucket(r) for r in reportRows(self.db, season, year, followed, completed, current)}

    def test_follows_by_season(self):
        with mock.patch.object(cli, "carryOverCutoff", return_value=datetime(2026, 4, 1).date()):
            self.assertEqual(self.page("FALL", 2026, True), {1: "following", 2: "following", 4: "following"})
            self.assertEqual(self.page("WINTER", 2027, False), {2: "following", 3: "following"})

    def test_completed_is_listed_apart_and_not_checked(self):
        self.assertTrue(self.db.complete(1))
        self.assertFalse(self.db.complete(1))
        self.assertNotIn(1, self.db.followedIDs())
        self.assertNotIn(1, [r["anilist_id"] for r in self.db.follows()])      # what check goes through
        self.assertEqual(self.db.completedIDs(), {1})
        with mock.patch.object(cli, "carryOverCutoff", return_value=datetime(2026, 4, 1).date()):
            self.assertEqual(self.page("FALL", 2026, True)[1], "completed")
            self.assertNotIn(1, self.page("WINTER", 2027, False))
            # An old season's completed show leaves the page with its season.
            self.db.complete(4)
            self.assertNotIn(4, self.page("FALL", 2026, True))
        self.assertTrue(self.db.resume(1))
        self.assertIn(1, self.db.followedIDs())

    def test_follow_again_clears_completed(self):
        self.db.complete(1)
        self.db.follow(1)
        self.assertIn(1, self.db.followedIDs())


if __name__ == "__main__":
    unittest.main()
