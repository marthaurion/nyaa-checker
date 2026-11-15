"""Find Nyaa releases for a show and pick the best one per episode."""
import logging
import re
import sqlite3
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple

import requests

from .db import allTitles
from .match import ParsedRelease, canon, parseRelease, searchTerms, titlesMatch
from .sources import NYAA_DELAY, NyaaRelease, fetchNyaa

_DUB = re.compile(r"\b(dual[- ]audio|dual|multi[- ]audio|dub|dubbed)\b", re.I)


class Candidate(NamedTuple):
    release: NyaaRelease
    parsed: ParsedRelease


def searchQueries(show: sqlite3.Row, customSearch: str | None) -> list[str]:
    if customSearch:
        return [customSearch]
    queries = []
    # SubsPlease's own name first: AniList's "2nd Season" doesn't find "S2".
    for t in (show["subsplease_title"], show["romaji"], show["english"]):
        q = searchTerms(t) if t else ""
        if q and q.lower() not in (x.lower() for x in queries):
            queries.append(q)
    return queries


def showTargets(show: sqlite3.Row, customSearch: str | None) -> list[str]:
    """canon() forms of every name a release of this show might use."""
    targets = [canon(t) for t in allTitles(show)]
    if show["subsplease_title"]:  # e.g. "Kusuriya no Hitorigoto" for season 3
        targets.append(canon(show["subsplease_title"]))
    if customSearch:
        targets.append(canon(customSearch))
    return [t for t in targets if t]


def nameMatches(parsed: ParsedRelease, targets: list[str]) -> bool:
    return any(titlesMatch(canon(n), t) for n in parsed.names for t in targets)


def notBeforeFor(show: sqlite3.Row) -> datetime | None:
    """Anything from before the premiere belongs to an earlier season with a
    similar name (e.g. "Steel Ball Run - 01" from the previous stage)."""
    if not show["start_date"]:
        return None
    return datetime.fromisoformat(show["start_date"]).replace(tzinfo=timezone.utc) - timedelta(days=1)


def findReleases(session: requests.Session, show: sqlite3.Row, customSearch: str | None,
                 excludedGroups: list[str], mainGroups: list[str] | None = None) -> list[Candidate]:
    """Search Nyaa with the show's titles and keep releases whose parsed name
    matches one of its AniList titles (or the custom search term).

    Nyaa's RSS only returns the newest 75 results, so a group that uploads
    several resolutions per episode (SubsPlease) loses its older episodes
    first. With `mainGroups`, every listed group found in the first pass gets
    its own search, using the name that group uses, for a complete count."""
    targets = showTargets(show, customSearch)
    excluded = {g.lower() for g in excludedGroups}
    notBefore = notBeforeFor(show)
    seen: set[str] = set()
    found: list[Candidate] = []

    def search(query: str) -> None:
        try:
            releases = fetchNyaa(session, query)
        except requests.RequestException as e:
            logging.error(f"Nyaa search failed for '{query}': {e}")
            return
        for r in releases:
            if r.guid in seen or r.remake or (notBefore and r.published < notBefore):
                continue
            seen.add(r.guid)
            p = parseRelease(r.title)
            if not p or p.group.lower() in excluded:
                continue
            if nameMatches(p, targets):
                found.append(Candidate(r, p))

    for i, query in enumerate(searchQueries(show, customSearch)):
        if i:
            time.sleep(NYAA_DELAY)
        search(query)

    mainLower = {g.lower() for g in mainGroups or []}
    groupNames: dict[str, str] = {}  # group -> the show name it uses
    for c in found:
        if c.parsed.group.lower() in mainLower:
            groupNames.setdefault(c.parsed.group, c.parsed.names[0])
    for group, name in groupNames.items():
        time.sleep(NYAA_DELAY)
        search(f"{group} {searchTerms(name)}")
    return found


def groupRank(group: str, preferred: list[str]) -> int:
    lowered = [g.lower() for g in preferred]
    return lowered.index(group.lower()) if group.lower() in lowered else len(lowered)


class ShowPlan(NamedTuple):
    """Which groups to use for a show, worked out from all its releases."""
    mainGroup: str | None
    pool: set[str]                 # lower-cased groups allowed as backups (includes main)
    resolutionsByGroup: dict[str, set[str]]  # lower-cased group -> resolutions it has used
    fallback: bool                 # True if none of cfg["mainGroups"] has the show


def episodesByGroup(byEp: dict[int, list[Candidate]]) -> dict[str, set[int]]:
    out: dict[str, set[int]] = defaultdict(set)
    for ep, cands in byEp.items():
        for c in cands:
            out[c.parsed.group].add(ep)
    return out


def planShow(byEp: dict[int, list[Candidate]], mainGroups: list[str]) -> ShowPlan:
    """The main group is whichever of cfg["mainGroups"] has released the most
    episodes of this show (ties go to the earlier one in the list). Only those
    groups are used; any group is allowed only if none of them has the show."""
    eps = episodesByGroup(byEp)
    mainLower = {g.lower() for g in mainGroups}
    inMain = {g: e for g, e in eps.items() if g.lower() in mainLower}
    pool = inMain or eps
    mainGroup = max(pool, key=lambda g: (len(pool[g]), -groupRank(g, mainGroups))) if pool else None
    resolutions: dict[str, set[str]] = defaultdict(set)
    for cands in byEp.values():
        for c in cands:
            resolutions[c.parsed.group.lower()].add((c.parsed.resolution or "").lower())
    return ShowPlan(mainGroup, {g.lower() for g in pool}, dict(resolutions), fallback=not inMain)


