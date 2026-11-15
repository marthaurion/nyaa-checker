"""Title normalisation and release-name parsing for the anime tracker.

Release names on Nyaa vary a lot between groups, for example:
    [Erai-raws] Shiotaiou no Satou-san ga Ore ni dake Amai - 06 [1080p CR WEBRip HEVC AAC][MultiSub][5711FB28]
    [ToonsHub] Magic Repo Man S01E07 1080p CR WEB-DL AAC2.0 H.264 (Kashita Maryoku wa Revo Barai de Kyousei Choushuu, Multi-Subs)
    [Doomdos] - Shiotaiou no Satou-san ga Ore ni dake Amai - S01E06 [1080p BILIBILI INTERNATIONAL WEB-DL] [The Cold Sato-san is Only Sweet to Me]
so parsing is deliberately forgiving and collects every plausible show name
from a release, which is then compared against all of a show's AniList titles.
"""
import re
import unicodedata
from difflib import SequenceMatcher
from typing import NamedTuple

_ORDINAL_SEASON = re.compile(r"\b(\d+)(?:st|nd|rd|th) season\b")
_SEASON_N = re.compile(r"\bseason (\d+)\b")
_ORDINAL_PART = re.compile(r"\b(\d+)(?:st|nd|rd|th) (?:part|cour)\b")
_PART_N = re.compile(r"\b(?:part|cour) (\d+)\b")
_SEASON_TOKEN = re.compile(r"\b[sp]\d+\b")
_WORD_ORDINALS = {"second": "2nd", "third": "3rd", "fourth": "4th", "fifth": "5th", "sixth": "6th"}
_TRAILING_ROMAN = {"ii": "s2", "iii": "s3", "iv": "s4", "v": "s5", "vi": "s6"}
_TRAILING_YEAR = re.compile(r"\s(?:19|20)\d\d$")

MATCH_RATIO = 0.88


def canon(title: str) -> str:
    """Lower-case, strip accents/punctuation and normalise season markers so
    '2nd Season', 'Season 2' and 'S2' all become 's2'. Season 1 is implicit."""
    t = unicodedata.normalize("NFKD", title)
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    t = t.replace("&", " and ")
    t = re.sub(r"['’`]", "", t)
    t = re.sub(r"[^a-z0-9]+", " ", t)
    t = re.sub(r"\b(second|third|fourth|fifth|sixth)\b", lambda m: _WORD_ORDINALS[m.group(1)], t)
    words = t.split()
    if len(words) > 1 and words[-1] in _TRAILING_ROMAN:  # "Title II" = season 2
        words[-1] = _TRAILING_ROMAN[words[-1]]
    t = " ".join(words)
    t = _ORDINAL_SEASON.sub(r"s\1", t)
    t = _SEASON_N.sub(r"s\1", t)
    t = _ORDINAL_PART.sub(r"p\1", t)
    t = _PART_N.sub(r"p\1", t)
    t = re.sub(r"\bs0*(\d+)\b", r"s\1", t)
    t = re.sub(r"\b[sp]1\b", " ", t)
    return " ".join(t.split())


def _seasonTokens(c: str) -> set[str]:
    return set(_SEASON_TOKEN.findall(c))


def titlesMatch(a: str, b: str) -> bool:
    """Compare two canon() titles. Season/part markers must agree exactly;
    the rest may differ slightly, or one may be a word-prefix of the other
    (groups often shorten long titles)."""
    if not a or not b:
        return False
    if a == b:
        return True
    if _seasonTokens(a) != _seasonTokens(b):
        return False
    baseA = _SEASON_TOKEN.sub(" ", a).split()
    baseB = _SEASON_TOKEN.sub(" ", b).split()
    if not baseA or not baseB:
        return False
    if baseA == baseB:
        return True
    shorter, longer = sorted((baseA, baseB), key=len)
    if len(shorter) >= 3 and longer[: len(shorter)] == shorter:
        return True
    return SequenceMatcher(None, " ".join(baseA), " ".join(baseB)).ratio() >= MATCH_RATIO


def looseMatch(short: str, full: str) -> int:
    """Season-agnostic comparison of canon() titles, for SubsPlease names like
    'Kusuriya no Hitorigoto' that mean whichever season is airing now.
    Returns 0 for no match, 2 for the same base title, 1 when `short` is a
    word-prefix of `full`."""
    a = _TRAILING_YEAR.sub("", " " + _SEASON_TOKEN.sub(" ", short).strip()).split()
    b = _TRAILING_YEAR.sub("", " " + _SEASON_TOKEN.sub(" ", full).strip()).split()
    if not a or not b:
        return 0
    if a == b:
        return 2
    if len(a) >= 2 and b[: len(a)] == a:
        return 1
    return 0


