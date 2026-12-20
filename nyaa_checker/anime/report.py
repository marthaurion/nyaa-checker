"""Render the catalogue as one HTML page: a static file (no server needed), or
the page `anime serve` shows, with Follow/Unfollow buttons instead of commands."""
import base64
import json
import re
import sqlite3
from datetime import datetime, timezone
from html import escape
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from .db import MISSING, ON_SUBSPLEASE, PENDING, UPCOMING

OBSCURE = "obscure"

REPORT_FILE = Path("anime_catalog.html")
ICON_FILE = Path(__file__).resolve().parent / "static" / "icon.png"  # 512x512 PNG

SECTIONS = [
    ("following", "Following", "Shows you follow. <code>python main.py anime check</code> downloads new episodes."),
    ("completed", "Completed", "Followed shows marked finished: <code>anime check</code> no longer looks for "
                  "them. They leave the page once their season is over."),
    (ON_SUBSPLEASE, "On SubsPlease", "Covered by SubsPlease. Shows you follow are listed under Following instead."),
    (MISSING, "Not on SubsPlease", "Airing for a while and SubsPlease still doesn't have them."),
    (PENDING, "Too early to tell", "Started recently. They move to another section once it's clear."),
    (UPCOMING, "Not started yet", "Haven't premiered yet."),
    (OBSCURE, "Obscure", "Not on SubsPlease, but few AniList users track them (kids' shows, YouTube shorts, promos)."),
]
OPEN_SECTIONS = {ON_SUBSPLEASE, "following", MISSING}

_CSS = """
:root{--bg:#f6f6f4;--card:#fff;--text:#1d1d1b;--muted:#6b6b66;--line:#e2e2dd;--accent:#2f6fde;--chip:#eef1f6}
@media (prefers-color-scheme:dark){:root{--bg:#161616;--card:#1f1f1f;--text:#ececea;--muted:#9a9a94;--line:#2e2e2c;--accent:#7aa7ff;--chip:#28303d}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}
main{padding:24px clamp(16px,2vw,32px) 60px}
h1{font-size:22px;margin:0 0 4px}
.sub{color:var(--muted);margin:0 0 20px}
input[type=search]{width:100%;max-width:420px;padding:9px 12px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--text);font:inherit;margin-bottom:8px}
details{margin-top:22px}
summary{cursor:pointer;font-size:17px;font-weight:600;padding:6px 0}
summary .n{color:var(--muted);font-weight:400}
.desc{color:var(--muted);margin:2px 0 12px;font-size:14px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(340px,100%),1fr));gap:12px}
.card{display:flex;gap:12px;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px}
.card img{width:70px;height:100px;object-fit:cover;border-radius:6px;flex:none;background:var(--line)}
.body{min-width:0;flex:1}
.title{font-weight:600;margin:0;overflow-wrap:anywhere}
.title a{color:inherit;text-decoration:none}.title a:hover{text-decoration:underline}
.alt{color:var(--muted);font-size:13px;margin:1px 0 4px;overflow-wrap:anywhere}
.meta{font-size:13px;color:var(--muted)}
.syn{font-size:13px;color:var(--muted);white-space:pre-line;overflow-wrap:anywhere;margin:0;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:4;overflow:hidden}
.syn.open{display:block}
button.more{border:0;background:none;padding:2px 0}
button.more[hidden]{display:none}
.chips{display:flex;flex-wrap:wrap;gap:4px;margin:5px 0}
.chip{background:var(--chip);border-radius:999px;padding:1px 8px;font-size:12px}
.chip.none{opacity:.7}
.chip.score{background:var(--accent);color:var(--card);font-weight:600}
.cmd{display:flex;gap:6px;align-items:center;margin-top:6px}
.cmd code{font-size:12px;background:var(--chip);padding:2px 6px;border-radius:5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
button{font:inherit;font-size:12px;border:1px solid var(--line);background:var(--card);color:var(--accent);border-radius:6px;padding:2px 8px;cursor:pointer}
code{font-family:ui-monospace,Consolas,monospace}
.note{background:var(--chip);border-radius:8px;padding:8px 12px;margin:0 0 12px;font-size:14px}
form.act{display:flex;flex-wrap:wrap;gap:6px;align-items:flex-start;margin-top:6px}
form.act.b{display:inline-flex;margin-right:6px}
form.act button.main{font-size:13px;padding:3px 12px;font-weight:600}
form.act details{margin:0;flex-basis:100%}
form.act details summary{font-size:12px;font-weight:400;color:var(--muted);padding:0}
form.act label{display:block;font-size:12px;color:var(--muted);margin-top:4px}
form.act input{font:inherit;font-size:12px;width:100%;max-width:220px;padding:2px 6px;border:1px solid var(--line);border-radius:5px;background:var(--bg);color:var(--text)}
.card:target{outline:2px solid var(--accent)}
.top{display:flex;flex-wrap:wrap;gap:0 16px;align-items:center;border-bottom:1px solid var(--line);margin:0 0 14px}
.top .links{display:flex;gap:14px;align-items:baseline;margin-left:auto;padding:4px 0}
.top .links a,.top .links button{font-size:13px;color:var(--muted);text-decoration:none;border:0;padding:0;background:none}
.top .links a:hover,.top .links button:hover{color:var(--text);text-decoration:underline}
nav.tabs{display:flex;gap:4px}
nav.tabs a{padding:6px 14px;color:var(--muted);text-decoration:none;border-bottom:2px solid transparent;margin-bottom:-1px}
nav.tabs a.on{color:var(--text);border-color:var(--accent);font-weight:600}
.bar{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:0 0 14px}
.bar .sub{margin:0}
.bar button{font-size:13px;padding:3px 12px}
.bar button:disabled{color:var(--muted);cursor:default}
"""

