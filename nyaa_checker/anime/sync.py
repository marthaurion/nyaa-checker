"""Share db/anime.db between computers (and the web catalog) through Turso.

The same approach as comic-downloader's turso_sync.py: every command still
reads and writes the local db/anime.db with sqlite3, so nothing waits on the
network mid-run. Triggers note each changed row in a local-only _sync_outbox
table, and Turso is only touched at the edges of a command:

- start: send the outbox (including changes from an offline run), then copy
  Turso's data into anime.db, so changes made elsewhere (a follow on the web
  page, episodes the laptop downloaded) arrive. A copy of anime.db is kept in
  db/backups/ first, one a day for a week.
- finish: send the outbox again.

A follow or show only replaces Turso's copy if it changed later than that copy
(updated_at), so an old offline change can't undo a newer one. Unfollowing
keeps the row (unfollowed_at), so it travels like any other change. Downloads
are only ever added.

If Turso can't be reached, the command carries on with the local file and a
warning; its changes stay in the outbox and go up next time. anime.db is only
replaced by Turso's copy once the outbox has been fully sent, so nothing
unsent is ever overwritten.

Only one command syncs at a time (db/turso/sync.lock). Long commands (check,
refresh) hold it until they finish; another command started meanwhile works
locally, and its changes go up when the long one finishes.

Without a "turso" section in config/config.json (or TURSO_URL and
TURSO_AUTH_TOKEN in the environment), none of this happens.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import time
from datetime import date
from pathlib import Path
from typing import Any

from ..shared.config import getTursoConfig

DB_DIR = Path("db")
DB_FILE = DB_DIR / "anime.db"
TURSO_DIR = DB_DIR / "turso"
REPLICA_PATH = TURSO_DIR / "replica.db"
URL_PATH = TURSO_DIR / "url.txt"  # which database the replica belongs to (not the token)
LOCK_PATH = TURSO_DIR / "sync.lock"
BACKUP_DIR = DB_DIR / "backups"
KEEP_BACKUPS = 7
LOCK_WAIT = 30  # seconds a long command waits for another command's sync
ROWS_PER_STATEMENT = 80
MARKER_TABLE = "_sync_meta"  # exists in Turso once `turso-upload` has filled it
OUTBOX = "_sync_outbox"

# Shared tables: their key columns, and the column a row has to be newer in to win.
TABLES: dict[str, tuple[tuple[str, ...], str | None]] = {
    "shows": (("anilist_id",), "updated_at"),
    "follows": (("anilist_id",), "updated_at"),
    "downloads": (("anilist_id", "episode", "guid"), None),
}

log = logging.getLogger("turso")


class SyncError(Exception):
    pass


def isConfigured() -> bool:
    return getTursoConfig() is not None


# ---------------------------------------------------------------- local side
def installOutbox(conn: sqlite3.Connection) -> None:
    """The local-only change log and the triggers that fill it. The key
    columns have no type, so ids stay numbers."""
    conn.execute(f"CREATE TABLE IF NOT EXISTS {OUTBOX} (tbl TEXT NOT NULL, k1, k2, k3)")
    for table, (keys, _) in TABLES.items():
        vals = ", ".join([f"NEW.{k}" for k in keys] + ["NULL"] * (3 - len(keys)))
        for event in ("INSERT", "UPDATE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS _sync_{table}_{event.lower()} AFTER {event} ON {table} "
                f"BEGIN INSERT INTO {OUTBOX} (tbl, k1, k2, k3) VALUES ('{table}', {vals}); END")
    conn.commit()


def snapshot(db: Path) -> None:
    """Copy anime.db into db/backups/ (once a day), keeping the newest
    KEEP_BACKUPS. A mirror copies mistakes too, so these are the way back."""
    if not db.exists():
        return
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    target = BACKUP_DIR / f"anime_{date.today():%Y-%m-%d}.db"
    if target.exists():
        return
    src = sqlite3.connect(db, timeout=30)
    dst = sqlite3.connect(target)
    try:
        with dst:
            src.backup(dst)
    finally:
        src.close()
        dst.close()
    for old in sorted(BACKUP_DIR.glob("anime_*.db"))[:-KEEP_BACKUPS]:
        old.unlink(missing_ok=True)


def pending(conn: sqlite3.Connection) -> int:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (OUTBOX,)).fetchone():
        return 0
    (n,) = conn.execute(f"SELECT count(*) FROM {OUTBOX}").fetchone()
    return n


# ---------------------------------------------------------------- lock
class _Lock:
    """An OS file lock: released automatically if the process dies."""

    def __init__(self, path: Path):
        self.path = path
        self._file: Any = None

    def acquire(self, wait: float = 0) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + wait
        while True:
            f = self.path.open("a+")
            try:
                if os.name == "nt":
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)  # pyright: ignore[reportAttributeAccessIssue]
                else:
                    import fcntl
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)  # pyright: ignore[reportAttributeAccessIssue]
                self._file = f
                return True
            except OSError:
                f.close()
                if time.monotonic() >= deadline:
                    return False
                time.sleep(1)

    def release(self) -> None:
        if self._file is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)  # pyright: ignore[reportAttributeAccessIssue]
        except OSError:
            pass
        self._file.close()  # closing also drops a POSIX flock
        self._file = None

    @property
    def held(self) -> bool:
        return self._file is not None


_lock = _Lock(LOCK_PATH)


# ---------------------------------------------------------------- Turso side
def _replica() -> Any:
    """A libsql connection to the embedded replica in db/turso, synced with Turso."""
    import libsql  # pyright: ignore[reportMissingImports]

    creds = getTursoConfig()
    if creds is None:
        raise SyncError('no Turso settings; add a "turso" section to config/config.json')
    url, token = creds
    TURSO_DIR.mkdir(parents=True, exist_ok=True)
    if not URL_PATH.exists() or URL_PATH.read_text(encoding="utf-8").strip() != url:
        # a replica of another database (or none yet): start it afresh
        for p in TURSO_DIR.glob(REPLICA_PATH.name + "*"):
            p.unlink()
        URL_PATH.write_text(url, encoding="utf-8")
    try:
        remote = libsql.connect(str(REPLICA_PATH), sync_url=url, auth_token=token)
        remote.sync()
    except Exception as e:  # libsql's errors aren't one type
        raise SyncError(f"couldn't reach Turso ({type(e).__name__}: {e})") from e
    return remote


def _columns(conn: Any, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def _initialized(remote: Any) -> bool:
    return bool(remote.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                               (MARKER_TABLE,)).fetchall())


def _ensureRemoteSchema(conn: sqlite3.Connection, remote: Any) -> None:
    """Create any shared table Turso lacks and add any column added here since."""
    for table in TABLES:
        remoteCols = _columns(remote, table)
        if not remoteCols:
            (sql,) = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                                  (table,)).fetchone()
            remote.execute(sql)
            continue
        types = {row[1]: row[2] for row in conn.execute(f"PRAGMA table_info({table})")}
        for col in _columns(conn, table):
            if col not in remoteCols:
                remote.execute(f"ALTER TABLE {table} ADD COLUMN {col} {types[col]}")


def _upsert(remote: Any, table: str, cols: list[str], rows: list[tuple]) -> None:
    """Multi-row upsert. With a "newer" column, an incoming row only replaces
    one that changed at the same time or earlier. Only the columns this
    computer knows are set, so a column a newer version added keeps its value."""
    keys, newer = TABLES[table]
    updates = ", ".join(f"{c} = excluded.{c}" for c in cols if c not in keys)
    guard = f" WHERE excluded.{newer} >= {table}.{newer} OR {table}.{newer} IS NULL" if newer else ""
    action = f"UPDATE SET {updates}{guard}" if updates else "NOTHING"
    placeholder = "(" + ", ".join("?" * len(cols)) + ")"
    for i in range(0, len(rows), ROWS_PER_STATEMENT):
        chunk = rows[i:i + ROWS_PER_STATEMENT]
        remote.execute(
            f"INSERT INTO {table} ({', '.join(cols)}) VALUES {', '.join([placeholder] * len(chunk))} "
            f"ON CONFLICT ({', '.join(keys)}) DO {action}",
            [v for row in chunk for v in row])


def _push(conn: sqlite3.Connection, remote: Any) -> int:
    """Send every outboxed change (each row as it is now) in one transaction,
    then clear what was sent. Returns rows sent."""
    (upto,) = conn.execute(f"SELECT max(rowid) FROM {OUTBOX}").fetchone()
    _ensureRemoteSchema(conn, remote)
    if upto is None:
        remote.commit()
        return 0
    sent = 0
    for table, (keys, _) in TABLES.items():
        changed = conn.execute(f"SELECT DISTINCT k1, k2, k3 FROM {OUTBOX} WHERE tbl = ? AND rowid <= ?",
                               (table, upto)).fetchall()
        if not changed:
            continue
        cols = _columns(conn, table)
        where = " AND ".join(f"{k} = ?" for k in keys)
        rows = []
        for key in changed:
            row = conn.execute(f"SELECT {', '.join(cols)} FROM {table} WHERE {where}",
                               tuple(key)[:len(keys)]).fetchone()
            if row is not None:  # nothing shared is ever deleted (unfollow keeps the row)
                rows.append(tuple(row))
        _upsert(remote, table, cols, rows)
        sent += len(rows)
    remote.commit()
    conn.execute(f"DELETE FROM {OUTBOX} WHERE rowid <= ?", (upto,))
    conn.commit()
    return sent


def _pull(conn: sqlite3.Connection) -> None:
    """Replace anime.db's contents with the (just synced) replica's. Only
    called with an empty outbox, so nothing unsent is lost. The caller
    re-applies the schema (AnimeDB._migrate), which puts the outbox back."""
    src = sqlite3.connect(f"file:{REPLICA_PATH.as_posix()}?mode=ro", uri=True)
    try:
        src.backup(conn)
    finally:
        src.close()
    installOutbox(conn)


def _sync(conn: sqlite3.Connection, pull: bool) -> bool:
    remote = _replica()
    try:
        if not _initialized(remote):
            raise SyncError("the Turso database hasn't been filled yet; run: python main.py anime turso-upload")
        sent = _push(conn, remote)
        remote.sync()
    finally:
        remote.close()
    if sent:
        log.info(f"turso: sent {sent} changed row{'s' * (sent != 1)}")
    if pull and pending(conn) == 0:
        _pull(conn)
        return True
    return False


def start(conn: sqlite3.Connection, hold: bool = True) -> bool:
    """Bring anime.db up to date with Turso before a command. hold=True keeps
    the lock until finish(). Returns whether Turso's copy was taken in."""
    if not isConfigured():
        return False
    if not _lock.acquire(wait=LOCK_WAIT if hold else 0):
        if hold:
            log.warning("turso: another command is syncing (db/turso/sync.lock); this one works from "
                        "the local copy, and its changes go up next time")
        else:
            log.info("turso: another command is syncing, so this one works from the local copy")
        return False
    try:
        conn.commit()
        snapshot(DB_FILE)
        return _sync(conn, pull=True)
    except Exception as e:  # never lose a run over syncing
        detail = str(e) if isinstance(e, SyncError) else f"sync failed ({type(e).__name__}: {e})"
        log.warning(f"turso: {detail}. Working from the local copy; changes go up next time.")
        return False
    finally:
        if not hold:
            _lock.release()


