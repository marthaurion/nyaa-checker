"""Fetchers for AniList (season catalogue), SubsPlease (schedule) and Nyaa (RSS)."""
import logging
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, NamedTuple

import requests

USER_AGENT = "nyaa-checker/1.0 (personal anime downloader)"
ANILIST_URL = "https://graphql.anilist.co"
SUBSPLEASE_SCHEDULE_URL = "https://subsplease.org/api/?f=schedule&tz=UTC"
NYAA_URL = "https://nyaa.si/"
NYAA_CATEGORY = "1_2"  # Anime - English-translated
NYAA_NS = {"nyaa": "https://nyaa.si/xmlns/nyaa"}

ANILIST_DELAY = 1.0  # AniList allows ~30-90 req/min
NYAA_DELAY = 1.5
TORRENT_RETRY_WAITS = (5, 15)  # seconds before each retry of a failed .torrent download

_MEDIA_QUERY = """
query ($page: Int, $season: MediaSeason, $year: Int, $status: MediaStatus, $startedAfter: FuzzyDateInt) {
  Page(page: $page, perPage: 50) {
    pageInfo { hasNextPage }
    media(type: ANIME, season: $season, seasonYear: $year, status: $status, startDate_greater: $startedAfter,
          format_in: [TV, TV_SHORT, ONA], isAdult: false, countryOfOrigin: "JP",
          sort: POPULARITY_DESC) {
      id
      title { romaji english native }
      synonyms
      format
      status
      season
      seasonYear
      startDate { year month day }
      episodes
      nextAiringEpisode { episode airingAt }
      externalLinks { site type }
      coverImage { medium }
      siteUrl
      popularity
      averageScore
      meanScore
      description(asHtml: false)
    }
  }
}
"""


def makeSession() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT})
    return s


def fetchAniList(session: requests.Session, **variables: Any) -> list[dict[str, Any]]:
    """All JP TV/ONA anime matching the filters (e.g. season=FALL, year=2026,
    or status=RELEASING). AniList ignores null variables."""
    results: list[dict[str, Any]] = []
    page = 1
    while True:
        payload = {"query": _MEDIA_QUERY, "variables": {**variables, "page": page}}
        for attempt in range(3):
            resp = session.post(ANILIST_URL, json=payload, timeout=30)
            if resp.status_code == 429:
                wait = int(resp.headers.get("Retry-After", "60"))
                logging.warning(f"AniList rate limit hit, waiting {wait}s")
                time.sleep(wait)
                continue
            resp.raise_for_status()
            break
        else:
            raise RuntimeError("AniList kept rate-limiting; try again later")
        data = resp.json()["data"]["Page"]
        results.extend(data["media"])
        if not data["pageInfo"]["hasNextPage"]:
            return results
        page += 1
        time.sleep(ANILIST_DELAY)


_PREQUEL_QUERY = """
query ($id: Int) {
  Media(id: $id) {
    relations { edges { relationType node { id type format episodes title { romaji } } } }
  }
}
"""
_SERIES_FORMATS = ("TV", "TV_SHORT", "ONA")


def fetchPrequelEpisodeTotal(session: requests.Session, anilistID: int, maxDepth: int = 15) -> int | None:
    """Total episodes of all earlier TV/ONA seasons, i.e. the offset groups like
    SubsPlease use when they keep counting (Kusuriya S3 ep 1 = '49').
    None if a prequel's episode count is unknown."""
    total, current, seen = 0, anilistID, {anilistID}
    for _ in range(maxDepth):
        resp = session.post(ANILIST_URL, json={"query": _PREQUEL_QUERY, "variables": {"id": current}}, timeout=30)
        resp.raise_for_status()
        edges = resp.json()["data"]["Media"]["relations"]["edges"]
        prequels = [e["node"] for e in edges
                    if e["relationType"] == "PREQUEL" and e["node"]["type"] == "ANIME"
                    and e["node"]["format"] in _SERIES_FORMATS and e["node"]["id"] not in seen]
        if not prequels:
            return total
        prequel = sorted(prequels, key=lambda n: _SERIES_FORMATS.index(n["format"]))[0]
        if prequel["episodes"] is None:
            logging.warning(f"Unknown episode count for prequel {prequel['title']['romaji']}")
            return None
        total += prequel["episodes"]
        current = prequel["id"]
        seen.add(current)
        time.sleep(ANILIST_DELAY)
    return total


def fetchSubsPleaseTitles(session: requests.Session) -> list[str]:
    resp = session.get(SUBSPLEASE_SCHEDULE_URL, timeout=30)
    resp.raise_for_status()
    schedule = resp.json().get("schedule", {})
    return [entry["title"] for day in schedule.values() for entry in day]


class NyaaRelease(NamedTuple):
    guid: str
    title: str
    link: str  # .torrent URL
    published: datetime
    seeders: int
    trusted: bool
    remake: bool
    infoHash: str = ""


def fetchNyaa(session: requests.Session, query: str) -> list[NyaaRelease]:
    params = {"page": "rss", "q": query, "c": NYAA_CATEGORY, "f": "0"}
    resp = session.get(NYAA_URL, params=params, timeout=30)
    resp.raise_for_status()
    root = ET.fromstring(resp.content)
    releases = []
    for item in root.iter("item"):
        try:
            published = parsedate_to_datetime(item.findtext("pubDate", ""))
            if published.tzinfo is None:  # Nyaa sends "-0000", which parses as naive
                published = published.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            published = datetime.now(timezone.utc)
        releases.append(NyaaRelease(
            guid=item.findtext("guid", "").removeprefix("https://nyaa.si/view/"),
            title=item.findtext("title", "").strip(),
            link=item.findtext("link", ""),
            published=published,
            seeders=int(item.findtext("nyaa:seeders", "0", NYAA_NS) or 0),
            trusted=item.findtext("nyaa:trusted", "No", NYAA_NS) == "Yes",
            remake=item.findtext("nyaa:remake", "No", NYAA_NS) == "Yes",
            infoHash=item.findtext("nyaa:infoHash", "", NYAA_NS).lower(),
        ))
    return releases


def fetchTorrent(session: requests.Session, url: str) -> bytes:
    """A release's .torrent file. Dropped connections, 429 and server errors are
    retried after a wait; anything else (a 403 block, a 404) raises at once."""
    for wait in (*TORRENT_RETRY_WAITS, None):
        try:
            resp = session.get(url, timeout=30)
            resp.raise_for_status()
            if not resp.content.startswith(b"d") or b"4:info" not in resp.content:
                raise requests.RequestException("the response isn't a .torrent file")
            return resp.content
        except (requests.ConnectionError, requests.Timeout, requests.HTTPError) as e:
            status = e.response.status_code if e.response is not None else None
            if wait is None or (status is not None and status != 429 and status < 500):
                raise
            if status == 429 and e.response is not None:
                retryAfter = e.response.headers.get("Retry-After", "")
                if retryAfter.isdigit():
                    wait = min(max(wait, int(retryAfter)), 60)
            logging.info(f"Retrying {url} in {wait}s ({type(e).__name__}, status {status})")
            time.sleep(wait)
    raise AssertionError("unreachable")