_JS = """
// Show "More" only on synopses that are cut off. Ones that aren't on screen
// (a closed section) have no size yet, so they're measured when it opens.
function fitMore(){document.querySelectorAll('.syn:not(.open)').forEach(p=>{
 if(p.clientHeight)p.nextElementSibling.hidden=p.scrollHeight<=p.clientHeight+1;});}
// Cards in a row share a height. Expanding one pins its row's cards at that
// height first, so only the expanded one grows.
function unpin(root){root.querySelectorAll('.card').forEach(c=>{c.style.minHeight=c.style.alignSelf='';});}
document.querySelectorAll('button.more').forEach(b=>b.addEventListener('click',()=>{
 const card=b.closest('.card'),grid=card.parentElement;
 if(!b.previousElementSibling.classList.contains('open')){
  const row=[...grid.children].filter(c=>c.offsetTop===card.offsetTop&&!c.style.minHeight);
  row.map(c=>[c,c.offsetHeight]).forEach(([c,h])=>{c.style.minHeight=h+'px';c.style.alignSelf='start';});}
 const open=b.previousElementSibling.classList.toggle('open');
 b.textContent=open?'Less':'More';b.setAttribute('aria-expanded',open);
 if(!grid.querySelector('.syn.open'))unpin(grid);}));
document.addEventListener('toggle',fitMore,true);
addEventListener('resize',()=>{unpin(document);fitMore();});
fitMore();
const q=document.getElementById('q');
q.addEventListener('input',()=>{const v=q.value.toLowerCase();
 document.querySelectorAll('.card').forEach(c=>{c.style.display=c.dataset.k.includes(v)?'':'none'});fitMore();});
document.querySelectorAll('button[data-cmd]').forEach(b=>b.addEventListener('click',async()=>{
 try{await navigator.clipboard.writeText(b.dataset.cmd);b.textContent='Copied'}
 catch(e){const r=document.createRange();r.selectNodeContents(b.previousElementSibling);
  const s=getSelection();s.removeAllRanges();s.addRange(r);b.textContent='Ctrl+C'}
 setTimeout(()=>b.textContent='Copy',1500);}));
const t=location.hash&&document.getElementById(location.hash.slice(1));
if(t){const d=t.closest('details');if(d)d.open=true;t.scrollIntoView({block:'center'});}
// Times are sent in UTC and shown in the browser's time zone.
document.querySelectorAll('time[datetime]').forEach(e=>{
 e.textContent=new Date(e.dateTime).toLocaleString(undefined,e.classList.contains('ep')
  ?{weekday:'short',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}
  :{dateStyle:'medium',timeStyle:'short'})});
"""


class WebPage(NamedTuple):
    """What the served page needs on top of the static one."""
    follows: dict[int, sqlite3.Row]  # anilist_id -> follows row (from_episode, search, ep_offset, completed_at)
    note: str = ""                   # shown under the heading (sync status), plain text
    tabs: tuple[tuple[str, str], ...] = ()  # (label, path) of each season page
    path: str = "/"                  # this page's path; forms come back to it
    refreshing: bool = False         # a refresh is running
    refreshedAt: str | None = None   # when the catalogue was last refreshed (UTC, ISO)


