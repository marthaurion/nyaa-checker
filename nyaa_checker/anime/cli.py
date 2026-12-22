"""Anime tracker: catalogue seasonal anime (flagging what SubsPlease doesn't
carry), follow shows, and download new episodes into qBittorrent.

    python main.py anime refresh            # update catalogue + write anime_catalog.html
    python main.py anime list               # print shows not on SubsPlease
    python main.py anime follow <id|title>  # start following a show
    python main.py anime unfollow <id>
    python main.py anime complete <id>      # finished: keep it listed, stop checking it
    python main.py anime resume <id>        # undo complete
    python main.py anime check              # download new episodes of followed shows
    python main.py anime serve              # the catalog as a web page with Follow buttons

With a "turso" config section, every command syncs db/anime.db with Turso
before and after it runs (see sync.py).
"""
import argparse
import json
import logging
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

from ..shared.config import getAnimeConfig
from ..shared.logs import setupLogging
from ..shared.torrentHandler import QBHandler
from .db import MISSING, ON_SUBSPLEASE, PENDING, UPCOMING, AnimeDB, allTitles, classify
from .downloader import (
    chooseRelease, episodeCandidates, findReleases, groupsAvailable, mainGroupRelease, planShow,
)
from .library import episodesOnDisk, scanLibrary
from .match import canon, looseMatch, safeFolderName, titlesMatch
from .report import OBSCURE, writeReport
from .sources import (
    NYAA_DELAY, fetchAniList, fetchPrequelEpisodeTotal, fetchSubsPleaseTitles, fetchTorrent,
    makeSession,
)

SEASONS = ["WINTER", "SPRING", "SUMMER", "FALL"]
PROBE_MAX_AGE = timedelta(hours=20)
CARRY_OVER_DAYS = 270  # still-airing shows that started this recently count as "this season"


@contextmanager
def openDB(hold: bool = False) -> Iterator[AnimeDB]:
    """The local database, synced with Turso before and after (if set up).
    hold=True keeps the sync lock for the whole command (check, refresh)."""
    db = AnimeDB()
    try:
        db.syncStart(hold)
        yield db
    finally:
        try:
            db.syncFinish()
        finally:
            db.close()


