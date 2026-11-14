import json
import logging
from collections.abc import Mapping
from qbittorrentapi import Client
from qbittorrentapi.exceptions import APIError
from .helpers import loadQBConfig, getSavePath


class QBHandler():
    def __init__(self):
        cfg = loadQBConfig()
        self.qb = Client(
            host=cfg.host,
            port=cfg.port,
            username=cfg.username,
            password=cfg.password,
        )
        self.savePath = getSavePath()

    def addToQB(self, magnet_url: str, title: str) -> bool:
        logging.debug(f"Adding to qBittorrent: {title}")
        try:
            result = self.qb.torrents_add(urls=magnet_url, save_path=self.savePath)
        except APIError as e:
            logging.error(f"qBittorrent error adding '{title}': {type(e).__name__} {e}")
            return False
        if not self._addSucceeded(result):
            logging.error(f"qBittorrent rejected '{title}': {result}")
            return False
        return True

    @staticmethod
    def _addSucceeded(result) -> bool:
        """qBittorrent < 5 replies with plain 'Ok.' / 'Fails.'; Web API 2.13+
        (qBittorrent 5.x) replies with JSON like
        {"success_count": 1, "failure_count": 0, "pending_count": 0, ...},
        which newer qbittorrent-api versions return already parsed as a
        dict subclass (TorrentsAddedMetadata)."""
        if isinstance(result, Mapping):
            data = result
        else:
            text = str(result).strip()
            if text == "Ok.":
                return True
            try:
                data = json.loads(text)
            except ValueError:
                return False
        if not isinstance(data, Mapping):
            return False
        succeeded = data.get("success_count", 0) + data.get("pending_count", 0)
        return data.get("failure_count", 0) == 0 and succeeded > 0
