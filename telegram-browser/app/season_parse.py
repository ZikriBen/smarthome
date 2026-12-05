"""Season-level SearchGram result parsing and ranking. Pure functions: no Telegram, no network.

The idea (one season-level search, re-parse every result title, validate against an episode list) comes from
the prototype on branch feature/searchgram-season-candidates (9cea2f9). This is a fresh implementation that
fixes the gaps found in its review: Hebrew episode ranges, a year between the show name and the marker, the
``1x07`` form, case-insensitive titles, season-pack detection, and a deterministic ranking.

Ranking (Ben, 2026-10-24): file size first: "smallest sufficient". A candidate is
  * BROKEN        size < hard_min_mb_per_min x runtime        never auto-picked (sample / truncated file)
  * SUFFICIENT    resolution known: resolution >= min_res
                  resolution unknown: size >= floor_mb_per_min x runtime
  * LARGE         sufficient but size > max_mb_per_min x runtime (remux-sized outlier)
  * LOW           known resolution below min_res, or unknown resolution under the floor
  * UNKNOWN_SIZE  no parsable size
Tier order: SUFFICIENT < LARGE < LOW < UNKNOWN_SIZE (BROKEN excluded). Inside a tier the smallest wins (0015:
except LOW, where the better file within 2.0x of the smallest wins, see _prefer_better_low); files
within size_tie_pct of each other are a tie, broken by: higher resolution, Hebrew-subtitle marker, the season's
majority release group, then SearchGram result order (earlier first; used as a recency proxy).

0014 (Ben, 2026-10-25: "improvements, no slowdown, no less accuracy"). Constants live in RankConfig:
  * unknown_res_floor_mb_per_min (6): a file WITHOUT a resolution tag is SUFFICIENT only from 6 MB/min; between
    floor_mb_per_min (4) and 6 it is LOW and flagged ``likely_sd`` (e.g. a 4.3 MB/min "SD" season).
  * known_res_max_ratio (2.0): when the smallest sufficient file has no resolution tag, a file with a known
    resolution >= min_res wins if it is at most 2.0x that size and does not lose Hebrew subtitles. 0014 shipped
    2.5; 0015 sets 2.0 to match the deployed .env (Ben-approved), so E21 346 MB vs 806 MB 720p (2.33x) stays.
  * heb_subs_margin_pct (30): Hebrew subtitles are a scored preference, not only a tie-break: inside a tier a
    Hebrew-subtitled file is compared as if it were 30% smaller (a 650 MB HebSub file beats a 500 MB one without).
  * group_season_margin_pct (15): if one release group covers every single-episode pick at no worse tier,
    resolution floor or Hebrew-subtitle coverage, and its season total is at most 15% above the per-episode
    optimum, the whole season is taken from that group.
  * Files numbered right after the episode list's last episode (a contiguous run: E12, E13, E14 after E11) are
    reported as ``extras`` (best file per extra episode); they are never picked.
The scan stop rule (``scan_done``) is deliberately the 0012 rule, so the re-classification above never makes a
scan page further than 0012 did (no extra Telegram calls on the fast path).
"""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass, field

_HEB = "\u0590-\u05ff"
_HEB_RE = re.compile(f"[{_HEB}]")
_LATIN_RE = re.compile(r"[a-z]", re.I)


def has_hebrew(text: str) -> bool:
    return bool(_HEB_RE.search(text or ""))


def has_latin(text: str) -> bool:
    return bool(_LATIN_RE.search(text or ""))


def hebrew_subs(title: str) -> bool:
    """0015 (Ben: "עצם השם בעברית הוא מספיק"): a file whose title has Hebrew letters counts as Hebrew-subtitled
    (Israeli uploads rarely mark it; in the recorded corpus 38 of 698 Hebrew titles carry a marker). A Latin-only
    title still counts with an explicit marker (HebSub, heb, hebrew). Hebrew-language shows are labelled
    "דובר עברית" by Command Center instead."""
    return has_hebrew(title) or bool(_HEB_SUBS_RE.search(norm(title)))


def heb_source(title: str) -> str:
    """Why a file counts as Hebrew-subtitled (UX spec §1.3): ``marker`` (ת.מ / מתורגם / HebSub …), ``name``
    (Hebrew letters, no marker: Ben's rule) or ``none`` (Latin-only, no marker = UNKNOWN, never "no subs")."""
    if _HEB_SUBS_RE.search(norm(title)):
        return "marker"
    return "name" if has_hebrew(title) else "none"


