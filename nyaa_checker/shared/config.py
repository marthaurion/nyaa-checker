import json
import os
from pathlib import Path
from typing import Any, NamedTuple

CONFIG_FILE = Path("config") / "config.json"
DEFAULT_SAVE_PATH = "E:/Downloads/Light Novels"

_config: dict[str, Any] | None = None


class QBConfig(NamedTuple):
    host: str
    port: int
    username: str
    password: str


def _load() -> dict[str, Any]:
    global _config
    if _config is None:
        data: dict[str, Any] = {}
        # The web catalog's server has no config file: it takes its settings
        # from the environment instead (see getTursoConfig).
        if CONFIG_FILE.exists():
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        _config = data
        return data
    return _config


def loadQBConfig() -> QBConfig:
    qb = _load().get("qbittorrent", {})
    try:
        cfg = QBConfig(qb["host"], int(qb["port"]), qb["username"], qb["password"])
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(f"Invalid or missing qBittorrent configuration in {CONFIG_FILE}") from e
    if not all([cfg.host, cfg.port, cfg.username, cfg.password]):
        raise ValueError(f"Invalid or missing qBittorrent configuration in {CONFIG_FILE}")
    return cfg


def getNyaaStartPage() -> int:
    return _load().get("nyaa", {}).get("startPage", 1)


def getLNFollowsConfig() -> tuple[str, str] | None:
    """(url, authToken) of the light novel organization script's Turso database,
    from "ln" -> "follows" in config.json, used to read the series you follow.
    A read-only token is enough. None when it isn't set up."""
    section = _load().get("ln", {}).get("follows", {})
    url, token = section.get("url") or "", section.get("authToken") or ""
    return (url, token) if url and token else None


def getSavePath() -> str:
    return _load().get("download", {}).get("savePath", DEFAULT_SAVE_PATH)


ANIME_DEFAULTS: dict[str, Any] = {
    "savePath": "",                     # required: where new episodes are saved
    "showSubfolders": False,            # True: save to <savePath>/<show>; False: straight into savePath
    "libraryPaths": [],                 # folders scanned (recursively) for episodes you already have;
                                        # savePath is always included
    "category": "Anime",
    # Groups to download from, in tie-break order. A show's main group is the
    # one of these with the most episodes; others in the list are backups.
    # Groups not listed are only used for shows none of these release.
    "mainGroups": ["SubsPlease", "Erai-raws", "ToonsHub", "Doomdos"],
    "backupAfterHours": 1,              # wait this long for the main group before using a backup
    "resolutions": ["720p", "1080p"],   # preference *within* a group
    "resolutionWaitHours": 1,           # wait this long for a group's usual 720p before taking its 1080p
    "excludedGroups": [],
    # `check` skips searching Nyaa for a show when, going by AniList's airing
    # schedule, nothing new has aired, but still searches it at least this
    # often (episodes streamed before their TV airing, schedule changes).
    "recheckHours": 12,
    "subsPleaseGraceDays": 7,           # days after premiere before a show counts as missing
    "minPopularity": 1000,              # AniList users; below this a show goes in "Obscure"
}


def getAnimeConfig() -> dict[str, Any]:
    """The optional "anime" section of config.json, merged over ANIME_DEFAULTS."""
    return {**ANIME_DEFAULTS, **_load().get("anime", {})}


def getTursoConfig() -> tuple[str, str] | None:
    """(url, authToken) of the Turso database that shares db/anime.db, from the
    "turso" section of config.json or TURSO_URL / TURSO_AUTH_TOKEN. None means
    the database stays purely local."""
    section = _load().get("turso", {})
    url = os.environ.get("TURSO_URL") or section.get("url") or ""
    token = os.environ.get("TURSO_AUTH_TOKEN") or section.get("authToken") or ""
    return (url, token) if url and token else None
