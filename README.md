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

## Usage

```
python main.py                 # crawl up to 30 pages
python main.py --pages 5       # crawl fewer pages
python main.py --keep-days 180 # prune DB entries older than 180 days this run
```

On every run the database is pruned of entries older than `--keep-days`
(default 365). This is safe because only recent pages are ever re-scraped, so a
pruned entry cannot reappear.

Edit `KEYWORDS` in `main.py` to change which publisher tags are matched.

The console shows page progress and any warnings/errors. A full record of every
queued torrent goes to `logs/output.log` for later review; each run starts a
fresh file and the previous run is kept as `logs/output.log.1`.
