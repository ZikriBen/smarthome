"""SearchGram scenarios modelling the 7 live read-only checks of 2026-10-25 (0014; 0015: Mentalist S6 is a sanitized
replay of the live session, tests/fixtures/mentalist_s6_live.json). Otherwise synthetic: titles,
sizes, groups and page layouts are invented to reproduce each case's shape (truncation, SD sizes, mixed
resolutions, extras, a season that does not exist). Shared by tests/test_season_0014.py and the box-only
before/after simulation. Each case: titles, season, episodes ([{"n", "runtime"}] or None), tmdb (synthetic TMDb
show for the Command Center simulation) and pages {query: [page, ...]}."""

import copy
import json
import os

PER_PAGE = 10


def paginate(query, items, message_id, per_page=PER_PAGE):
    chunks = [items[i:i + per_page] for i in range(0, len(items), per_page)] or [[]]
    pages = []
    for number, chunk in enumerate(chunks, 1):
        nav = [{"text": f"עמוד {number}/{len(chunks)}", "callback_data": "noop"}]
        if number > 1:
            nav.insert(0, {"text": "⬅️", "callback_data": f"search#{query}#{number - 1}"})
        if number < len(chunks):
            nav.append({"text": "➡️", "callback_data": f"search#{query}#{number + 1}"})
        pages.append({"query": query, "message_id": message_id, "total_results": None, "page": number,
                      "total_pages": len(chunks), "navigation": nav,
                      "items": [dict(it, callback_data=f"dl_{message_id}_{number}_{i}") for i, it in enumerate(chunk)]})
    return pages


def _f(title, mb):
    return {"title": title, "size": f"{mb / 1024:.2f} GB" if mb >= 1024 else f"{mb:.0f} MB"}


def _junk(prefix, n, seasons=(5, 7)):
    return [_f(f"{prefix} עונה {seasons[i % len(seasons)]} פרק {i % 20 + 1} מתורגם", 340 + i) for i in range(n)]


def _live_pages(name):
    path = os.path.join(os.path.dirname(__file__), "fixtures", name)
    with open(path, encoding="utf-8") as f:
        return json.load(f)["pages"]


def mentalist_s6():
    """0015: replay of the LIVE read-only Mentalist S6 session (sanitized fixture, see its "assumptions"): 22
    untagged Hebrew-titled files, each listed twice, over pages 2-6(+7) of "<he> עונה 6"; the 720p ת.מ group on
    "<he> ע6"; E22 found live by the targeted search. English pages are synthetic (only read with search_english)."""
    he, en = "המנטליסט", "The Mentalist"
    live = _live_pages("mentalist_s6_live.json")
    pages = {}
    for number, (query, chunks) in enumerate(live.items()):
        flat = [it for chunk in chunks for it in chunk]
        pages[query] = paginate(query, [{"title": it["title"], "size": it["size"]} for it in flat], 5101 + number)
    eng = [_f(f"{en} S06E21 720p HebSub-KILLERS", 806)]
    eng += [_f(f"{en}.S06E{e:02d}.720p.HDTV.x264-KILLERS", 790) for e in range(1, 21)]
    q3 = eng + [_f(f"{en}.S05E{e:02d}.720p.HDTV.x264-KILLERS", 780) for e in range(1, 21)]
    pages[f"{en} S06"] = paginate(f"{en} S06", q3, 5110)
    pages[f"{en} S06E22"] = paginate(f"{en} S06E22", [_f(f"{en}.S06E22.720p.HDTV.x264-KILLERS", 800)], 5111)
    return {"name": "Mentalist S6 (live replay)", "titles": [he, en], "season": 6,
            "episodes": [{"n": n, "runtime": 43} for n in range(1, 23)],
            "tmdb": {"id": 990001, "name": he, "original_name": en, "english": en, "seasons": {n: 22 if n == 6 else 23
                     for n in range(1, 8)}, "runtime": 43},
            "pages": pages}


def ginny_georgia_s2():
    he, en = "ג'יני וג'ורג'יה", "Ginny & Georgia"
    items = []
    for e in range(1, 11):
        a, b = (900, 1000) if e % 2 else (1000, 880)
        items.append(_f(f"{he} עונה 2 פרק {e} 720p WEB-DL מתורגם - אלפא", a))
        items.append(_f(f"{he} עונה 2 פרק {e} 720p WEB-DL מתורגם - בטא", b))
    items += _junk(he, 18, seasons=(1, 3))
    return {"name": "Ginny & Georgia S2", "titles": [he, en], "season": 2,
            "episodes": [{"n": n, "runtime": 55} for n in range(1, 11)],
            "tmdb": {"id": 990002, "name": he, "original_name": en, "english": en, "seasons": {1: 10, 2: 10},
                     "runtime": 55},
            "pages": {f"{he} עונה 2": paginate(f"{he} עונה 2", items, 5201)}}


def peaky_s1():
    he, en = "פיקי בליינדרס", "Peaky Blinders"
    items = [_f(f"{he} עונה 1 פרק {e}", 250 + e) for e in range(1, 7)]               # ~4.3 MB/min, untagged
    eng = [_f(f"{en}.S01E{e:02d}.720p.BluRay.x264-SHORTBREHD", 1200) for e in range(1, 7)]
    return {"name": "Peaky Blinders S1 (he)", "titles": [he, en], "season": 1,
            "episodes": [{"n": n, "runtime": 58} for n in range(1, 7)],
            "tmdb": {"id": 990003, "name": he, "original_name": en, "english": en, "seasons": {n: 6 for n in range(1, 7)},
                     "runtime": 58},
            "pages": {f"{he} עונה 1": paginate(f"{he} עונה 1", items, 5301),
                      f"{en} S01": paginate(f"{en} S01", eng, 5303)}}


