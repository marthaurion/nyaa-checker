"""Find episodes already on disk, so they aren't downloaded again.

Episodes are matched by file name, not folder: the library is scanned
recursively and every video file is parsed like a Nyaa release. That works
however the folders are named or arranged (unwatched episodes in the root,
watched ones moved into show folders, an S1 folder holding a different
season, and so on), as long as files keep their release names.
"""
import logging
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from .downloader import nameMatches, notBeforeFor, seasonEpisode, showTargets
from .match import ParsedRelease, parseRelease

VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".m4v", ".webm", ".ogm", ".ts"}


class LibraryFile(NamedTuple):
    path: Path
    parsed: ParsedRelease
    modified: datetime


def scanLibrary(roots: list[str]) -> list[LibraryFile]:
    files: list[LibraryFile] = []
    for root in roots:
        if not os.path.isdir(root):
            logging.warning(f"Library folder not found: {root}")
            continue
        for dirpath, _, filenames in os.walk(root):
            for name in filenames:
                path = Path(dirpath) / name
                if path.suffix.lower() not in VIDEO_EXTENSIONS:
                    continue
                parsed = parseRelease(path.stem, requireGroup=False)
                if not parsed or parsed.episode is None or parsed.isBatch:
                    continue
                try:
                    modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
                except OSError:
                    continue
                files.append(LibraryFile(path, parsed, modified))
    return files


def episodesOnDisk(show: sqlite3.Row, customSearch: str | None, library: list[LibraryFile],
                   offset: int | None = None) -> dict[int, set[str]]:
    """Season episode number -> lower-cased groups of the files that have it.
    Files older than the show's premiere are ignored (they'd be an earlier
    season with the same name); absolute numbers are converted with `offset`."""
    targets = showTargets(show, customSearch)
    notBefore = notBeforeFor(show)
    found: dict[int, set[str]] = {}
    for f in library:
        if notBefore and f.modified < notBefore:
            continue
        if f.parsed.episode is not None and nameMatches(f.parsed, targets):
            ep = seasonEpisode(f.parsed.episode, offset, show["episodes"])
            found.setdefault(ep, set()).add(f.parsed.group.lower())
    return found
