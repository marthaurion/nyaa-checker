import logging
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
            logging.error(f"qBittorrent error adding '{title}': {e}")
            return False
        if str(result).strip() != "Ok.":
            logging.error(f"qBittorrent rejected '{title}': {result}")
            return False
        return True
