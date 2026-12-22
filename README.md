# Nyaa Checker

Scrapes nyaa.si for newly uploaded English-translated light novels, matches them
against a list of publisher tags, and hands the magnet links to qBittorrent. A
small SQLite database tracks what has already been queued so nothing is added
twice.

## Setup

```
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Copy `config/config.json.example` to `config/config.json` and fill it in:

```json
{
  "qbittorrent": {
    "host": "localhost",
    "port": 8080,
    "username": "admin",
    "password": "your-password"
  },
  "nyaa": {
    "startPage": 1
  },
  "download": {
    "savePath": "E:/Downloads/Light Novels"
  }
}
```

- `qbittorrent` – connection details for the qBittorrent Web UI.
- `nyaa.startPage` – first results page to scrape (default `1`).
- `download.savePath` – where qBittorrent saves the downloads.
- `ln.follows` – optional: the `url` and `authToken` of the light novel
  organization script's Turso database (the one behind its web page). With it,
  each run warns about releases of series you follow that the publisher filter
  skipped. A read-only token is enough (Turso dashboard → the database → create
  token → read-only).

## Usage

```
python main.py                    # crawl up to 30 pages (same as `python main.py ln`)
python main.py ln --pages 5       # crawl fewer pages
python main.py ln --keep-days 180 # prune DB entries older than 180 days this run
python main.py ln --dry-run       # check and report, but send nothing to qBittorrent
```

`main.py` runs both trackers: `python main.py ln ...` for light novels (the
default when no command is given) and `python main.py anime ...` for anime
(see below).

On every run the database is pruned of entries older than `--keep-days`
(default 365). This is safe because only recent pages are ever re-scraped, so a
pruned entry cannot reappear.

Edit `KEYWORDS` in `nyaa_checker/ln/scraper.py` to change which publisher tags are matched.

The console shows page progress and any warnings/errors. A full record of every
queued torrent goes to `logs/output.log` for later review; each run starts a
fresh file and the previous run is kept as `logs/output.log.1`.

Every title looked at, with its Nyaa link, goes to `logs/ln_checked.log`
(previous run: `.1`), marked:

| Mark | Meaning |
|---|---|
| `queued` | sent to qBittorrent (`would queue` with `--dry-run`) |
| `have` | sent on an earlier run |
| `skipped` | no publisher tag from `KEYWORDS` |
| `SKIPPED` | no publisher tag from `KEYWORDS`, but it's a series you follow; the note says which volumes in it you don't own |
| `failed` | qBittorrent refused it |

The end of each run counts the skipped titles and their most common tags, which
helps spot an uploader worth adding to `KEYWORDS`.

### Series you follow

With `ln.follows` set up, the run reads the series you follow from the light
novel organization script (what its `send`, menu choice 2, last published;
Completed and Dropped left out, including ones marked on its web page since).
A skipped title from one of them is logged as a warning, once per torrent, when
it has a volume you don't own, a volume number that couldn't be read, or words
past the series' name (perhaps a side series). Audiobooks, manga (scene
releases tagged `(Digital)`, or chapter ranges like `001-029`) and web-novel
chapter posts share Nyaa's category; they're noted in `logs/ln_checked.log` but
not warned about. Titles are matched by the
series' English title or Calibre name, ignoring case, punctuation and a leading
"The"/"A". Only reading is done; nothing changes in the organization script's
data. Without a connection, the last copy (kept in `db/novel_follows`) is used.

---

# Anime tracker (`main.py anime`)

Finds this season's anime that **SubsPlease doesn't carry** (Netflix, Prime
Video, OceanVeil and similar exclusives), lets you follow the ones you want, and
downloads new episodes from other Nyaa groups (Erai-raws, ToonsHub, ...) into
qBittorrent.

How it decides what's missing: it pulls every JP TV/ONA show for the season
from AniList, plus shows still airing that started in the last ~9 months, and
compares them with the SubsPlease schedule. A show only counts as "not on
SubsPlease" once it has been airing for `subsPleaseGraceDays` (default 7), so
running `refresh` regularly sorts the early-season unknowns out by itself.
Once a show is matched to SubsPlease it stays matched.

## Usage

```
python main.py anime refresh --open        # update catalogue, write + open anime_catalog.html
python main.py anime open                  # open the catalog page
python main.py anime list                  # same list in the terminal (--all for everything)
python main.py anime follow 189123         # follow by AniList id (shown on the page / in list)
python main.py anime follow blue box       # ...or by part of a title
python main.py anime follow 191656 --from 5            # skip episodes 1-4
python main.py anime follow 195516 --offset 48         # override the earlier-seasons episode count
python main.py anime follow 12345 --search "Some Name" # custom Nyaa search if titles don't find it
python main.py anime unfollow 189123
python main.py anime complete 189123       # finished: listed under Completed, no longer checked
python main.py anime resume 189123         # undo complete
python main.py anime check --dry-run       # show what would be downloaded
python main.py anime check                 # add new episodes to qBittorrent
python main.py anime check --full          # ...searching every show, even ones with nothing due
python main.py anime refresh --season winter --year 2027   # look at another season
python main.py anime refresh --next        # also include next season (useful in Dec/Mar/Jun/Sep)
python main.py anime serve                 # the catalog as a web page with Follow/Unfollow buttons
python main.py anime sync                  # sync with Turso now (commands do this themselves)
python main.py anime turso-upload          # once: fill an empty Turso database from db/anime.db
```

`anime_catalog.html` is a static file, so no server is needed: open it straight
from disk. Each card shows the AniList user score (★, out of 100), which
streaming services have the show, and the Nyaa groups that have released it
(most episodes first, up to four). Each card also has a copyable
follow/unfollow command. Followed shows are listed first, under Following.

A followed show is on the page of every season it airs in: its own, and the
next one too when it runs into it (a two-cour show, going by AniList's episode
count and airing schedule; a show with no episode count yet counts as one
cour). The current season's page also keeps older follows that are still
followed, but never a later season's.

When a show you follow has ended, `complete` (or **Completed** on the web page)
moves it to a Completed section and `check` stops looking for it, without
losing its settings. Completed shows leave the page once their season is over.
`resume`, **Resume** or following it again undoes it.

`follow`, `unfollow` and `check` rewrite the page from the local database
straight away (no network besides the Turso sync). Only `refresh` fetches new shows, scores and the
SubsPlease schedule. `python main.py anime open` opens the page in your
browser.

`python main.py anime serve` serves the same catalog at
<http://127.0.0.1:8000> with **Follow**, **Unfollow** and **Completed** buttons in place of
the commands (and the `--from` / `--search` / `--offset` options under
"options"). It has a tab for the current season and one for the next, and a
**Refresh now** button that runs `refresh --next` in the background. With
`ANIME_WEB_PASSWORD` set it has a login page (one password, 30-day sessions);
without one it only serves on 127.0.0.1. With Turso set up it runs on the home server, so you can follow
shows from anywhere; see [deploy/DEPLOY.md](deploy/DEPLOY.md).

## Download rules

Each show gets a **main group**: whichever of `mainGroups` has released the
most episodes of it, with ties going to the earlier group in the list. Only
groups in `mainGroups` are used. Any other group is used only for a show none
of them release (e.g. Umayuru, which only Bird releases).

For each new episode:

1. **Main group first, at any resolution.** If the main group has released
   it, that release is used. If its only upload so far is 1080p but it
   normally uploads 720p for this show, the script waits up to
   `resolutionWaitHours` for the 720p. If the group never uploads 720p for the
   show (e.g. Erai-raws' Netflix shows), its 1080p is taken right away. A 720p
   from another group never beats the main group's release.
2. **Backup after a wait.** If the main group hasn't released the episode
   `backupAfterHours` after anyone else did, the script downloads another main
   group's release, chosen by `mainGroups` order and then resolution.
3. **Main group release when it arrives.** If an episode was downloaded as a
   backup, the main group's release is downloaded as well once it's out, so
   you get both. Episodes you already had from other groups before following
   are left alone.

Within a group: `resolutions` order, then subbed-only over dual-audio, then
trusted uploaders, then seeders. Batches and releases uploaded before the
show's premiere are ignored.

The first search uses the show's titles. Then each main group found gets its
own search (`SubsPlease Kusuriya no Hitorigoto`), because Nyaa's RSS only
returns the newest 75 results. Without that search, groups that upload three
resolutions per episode would lose their older episodes from the count.
- New episodes go straight into `savePath` (or `<savePath>/<show>` with
  `showSubfolders`), in the `category` qBittorrent category (created
  automatically).
- `check` downloads the `.torrent` files itself, one at a time with a pause
  between them, retrying dropped connections. An episode only counts as
  downloaded once qBittorrent has the torrent; one that failed is reported and
  tried again on the next run.

**Skipping shows with nothing due.** Searching Nyaa takes 10-15 seconds per
show, so `check` skips a show when AniList's airing schedule says every aired
episode is already here (e.g. ep 10 is, and ep 11 airs on Friday). It still
searches a show when:

- the schedule is out of date (the next episode's airing time has passed;
  the catalog's refresh updates it),
- a backup is still waiting for the main group's release, or
- the show hasn't been searched in `recheckHours` (default 12), which catches
  episodes that stream before their TV airing.

`check --full` searches every show regardless.

## Episodes you already have

Before downloading, `check` scans `savePath` and any `libraryPaths`
recursively and skips episodes it finds there. Files are matched by **file
name**, not folder, so it doesn't matter how the folders are named or
arranged. For example, unwatched episodes can sit in the root while watched
ones live in show folders, and an S1 folder can also hold S2 files. The only
requirement is that files keep their release names (`[Group] Title - 05 ...`).
Files older than a show's premiere are ignored, since they're from an earlier
season.

Every episode found on disk is also recorded in `db/anime.db`, next to the
ones `check` downloaded. So the database alone knows what you have. To use the
tracker on another PC (e.g. while travelling), give it the same `turso`
settings (or, without Turso, copy `db/anime.db` over) and set that PC's
`savePath` in its `config/config.json`. Only episodes newer than the
database's record will be downloaded there. With Turso, the main PC knows
about them when you're back; copy the files over or let it re-download them.

Some groups (SubsPlease especially) keep counting across seasons, so
*Kusuriya no Hitorigoto S3* ep 1 is released as `- 49`. On a show's first
check, the script adds up the earlier seasons' episodes on AniList (48 here)
and converts those numbers to season numbering. If AniList gets it wrong, set
it yourself with `python main.py anime follow <id> --offset 48`.

## Config (`"anime"` section of `config/config.json`)

Only `savePath` is required; everything else has a default. See
`config/config.json.example`.

| key | default | meaning |
|---|---|---|
| `savePath` | *(required)* | where new episodes are saved |
| `showSubfolders` | `false` | save to `<savePath>/<show>` instead of `savePath` itself |
| `libraryPaths` | `[]` | extra folders to scan for episodes you already have (`savePath` is always scanned) |
| `category` | `Anime` | qBittorrent category |
| `mainGroups` | `SubsPlease, Erai-raws, ToonsHub, Doomdos` | groups to download from; order breaks ties and ranks backups |
| `backupAfterHours` | `1` | wait for the main group before downloading a backup |
| `resolutions` | `["720p", "1080p"]` | preference order within a group |
| `resolutionWaitHours` | `1` | wait for a group's usual 720p before taking its 1080p |
| `excludedGroups` | `[]` | never download from these |
| `recheckHours` | `12` | search a show at least this often, even if nothing is due by the schedule |
| `subsPleaseGraceDays` | `7` | days after premiere before a show counts as missing |
| `minPopularity` | `1000` | AniList users; below this a show is filed under "Obscure" |

## Sharing the database (Turso)

With a `"turso"` section in `config/config.json` (`url` and `authToken` of a
Turso database), `db/anime.db` is kept in step with Turso, so the main PC, a
laptop and the web catalog on the home server all see the same follows and
downloads. Without it, nothing changes: the database is purely local.

```json
"turso": { "url": "libsql://anime-<you>.turso.io", "authToken": "<token>" }
```

(`TURSO_URL` and `TURSO_AUTH_TOKEN` in the environment work too; the server
uses those.) Every command still works on the local file and only syncs before
and after. If Turso can't be reached it warns, works locally, and sends its
changes next time. Fill the Turso database once with
`python main.py anime turso-upload` from the PC that has the data. The details,
and setting up the web catalog on the home server, are in
[deploy/DEPLOY.md](deploy/DEPLOY.md).

## Scheduling (Windows Task Scheduler)

Run `refresh` once a day and `check` every hour or two, using the venv's
Python with the project folder as the working directory. (With the web catalog
on the home server, the server refreshes, so only `check` is needed.)

```
schtasks /Create /TN "Anime catalog refresh" /SC DAILY /ST 09:00 /TR "\"C:\Users\marth\Documents\workspace\nyaa checker\.venv\Scripts\pythonw.exe\" \"C:\Users\marth\Documents\workspace\nyaa checker\main.py\" anime refresh"
schtasks /Create /TN "Anime episode check" /SC HOURLY /MO 2 /TR "\"C:\Users\marth\Documents\workspace\nyaa checker\.venv\Scripts\pythonw.exe\" \"C:\Users\marth\Documents\workspace\nyaa checker\main.py\" anime check"
```

Logs go to `logs/anime.log`.

## Project layout

```
main.py                    entry point for both trackers
nyaa_checker/
  shared/                  config, qBittorrent client, logging
  ln/                      light-novel tracker (scraper.py, tracker.py, follows.py)
  anime/                   anime tracker
    cli.py                 `main.py anime` commands
    sources.py             AniList, SubsPlease and Nyaa RSS fetchers
    match.py               title normalisation and release-name parsing
    downloader.py          finding releases and picking one per episode
    library.py             scanning the library for episodes you already have
    db.py, report.py       SQLite store and the HTML catalog
    sync.py                sharing db/anime.db through Turso
    web.py                 `main.py anime serve`: the catalog with Follow buttons
deploy/                    Docker setup for the home server (DEPLOY.md)
tests/                     `python -m unittest discover tests`
```