def _bestFromGroup(cands: list[Candidate], cfg: dict[str, Any], plan: ShowPlan,
                   now: datetime, wait: bool) -> tuple[Candidate | None, str]:
    """Best release from one group's uploads of an episode. Takes the first
    resolution in cfg["resolutions"] the group has. If it's missing but the
    group normally releases it for this show, waits up to
    cfg["resolutionWaitHours"] for it (when `wait`)."""
    group = cands[0].parsed.group
    resolutions = [r.lower() for r in cfg["resolutions"]]
    usual = plan.resolutionsByGroup.get(group.lower(), set())
    earliest = min(c.release.published for c in cands)
    for i, res in enumerate(resolutions):
        atRes = [c for c in cands if (c.parsed.resolution or "").lower() == res]
        if not atRes:
            continue
        missing = [r for r in resolutions[:i] if r in usual]
        if wait and missing and now - earliest < timedelta(hours=float(cfg["resolutionWaitHours"])):
            return None, f"{group} has {res}; waiting for its {missing[0]}"
        atRes.sort(key=lambda c: (bool(_DUB.search(c.release.title)), not c.release.trusted, -c.release.seeders))
        return atRes[0], f"{group} {res}"
    found = sorted({c.parsed.resolution or "unknown" for c in cands})
    return None, f"{group} has no {'/'.join(resolutions)} (found: {', '.join(found)})"


def chooseRelease(cands: list[Candidate], plan: ShowPlan, cfg: dict[str, Any],
                  now: datetime | None = None) -> tuple[Candidate | None, bool, str]:
    """Pick a release for an episode we don't have. Returns (candidate,
    isBackup, reason). The main group's release wins at any resolution. Another
    group's release is only used once the episode has been out
    cfg["backupAfterHours"] with nothing from the main group; when the main
    group's release turns up later, mainGroupRelease() fetches it too."""
    now = now or datetime.now(timezone.utc)
    if plan.mainGroup:
        own = [c for c in cands if c.parsed.group == plan.mainGroup]
        if own:
            cand, reason = _bestFromGroup(own, cfg, plan, now, wait=True)
            return cand, False, reason

    others = [c for c in cands if c.parsed.group.lower() in plan.pool and c.parsed.group != plan.mainGroup]
    if not others:
        return None, False, f"no release from {plan.mainGroup or 'any group'} yet"
    earliest = min(c.release.published for c in cands)
    if now - earliest < timedelta(hours=float(cfg["backupAfterHours"])):
        return None, False, f"waiting for {plan.mainGroup} before using a backup"

    byGroup: dict[str, list[Candidate]] = defaultdict(list)
    for c in others:
        byGroup[c.parsed.group].append(c)
    reasons = []
    for group in sorted(byGroup, key=lambda g: (groupRank(g, cfg["mainGroups"]), -len(byGroup[g]))):
        cand, reason = _bestFromGroup(byGroup[group], cfg, plan, now, wait=False)
        if cand:
            return cand, True, f"backup: {reason} ({plan.mainGroup} hasn't released it)"
        reasons.append(reason)
    return None, False, "; ".join(reasons)


def mainGroupRelease(cands: list[Candidate], plan: ShowPlan, cfg: dict[str, Any],
                     now: datetime | None = None) -> tuple[Candidate | None, str]:
    """For an episode we only have as a backup: the main group's release, if
    it's out now."""
    own = [c for c in cands if plan.mainGroup and c.parsed.group == plan.mainGroup]
    if not own:
        return None, f"still waiting for {plan.mainGroup}"
    return _bestFromGroup(own, cfg, plan, now or datetime.now(timezone.utc), wait=True)


def seasonEpisode(episode: int, offset: int | None, seasonLength: int | None) -> int:
    """Convert an absolute episode number (SubsPlease's 'Kusuriya no Hitorigoto
    - 55') to the season's own numbering (ep 7) when it can't be a season
    number: above the prequels' episode total and above this season's length."""
    if offset and episode > offset and (seasonLength is None or episode > seasonLength):
        return episode - offset
    return episode


def episodeCandidates(found: list[Candidate], offset: int | None = None,
                      seasonLength: int | None = None) -> dict[int, list[Candidate]]:
    """Releases grouped by (season-numbered) episode."""
    byEp: dict[int, list[Candidate]] = defaultdict(list)
    for c in found:
        if c.parsed.episode is not None and not c.parsed.isBatch:
            byEp[seasonEpisode(c.parsed.episode, offset, seasonLength)].append(c)
    return byEp


def groupsAvailable(found: list[Candidate]) -> list[str]:
    """Group names with at least one matching release, most episodes first."""
    eps: dict[str, set] = defaultdict(set)
    for c in found:
        eps[c.parsed.group].add(c.parsed.episode)
    return sorted(eps, key=lambda g: (-len(eps[g]), g.lower()))