# --------------------------------------------------------------------------- normalisation

_QUOTES = dict.fromkeys(map(ord, "'\"`\u2019\u2018\u05f3\u05f4\u201c\u201d"), None)


def norm(text: str) -> str:
    """casefold; quotes/geresh removed; every separator except '-' becomes one space."""
    text = unicodedata.normalize("NFKC", text or "").casefold().translate(_QUOTES)
    text = re.sub(r"[^\w\-]+|_", " ", text)
    text = re.sub(r"\s*-\s*", "-", text)          # "פ1 - 2" -> "פ1-2"; keeps hyphenated names joined
    return re.sub(r"\s+", " ", text).strip()


def title_key(text: str) -> str:
    """Comparison key for show titles: letters and digits only."""
    return "".join(c for c in norm(text) if c.isalnum())


# --------------------------------------------------------------------------- size / resolution / hints

_SIZE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(kb|mb|gb|tb)\b", re.I)
_UNIT_MB = {"kb": 1 / 1024, "mb": 1.0, "gb": 1024.0, "tb": 1024.0 * 1024}


def parse_size_mb(size: str | None) -> float | None:
    if not size:
        return None
    match = _SIZE_RE.search(str(size))
    if not match:
        return None
    return float(match.group(1).replace(",", ".")) * _UNIT_MB[match.group(2).lower()]


def format_mb(mb: float | None) -> str | None:
    if mb is None:
        return None
    return f"{mb / 1024:.2f} GB" if mb >= 1024 else f"{mb:.0f} MB"


_RES_RE = re.compile(r"(?<![0-9])(2160|1080|720|576|480|360)[pi](?![a-z0-9])|(?<![a-z0-9])(4k|uhd)(?![a-z0-9])")


def parse_resolution(n: str) -> int | None:
    best = None
    for match in _RES_RE.finditer(n):
        value = 2160 if match.group(2) else int(match.group(1))
        best = value if best is None else max(best, value)
    return best


_HEB_SUBS_RE = re.compile(r"מתורגם|תרגום|כתוביות|hebsub|heb-?sub|hebrew|(?<![a-z])heb(?![a-z])|(?:^| )ת מ(?: |$)")
_DUB_RE = re.compile(r"מדובב|dubbed|(?<![a-z])dub(?![a-z])")
_NOISE_TOKENS = re.compile(r"(?<![0-9])(?:2160|1080|720|576|480|360)[pi]|4k|uhd|web[ -]?dl|web[ -]?rip|hdtv|"
                           r"bluray|x26[45]|"
                           r"h26[45]|hevc|aac|mkv|mp4|avi|ת מ|מתורגם|מדובב|תרגום|כתוביות|hebsub|heb", re.I)


# --------------------------------------------------------------------------- episode markers

_SEP = r"[ \-]*"
# Each marker: (kind, regex). Groups: s=season, a=first episode, b=last episode (optional).
_MARKERS = [
    ("sxe", re.compile(r"(?<![a-z0-9])s(?P<s>\d{1,2})" + _SEP + r"e(?P<a>\d{1,3})"
                       r"(?:(?:-e?|e)(?P<b>\d{1,3}))?(?![0-9p])")),
    ("x", re.compile(r"(?<![a-z0-9])(?P<s>\d{1,2})x(?P<a>\d{1,3})(?:-(?:\d{1,2}x)?(?P<b>\d{1,3}))?(?![0-9p])")),
    ("en_verbose", re.compile(r"(?<![a-z])season ?(?P<s>\d{1,2})" + _SEP + r"(?:episodes?|eps?) ?(?P<a>\d{1,3})"
                              r"(?: ?(?:-|to) ?(?P<b>\d{1,3}))?(?![0-9])")),
    ("he", re.compile(rf"(?<![{_HEB}])(?:עונה|ע) ?(?P<s>\d{{1,2}})" + _SEP +
                      r"(?:פרקים|פרק|פ) ?(?P<a>\d{1,3})(?: ?(?:-|עד ) ?(?:פ ?)?(?P<b>\d{1,3}))?(?![0-9])")),
]
_SEASON_ONLY = [
    re.compile(r"(?<![a-z0-9])s(?P<s>\d{1,2})(?![0-9]|[ \-]*e[0-9])"),
    re.compile(r"(?<![a-z])season ?(?P<s>\d{1,2})(?![0-9])"),
    re.compile(rf"(?<![{_HEB}])(?:עונה|ע) ?(?P<s>\d{{1,2}})(?![0-9])"),
]
_COMPLETE_RE = re.compile(r"complete|full season|מלאה|כל הפרקים|כל העונה")