def finish(conn: sqlite3.Connection) -> bool:
    """Send this command's changes. Returns False if some are still waiting."""
    if not isConfigured():
        return True
    if not _lock.held and not _lock.acquire():
        return False  # another command is going; it sends everything when it finishes
    try:
        conn.commit()
        if pending(conn):
            _sync(conn, pull=False)
        return pending(conn) == 0
    except Exception as e:
        log.warning(f"turso: couldn't send this command's changes ({e}); they go up next time")
        return False
    finally:
        _lock.release()


# ---------------------------------------------------------------- one-time upload
def upload(conn: sqlite3.Connection) -> int:
    """Fill an empty Turso database from this computer's anime.db. Refuses if
    it's been filled already."""
    if not isConfigured():
        print('Add a "turso" section (url, authToken) to config/config.json first.')
        return 1
    if not _lock.acquire():
        print("Another command is syncing; try again when it's finished.")
        return 1
    try:
        remote = _replica()
        try:
            if _initialized(remote):
                print("The Turso database has been filled already; commands keep it in sync.")
                return 1
            _ensureRemoteSchema(conn, remote)
            for table in TABLES:
                cols = _columns(conn, table)
                rows = [tuple(r) for r in conn.execute(f"SELECT {', '.join(cols)} FROM {table}")]
                print(f"  {table}: {len(rows)} rows ...")
                _upsert(remote, table, cols, rows)
            remote.execute(f"CREATE TABLE {MARKER_TABLE} (key TEXT PRIMARY KEY, value TEXT)")
            remote.execute(f"INSERT INTO {MARKER_TABLE} VALUES ('filled_at', datetime('now'))")
            remote.commit()
            remote.sync()
            mismatched = []
            for table in TABLES:
                (here,) = conn.execute(f"SELECT count(*) FROM {table}").fetchone()
                (there,) = remote.execute(f"SELECT count(*) FROM {table}").fetchone()
                if here != there:
                    mismatched.append(f"{table}: {here} here, {there} in Turso")
        finally:
            remote.close()
        conn.execute(f"DELETE FROM {OUTBOX}")  # all of it is up there now
        conn.commit()
        if mismatched:
            print("Uploaded, but the counts differ:", "; ".join(mismatched))
            return 1
        print("Uploaded; every table's row count matches. Commands now sync with Turso.")
        return 0
    except SyncError as e:
        print(f"Upload failed: {e}")
        return 1
    finally:
        _lock.release()