def _webHeader(web: WebPage, seasonLabel: str) -> str:
    on = ' class="on"'
    tabs = "".join(f'<a href="{escape(path)}"{on if path == web.path else ""}>{escape(label)}</a>'
                   for label, path in web.tabs)
    when = (f'<time datetime="{escape(web.refreshedAt)}">{escape(web.refreshedAt)}</time>'
            if web.refreshedAt else "never")
    button = ('<button disabled>Refreshing…</button>' if web.refreshing
              else '<button>Refresh now</button>')
    return f"""<div class="top"><nav class="tabs">{tabs}</nav>
<div class="links"><a href="https://feedback.marthaurion.com/?service=nyaa-checker" target="_blank" rel="noopener">Feedback</a>
<form method="post" action="/logout"><button>Log out</button></form></div></div>
<h1>Anime catalog: {escape(seasonLabel)}</h1>
<div class="bar"><span class="sub">Catalog refreshed {when}. Follows take effect at the main PC's next <code>anime check</code>.</span>
<form method="post" action="/refresh"><input type="hidden" name="back" value="{escape(web.path)}">{button}</form></div>"""


def _actions(row: sqlite3.Row, follow: sqlite3.Row | None, back: str) -> str:
    """Follow (with options) or Unfollow (plus editing the options) forms."""
    aid = row["anilist_id"]
    fromEp = follow["from_episode"] if follow else 1
    search = (follow["search"] if follow else None) or ""
    offset = follow["ep_offset"] if follow and follow["ep_offset"] is not None else ""
    options = f"""<label>First episode to download <input name="from" type="number" min="1" value="{fromEp}"></label>
<label>Custom Nyaa search <input name="search" value="{escape(search)}" placeholder="titles"></label>
<label>Episodes in earlier seasons <input name="offset" type="number" min="0" value="{offset}" placeholder="looked up"></label>"""
    hidden = f'<input type="hidden" name="id" value="{aid}"><input type="hidden" name="back" value="{escape(back)}">'
    if follow is None:
        return f"""<form class="act" method="post" action="/follow">{hidden}
<button class="main">Follow</button><details><summary>options</summary>{options}</details></form>"""
    if follow["completed_at"]:
        return f"""<form class="act b" method="post" action="/resume">{hidden}
<button class="main">Resume</button></form>
<form class="act b" method="post" action="/unfollow">{hidden}<button class="main">Unfollow</button></form>"""
    return f"""<form class="act b" method="post" action="/unfollow">{hidden}
<button class="main">Unfollow</button></form>
<form class="act b" method="post" action="/complete">{hidden}<button class="main">Completed</button></form>
<form class="act" method="post" action="/follow">{hidden}
<details><summary>options</summary>{options}<p><button>Save</button></p></details></form>"""


