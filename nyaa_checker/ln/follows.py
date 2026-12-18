"""The light novels you follow, as the light novel organization script publishes
them for its web page, and matching Nyaa titles against them.

That script keeps one row in its own Turso database: a JSON snapshot of every
series being followed (Completed and Dropped left out) with the volumes already
owned. This module only ever reads it, through a local replica in
db/novel_follows, so a run without a network connection uses the last copy.
"""
import json
import logging
import re
from pathlib import Path
from typing import Any, NamedTuple

from ..shared.config import getLNFollowsConfig

REPLICA_DIR = Path("db") / "novel_follows"
REPLICA_PATH = REPLICA_DIR / "replica.db"
URL_PATH = REPLICA_DIR / "url.txt"  # which database the replica belongs to (not the token)


class Series(NamedTuple):
    name: str                 # the Calibre series name
    english_title: str
    owned: frozenset[float]   # volume numbers owned or ready to import


class Match(NamedTuple):
    series: Series
    volumes: list[float]      # volume numbers read from the Nyaa title ([] if none)
    sideSeries: bool = False  # the title has words past the series' name ("... ZERO"):
                              # perhaps a spin-off, whose volumes aren't the series' own

    @property
    def missing(self) -> list[float]:
        if self.sideSeries:
            return list(self.volumes)
        return [v for v in self.volumes if v not in self.series.owned]


# ------------------------------------------------------------------ loading
def _openReplica(url: str, token: str) -> Any:
    import libsql  # pyright: ignore[reportMissingImports]

    REPLICA_DIR.mkdir(parents=True, exist_ok=True)
    if not URL_PATH.exists() or URL_PATH.read_text(encoding="utf-8").strip() != url:
        for p in REPLICA_DIR.glob(REPLICA_PATH.name + "*"):  # a replica of another database
            p.unlink()
        URL_PATH.write_text(url, encoding="utf-8")
    return libsql.connect(str(REPLICA_PATH), sync_url=url, auth_token=token)


def parseSnapshot(body: str, pending: dict[str, str] | None = None) -> list[Series]:
    """The followed series in a snapshot, minus any marked Completed or Dropped
    on the web page since (``pending``: {series name: status})."""
    pending = pending or {}
    out = []
    for s in json.loads(body).get("series", []):
        name = s.get("name") or ""
        if not name or pending.get(name) in ("Completed", "Dropped"):
            continue
        owned = frozenset(float(v) for v in s.get("owned") or [])
        out.append(Series(name, s.get("english_title") or name, owned))
    return out


def loadFollows() -> list[Series] | None:
    """The series you follow, or None when this isn't set up or can't be read."""
    creds = getLNFollowsConfig()
    if creds is None:
        return None
    url, token = creds
    try:
        conn = _openReplica(url, token)
    except Exception as e:  # libsql's errors aren't one type
        logging.warning(f"Couldn't open the followed-novels list ({type(e).__name__}: {e})")
        return None
    try:
        try:
            conn.sync()
        except Exception as e:
            logging.warning(f"Couldn't reach the followed-novels list, using the last copy "
                            f"({type(e).__name__}: {e})")
        try:
            row = conn.execute("SELECT body, sent_at FROM snapshot WHERE id = 1").fetchone()
        except Exception:
            row = None  # no copy yet (first run offline) or nothing sent yet
        if row is None:
            logging.warning("The followed-novels list is empty: run the light novel organization "
                            "script's send (menu choice 2) first")
            return None
        try:
            pending = dict(conn.execute("SELECT series, status FROM status_changes").fetchall())
        except Exception:
            pending = {}
        follows = parseSnapshot(row[0], pending)
        logging.info(f"Following {len(follows)} light novel series (list sent {row[1]})")
        return follows
    finally:
        conn.close()


# ----------------------------------------------------------------- matching
_BRACKETS = re.compile(r"\[[^\]]*\]|\([^)]*\)|\{[^}]*\}")
# Where the series name ends: the first volume number, or a volume range.
_VOLUME_START = re.compile(r"(?:^|[\s\-_.,(])(?:v|vol\.?\s*|volume\s*)(\d+(?:\.\d+)?)(?=\b|[-~])", re.I)
_VOLUME_RANGE = re.compile(
    r"(?:^|[\s\-_.,(])(?:v|vol\.?\s*|volume\s*)(\d+(?:\.\d+)?)"
    r"(?:\s*[-~]\s*(?:v|vol\.?\s*|volume\s*)?(\d+(?:\.\d+)?))?", re.I)