@dataclass
class Marker:
    season: int
    episodes: list[int] | None      # None = season pack without an episode list
    start: int                      # index in the normalised title
    end: int
    multi: bool = False
    pack: bool = False


def find_marker(n: str, pack_min_range: int = 4) -> Marker | None:
    """First season/episode marker in a normalised title. Ranges map to every covered episode."""
    best = None
    for _kind, rx in _MARKERS:
        match = rx.search(n)
        if match and (best is None or match.start() < best.start()):
            best = match
    if best is not None:
        season, first = int(best.group("s")), int(best.group("a"))
        last = int(best.group("b")) if best.group("b") else first
        if last < first or last - first > 60:
            last = first
        episodes = list(range(first, last + 1))
        pack = len(episodes) >= pack_min_range or bool(_COMPLETE_RE.search(n))
        return Marker(season, episodes, best.start(), best.end(), multi=len(episodes) > 1 and not pack, pack=pack)
    for rx in _SEASON_ONLY:
        match = rx.search(n)
        if match:
            return Marker(int(match.group("s")), None, match.start(), match.end(), pack=True)
    return None


# --------------------------------------------------------------------------- show-title match

# Between the show title and the marker only separators, a year and quality tags are allowed.
_GAP_TOKEN = r"(?:\(?(?:19|20)\d{2}\)?|\d{3,4}[pi]|\d{3,4}x\d{3,4}|4k|uhd)"
_GAP_OK = re.compile(rf"^[ \-]*(?:{_GAP_TOKEN}[ \-]*)*$")


def _show_regex(show: str) -> re.Pattern | None:
    tokens = norm(show).replace("-", " ").split()
    if not tokens:
        return None
    body = r"[ \-]+".join(re.escape(t) for t in tokens)
    return re.compile(rf"(?<![\w]){body}(?![\w])")


def match_show(n: str, marker: Marker, shows: list[str]) -> tuple[str, str] | None:
    """(matched show, text before it) when a show title ends right before the marker.

    Only separators and an optional year may sit between the title and the marker, so "בית הנייר קוריאה ע1"
    (a different show) does not match "בית הנייר". Anything may precede the title (uploader prefixes)."""
    for show in shows:
        rx = _show_regex(show)
        if rx is None:
            continue
        for match in rx.finditer(n, 0, marker.start + 1):
            if match.end() <= marker.start and _GAP_OK.match(n[match.end():marker.start]):
                return show, n[:match.start()]
    return None


def _group(prefix: str, suffix: str) -> str | None:
    for part in (prefix, suffix):
        cleaned = re.sub(r"\s+", " ", _NOISE_TOKENS.sub(" ", part).replace("-", " ")).strip()
        cleaned = re.sub(r"(?<![\w])(?:19|20)\d{2}(?![\w])", "", cleaned).strip()
        if cleaned and len(cleaned.split()) <= 3:
            return cleaned
    return None


# --------------------------------------------------------------------------- candidates

@dataclass
class Candidate:
    id: str
    title: str
    size: str | None
    size_mb: float | None
    res: int | None
    heb: bool
    dubbed: bool
    group: str | None
    season: int
    episodes: list[int] | None
    kind: str                       # episode | multi | pack
    order: int
    raw: dict = field(default_factory=dict)   # message_id / callback_data / page / page_callback / query
    tier: str = ""
    mb_per_min: float | None = None
    legacy_ok: bool = False         # sufficient/large under the 0012 rule (scan stop rule; see scan_done)
    note: str | None = None         # extra 'why' bit set by the ranking (known-resolution preference)
    heb_source: str = "none"        # 0015 UX: marker | name | none (see heb_source())