def pitt_s2():
    """Live: most picks came from the short Hebrew variant "<he> ע2"; English releases exist too."""
    he, en = "הפיט", "The Pitt"
    he_long = [_f(f"{he} עונה 2 פרק {e} 1080p", 1900) for e in range(1, 4)]
    he_short = []
    for e in range(1, 16):
        if e <= 10:
            he_short.append(_f(f"הפיט_ע2פ{e}_720p", 950))
        else:
            he_short.append(_f(f"הפיט ע2 פ{e}", 640))                                 # untagged, 12.8 MB/min
            he_short.append(_f(f"הפיט_ע2פ{e}_720p", 1250))                            # 1.95x: preferred (<= 2.0)
    eng = [_f(f"{en}.S02E{e:02d}.720p.WEB.h264-ETHEL", 900) for e in range(1, 16)]
    return {"name": "The Pitt S2", "titles": [he, en], "season": 2,
            "episodes": [{"n": n, "runtime": 50} for n in range(1, 16)],
            "tmdb": {"id": 990004, "name": he, "original_name": en, "english": en, "seasons": {1: 15, 2: 15},
                     "runtime": 50},
            "pages": {f"{he} עונה 2": paginate(f"{he} עונה 2", he_long, 5401),
                      f"{he} ע2": paginate(f"{he} ע2", he_short, 5402),
                      f"{en} S02": paginate(f"{en} S02", eng, 5403)}}


def shtisel_s3():
    he = "שטיסל"
    items = [_f(f"{he} עונה 3 פרק {e} HDTV", 460 + 3 * e) for e in range(1, 10)]
    items += _junk(he, 15, seasons=(1, 2))
    return {"name": "Shtisel S3 (he)", "titles": [he], "season": 3,
            "episodes": [{"n": n, "runtime": 45} for n in range(1, 10)],
            "tmdb": {"id": 990005, "name": he, "original_name": he, "english": "Shtisel", "seasons": {1: 12, 2: 12, 3: 9},
                     "runtime": 45},
            "pages": {f"{he} עונה 3": paginate(f"{he} עונה 3", items, 5501)}}


def firefly_s1():
    he, en = "פיירפליי", "Firefly"
    items = [_f(f"{he} עונה 1 פרק {e} 720p מתורגם", 700 + e) for e in range(1, 15)]   # E12-E14 beyond TMDb's 11
    return {"name": "Firefly S1", "titles": [he, en], "season": 1,
            "episodes": [{"n": n, "runtime": 44} for n in range(1, 12)],
            "tmdb": {"id": 990006, "name": he, "original_name": en, "english": en, "seasons": {1: 11}, "runtime": 44},
            "pages": {f"{he} עונה 1": paginate(f"{he} עונה 1", items, 5601)}}


def mentalist_s20():
    he, en = "המנטליסט", "The Mentalist"
    return {"name": "Mentalist S20", "titles": [he, en], "season": 20, "episodes": None,
            "tmdb": {"id": 990001, "name": he, "original_name": en, "english": en,
                     "seasons": {n: 22 for n in range(1, 8)}, "runtime": 43},
            "pages": {f"{he} עונה 20": paginate(f"{he} עונה 20", _junk(he, 25), 5701),
                      f"{he} ע20": paginate(f"{he} ע20", _junk(he, 25), 5702),
                      f"{en} S20": paginate(f"{en} S20", [_f(f"{en}.S02E{e:02d}.720p", 700) for e in range(1, 21)], 5703)}}


CASES = [mentalist_s6, ginny_georgia_s2, peaky_s1, pitt_s2, shtisel_s3, firefly_s1, mentalist_s20]


class SimSearchGram:
    """Replays a case's pages; counts calls and advances a simulated clock (search_seconds per search round trip,
    nav_seconds per page press; sleeps advance it too) so budgets and deadlines behave as live. 0015 latency model:
    old navigation = 16 s per press (GetBotCallbackAnswer waits for BOT_RESPONSE_TIMEOUT), new = poll latency."""

    def __init__(self, case, seconds_per_call=8.5, search_seconds=None, nav_seconds=None):
        self.pages = copy.deepcopy(case["pages"])
        self.calls = []
        self.now = 0.0
        self.search_seconds = seconds_per_call if search_seconds is None else search_seconds
        self.nav_seconds = seconds_per_call if nav_seconds is None else nav_seconds

    def clock(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds

    async def search(self, query):
        self.calls.append(("search", query))
        self.now += self.search_seconds
        pages = self.pages.get(query)
        if not pages:
            return {"query": query, "message_id": 9999, "page": 1, "total_pages": 1, "items": [], "navigation": []}
        return copy.deepcopy(pages[0])

    async def navigate(self, *, message_id, callback_data, query):
        target = int(callback_data.rsplit("#", 1)[1])
        self.calls.append(("navigate", query, target))
        self.now += self.nav_seconds
        return copy.deepcopy(self.pages[query][target - 1])
