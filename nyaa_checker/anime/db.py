"""SQLite store for the anime catalogue, follows and downloaded episodes."""
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DB_FILE = Path("db") / "anime.db"

# Catalogue states, computed from stored data (see classify()).
ON_SUBSPLEASE = "subsplease"
UPCOMING = "upcoming"      # hasn't started airing yet
PENDING = "pending"        # airing, but too early to say SubsPlease won't pick it up
MISSING = "missing"        # airing for a while and still not on SubsPlease


class AnimeDB:
    def __init__(self, path: Path = DB_FILE):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS shows (
                anilist_id INTEGER PRIMARY KEY,
                romaji TEXT, english TEXT, native TEXT,
                synonyms TEXT,            -- JSON list
                format TEXT, status TEXT,
                season TEXT, year INTEGER,
                start_date TEXT,          -- YYYY-MM-DD, may be partial/NULL
                episodes INTEGER,
                next_episode INTEGER, next_airing_at INTEGER,
                streaming TEXT,           -- JSON list of site names
                cover TEXT, site_url TEXT, description TEXT,
                subsplease_title TEXT,    -- sticky once matched
                subsplease_since TEXT,
                nyaa_groups TEXT,         -- JSON list from the last probe
                probed_at TEXT,
                updated_at TEXT
            );
            CREATE TABLE IF NOT EXISTS follows (
                anilist_id INTEGER PRIMARY KEY,
                from_episode INTEGER NOT NULL DEFAULT 1,
                search TEXT,              -- optional custom Nyaa search term
                followed_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            """
        )
        self._createDownloads()
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(shows)")}
        if "popularity" not in cols:
            self.conn.execute("ALTER TABLE shows ADD COLUMN popularity INTEGER")
        if "score" not in cols:
            self.conn.execute("ALTER TABLE shows ADD COLUMN score INTEGER")  # AniList 0-100
        followCols = {r[1] for r in self.conn.execute("PRAGMA table_info(follows)")}
        if "ep_offset" not in followCols:
            # Episodes in earlier seasons; NULL = not looked up yet.
            self.conn.execute("ALTER TABLE follows ADD COLUMN ep_offset INTEGER")
        self.conn.commit()

    _DOWNLOADS_SQL = """CREATE TABLE {name} (
        anilist_id INTEGER NOT NULL,
        episode INTEGER NOT NULL,
        release_title TEXT, guid TEXT NOT NULL, resolution TEXT, group_name TEXT,
        is_backup INTEGER NOT NULL DEFAULT 0,  -- 1 = another group's release, used while waiting for the main group
        source TEXT NOT NULL DEFAULT 'qbittorrent',  -- 'qbittorrent' (sent by check) or 'disk' (found in the library)
        added_at TEXT NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (anilist_id, episode, guid)
    )"""

    def _createDownloads(self) -> None:
        """An episode can have several downloads (a backup, then the main
        group's release). Older databases allowed one per episode; migrate."""
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(downloads)")}
        if not cols:
            self.conn.execute(self._DOWNLOADS_SQL.format(name="downloads"))
        elif "is_backup" not in cols:
            self.conn.execute(self._DOWNLOADS_SQL.format(name="downloads_new"))
            self.conn.execute(
                """INSERT INTO downloads_new (anilist_id, episode, release_title, guid, resolution, group_name, added_at)
                   SELECT anilist_id, episode, release_title, COALESCE(guid, ''), resolution, group_name, added_at
                   FROM downloads"""
            )
            self.conn.execute("DROP TABLE downloads")
            self.conn.execute("ALTER TABLE downloads_new RENAME TO downloads")
        elif "source" not in cols:
            self.conn.execute("ALTER TABLE downloads ADD COLUMN source TEXT NOT NULL DEFAULT 'qbittorrent'")
        self.conn.commit()

    # ---- shows -------------------------------------------------------------
    def upsertShow(self, media: dict[str, Any]) -> None:
        sd = media.get("startDate") or {}
        startDate = None
        if sd.get("year"):
            startDate = f"{sd['year']:04d}-{sd.get('month') or 1:02d}-{sd.get('day') or 1:02d}"
            if not sd.get("day"):
                startDate = None if not sd.get("month") else startDate  # month-only is a guess
        nxt = media.get("nextAiringEpisode") or {}
        streaming = sorted({l["site"] for l in media.get("externalLinks") or [] if l.get("type") == "STREAMING"})
        t = media["title"]
        self.conn.execute(
            """INSERT INTO shows (anilist_id, romaji, english, native, synonyms, format, status,
                   season, year, start_date, episodes, next_episode, next_airing_at, streaming,
                   cover, site_url, description, popularity, score, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, datetime('now'))
               ON CONFLICT(anilist_id) DO UPDATE SET
                   romaji=excluded.romaji, english=excluded.english, native=excluded.native,
                   synonyms=excluded.synonyms, format=excluded.format, status=excluded.status,
                   season=excluded.season, year=excluded.year, start_date=excluded.start_date,
                   episodes=excluded.episodes, next_episode=excluded.next_episode,
                   next_airing_at=excluded.next_airing_at, streaming=excluded.streaming,
                   cover=excluded.cover, site_url=excluded.site_url,
                   description=excluded.description, popularity=excluded.popularity,
                   score=excluded.score,
                   updated_at=excluded.updated_at""",
            (
                media["id"], t.get("romaji"), t.get("english"), t.get("native"),
                json.dumps(media.get("synonyms") or []), media.get("format"), media.get("status"),
                media.get("season"), media.get("seasonYear"), startDate, media.get("episodes"),
                nxt.get("episode"), nxt.get("airingAt"), json.dumps(streaming),
                (media.get("coverImage") or {}).get("medium"), media.get("siteUrl"),
                media.get("description"), media.get("popularity"),
                # averageScore is AniList's weighted score; it stays empty until
                # enough users have rated, so fall back to the plain mean.
                media.get("averageScore") or media.get("meanScore"),
            ),
        )

    def setSubsPlease(self, anilistID: int, spTitle: str) -> None:
        self.conn.execute(
            """UPDATE shows SET subsplease_title = ?,
                   subsplease_since = COALESCE(subsplease_since, datetime('now'))
               WHERE anilist_id = ?""",
            (spTitle, anilistID),
        )

    def setProbe(self, anilistID: int, groups: list[str]) -> None:
        self.conn.execute(
            "UPDATE shows SET nyaa_groups = ?, probed_at = datetime('now') WHERE anilist_id = ?",
            (json.dumps(groups), anilistID),
        )

    def shows(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM shows ORDER BY COALESCE(popularity, 0) DESC, romaji").fetchall()

    def show(self, anilistID: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM shows WHERE anilist_id = ?", (anilistID,)).fetchone()

    def findShows(self, text: str) -> list[sqlite3.Row]:
        like = f"%{text}%"
        return self.conn.execute(
            "SELECT * FROM shows WHERE romaji LIKE ? OR english LIKE ? OR synonyms LIKE ?",
            (like, like, like),
        ).fetchall()

    # ---- follows -----------------------------------------------------------
    def follow(self, anilistID: int, fromEpisode: int = 1, search: str | None = None,
               offset: int | None = None) -> None:
        """offset=None keeps any stored offset (or leaves it to be looked up)."""
        self.conn.execute(
            """INSERT INTO follows (anilist_id, from_episode, search, ep_offset) VALUES (?,?,?,?)
               ON CONFLICT(anilist_id) DO UPDATE SET from_episode=excluded.from_episode,
                   search=excluded.search, ep_offset=COALESCE(excluded.ep_offset, ep_offset)""",
            (anilistID, fromEpisode, search, offset),
        )
        self.conn.commit()

    def setOffset(self, anilistID: int, offset: int) -> None:
        self.conn.execute("UPDATE follows SET ep_offset = ? WHERE anilist_id = ?", (offset, anilistID))
        self.conn.commit()

    def unfollow(self, anilistID: int) -> bool:
        cur = self.conn.execute("DELETE FROM follows WHERE anilist_id = ?", (anilistID,))
        self.conn.commit()
        return cur.rowcount > 0

    def follows(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT f.*, s.* FROM follows f JOIN shows s USING (anilist_id) ORDER BY s.romaji"
        ).fetchall()

    def followedIDs(self) -> set[int]:
        return {r[0] for r in self.conn.execute("SELECT anilist_id FROM follows")}

    # ---- downloads ---------------------------------------------------------
    def downloadedEpisodes(self, anilistID: int) -> set[int]:
        return {r[0] for r in self.conn.execute(
            "SELECT episode FROM downloads WHERE anilist_id = ?", (anilistID,))}

    def downloadedGroups(self, anilistID: int) -> dict[int, set[str]]:
        """Episode -> lower-cased groups whose release was downloaded."""
        out: dict[int, set[str]] = {}
        for ep, group in self.conn.execute(
                "SELECT episode, group_name FROM downloads WHERE anilist_id = ?", (anilistID,)):
            out.setdefault(ep, set()).add((group or "").lower())
        return out

    def backupEpisodes(self, anilistID: int) -> set[int]:
        """Episodes that `check` downloaded a backup release for."""
        return {r[0] for r in self.conn.execute(
            "SELECT DISTINCT episode FROM downloads WHERE anilist_id = ? AND is_backup = 1", (anilistID,))}

    def recordOnDisk(self, anilistID: int, episode: int, fileName: str,
                     resolution: str | None, group: str) -> bool:
        """Remember an episode found in the library, so the database alone
        knows what you have (e.g. on a PC without the library). Returns True
        if it wasn't recorded before."""
        cur = self.conn.execute(
            """INSERT OR IGNORE INTO downloads
                   (anilist_id, episode, release_title, guid, resolution, group_name, source)
               VALUES (?,?,?,?,?,?, 'disk')""",
            (anilistID, episode, fileName, f"disk:{fileName}", resolution, group),
        )
        return cur.rowcount > 0

    def markDownloaded(self, anilistID: int, episode: int, title: str, guid: str,
                       resolution: str | None, group: str, isBackup: bool = False) -> None:
        self.conn.execute(
            """INSERT OR IGNORE INTO downloads
                   (anilist_id, episode, release_title, guid, resolution, group_name, is_backup)
               VALUES (?,?,?,?,?,?,?)""",
            (anilistID, episode, title, guid, resolution, group, int(isBackup)),
        )
        self.conn.commit()

    def commit(self) -> None:
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()


def classify(row: sqlite3.Row, graceDays: int, today: date | None = None) -> str:
    """Decide where a show stands relative to SubsPlease."""
    if row["subsplease_title"]:
        return ON_SUBSPLEASE
    today = today or datetime.now(timezone.utc).date()
    if row["status"] == "NOT_YET_RELEASED":
        return UPCOMING
    if not row["start_date"]:
        return PENDING if row["status"] == "RELEASING" else UPCOMING
    start = date.fromisoformat(row["start_date"])
    if start > today:
        return UPCOMING
    if today - start < timedelta(days=graceDays):
        return PENDING
    return MISSING


def allTitles(row: sqlite3.Row) -> list[str]:
    titles = [row["romaji"], row["english"]] + json.loads(row["synonyms"] or "[]")
    return [t for t in titles if t]