# Uploads without a "v": "The Apothecary Diaries 01-15".
_BARE_RANGE = re.compile(r"(?:^|\s)(\d{1,3}(?:\.\d)?)\s*[-~]\s*(\d{1,3}(?:\.\d)?)(?=\s|$)")
_ARTICLES = ("the", "a", "an")


def words(text: str) -> list[str]:
    """Lower-case words with punctuation (and a mangled apostrophe) dropped,
    without a leading article: "The Nation's Dragon" -> ["nations", "dragon"]."""
    text = re.sub(r"['\u2019\u2018\ufffd`]", "", text.lower())
    out = re.findall(r"[a-z0-9]+", text)
    if out and out[0] in _ARTICLES:
        out = out[1:]
    return out


def notANovel(title: str) -> str | None:
    """What a release in Nyaa's literature category is when it clearly isn't a
    light novel volume: "audiobook", "manga" (scene releases tagged "(Digital)",
    or chapter ranges like 001-029) or "chapters" ("Kumo desu ga nani ka 81-2")."""
    low = title.lower()
    if "audiobook" in low:
        return "audiobook"
    if re.search(r"\(digital(?:-compilation)?\)", low) or re.search(r"(?:^|\s)\d{3}\s*-\s*\d{3}(?=\s|$)", low):
        return "manga"
    m = _BARE_RANGE.search(_BRACKETS.sub(" ", title))
    if m and float(m.group(2)) < float(m.group(1)):
        return "chapters"
    return None


def tags(title: str) -> list[str]:
    return re.findall(r"\[[^\]]*\]", title)


def seriesPart(title: str) -> str:
    """The series name in a Nyaa title: tags removed, cut at the first volume number."""
    text = _BRACKETS.sub(" ", title)
    m = _VOLUME_START.search(text) or _BARE_RANGE.search(text)
    return text[:m.start()] if m else text


def volumes(title: str) -> list[float]:
    """Volume numbers in a Nyaa title: "v01-03" -> [1, 2, 3]; "Volume 2 Part 1" -> [2]."""
    text = _BRACKETS.sub(" ", title)
    m = _VOLUME_RANGE.search(text) or _BARE_RANGE.search(text)
    if not m:
        return []
    first = float(m.group(1))
    if not m.group(2):
        return [first]
    last = float(m.group(2))
    if last < first or last - first > 100:
        return [first]
    out = [float(v) for v in range(int(first), int(last) + 1)]
    return out if first == int(first) else [first] + out[1:]


def _prefixMatch(a: list[str], b: list[str]) -> bool:
    """True if the shorter of two word lists starts the longer one. A one-word
    name only matches exactly, so "Overlord" doesn't catch "Overlord Prince"
    but does catch "Overlord"."""
    if not a or not b:
        return False
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) == 1:
        return a == b
    return long_[:len(short)] == short


class Matcher:
    def __init__(self, follows: list[Series]):
        self.follows = [(s, [w for w in (words(s.english_title), words(s.name)) if w]) for s in follows]

    def match(self, title: str) -> Match | None:
        """The followed series a Nyaa title is for, if any. The longest matching
        name wins, so a spin-off doesn't match its parent series by accident."""
        # "Romaji Title / English Title": try each
        parts = [words(p) for p in re.split(r"\s+[/|]\s+", seriesPart(title))]
        best: tuple[int, Series, bool] | None = None
        for part in parts:
            for series, names in self.follows:
                for name in names:
                    if _prefixMatch(part, name) and (best is None or len(name) > best[0]):
                        best = (len(name), series, len(part) > max(len(n) for n in names))
        return Match(best[1], volumes(title), best[2]) if best else None


def _volumeList(vols: list[float]) -> str:
    """[1, 2, 3, 5, 6.5] -> v1-3, v5, v6.5"""
    out: list[str] = []
    run: list[float] = []
    for v in sorted(vols) + [float("nan")]:
        if run and v == run[-1] + 1 and v == int(v):
            run.append(v)
            continue
        if run:
            out.append(f"v{run[0]:g}" + (f"-{run[-1]:g}" if len(run) > 1 else ""))
        run = [v]
    return ", ".join(out)


def describe(m: Match) -> str:
    if not m.volumes:
        return "volume not recognised"
    if m.sideSeries:
        return f"may be a side series ({_volumeList(m.volumes)})"
    if m.missing:
        return f"not owned: {_volumeList(m.missing)}"
    return "all owned"