def _synopsis(description: str | None) -> str:
    """AniList's description as plain text, keeping its paragraph breaks."""
    text = re.sub(r"<br\s*/?>[ \t]*\r?\n?", "\n", description or "", flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s*\n\s*\n\s*", "\n\n", text).strip()


def _card(row: sqlite3.Row, followed: bool, downloaded: int, web: WebPage | None = None) -> str:
    title = row["romaji"] or row["english"] or f"AniList {row['anilist_id']}"
    alt = row["english"] if row["english"] and row["english"] != title else ""
    streaming = json.loads(row["streaming"] or "[]")
    groups = json.loads(row["nyaa_groups"]) if row["nyaa_groups"] else None
    eps = row["episodes"] or "?"
    # Plain-text parts; the airing time is HTML (a <time> the page localises).
    bits = [row["format"] or "", row["start_date"] or "date TBA", f"{eps} eps",
            f"{row['popularity']:,} on AniList" if row["popularity"] else ""]
    if row["next_episode"] and row["next_airing_at"]:
        airs = datetime.fromtimestamp(row["next_airing_at"], timezone.utc)
        airing = (f'ep {row["next_episode"]} <time class="ep" datetime="{airs.isoformat()}">'
                  f'{airs.strftime("%a %b %d %H:%M")} UTC</time>')
    else:
        airing = ""
    chips = ""
    if row["score"]:
        chips += f'<span class="chip score" title="AniList average user score">★ {row["score"]}%</span>'
    chips += "".join(f'<span class="chip">{escape(s)}</span>' for s in streaming)
    if groups is not None:
        chips += "".join(f'<span class="chip">Nyaa: {escape(g)}</span>' for g in groups[:4]) or \
            '<span class="chip none">nothing on Nyaa yet</span>'
    if row["subsplease_title"]:
        chips += f'<span class="chip">SubsPlease: {escape(row["subsplease_title"])}</span>'
    if followed:
        cmd = f"python main.py anime unfollow {row['anilist_id']}"
        bits.append(f"{downloaded} downloaded")
    else:
        cmd = f"python main.py anime follow {row['anilist_id']}"
    synopsis = _synopsis(row["description"])
    synopsisHtml = (f'<p class="syn">{escape(synopsis)}</p>'
                    '<button type="button" class="more" aria-expanded="false" hidden>More</button>') if synopsis else ""
    key = " ".join(filter(None, [title, alt, row["synonyms"], " ".join(streaming)])).lower()
    img = f'<img src="{escape(row["cover"])}" alt="" loading="lazy">' if row["cover"] else "<img alt=''>"
    if web is None:
        action = f'<div class="cmd"><code>{escape(cmd)}</code><button data-cmd="{escape(cmd)}">Copy</button></div>'
    else:
        action = _actions(row, web.follows.get(row["anilist_id"]) if followed else None, web.path)
    return f"""<div class="card" id="a{row['anilist_id']}" data-k="{escape(key)}">{img}<div class="body">
<p class="title"><a href="{escape(row['site_url'] or '#')}" target="_blank" rel="noopener">{escape(title)}</a></p>
{f'<p class="alt">{escape(alt)}</p>' if alt else ''}
<div class="meta">{' · '.join([escape(b) for b in bits if b] + ([airing] if airing else []))}</div>
<div class="chips">{chips}</div>
{synopsisHtml}
{action}
</div></div>"""


def writeReport(rows: list[sqlite3.Row], followed: set[int], downloadedCounts: dict[int, int],
                bucketOf: Callable[[sqlite3.Row], str], seasonLabel: str,
                path: Path = REPORT_FILE) -> Path:
    path.write_text(renderReport(rows, followed, downloadedCounts, bucketOf, seasonLabel), encoding="utf-8")
    return path


def renderReport(rows: list[sqlite3.Row], followed: set[int], downloadedCounts: dict[int, int],
                 bucketOf: Callable[[sqlite3.Row], str], seasonLabel: str,
                 web: WebPage | None = None) -> str:
    """bucketOf maps a show to one of the SECTIONS keys. web=None: the static
    page with copyable commands; otherwise the served page with buttons."""
    buckets: dict[str, list[str]] = {key: [] for key, _, _ in SECTIONS}
    for row in rows:
        isFollowed = row["anilist_id"] in followed
        key = bucketOf(row)
        buckets[key].append(_card(row, isFollowed, downloadedCounts.get(row["anilist_id"], 0), web))

    sections = []
    for key, heading, desc in SECTIONS:
        cards = buckets[key]
        if not cards and (key in ("following", "completed") or web is not None):
            continue
        # A season page that isn't the current one is mostly "Not started yet": open everything.
        isOpen = " open" if key in OPEN_SECTIONS or (web is not None and web.path != "/") else ""
        if web is not None and key == "following":
            desc = "Shows you follow. The main PC's <code>anime check</code> downloads new episodes."
        sections.append(
            f'<details{isOpen}><summary>{heading} <span class="n">({len(cards)})</span></summary>'
            f'<p class="desc">{desc}</p><div class="grid">{"".join(cards)}</div></details>'
        )
    if web is None:  # a file opened from disk: the icon goes inside it
        iconHref = "data:image/png;base64," + base64.b64encode(ICON_FILE.read_bytes()).decode()
    else:
        iconHref = "/icon.png"
    if web is None:
        header = f"""<h1>Anime catalog: {escape(seasonLabel)}</h1>
<p class="sub">Updated {datetime.now().strftime('%Y-%m-%d %H:%M')}. Run commands from the nyaa checker folder.</p>"""
    else:
        header = _webHeader(web, seasonLabel)
    note = f'<p class="note">{escape(web.note)}</p>' if web is not None and web.note else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Anime Catalog</title>
<link rel="icon" type="image/png" href="{iconHref}"><link rel="apple-touch-icon" href="{iconHref}">
<style>{_CSS}</style></head><body><main>
{header}
{note}<input type="search" id="q" placeholder="Filter by title or service…">
{''.join(sections)}
</main><script>{_JS}</script></body></html>"""


def renderLogin(nextPath: str, error: str = "") -> str:
    """The web catalog's login page (one password)."""
    err = f'<p class="note">{escape(error)}</p>' if error else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Log in · Anime Catalog</title>
<link rel="icon" type="image/png" href="/icon.png"><link rel="apple-touch-icon" href="/icon.png">
<style>{_CSS}
.login{{max-width:340px;margin:12vh auto 0;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:24px}}
.login img{{width:56px;height:56px;display:block;margin:0 auto 10px}}
.login h1{{text-align:center;margin-bottom:16px}}
.login input{{width:100%;padding:9px 12px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--text);font:inherit;margin:0 0 12px}}
.login button{{width:100%;font-size:15px;padding:8px;font-weight:600}}
</style></head><body><main>
<form class="login" method="post" action="/login"><img src="/icon.png" alt="">
<h1>Anime catalog</h1>{err}
<input type="hidden" name="next" value="{escape(nextPath)}">
<input type="password" name="password" placeholder="Password" autocomplete="current-password" autofocus required>
<button>Log in</button></form>
</main></body></html>"""
