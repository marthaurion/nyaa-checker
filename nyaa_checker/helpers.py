import json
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
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data: dict[str, Any] = json.load(f)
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


def getSavePath() -> str:
    return _load().get("download", {}).get("savePath", DEFAULT_SAVE_PATH)