def parse_item(item: dict, *, season: int, shows: list[str], order: int, pack_min_range: int = 4) -> Candidate | None:
    title = str(item.get("title") or "")
    n = norm(title)
    marker = find_marker(n, pack_min_range)
    if marker is None or marker.season != season:
        return None
    matched = match_show(n, marker, shows)
    if matched is None:
        return None
    _show, prefix = matched
    kind = "pack" if marker.pack else ("multi" if marker.multi else "episode")
    size_mb = parse_size_mb(item.get("size"))
    return Candidate(id="", title=title, size=item.get("size"), size_mb=size_mb, res=parse_resolution(n),
                     heb=hebrew_subs(title), dubbed=bool(_DUB_RE.search(n)),
                     group=_group(prefix, n[marker.end:]), season=season,
                     episodes=None if marker.episodes is None else list(marker.episodes),
                     kind=kind, order=order, raw={k: item.get(k) for k in
                                                  ("message_id", "callback_data", "page", "page_callback", "query")},
                     heb_source=heb_source(title))


# --------------------------------------------------------------------------- ranking

@dataclass
class RankConfig:
    min_res: int = 720
    floor_mb_per_min: float = 4.0
    hard_min_mb_per_min: float = 1.5
    max_mb_per_min: float = 60.0
    default_runtime_min: float = 45.0
    size_tie_pct: float = 10.0
    pack_min_range: int = 4
    unknown_res_floor_mb_per_min: float = 6.0
    known_res_max_ratio: float = 2.0
    heb_subs_margin_pct: float = 30.0
    group_season_margin_pct: float = 15.0

    @classmethod
    def from_env(cls, env=os.environ) -> "RankConfig":
        def num(name, default, cast=float):
            try:
                return cast(env.get(name, default))
            except (TypeError, ValueError):
                return default
        return cls(min_res=num("SEASON_MIN_RES", 720, int),
                   floor_mb_per_min=num("SEASON_FLOOR_MB_PER_MIN", 4.0),
                   hard_min_mb_per_min=num("SEASON_HARD_MIN_MB_PER_MIN", 1.5),
                   max_mb_per_min=num("SEASON_MAX_MB_PER_MIN", 60.0),
                   default_runtime_min=num("SEASON_DEFAULT_RUNTIME_MIN", 45.0),
                   size_tie_pct=num("SEASON_SIZE_TIE_PCT", 10.0),
                   pack_min_range=num("SEASON_PACK_MIN_RANGE", 4, int),
                   unknown_res_floor_mb_per_min=num("SEASON_UNKNOWN_RES_FLOOR_MB_PER_MIN", 6.0),
                   known_res_max_ratio=num("SEASON_KNOWN_RES_MAX_RATIO", 2.0),
                   heb_subs_margin_pct=num("SEASON_HEB_SUBS_MARGIN_PCT", 30.0),
                   group_season_margin_pct=num("SEASON_GROUP_MARGIN_PCT", 15.0))

    def as_dict(self) -> dict:
        return dict(self.__dict__)


TIERS = ("sufficient", "large", "low", "unknown_size")
_TIER_INDEX = {name: i for i, name in enumerate(TIERS)}


def classify(c: Candidate, runtime_min: float, cfg: RankConfig) -> str:
    if c.size_mb is None:
        return "unknown_size"
    runtime_min = runtime_min if runtime_min and runtime_min > 0 else cfg.default_runtime_min
    c.mb_per_min = round(c.size_mb / runtime_min, 1)
    if c.mb_per_min < cfg.hard_min_mb_per_min:
        return "broken"
    if c.res is not None and cfg.min_res:
        sufficient = legacy = c.res >= cfg.min_res
    else:
        legacy = c.mb_per_min >= cfg.floor_mb_per_min
        sufficient = c.mb_per_min >= max(cfg.floor_mb_per_min, cfg.unknown_res_floor_mb_per_min)
    c.legacy_ok = legacy
    if not sufficient:
        return "low"
    return "large" if c.mb_per_min > cfg.max_mb_per_min else "sufficient"


def likely_sd(c: Candidate) -> bool:
    """No resolution tag and LOW by size only (under the untagged floor): probably SD."""
    return c.tier == "low" and c.res is None and c.mb_per_min is not None


def _score_mb(c: Candidate, cfg: RankConfig) -> float | None:
    """Size used for ranking: a Hebrew-subtitled file counts heb_subs_margin_pct smaller."""
    if c.size_mb is None:
        return None
    return c.size_mb / (1 + cfg.heb_subs_margin_pct / 100.0) if c.heb else c.size_mb


