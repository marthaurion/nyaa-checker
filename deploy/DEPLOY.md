# The anime catalog on the home server

The catalog page with Follow/Unfollow buttons (`python main.py anime serve`)
runs in Docker on the always-on home server, behind the shared Cloudflare
Tunnel, behind one password like gundam-tcg and manga-queue. It shares `db/anime.db` with the
main PC through a Turso database:

- Following or unfollowing on the page goes to Turso straight away. The main
  PC's next `anime check` takes it in and downloads accordingly.
- `anime check` on the main PC sends what it downloaded to Turso, so the page
  shows it.
- The server also runs `anime refresh --next` every 12 hours, so the catalog
  stays current while the main PC sleeps. **Refresh now** on the page runs it
  straight away (it takes a few minutes; reload to see the results).
- The page has a tab for the current season and one for the next, so you can
  follow next season's shows before it starts. The tabs move on by themselves
  when the season changes.

The server never downloads anything; qBittorrent and the library stay on the
main PC.

These steps assume the server is already set up as in the gundam tcg
`deploy/DEPLOY.md` "Home server" section: Docker, the `web` network, and
cloudflared in `~/infra`.

## 1. The Turso database

On [Turso](https://turso.tech), create a database (e.g. `anime`) and a
read/write token for it. With the Turso CLI:

```bash
turso db create anime
turso db show anime --url
turso db tokens create anime
```

This is its own database, separate from fanart download's and comic-downloader's.

## 2. The main PC: fill it

Add the address and token to `config/config.json` on the main PC:

```json
"turso": {
  "url": "libsql://anime-<you>.turso.io",
  "authToken": "<token>"
}
```

Then, once, from the project folder:

```powershell
.venv\Scripts\python.exe main.py anime turso-upload
```

It copies `db/anime.db` up and checks the row counts. It refuses if the
database has been filled already. From now on, every `anime` command syncs.

## 3. The server: the app

The repo is private, so give the server a read-only deploy key as in gundam
tcg's step 2 (use a `Host github-nyaa` entry and `~/.ssh/nyaa_deploy`), then:

```bash
mkdir -p ~/services && cd ~/services
git clone git@github-nyaa:marthaurion/nyaa-checker.git
cd nyaa-checker/deploy
cp .env.example .env && chmod 600 .env
openssl rand -hex 32             # for ANIME_WEB_SECRET
nano .env                        # TURSO_URL/TOKEN as on the main PC, a password, the secret
mkdir -p server-data/db server-data/logs && sudo chown -R 1000:1000 server-data
docker compose up -d --build && docker compose logs -f
```

The log shows `Serving the catalog on http://0.0.0.0:8000`. It refuses to
start without `ANIME_WEB_PASSWORD` (8+ characters), so the page is never
served without a login. The first page view takes in Turso's copy.

## 4. The hostname

In the tunnel's settings, **Public Hostname → Add**: subdomain `anime`, your
domain, service type **HTTP**, URL `anime:8000`.

Open `https://anime.<your domain>` and log in with the password. You stay
logged in for 30 days per device.
Five wrong passwords from one address lock it out for 15 minutes. Changing the
password (then `docker compose up -d`) logs every device out. (To share one login
with the other services, see the gundam-tcg DEPLOY.md, "One login for every service".)

A Cloudflare Access application in front isn't needed. If you made one while
following an earlier version of these steps, you can delete it (Zero Trust →
Access → Applications) or keep it as a second gate.

## 5. The main PC's schedule

The server refreshes the catalog now, so the main PC only needs `check`. Delete
the daily refresh task (the hourly check stays as it is):

```powershell
schtasks /Delete /TN "Anime catalog refresh" /F
```

`refresh` still works by hand on the main PC; its results sync too.

## Updating

```bash
cd ~/services/nyaa-checker && git pull && cd deploy && docker compose up -d --build
```

## How the syncing behaves

- Every command (and the page) still works on its own local `db/anime.db`, and
  only touches Turso before and after. That adds a second or two.
- **Offline or Turso down:** the command warns and carries on with the local
  copy. Its changes wait and go up with the next command that gets through.
  The local copy is only replaced once everything waiting has been sent.
- **Newer wins:** a follow change only replaces Turso's copy if it was made
  later, so an old offline change can't undo a newer one. Unfollowing keeps
  the row (marked unfollowed), so it travels like any other change.
- **Backups:** before taking in Turso's copy, the day's first command saves
  `db/backups/anime_YYYY-MM-DD.db` (7 days are kept). On the server that's in
  `deploy/server-data/db/backups/`.
- **Two commands at once:** the first syncs; the other works locally, and its
  changes go up when the first finishes (`db/turso/sync.lock`).
- **A laptop:** add the same `turso` section to its config and run as usual.
  The first command takes in everything, so there's no `anime.db` to copy.
- `db/turso/` holds the local copy libsql syncs from. Deleting it just means a
  full download next time.