def currentSeason(today: date | None = None) -> tuple[str, int]:
    today = today or date.today()
    return SEASONS[(today.month - 1) // 3], today.year


def nextSeason(season: str, year: int) -> tuple[str, int]:
    i = SEASONS.index(season)
    return (SEASONS[0], year + 1) if i == 3 else (SEASONS[i + 1], year)


def carryOverCutoff() -> date:
    return date.today() - timedelta(days=CARRY_OVER_DAYS)


def seasonWindow(season: str, year: int) -> tuple[date, date]:
    """First day of a season and first day of the next."""
    start = date(year, SEASONS.index(season) * 3 + 1, 1)
    nextS, nextY = nextSeason(season, year)
    return start, date(nextY, SEASONS.index(nextS) * 3 + 1, 1)


def lastAiring(row) -> date | None:
    """When a show's last episode should air: from its next episode's airing
    time and episode count, or, with no count yet, one cour (12 weeks) from its
    start. None when there's nothing to go on."""
    nextAir = (datetime.fromtimestamp(row["next_airing_at"], timezone.utc).date()
               if row["next_airing_at"] else None)
    if nextAir and row["episodes"] and row["next_episode"]:
        return nextAir + timedelta(weeks=max(0, row["episodes"] - row["next_episode"]))
    start = _startDate(row)
    guesses = [d for d in (start and start + timedelta(weeks=12), nextAir) if d]
    return max(guesses) if guesses else None


def _startDate(row) -> date | None:
    if row["start_date"]:
        return date.fromisoformat(row["start_date"])
    if row["season"] in SEASONS and row["year"]:
        return seasonWindow(row["season"], row["year"])[0]
    return None


def startsAfter(row, season: str, year: int) -> bool:
    """True for a show that starts after this season (a later season's show)."""
    start = _startDate(row)
    return start is not None and start >= seasonWindow(season, year)[1]


def airsIn(row, season: str, year: int) -> bool:
    """True if any of a show's episodes air during the season: its own season,
    or one that started earlier and runs into this one (a two-cour show)."""
    if row["season"] == season and row["year"] == year:
        return True
    first, end = seasonWindow(season, year)
    start = _startDate(row)
    if start is None or start >= end:
        return False
    if start >= first:
        return True
    if row["status"] not in ("RELEASING", "HIATUS"):
        return False
    last = lastAiring(row)
    return last is None or last >= first


def reportRows(db: AnimeDB, season: str, year: int, followed: set[int],
               completed: frozenset[int] | set[int] = frozenset(), current: bool = True):
    """The shows on one season's page: that season's shows, plus followed shows
    airing in it. The current season's page also has recent shows still airing,
    and every followed show except a later season's; completed shows only
    appear on the pages of the seasons they aired in."""
    cutoff = carryOverCutoff().isoformat()
    out = []
    for r in db.shows():
        aid = r["anilist_id"]
        if r["season"] == season and r["year"] == year:
            out.append(r)
        elif aid in completed:
            if airsIn(r, season, year):
                out.append(r)
        elif aid in followed:
            if airsIn(r, season, year) or (current and not startsAfter(r, season, year)):
                out.append(r)
        elif current and r["status"] == "RELEASING" and (r["start_date"] or "") >= cutoff:
            out.append(r)
    return out


def bucketFor(cfg: dict, followed: set[int], completed: frozenset[int] | set[int] = frozenset()):
    """Returns a function mapping a show to its catalog section."""
    def bucketOf(row) -> str:
        if row["anilist_id"] in completed:
            return "completed"
        if row["anilist_id"] in followed:
            return "following"
        state = classify(row, cfg["subsPleaseGraceDays"])
        if state != ON_SUBSPLEASE and (row["popularity"] or 0) < cfg["minPopularity"]:
            return OBSCURE
        return state
    return bucketOf


def writeCatalog(db: AnimeDB, season: str, year: int, cfg: dict) -> Path:
    followed, completed = db.followedIDs(), db.completedIDs()
    counts = {r["anilist_id"]: len(db.downloadedEpisodes(r["anilist_id"]))
              for r in db.follows(includeCompleted=True)}
    return writeReport(reportRows(db, season, year, followed, completed), followed | completed, counts,
                       bucketFor(cfg, followed, completed), f"{season.title()} {year}")


def matchSubsPlease(db: AnimeDB, spTitles: list[str]) -> int:
    """Link shows to SubsPlease schedule entries. A strict pass first (season
    numbers must agree), then a loose pass for names like 'Kusuriya no
    Hitorigoto' that SubsPlease uses for whichever season is airing now."""
    allRows = db.shows()
    already = {r["subsplease_title"] for r in allRows if r["subsplease_title"]}
    rows = [r for r in allRows if not r["subsplease_title"]]
    titlesOf = {r["anilist_id"]: [c for c in (canon(t) for t in allTitles(r)) if c] for r in rows}
    linked: set[int] = set()
    unmatched = []
    for spTitle in spTitles:
        if spTitle in already:
            continue
        spC = canon(spTitle)
        hit = next((r for r in rows if r["anilist_id"] not in linked
                    and any(titlesMatch(spC, t) for t in titlesOf[r["anilist_id"]])), None)
        if hit:
            db.setSubsPlease(hit["anilist_id"], spTitle)
            linked.add(hit["anilist_id"])
        else:
            unmatched.append(spTitle)

    for spTitle in unmatched:
        spC = canon(spTitle)
        best, bestKey = None, (0, 0)
        for r in rows:
            if r["anilist_id"] in linked or r["status"] not in ("RELEASING", "NOT_YET_RELEASED"):
                continue
            score = max((looseMatch(spC, t) for t in titlesOf[r["anilist_id"]]), default=0)
            key = (score, r["popularity"] or 0)
            if score and key > bestKey:
                best, bestKey = r, key
        if best:
            db.setSubsPlease(best["anilist_id"], spTitle)
            linked.add(best["anilist_id"])
            logging.info(f"Loosely matched SubsPlease '{spTitle}' -> {best['romaji']}")
        else:
            logging.info(f"SubsPlease show not found on AniList: {spTitle}")
    db.commit()
    return len(linked)


# ---------------------------------------------------------------- refresh
def cmdRefresh(args) -> None:
    cfg = getAnimeConfig()
    season, year = (args.season.upper(), args.year) if args.season else currentSeason()
    session = makeSession()
    with openDB(hold=True) as db:
        print(f"Fetching {season.title()} {year} from AniList...")
        media = {m["id"]: m for m in fetchAniList(session, season=season, year=year)}
        if args.next:
            ns, ny = nextSeason(season, year)
            print(f"Fetching {ns.title()} {ny} from AniList...")
            media.update({m["id"]: m for m in fetchAniList(session, season=ns, year=ny)})
        print("Fetching currently-airing carry-overs from AniList...")
        cutoff = int(carryOverCutoff().strftime("%Y%m%d"))
        for m in fetchAniList(session, status="RELEASING", startedAfter=cutoff):
            media.setdefault(m["id"], m)
        for m in media.values():
            db.upsertShow(m)
        db.commit()

        print("Fetching SubsPlease schedule...")
        spTitles = fetchSubsPleaseTitles(session)
        matched = matchSubsPlease(db, spTitles)
        logging.info(f"Matched {matched} new show(s) to SubsPlease ({len(spTitles)} on schedule)")

        followed = db.followedIDs()
        bucketOf = bucketFor(cfg, followed)
        rows = reportRows(db, season, year, followed)
        if not args.no_probe:
            now = datetime.now(timezone.utc)
            toProbe = [r for r in rows
                       if bucketOf(r) in (MISSING, "following")
                       and (args.reprobe or not r["probed_at"]
                            or now - datetime.fromisoformat(r["probed_at"]).replace(tzinfo=timezone.utc) > PROBE_MAX_AGE)]
            for i, row in enumerate(toProbe, 1):
                print(f"Checking Nyaa {i}/{len(toProbe)}: {row['romaji']}")
                found = findReleases(session, row, None, cfg["excludedGroups"])
                db.setProbe(row["anilist_id"], groupsAvailable(found))
                db.commit()
                time.sleep(NYAA_DELAY)

        counts = {k: 0 for k in (ON_SUBSPLEASE, MISSING, PENDING, UPCOMING, OBSCURE, "following", "completed")}
        completed = db.completedIDs()
        countOf = bucketFor(cfg, followed, completed)
        for r in reportRows(db, season, year, followed, completed):
            counts[countOf(r)] += 1
        path = writeCatalog(db, season, year, cfg)

    summary = (f"{counts[MISSING]} not on SubsPlease, {counts[PENDING]} too early to tell, "
               f"{counts[UPCOMING]} not started, {counts[OBSCURE]} obscure, "
               f"{counts[ON_SUBSPLEASE]} on SubsPlease, {counts['following']} followed"
               + (f", {counts['completed']} completed" if counts["completed"] else ""))
    print(f"Done. {summary}.\nCatalog: {path.resolve()}")
    logging.info(summary)
    if args.open:
        os.startfile(path.resolve())  # type: ignore[attr-defined]


# ---------------------------------------------------------------- list
def cmdList(args) -> None:
    cfg = getAnimeConfig()
    season, year = currentSeason()
    with openDB() as db:
        followed, completed = db.followedIDs(), db.completedIDs()
        rows = reportRows(db, season, year, followed, completed)
        if not rows:
            print("Catalogue is empty. Run: python main.py anime refresh")
            return
        bucketOf = bucketFor(cfg, followed, completed)
        wanted = [("Following", "following"), ("Not on SubsPlease", MISSING), ("Too early to tell", PENDING)]
        if args.all:
            wanted += [("Completed", "completed"), ("Not started yet", UPCOMING), ("Obscure", OBSCURE),
                       ("On SubsPlease", ON_SUBSPLEASE)]
        for heading, key in wanted:
            group = [r for r in rows if bucketOf(r) == key]
            if not group:
                continue
            print(f"\n{heading} ({len(group)})")
            for r in group:
                streaming = ", ".join(json.loads(r["streaming"] or "[]")) or "-"
                nyaa = json.loads(r["nyaa_groups"]) if r["nyaa_groups"] else None
                nyaaText = "" if nyaa is None else f"  nyaa: {', '.join(nyaa[:3]) or 'none yet'}"
                eng = f" / {r['english']}" if r["english"] and r["english"] != r["romaji"] else ""
                score = f"{r['score']:>3}%" if r["score"] else "  -"
                print(f"  {r['anilist_id']:>7}  {score}  {r['romaji']}{eng}  [{streaming}]{nyaaText}")


# ---------------------------------------------------------------- follow
def resolveShow(db: AnimeDB, target: str):
    if target.isdigit():
        row = db.show(int(target))
        if not row:
            sys.exit(f"No show with AniList id {target} in the catalogue (run refresh first).")
        return row
    rows = db.findShows(target)
    if len(rows) == 1:
        return rows[0]
    if not rows:
        sys.exit(f"No show matching '{target}'.")
    print(f"'{target}' matches several shows; use the id:")
    for r in rows:
        print(f"  {r['anilist_id']:>7}  {r['romaji']}" + (f" / {r['english']}" if r["english"] else ""))
    sys.exit(1)


def cmdFollow(args) -> None:
    with openDB() as db:
        row = resolveShow(db, " ".join(args.show))
        db.follow(row["anilist_id"], args.from_episode, args.search, args.offset)
        print(f"Following {row['romaji']} from episode {args.from_episode}"
              + (f" (searching Nyaa for '{args.search}')" if args.search else "") + ".")
        if row["subsplease_title"]:
            print(f"Note: SubsPlease carries this as '{row['subsplease_title']}'.")
        rewriteCatalog(db)


def cmdUnfollow(args) -> None:
    with openDB() as db:
        row = resolveShow(db, " ".join(args.show))
        print(f"Unfollowed {row['romaji']}." if db.unfollow(row["anilist_id"])
              else f"You weren't following {row['romaji']}.")
        rewriteCatalog(db)


def cmdComplete(args) -> None:
    with openDB() as db:
        row = resolveShow(db, " ".join(args.show))
        print(f"Marked {row['romaji']} completed; check won't look for it any more." if db.complete(row["anilist_id"])
              else f"{row['romaji']} isn't a followed show that's still in progress.")
        rewriteCatalog(db)


def cmdResume(args) -> None:
    with openDB() as db:
        row = resolveShow(db, " ".join(args.show))
        print(f"Following {row['romaji']} again." if db.resume(row["anilist_id"])
              else f"{row['romaji']} isn't marked completed.")
        rewriteCatalog(db)


def rewriteCatalog(db: AnimeDB) -> None:
    """Re-render the page from what's already in the database (no network),
    so the Following section reflects a follow/unfollow straight away."""
    season, year = currentSeason()
    writeCatalog(db, season, year, getAnimeConfig())


# ---------------------------------------------------------------- check
def nothingDue(follow, have: set[int], haveGroups: dict[int, set[str]],
               backupGroups: dict[int, set[str]], recheckHours: float,
               now: float | None = None) -> str | None:
    """Why Nyaa needn't be searched for this show now (None: search it).

    Skips only when AniList's schedule says every aired episode is already
    here, no backup is still waiting for the main group's release, and the
    show was searched within recheckHours (so early web releases and schedule
    changes are still caught)."""
    now = time.time() if now is None else now
    if follow["next_episode"] and follow["next_airing_at"]:
        if follow["next_airing_at"] <= now:
            return None  # the schedule is out of date: an episode may be out
        aired = follow["next_episode"] - 1
        upcoming = f"; ep {follow['next_episode']} airs " +             datetime.fromtimestamp(follow["next_airing_at"]).strftime("%a %b %d %H:%M")
    elif follow["status"] == "FINISHED" and follow["episodes"]:
        aired, upcoming = follow["episodes"], "; finished airing"
    else:
        return None
    if any(ep not in have for ep in range(max(follow["from_episode"], 1), aired + 1)):
        return None
    # A backup's upgrade is still owed while only the backup group(s) are here.
    if any(haveGroups.get(ep, set()) <= groups for ep, groups in backupGroups.items()):
        return None
    probed = follow["probed_at"]
    if not probed or now - datetime.fromisoformat(probed).replace(tzinfo=timezone.utc).timestamp()             > recheckHours * 3600:
        return None
    latest = max(have) if have else None
    return (f"have up to ep {latest}" if latest else "nothing aired yet") + upcoming


def cmdCheck(args) -> None:
    cfg = getAnimeConfig()
    savePath = cfg["savePath"].rstrip("/\\")
    if not savePath:
        sys.exit('Set "savePath" in the "anime" section of config/config.json (see README).')
    roots = list(dict.fromkeys([savePath] + list(cfg["libraryPaths"])))
    library = scanLibrary(roots)
    logging.info(f"Scanned {len(library)} episode file(s) in {', '.join(roots)}")
    session = makeSession()
    qb: QBHandler | None = None
    if not args.dry_run:
        qb = QBHandler()
        qb.ensureCategory(cfg["category"])

    added = 0
    with openDB(hold=True) as db:
        follows = db.follows()
        if not follows:
            print("Not following anything. Use: python main.py anime follow <id>")
            return
        searched = skipped = failed = 0
        blocked = False  # Nyaa is refusing requests: leave the rest for the next run
        for f in follows:
            if blocked:
                break
            aid = f["anilist_id"]
            name = f["romaji"] or f["english"]
            offset = f["ep_offset"]
            if offset is None:
                try:
                    offset = fetchPrequelEpisodeTotal(session, aid)
                except requests.RequestException as e:
                    logging.warning(f"Couldn't look up earlier seasons of {name}: {e}")
                if offset is not None:
                    db.setOffset(aid, offset)
                    logging.info(f"{name}: earlier seasons have {offset} episode(s)")
            onDisk = episodesOnDisk(f, f["search"], library, offset)
            if not args.dry_run:
                # Record what's on disk, so the database alone is enough on a PC
                # without this library (copy db/anime.db over).
                newlyRecorded = sum(
                    db.recordOnDisk(aid, ep, lf.path.name, lf.parsed.resolution, lf.parsed.group)
                    for ep, files in onDisk.items() for lf in files)
                db.commit()
                if newlyRecorded:
                    logging.info(f"{name}: recorded {newlyRecorded} file(s) found on disk")
            have = db.downloadedEpisodes(aid) | set(onDisk)
            haveGroups = db.downloadedGroups(aid)
            for ep, files in onDisk.items():
                haveGroups.setdefault(ep, set()).update(lf.parsed.group.lower() for lf in files)

            why = None if args.full else nothingDue(f, have, haveGroups, db.backupGroups(aid), cfg["recheckHours"])
            if why:
                skipped += 1
                print(f"{name}: nothing due ({why})")
                continue
            if searched:
                time.sleep(NYAA_DELAY)
            searched += 1
            found = findReleases(session, f, f["search"], cfg["excludedGroups"], cfg["mainGroups"])
            db.setProbe(aid, groupsAvailable(found))
            db.commit()
            byEp = episodeCandidates(found, offset, f["episodes"])
            plan = planShow(byEp, cfg["mainGroups"])
            mainLower = (plan.mainGroup or "").lower()
            if args.dry_run:
                pool = ", ".join(sorted(plan.pool - {mainLower})) or "none"
                print(f"{name}: main group {plan.mainGroup or '-'}"
                      + (" (no main group has it, using any)" if plan.fallback and plan.mainGroup else "")
                      + f"; backups: {pool}"
                      + (f"; on disk: {', '.join(str(e) for e in sorted(onDisk))}" if onDisk else ""))
            # Episodes `check` got as a backup and still lack the main group's
            # release (on disk or recorded). Episodes you already had from other
            # groups were never backups, so they don't count.
            upgrades = {ep for ep in db.backupEpisodes(aid) if mainLower not in haveGroups.get(ep, set())}

            todo = sorted(ep for ep in byEp if ep >= f["from_episode"] and (ep not in have or ep in upgrades))
            if not todo:
                latest = max(have) if have else None
                print(f"{name}: nothing new" + (f" (have up to ep {latest})" if latest else ""))
                continue
            folder = f"{savePath}/{safeFolderName(name)}" if cfg["showSubfolders"] else savePath
            for ep in todo:
                if ep in upgrades:
                    cand, reason = mainGroupRelease(byEp[ep], plan, cfg)
                    isBackup, verb = False, "main-group release of"
                else:
                    cand, isBackup, reason = chooseRelease(byEp[ep], plan, cfg)
                    verb = "backup for" if isBackup else ""
                if not cand:
                    if ep not in upgrades:  # an unfinished upgrade isn't news every run
                        print(f"{name} ep {ep}: not yet, {reason}")
                    logging.info(f"{name} ep {ep}: not yet, {reason}")
                    continue
                title = cand.release.title
                label = f"{name} ep {ep}" + (f" ({verb.split(' ')[0]})" if verb else "")
                if qb is None:  # dry run
                    print(f"{label}: would add {title}")
                    continue
                # Fetched here, one at a time: given the URLs, qBittorrent asks
                # Nyaa for all of them at once and Nyaa drops some. An episode
                # that fails isn't recorded, so the next run tries it again.
                time.sleep(NYAA_DELAY)
                try:
                    torrent = fetchTorrent(session, cand.release.link)
                except requests.RequestException as e:
                    failed += 1
                    logging.warning(f"{label}: couldn't download the .torrent, will try again next run ({e})")
                    if e.response is not None and e.response.status_code in (403, 429):
                        logging.warning("Nyaa is refusing requests; stopping here until the next run")
                        blocked = True
                        break
                    continue
                if not qb.addTorrentFile(torrent, title, cand.release.infoHash, save_path=folder,
                                         category=cfg["category"]):
                    failed += 1
                else:
                    db.markDownloaded(aid, ep, title, cand.release.guid, cand.parsed.resolution,
                                      cand.parsed.group, isBackup)
                    added += 1
                    print(f"{label}: added {title}")
                    logging.info(f"Queued {verb + ' ' if verb else ''}ep {ep}: {title} ({cand.release.guid}) -> {folder}")
        if not args.dry_run:
            season, year = currentSeason()
            writeCatalog(db, season, year, cfg)
    summary = f"Done. Added {added} episode(s)" + (
        f"; searched {searched} show(s), {skipped} had nothing due." if skipped else ".")
    if failed:
        summary += f" {failed} failed; the next run tries them again."
    print(summary)
    logging.info(summary)


# ---------------------------------------------------------------- report
def cmdReport(args) -> None:
    cfg = getAnimeConfig()
    season, year = currentSeason()
    with openDB() as db:
        path = writeCatalog(db, season, year, cfg)
    print(f"Catalog: {path.resolve()}")
    if not args.no_open:
        os.startfile(path.resolve())  # type: ignore[attr-defined]


# ---------------------------------------------------------------- Turso
def cmdTursoUpload(args) -> None:
    from . import sync
    db = AnimeDB()
    try:
        code = sync.upload(db.conn)
    finally:
        db.close()
    sys.exit(code)


def cmdSync(args) -> None:
    from . import sync
    if not sync.isConfigured():
        sys.exit("Turso isn't set up: add a \"turso\" section (url, authToken) to config/config.json.")
    db = AnimeDB()
    try:
        took = db.syncStart(hold=False)
        left = sync.pending(db.conn)
    finally:
        db.close()
    if took:
        print("In sync with Turso.")
    else:
        sys.exit(f"Not synced (see the warning above); {left} change(s) waiting to go up.")


def cmdServe(args) -> None:
    from . import web
    web.serve(args.host, args.port, args.refresh_hours)


def addArguments(parser: argparse.ArgumentParser) -> None:
    """Register the `anime` sub-commands on main.py's `anime` parser."""
    sub = parser.add_subparsers(dest="animeCommand", required=True, metavar="COMMAND")

    p = sub.add_parser("refresh", help="update the catalogue from AniList + SubsPlease")
    p.add_argument("--season", choices=[s.lower() for s in SEASONS], help="default: current season")
    p.add_argument("--year", type=int, default=date.today().year)
    p.add_argument("--next", action="store_true", help="also include the following season")
    p.add_argument("--no-probe", action="store_true", help="skip checking Nyaa for missing shows")
    p.add_argument("--reprobe", action="store_true", help="re-check Nyaa even if checked recently")
    p.add_argument("--open", action="store_true", help="open the catalog page afterwards")
    p.set_defaults(func=cmdRefresh)

    p = sub.add_parser("list", help="print shows not on SubsPlease")
    p.add_argument("--all", action="store_true", help="include upcoming and SubsPlease shows")
    p.set_defaults(func=cmdList)

    p = sub.add_parser("follow", help="follow a show (AniList id or part of its title)")
    p.add_argument("show", nargs="+")
    p.add_argument("--from", dest="from_episode", type=int, default=1, help="first episode to download (default 1)")
    p.add_argument("--search", help="custom Nyaa search term if the titles don't find it")
    p.add_argument("--offset", type=int,
                   help="episodes in earlier seasons, for groups that keep counting "
                        "(default: looked up on AniList)")
    p.set_defaults(func=cmdFollow)

    p = sub.add_parser("unfollow", help="stop following a show")
    p.add_argument("show", nargs="+")
    p.set_defaults(func=cmdUnfollow)

    p = sub.add_parser("complete", help="mark a followed show finished: listed under Completed, no longer checked")
    p.add_argument("show", nargs="+")
    p.set_defaults(func=cmdComplete)

    p = sub.add_parser("resume", help="undo complete: follow and check a completed show again")
    p.add_argument("show", nargs="+")
    p.set_defaults(func=cmdResume)

    p = sub.add_parser("check", help="download new episodes of followed shows")
    p.add_argument("--dry-run", action="store_true", help="show what would be added without adding")
    p.add_argument("--full", action="store_true",
                   help="search every show, even ones with nothing due by AniList's schedule")
    p.set_defaults(func=cmdCheck)

    p = sub.add_parser("open", aliases=["report"],
                       help="open the catalog page in your browser (rewritten from the local database first)")
    p.add_argument("--no-open", action="store_true", help="just rewrite the page")
    p.set_defaults(func=cmdReport)

    p = sub.add_parser("serve", help="serve the catalog as a web page with Follow/Unfollow buttons")
    p.add_argument("--host", default="127.0.0.1", help="default 127.0.0.1 (use 0.0.0.0 in Docker)")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--refresh-hours", type=float, default=0,
                   help="also run `refresh` every this many hours (default 0: never)")
    p.set_defaults(func=cmdServe)

    p = sub.add_parser("sync", help="sync db/anime.db with Turso now (commands do this themselves)")
    p.set_defaults(func=cmdSync)

    p = sub.add_parser("turso-upload", help="once: fill an empty Turso database from this db/anime.db")
    p.set_defaults(func=cmdTursoUpload)

    parser.set_defaults(run=run)


def run(args: argparse.Namespace) -> None:
    setupLogging("anime.log")
    try:
        args.func(args)
    except requests.RequestException as e:
        logging.error(f"Network error: {e}")
        sys.exit(1)