def _bucketed(cands: list[Candidate], tie_pct: float, cfg: RankConfig) -> dict[str, int]:
    buckets, start, index = {}, None, -1
    for c in sorted(cands, key=lambda x: (x.size_mb is None, _score_mb(x, cfg) or 0, x.order)):
        score = _score_mb(c, cfg)
        if score is None:
            buckets[c.id] = 10 ** 6
            continue
        if start is None or score > start * (1 + tie_pct / 100.0):
            start, index = score, index + 1
        buckets[c.id] = index
    return buckets


def _prefer_known_res(group: list[Candidate], cfg: RankConfig) -> list[Candidate]:
    """Smallest sufficient file has no resolution tag: a known >= min_res file up to known_res_max_ratio x its
    size goes first (the untagged one may well be SD)."""
    if not group or group[0].res is not None or group[0].size_mb is None or not cfg.min_res:
        return group
    limit = group[0].size_mb * cfg.known_res_max_ratio
    better = next((c for c in group[1:] if c.res is not None and c.res >= cfg.min_res
                   and c.size_mb is not None and c.size_mb <= limit
                   and (c.heb or not group[0].heb)), None)          # never trade away Hebrew subtitles
    if better is None:
        return group
    better.note = f"known {better.res}p preferred over a smaller untagged file (<= {cfg.known_res_max_ratio:g}x)"
    return [better] + [c for c in group if c is not better]


def _prefer_better_low(group: list[Candidate], cfg: RankConfig) -> list[Candidate]:
    """0015 (QA 2026-10-25, Shtisel S3: 149 MB picked over 258 MB, 220 over 296): inside the LOW tier every file
    is already below the quality floor, so "smallest" only buys a worse picture. Prefer Hebrew subtitles, then the
    higher resolution, then the LARGER file, within known_res_max_ratio (2.0x) of the smallest low file so a
    remux-sized outlier is never chosen. Sufficient files still always win (tier order is unchanged)."""
    sized = [c for c in group if c.size_mb is not None]
    if len(sized) < 2:
        return group
    limit = min(c.size_mb for c in sized) * cfg.known_res_max_ratio
    eligible = [c for c in sized if c.size_mb <= limit]
    best = max(eligible, key=lambda c: (c.heb, c.res or 0, c.size_mb, -c.order))
    if best is group[0]:
        return group
    best.note = f"larger low-quality file preferred (better picture, <= {cfg.known_res_max_ratio:g}x the smallest)"
    return [best] + [c for c in group if c is not best]


def _rank(cands: list[Candidate], cfg: RankConfig, majority: str | None) -> list[Candidate]:
    out = []
    for tier in TIERS:
        group = [c for c in cands if c.tier == tier]
        buckets = _bucketed(group, cfg.size_tie_pct, cfg)
        group.sort(key=lambda c: (buckets[c.id], -(c.res or 0), not c.heb,
                                  not (majority and c.group == majority), c.order))
        if tier == "sufficient":
            group = _prefer_known_res(group, cfg)
        elif tier == "low":
            group = _prefer_better_low(group, cfg)
        out.extend(group)
    return out


def _why(c: Candidate, cfg: RankConfig, majority: str | None, alternatives: int) -> str:
    size = format_mb(c.size_mb) or "size unknown"
    rate = f", {c.mb_per_min:g} MB/min" if c.mb_per_min is not None else ""
    res = f"{c.res}p" if c.res else "resolution unknown"
    head = {
        "sufficient": f"smallest sufficient ({size}{rate}, {res})",
        "large": f"only remux-sized files ({size}{rate}, above {cfg.max_mb_per_min:g} MB/min)",
        "low": (f"best available but below {cfg.min_res}p ({size}, {res})" if c.res
                else f"best available but under the size floor ({size}{rate}; likely SD)"),
        "unknown_size": "size unknown",
    }[c.tier]
    bits = [head]
    if c.note:
        bits.append(c.note)
    if c.kind == "multi":
        bits.append(f"multi-episode file E{c.episodes[0]}-E{c.episodes[-1]} (no single-episode file)")
    if c.heb:
        bits.append("Hebrew subtitles")
    if c.dubbed:
        bits.append("dubbed")
    if majority and c.group == majority:
        bits.append("same release group as the season")
    if alternatives:
        bits.append(f"{alternatives} alternative(s)")
    return "; ".join(bits)


