import logging
import sqlite3
from pathlib import Path

DB_FILE = Path("db") / "nyaa_ln.db"


class LNTracker():
    def __init__(self):
        DB_FILE.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(DB_FILE))
        self.conn.execute(
            """CREATE TABLE IF NOT EXISTS seen (
                guid TEXT PRIMARY KEY,
                title TEXT,
                seen_at TEXT NOT NULL DEFAULT (datetime('now'))
            )"""
        )
        # Skipped releases of followed series already reported, so each is only
        # reported once rather than every run until it drops off the pages.
        self.conn.execute(
            """CREATE TABLE IF NOT EXISTS reported (
                guid TEXT PRIMARY KEY,
                title TEXT,
                reported_at TEXT NOT NULL DEFAULT (datetime('now'))
            )"""
        )
        self.conn.commit()

    def wasReported(self, guid: str) -> bool:
        return self.conn.execute("SELECT 1 FROM reported WHERE guid = ?", (guid,)).fetchone() is not None

    def markReported(self, guid: str, title: str) -> None:
        self.conn.execute("INSERT OR IGNORE INTO reported (guid, title) VALUES (?, ?)", (guid, title))
        self.conn.commit()

    def isNew(self, guid: str) -> bool:
        cur = self.conn.execute("SELECT 1 FROM seen WHERE guid = ?", (guid,))
        return cur.fetchone() is None

    def markSeen(self, guid: str, title: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO seen (guid, title, seen_at) VALUES (?, ?, datetime('now'))",
            (guid, title),
        )
        self.conn.commit()

    def prune(self, keep_days: int = 365) -> int:
        """Delete entries older than keep_days. Safe because only recent pages
        are ever re-scraped, so a pruned row cannot reappear."""
        cur = self.conn.execute(
            "DELETE FROM seen WHERE seen_at < datetime('now', ?)", (f"-{keep_days} days",)
        )
        self.conn.execute(
            "DELETE FROM reported WHERE reported_at < datetime('now', ?)", (f"-{keep_days} days",)
        )
        self.conn.commit()
        if cur.rowcount:
            logging.info(f"Pruned {cur.rowcount} DB entries older than {keep_days} days")
        return cur.rowcount

    def close(self) -> None:
        self.conn.close()
