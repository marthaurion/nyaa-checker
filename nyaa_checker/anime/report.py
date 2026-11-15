"""Write the catalogue as a single static HTML file (no server needed)."""
import json
import re
import sqlite3
from datetime import datetime
from html import escape
from pathlib import Path

from collections.abc import Callable

from .db import MISSING, ON_SUBSPLEASE, PENDING, UPCOMING

OBSCURE = "obscure"

REPORT_FILE = Path("anime_catalog.html")

SECTIONS = [
    ("following", "Following", "Shows you follow. <code>python main.py anime check</code> downloads new episodes."),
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
main{max-width:1100px;margin:0 auto;padding:24px 16px 60px}
h1{font-size:22px;margin:0 0 4px}
.sub{color:var(--muted);margin:0 0 20px}
input[type=search]{width:100%;max-width:420px;padding:9px 12px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--text);font:inherit;margin-bottom:8px}
details{margin-top:22px}
summary{cursor:pointer;font-size:17px;font-weight:600;padding:6px 0}
summary .n{color:var(--muted);font-weight:400}
.desc{color:var(--muted);margin:2px 0 12px;font-size:14px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:12px}
.card{display:flex;gap:12px;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px}
.card img{width:70px;height:100px;object-fit:cover;border-radius:6px;flex:none;background:var(--line)}
.body{min-width:0;flex:1}
.title{font-weight:600;margin:0;overflow-wrap:anywhere}
.title a{color:inherit;text-decoration:none}.title a:hover{text-decoration:underline}
.alt{color:var(--muted);font-size:13px;margin:1px 0 4px;overflow-wrap:anywhere}
.meta{font-size:13px;color:var(--muted)}
.chips{display:flex;flex-wrap:wrap;gap:4px;margin:5px 0}
.chip{background:var(--chip);border-radius:999px;padding:1px 8px;font-size:12px}
.chip.none{opacity:.7}
.chip.score{background:var(--accent);color:var(--card);font-weight:600}
.cmd{display:flex;gap:6px;align-items:center;margin-top:6px}
.cmd code{font-size:12px;background:var(--chip);padding:2px 6px;border-radius:5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
button{font:inherit;font-size:12px;border:1px solid var(--line);background:var(--card);color:var(--accent);border-radius:6px;padding:2px 8px;cursor:pointer}
code{font-family:ui-monospace,Consolas,monospace}
"""

_JS = """
const q=document.getElementById('q');
q.addEventListener('input',()=>{const v=q.value.toLowerCase();
 document.querySelectorAll('.card').forEach(c=>{c.style.display=c.dataset.k.includes(v)?'':'none'});});
document.querySelectorAll('button[data-cmd]').forEach(b=>b.addEventListener('click',async()=>{
 try{await navigator.clipboard.writeText(b.dataset.cmd);b.textContent='Copied'}
 catch(e){const r=document.createRange();r.selectNodeContents(b.previousElementSibling);
  const s=getSelection();s.removeAllRanges();s.addRange(r);b.textContent='Ctrl+C'}
 setTimeout(()=>b.textContent='Copy',1500);}));
"""


def _card(row: sqlite3.Row, followed: bool, downloaded: int) -> str:
    title = row["romaji"] or row["english"] or f"AniList {row['anilist_id']}"
    alt = row["english"] if row["english"] and row["english"] != title else ""
    streaming = json.loads(row["streaming"] or "[]")
    groups = json.loads(row["nyaa_groups"]) if row["nyaa_groups"] else None
    eps = row["episodes"] or "?"
    bits = [row["format"] or "", row["start_date"] or "date TBA", f"{eps} eps",
            f"{row['popularity']:,} on AniList" if row["popularity"] else ""]
    if row["next_episode"] and row["next_airing_at"]:
        when = datetime.fromtimestamp(row["next_airing_at"]).strftime("%a %b %d %H:%M")
        bits.append(f"ep {row['next_episode']} {when}")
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
    desc = re.sub(r"<[^>]+>", "", row["description"] or "")
    desc = desc[:260] + ("…" if len(desc) > 260 else "")
    key = " ".join(filter(None, [title, alt, row["synonyms"], " ".join(streaming)])).lower()
    img = f'<img src="{escape(row["cover"])}" alt="" loading="lazy">' if row["cover"] else "<img alt=''>"
    return f"""<div class="card" data-k="{escape(key)}">{img}<div class="body">
<p class="title"><a href="{escape(row['site_url'] or '#')}" target="_blank" rel="noopener">{escape(title)}</a></p>
{f'<p class="alt">{escape(alt)}</p>' if alt else ''}
<div class="meta">{escape(' · '.join(b for b in bits if b))}</div>
<div class="chips">{chips}</div>
<div class="meta" title="{escape(desc)}">{escape(desc[:120] + ('…' if len(desc) > 120 else ''))}</div>
<div class="cmd"><code>{escape(cmd)}</code><button data-cmd="{escape(cmd)}">Copy</button></div>
</div></div>"""


def writeReport(rows: list[sqlite3.Row], followed: set[int], downloadedCounts: dict[int, int],
                bucketOf: Callable[[sqlite3.Row], str], seasonLabel: str,
                path: Path = REPORT_FILE) -> Path:
    """bucketOf maps a show to one of the SECTIONS keys."""
    buckets: dict[str, list[str]] = {key: [] for key, _, _ in SECTIONS}
    for row in rows:
        isFollowed = row["anilist_id"] in followed
        key = bucketOf(row)
        buckets[key].append(_card(row, isFollowed, downloadedCounts.get(row["anilist_id"], 0)))

    sections = []
    for key, heading, desc in SECTIONS:
        cards = buckets[key]
        if not cards and key == "following":
            continue
        isOpen = " open" if key in OPEN_SECTIONS else ""
        sections.append(
            f'<details{isOpen}><summary>{heading} <span class="n">({len(cards)})</span></summary>'
            f'<p class="desc">{desc}</p><div class="grid">{"".join(cards)}</div></details>'
        )
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Anime Catalog</title><style>{_CSS}</style></head><body><main>
<h1>Anime catalog: {escape(seasonLabel)}</h1>
<p class="sub">Updated {datetime.now().strftime('%Y-%m-%d %H:%M')}. Run commands from the nyaa checker folder.</p>
<input type="search" id="q" placeholder="Filter by title or service…">
{''.join(sections)}
</main><script>{_JS}</script></body></html>"""
    path.write_text(html, encoding="utf-8")
    return path