def rank_season(items: list[dict], *, season: int, shows: list[str], episodes: list[dict] | None,
                have: list[int] = (), cfg: RankConfig | None = None) -> dict:
    """Parse, validate and rank. ``episodes``: [{"n": int, "runtime": minutes|None}] or None when unknown."""
    cfg = cfg or RankConfig()
    have = set(int(x) for x in have or ())
    known = None if episodes is None else {int(e["n"]): e.get("runtime") for e in episodes}
    cands: list[Candidate] = []
    seen = set()
    for order, item in enumerate(items):
        key = item.get("callback_data") or (item.get("title"), item.get("size"))
        if key in seen:
            continue
        seen.add(key)
        c = parse_item(item, season=season, shows=shows, order=order, pack_min_range=cfg.pack_min_range)
        if c is not None:
            c.id = f"c{len(cands) + 1}"
            cands.append(c)

    def runtime(eps):
        if not eps:
            return cfg.default_runtime_min * max(1, len(known or ()) or 1)
        total = 0.0
        for e in eps:
            r = (known or {}).get(e)
            total += r if r else cfg.default_runtime_min
        return total

    outside: set[int] = set()
    usable: list[Candidate] = []
    packs: list[Candidate] = []
    for c in cands:
        if c.kind == "pack":
            c.tier = classify(c, runtime(c.episodes or list((known or {}).keys())), cfg)
            packs.append(c)
            continue
        if known is not None:
            bad = [e for e in c.episodes if e not in known]
            if bad:
                outside.update(bad)
                continue
        c.tier = classify(c, runtime(c.episodes), cfg)
        usable.append(c)

    observed = sorted({e for c in usable for e in c.episodes})
    target = sorted(known) if known is not None else observed
    needed = [e for e in target if e not in have]

    def pickable(c):
        return c.tier in _TIER_INDEX

    singles = {e: [c for c in usable if c.kind == "episode" and c.episodes == [e] and pickable(c)] for e in needed}
    # Majority release group of the provisional (group-blind) single-episode picks.
    provisional = [_rank(lst, cfg, None)[0] for lst in singles.values() if lst]
    counts: dict[str, int] = {}
    for c in provisional:
        if c.group:
            counts[c.group] = counts.get(c.group, 0) + 1
    majority = max(sorted(counts), key=lambda g: counts[g]) if counts else None
    if majority and counts[majority] < 2:
        majority = None

    picks: dict[int, dict] = {}
    ranked: dict[int, list[Candidate]] = {}
    for e in needed:
        lst = _rank(singles[e], cfg, majority)
        ranked[e] = lst
        if lst and lst[0].tier in ("sufficient", "large"):
            picks[e] = {"ep": e, "id": lst[0].id, "why": _why(lst[0], cfg, majority, len(lst) - 1)}
    # Episodes without a sufficient single: a sufficient multi-episode file, else the best low/unknown single.
    multis = [c for c in usable if c.kind == "multi" and pickable(c)]
    for e in needed:
        if e in picks:
            continue
        covering = _rank([c for c in multis if e in c.episodes], cfg, majority)
        good_multi = next((c for c in covering if c.tier in ("sufficient", "large")), None)
        if good_multi is not None:
            for covered in good_multi.episodes:
                if covered in needed and covered not in picks:
                    picks[covered] = {"ep": covered, "id": good_multi.id,
                                      "why": _why(good_multi, cfg, majority, len(covering) - 1)}
            continue
        fallback = (ranked.get(e) or []) + covering
        fallback = _rank(fallback, cfg, majority)
        if fallback:
            best = fallback[0]
            for covered in best.episodes:
                if covered in needed and covered not in picks:
                    picks[covered] = {"ep": covered, "id": best.id, "why": _why(best, cfg, majority, len(fallback) - 1)}

    season_group = _one_group_for_season(picks, ranked, {c.id: c for c in cands}, cfg)
    if season_group:
        by_id = {c.id: c for c in cands}
        for e, cid in season_group.pop("choice").items():
            c = by_id[cid]
            picks[e] = {"ep": e, "id": cid, "why": _why(c, cfg, majority, len(ranked[e]) - 1)
                        + f"; one release group for the season ({season_group['group']}, "
                          f"+{season_group['extra_pct']:g}% total)"}

    # 0012 stop rule, kept verbatim so the 0014 re-classification never pages further: every needed episode has
    # an in-list single/multi file that was sufficient/large under the 0012 tiers.
    scan_done = known is not None and all(
        any(c.legacy_ok and c.tier in _TIER_INDEX and e in c.episodes for c in usable if c.kind != "pack")
        for e in needed)

    extras = []
    if known:
        run, e = [], max(known) + 1             # only the contiguous run right after the list (E12-E14 after
        while e in outside:                     # E11); a stray far-off number stays a note only
            run.append(e)
            e += 1
        for e in (x for x in run if x not in have):
            lst = [c for c in cands if c.kind == "episode" and c.episodes == [e]]
            for c in lst:
                if not c.tier:
                    c.tier = classify(c, cfg.default_runtime_min, cfg)
            lst = _rank([c for c in lst if pickable(c)], cfg, majority)
            if lst:
                extras.append({"ep": e, "id": lst[0].id, "why": _why(lst[0], cfg, majority, len(lst) - 1)})

    best_pack = None
    if packs:
        ordered = _rank([p for p in packs if p.tier in _TIER_INDEX] or packs, cfg, majority)
        p = ordered[0]
        best_pack = {"id": p.id, "title": p.title, "size": format_mb(p.size_mb) or p.size,
                     "covers": "season" if p.episodes is None else f"E{p.episodes[0]}-E{p.episodes[-1]}",
                     "count": len(packs)}

    missing = [e for e in needed if e not in picks]
    gaps = []
    if known is None and observed:
        gaps = [e for e in range(1, observed[-1] + 1) if e not in observed and e not in have]
    return {
        "candidates": [_cand_dict(c) for c in cands],
        "picks": [picks[e] for e in sorted(picks)],
        "missing": missing,
        "needed": needed,
        "observed": observed,
        "gaps": gaps,
        "outside_list": sorted(outside),
        "pack": best_pack,
        "majority_group": majority,
        "season_group": season_group,
        "extras": extras,
        "scan_done": scan_done,
        "config": cfg.as_dict(),
    }