class ParsedRelease(NamedTuple):
    group: str
    names: list[str]       # every plausible show name in the release title
    episode: int | None
    resolution: str | None  # e.g. "720p"
    isBatch: bool


_GROUP = re.compile(r"^\s*\[([^\]]+)\]\s*(?:-\s*)?(.*)$")
_RESOLUTION = re.compile(r"\b(2160|1080|720|576|540|480)p\b", re.I)
_EP_PATTERNS = [
    re.compile(r"^(?P<name>.+?)\s*-?\s+S(?P<s>\d{1,2})\s?E(?P<e>\d{1,4})(?:v\d+)?(?P<rest>.*)$", re.I),
    re.compile(r"^(?P<name>.+?)\s+-\s+(?P<e>\d{1,4})(?:v\d+)?(?P<rest>(?:$|[\s\[\(]).*)$"),
    re.compile(r"^(?P<name>.+?)\s+(?:E|EP|Episode\s?)(?P<e>\d{1,4})(?:v\d+)?(?P<rest>(?:$|[\s\[\(]).*)$", re.I),
]
_RANGE_AFTER = re.compile(r"^\s*(?:[-~]|to)\s*(?:E|EP)?\d{1,4}\b", re.I)
_BATCH_WORDS = re.compile(r"\b(batch|complete|season pack)\b", re.I)
# Bracketed bits that are tags rather than titles.
_TAGGY = re.compile(
    r"\b(\d{3,4}p|web|webrip|web-dl|hevc|avc|aac|x26[45]|h\.?26[45]|10bit|multi|sub|subs|dual|audio|"
    r"vostfr|weekly|english|eng|uncensored|cr|nf|amzn|bili)\b",
    re.I,
)


def _extraNames(text: str) -> list[str]:
    """Pull alternative titles from '(Romaji Title, Multi-Subs)', '[English Title]'
    and '| Other Title' fragments."""
    names = []
    for part in re.split(r"\s+\|\s+", text)[1:]:
        names.append(re.split(r"[\[\(]", part)[0])
    for inner in re.findall(r"[\(\[]([^\)\]]+)[\)\]]", text):
        first = inner.split(",")[0].strip()
        if len(first.split()) >= 2 and not _TAGGY.search(first):
            names.append(first)
    return [n.strip() for n in names if n.strip()]


def parseRelease(title: str, requireGroup: bool = True) -> ParsedRelease | None:
    """Parse a Nyaa release name, or (requireGroup=False) a file name that may
    have no leading [Group] tag."""
    m = _GROUP.match(title)
    if m:
        group, rest = m.group(1).strip(), m.group(2).strip()
    elif requireGroup:
        return None
    else:
        group, rest = "", title.strip()
    if " " not in rest and rest.count("_") >= 2:  # underscore_separated names
        rest = rest.replace("_", " ")
    if " " not in rest and rest.count(".") >= 2:  # scene-style dotted names
        rest = rest.replace(".", " ")

    resMatch = _RESOLUTION.search(title)
    resolution = f"{resMatch.group(1)}p" if resMatch else None

    for pattern in _EP_PATTERNS:
        em = pattern.match(rest)
        if not em:
            continue
        name = em.group("name").strip(" -")
        after = em.group("rest")
        names = [n for n in re.split(r"\s+\|\s+", name) if n]
        season = int(em.groupdict().get("s") or 1)
        if season > 1:
            names = [f"{n} Season {season}" for n in names]
        extras = _extraNames(after)
        if season > 1:
            extras = [f"{n} Season {season}" for n in extras]
        isBatch = bool(_RANGE_AFTER.match(after) or _BATCH_WORDS.search(title))
        return ParsedRelease(group, names + extras, int(em.group("e")), resolution, isBatch)

    # No episode number: most likely a batch / movie. Keep the name for probing.
    name = re.split(r"[\[\(]", rest)[0].strip(" -")
    return ParsedRelease(group, [name] + _extraNames(rest), None, resolution, True)


def searchTerms(title: str, maxWords: int = 6) -> str:
    """Turn a title into a Nyaa search query (all terms must match)."""
    cleaned = re.sub(r"[^\w\s'-]", " ", title)
    words = [w.strip("-'") for w in cleaned.split()]
    return " ".join([w for w in words if w][:maxWords])


def safeFolderName(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*]', " ", name)
    name = " ".join(name.split()).rstrip(". ")
    return name or "Unknown"
