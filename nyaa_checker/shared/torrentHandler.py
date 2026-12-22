import json
import logging
from collections.abc import Mapping
from qbittorrentapi import Client
from qbittorrentapi.exceptions import APIError
from .config import loadQBConfig, getSavePath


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

    def addToQB(self, magnet_url: str, title: str, save_path: str | None = None,
                category: str | None = None) -> bool:
        """Add a magnet or .torrent URL. save_path defaults to the light-novel path."""
        logging.debug(f"Adding to qBittorrent: {title}")
        try:
            result = self.qb.torrents_add(
                urls=magnet_url,
                save_path=save_path or self.savePath,
                category=category or None,
            )
        except APIError as e:
            logging.error(f"qBittorrent error adding '{title}': {type(e).__name__} {e}")
            return False
        if not self._addSucceeded(result):
            logging.error(f"qBittorrent rejected '{title}': {result}")
            return False
        return True

    def addTorrentFile(self, torrent: bytes, title: str, infoHash: str = "", save_path: str | None = None,
                       category: str | None = None) -> bool:
        """Add a .torrent file's contents. Unlike a URL, which qBittorrent only
        fetches after answering, the answer says whether it was really added.
        A torrent qBittorrent already has counts as added."""
        try:
            result = self.qb.torrents_add(
                torrent_files=torrent,
                save_path=save_path or self.savePath,
                category=category or None,
            )
            if self._addSucceeded(result):
                return True
            problem = str(result)
        except APIError as e:
            problem = f"{type(e).__name__} {e}"
        if infoHash and self._hasTorrent(infoHash):
            logging.info(f"Already in qBittorrent: {title}")
            return True
        logging.error(f"qBittorrent didn't add '{title}': {problem}")
        return False

    def _hasTorrent(self, infoHash: str) -> bool:
        try:
            return bool(self.qb.torrents_info(torrent_hashes=infoHash))
        except APIError:
            return False

    def ensureCategory(self, category: str) -> None:
        """Create a qBittorrent category if it doesn't exist yet."""
        if not category:
            return
        try:
            if category not in self.qb.torrents_categories():
                self.qb.torrents_create_category(name=category)
        except APIError as e:
            logging.warning(f"Could not create qBittorrent category '{category}': {e}")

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
