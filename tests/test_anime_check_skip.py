"""When `anime check` can skip searching Nyaa for a show (nothingDue)."""
import unittest
from datetime import datetime, timezone

from nyaa_checker.anime.cli import nothingDue

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc).timestamp()
HOUR = 3600


def follow(**kw):
    row = {"next_episode": 11, "next_airing_at": NOW + 2 * 24 * HOUR, "status": "RELEASING",
           "episodes": 12, "from_episode": 1, "probed_at": "2026-12-08 08:00:00"}  # 4h ago
    row.update(kw)
    return row


def due(f, have=frozenset(range(1, 11)), haveGroups=None, backups=None, recheck=12):
    return nothingDue(f, set(have), haveGroups or {}, backups or {}, recheck, now=NOW)


class NothingDueTest(unittest.TestCase):
    def test_all_aired_episodes_here_skips(self):
        self.assertIn("have up to ep 10", due(follow()))

    def test_missing_aired_episode_searches(self):
        self.assertIsNone(due(follow(), have=range(1, 10)))

    def test_episodes_before_from_episode_dont_count(self):
        self.assertIsNotNone(due(follow(from_episode=5), have=range(5, 11)))

    def test_schedule_out_of_date_searches(self):
        self.assertIsNone(due(follow(next_airing_at=NOW - HOUR)))

    def test_searched_too_long_ago_searches(self):
        self.assertIsNone(due(follow(probed_at="2026-12-07 20:00:00")))  # 16h ago
        self.assertIsNone(due(follow(probed_at=None)))

    def test_backup_waiting_for_main_group_searches(self):
        backups = {10: {"erai-raws"}}
        self.assertIsNone(due(follow(), haveGroups={10: {"erai-raws"}}, backups=backups))
        # The main group's release arrived: nothing owed.
        self.assertIsNotNone(due(follow(), haveGroups={10: {"erai-raws", "subsplease"}}, backups=backups))

    def test_finished_show(self):
        f = follow(next_episode=None, next_airing_at=None, status="FINISHED")
        self.assertIsNone(due(f, have=range(1, 12)))
        self.assertIn("finished airing", due(f, have=range(1, 13)))

    def test_unknown_schedule_searches(self):
        self.assertIsNone(due(follow(next_episode=None, next_airing_at=None)))

    def test_not_started_yet_skips(self):
        self.assertIn("nothing aired yet", due(follow(next_episode=1), have=()))


if __name__ == "__main__":
    unittest.main()
