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
        # Migrate older databases that predate the seen_at column.
        cols = [row[1] for row in self.conn.execute("PRAGMA table_info(seen)")]
        if "seen_at" not in cols:
            self.conn.execute("ALTER TABLE seen ADD COLUMN seen_at TEXT")
            self.conn.execute("UPDATE seen SET seen_at = datetime('now') WHERE seen_at IS NULL")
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
        self.conn.commit()
        if cur.rowcount:
            logging.info(f"Pruned {cur.rowcount} DB entries older than {keep_days} days")
        return cur.rowcount

    def close(self) -> None:
        self.conn.close()