def _cand_dict(c: Candidate) -> dict:
    return {"id": c.id, "title": c.title, "size": format_mb(c.size_mb) or c.size, "size_mb": c.size_mb,
            "res": c.res, "heb": c.heb, "heb_source": c.heb_source, "dubbed": c.dubbed, "group": c.group, "season": c.season,
            "episodes": c.episodes, "kind": c.kind, "tier": c.tier or None, "mb_per_min": c.mb_per_min,
            "order": c.order, "likely_sd": likely_sd(c), **c.raw}


def _one_group_for_season(picks: dict, ranked: dict, by_id: dict, cfg: RankConfig) -> dict | None:
    """Item 5: take the whole season from one release group when that costs at most group_season_margin_pct more.

    Only single-episode picks are considered; a group qualifies only if, for EVERY such episode, it has a file at
    the same or a better tier, keeping a known >= min_res resolution and Hebrew subtitles where the pick had them."""
    eps = sorted(e for e, p in picks.items() if by_id[p["id"]].kind == "episode")
    if len(eps) < 2 or not cfg.group_season_margin_pct:
        return None
    current = [by_id[picks[e]["id"]] for e in eps]
    if any(c.size_mb is None for c in current):
        return None
    if len({c.group for c in current}) == 1 and current[0].group:
        return None
    base = sum(c.size_mb for c in current)
    groups = sorted({c.group for e in eps for c in ranked.get(e) or [] if c.group})
    best = None
    for g in groups:
        choice, total = {}, 0.0
        for e, p in zip(eps, current):
            ok = [c for c in ranked.get(e) or [] if c.group == g and c.size_mb is not None
                  and c.tier in _TIER_INDEX and _TIER_INDEX[c.tier] <= _TIER_INDEX[p.tier]
                  and (c.heb or not p.heb)
                  and (p.res is None or p.res < cfg.min_res or (c.res or 0) >= cfg.min_res)]
            if not ok:
                break
            choice[e] = ok[0].id
            total += ok[0].size_mb
        else:
            if total <= base * (1 + cfg.group_season_margin_pct / 100.0) and (best is None or total < best[0]):
                best = (total, g, choice)
    if best is None:
        return None
    total, g, choice = best
    changed = {e: cid for e, cid in choice.items() if picks[e]["id"] != cid}
    return {"group": g, "extra_pct": round(max(0.0, (total / base - 1) * 100), 1), "choice": changed,
            "episodes": len(eps)}
