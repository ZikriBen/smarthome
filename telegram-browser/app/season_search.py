"""Season-level SearchGram scan: a few query variants, bounded paging, every page's results kept addressable.

Every result keeps the ``message_id`` it was shown on plus the page callback (``search#<query>#<page>``) so an
item from an earlier page can be queued after paging on (``/api/search/download`` re-opens that page once if the
direct callback is refused). Credits: the season-level search idea is from 9cea2f9.
"""

from __future__ import annotations

import asyncio
import os
import random
import re
import time

from app.season_parse import RankConfig, has_hebrew, has_latin, norm, rank_season


def _num(name, default, cast=float):
    try:
        return cast(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


MAX_PAGES_PER_QUERY = _num("SEASON_MAX_PAGES_PER_QUERY", 6, int)
MAX_PAGES_TOTAL = _num("SEASON_MAX_PAGES_TOTAL", 14, int)
# 0016 (QA stage 1, 2026-10-25: 0 FloodWait in 8 page turns at 1.0 s; a turn itself takes ~1.4 s): the fixed
# pause before a page press is 0.5 s plus 0..SEASON_PAGE_DELAY_JITTER_SECONDS of random jitter, and two presses are
# never closer than SEASON_PAGE_MIN_INTERVAL_SECONDS (press to press, whatever the round trip). A FloodWait doubles
# the pause for the rest of the scan (at most SEASON_FLOODWAIT_MAX_DELAY_SECONDS) after waiting it out once.
PAGE_DELAY_SECONDS = _num("SEASON_PAGE_DELAY_SECONDS", 0.5)
PAGE_DELAY_JITTER_SECONDS = _num("SEASON_PAGE_DELAY_JITTER_SECONDS", 0.2)
PAGE_MIN_INTERVAL_SECONDS = _num("SEASON_PAGE_MIN_INTERVAL_SECONDS", 1.2)
# A FloodWait of at most this many seconds is waited out and the same step retried ONCE; a longer one (or a second
# one in the same scan step) ends the scan with what was found so far (truncated; never hammers Telegram).
FLOODWAIT_MAX_WAIT_SECONDS = _num("SEASON_FLOODWAIT_MAX_WAIT_SECONDS", 15.0)
FLOODWAIT_MAX_DELAY_SECONDS = _num("SEASON_FLOODWAIT_MAX_DELAY_SECONDS", 3.0)
# SearchGram.search waits up to 15 s for the bot's reply and navigate up to 10 s plus a fallback read; the
# per-step guard sits above both. The whole scan stays well inside Command Center's 200 s call timeout.
STEP_TIMEOUT_SECONDS = _num("SEASON_STEP_TIMEOUT_SECONDS", 40.0)
BUDGET_SECONDS = _num("SEASON_BUDGET_SECONDS", 150.0)
MAX_QUERIES = 4
# 0014 targeted follow-up: only when the season scan was TRUNCATED and episodes are still missing (never on the
# fast path). Bounded by episode count, query count, pages per query, its own budget and a hard overall deadline
# that stays below Command Center's 200 s call timeout.
TARGETED_MAX_EPISODES = _num("SEASON_TARGETED_MAX_EPISODES", 4, int)
TARGETED_MAX_QUERIES = _num("SEASON_TARGETED_MAX_QUERIES", 6, int)
TARGETED_PAGES_PER_QUERY = _num("SEASON_TARGETED_PAGES_PER_QUERY", 2, int)
TARGETED_BUDGET_SECONDS = _num("SEASON_TARGETED_BUDGET_SECONDS", 40.0)
HARD_DEADLINE_SECONDS = _num("SEASON_HARD_DEADLINE_SECONDS", 185.0)
TARGETED_MIN_REMAINING_SECONDS = 10.0
# 0015: a variant that hit its page cap while at most this many episodes are still missing ends the variant
# scan; the targeted per-episode search takes over (0 = off).
SKIP_VARIANTS_MAX_MISSING = _num("SEASON_SKIP_VARIANTS_MAX_MISSING", 2, int)
# 0015: duplicates per episode push the last episodes past the 6-page cap (live Mentalist S6: E22). When the cap is
# hit with only 1..EXTEND_MAX_MISSING episodes missing, keep paging the same query up to EXTEND_PAGES_PER_QUERY
# pages (a page costs ~2.5 s with the 0015 no-wait navigation, a targeted search ~4 s+). Runs before the skip rule.
EXTEND_PAGES_PER_QUERY = _num("SEASON_EXTEND_PAGES_PER_QUERY", 8, int)
EXTEND_MAX_MISSING = _num("SEASON_EXTEND_PAGES_MAX_MISSING", 2, int)
# 0015 quality pass (QA 2026-10-25: Shtisel/Peaky all-SD picks; the stop rule looks at coverage only): when the
# scan is complete but at least QUALITY_PASS_MIN_LOW_SHARE of the picks are LOW / likely SD, run ONE more HEBREW
# variant (never English: Ben's rule), capped at QUALITY_PASS_PAGES pages, in search of better Hebrew files.
QUALITY_PASS_MIN_LOW_SHARE = _num("SEASON_QUALITY_PASS_MIN_LOW_SHARE", 0.5)
QUALITY_PASS_PAGES = _num("SEASON_QUALITY_PASS_PAGES", 3, int)


def build_queries(titles: list[str], season: int, search_english: bool = False) -> list[str]:
    """Hebrew variants only by default (Ben, 2026-10-25: Israeli media servers; English only when he asks):
    "<t> עונה N", "<t> עN" per Hebrew title. With search_english the 0012/0014 order is kept: Hebrew first, then
    "<t> SNN". At most MAX_QUERIES."""
    heb, lat, seen = [], [], set()
    for title in titles:
        title = re.sub(r"\s+", " ", str(title or "")).strip()
        key = norm(title)
        if not title or key in seen:
            continue
        seen.add(key)
        if has_hebrew(title):
            heb += [f"{title} עונה {season}", f"{title} ע{season}"]
        elif has_latin(title):
            lat.append(f"{title} S{season:02d}")
    if not search_english:
        return list(dict.fromkeys(heb))[:MAX_QUERIES]
    return list(dict.fromkeys(heb[:3] + lat[:2] + heb[3:]))[:MAX_QUERIES]


def query_owners(titles: list[str], season: int) -> dict[str, str]:
    """0016: the normalised Hebrew title each Hebrew query variant of build_queries belongs to."""
    out: dict[str, str] = {}
    for title in titles:
        title = re.sub(r"\s+", " ", str(title or "")).strip()
        if title and has_hebrew(title):
            for q in (f"{title} עונה {season}", f"{title} ע{season}"):
                out.setdefault(q, norm(title))
    return out


def _target(callback: str) -> int | None:
    try:
        return int(str(callback).rsplit("#", 1)[1])
    except (IndexError, ValueError):
        return None


def _page_dict(page) -> dict:
    return page.to_dict() if hasattr(page, "to_dict") else dict(page)


def flood_wait_seconds(exc: BaseException) -> int | None:
    """Seconds of a Telegram FloodWait (telethon FloodWaitError / FloodPremiumWaitError / SlowModeWaitError), else
    None. Duck-typed so the pure scan needs no Telethon import."""
    name = type(exc).__name__
    if "FloodWait" in name or "FloodPremiumWait" in name or "SlowModeWait" in name:
        try:
            return max(0, int(getattr(exc, "seconds", 0) or 0))
        except (TypeError, ValueError):
            return 0
    return None


class _FloodStop(Exception):
    """A FloodWait too long to wait out (or a repeat): stop the scan."""

    def __init__(self, seconds):
        super().__init__(f"flood_wait_{seconds}")
        self.seconds = seconds


async def scan(service, queries: list[str], *, done=None, sleep=asyncio.sleep, clock=time.monotonic,
               max_pages_per_query=None, max_pages_total=None, budget_seconds=None, step_timeout=None,
               hand_over=None, extend=None, page_cap=None, on_empty=None, rng=None) -> dict:
    """Run the query variants in order; stop early once ``done(items)`` is true after a finished query, or once
    ``hand_over(items)`` is true after a query that was cut by its page cap (0015: targeted search takes over).
    ``extend(items)`` true at the per-query cap lets that query page on up to EXTEND_PAGES_PER_QUERY (0015).
    ``on_empty(query, remaining)`` (0016) is called after a query that answered with NO results and returns the new
    order of the remaining queries (a title spelling with 0 results skips its other variants until the end).
    FloodWait (0016): waited out once when short, then the page pause is doubled; otherwise the scan stops."""
    max_pages_per_query = max_pages_per_query or MAX_PAGES_PER_QUERY
    max_pages_total = max_pages_total or MAX_PAGES_TOTAL
    budget_seconds = budget_seconds or BUDGET_SECONDS
    step_timeout = step_timeout or STEP_TIMEOUT_SECONDS
    rng = rng or random.random
    started = clock()
    items, attempted, ok, errors = [], [], [], []
    pages_total, truncated = 0, False
    skipped: list[str] = []
    extended = 0
    flood = {"waits": 0, "waited_seconds": 0, "stopped": None}
    delay = {"base": max(0.0, PAGE_DELAY_SECONDS), "last_press": None}

    def over_budget():
        return clock() - started > budget_seconds

    async def guarded(make_call):
        """One Telegram step with the FloodWait policy: a short wait is waited out and retried once."""
        for attempt in range(2):
            try:
                return await asyncio.wait_for(make_call(), step_timeout)
            except Exception as exc:
                seconds = flood_wait_seconds(exc)
                if seconds is None:
                    raise
                remaining = budget_seconds - (clock() - started)
                if attempt or seconds > FLOODWAIT_MAX_WAIT_SECONDS or seconds + 1 >= remaining:
                    raise _FloodStop(seconds) from exc
                flood["waits"] += 1
                flood["waited_seconds"] += seconds + 1
                delay["base"] = min(max(delay["base"] * 2, 1.0), max(FLOODWAIT_MAX_DELAY_SECONDS, delay["base"]))
                await sleep(seconds + 1)

    async def page_pause():
        pause = delay["base"] + max(0.0, PAGE_DELAY_JITTER_SECONDS) * rng()
        if delay["last_press"] is not None:
            pause = max(pause, PAGE_MIN_INTERVAL_SECONDS - (clock() - delay["last_press"]))
        if pause > 0:
            await sleep(pause)

    queue = list(queries)
    while queue:
        query = queue.pop(0)
        if pages_total >= max_pages_total or over_budget():
            truncated = True
            break
        attempted.append(query)
        try:
            page = _page_dict(await guarded(lambda: service.search(query)))
        except _FloodStop as exc:
            errors.append({"query": query, "error": "flood_wait", "seconds": exc.seconds})
            flood["stopped"] = exc.seconds
            truncated = True
            break
        except (asyncio.TimeoutError, TimeoutError):
            errors.append({"query": query, "error": "timeout"})
            continue
        except Exception as exc:  # SearchGram down / parse failure: try the next variant
            errors.append({"query": query, "error": type(exc).__name__})
            continue
        ok.append(query)
        if on_empty is not None and not page.get("items") and queue:
            queue = list(on_empty(query, list(queue)))
        pages_q = 0
        capped = False
        clicked = None          # the real callback that opened this page (Telegram may truncate the query)
        first_page_items = []
        while True:
            pages_q += 1
            pages_total += 1
            number = page.get("page") or 1
            for index, item in enumerate(page.get("items") or []):
                entry = {**item, "message_id": page.get("message_id"), "page": number, "query": query,
                         "page_callback": clicked or f"search#{query}#{number}", "index": index}
                items.append(entry)
                if number == 1:
                    first_page_items.append(entry)
            total = page.get("total_pages") or number
            if number >= total:
                break
            cap_q = (page_cap(query) if page_cap is not None else None) or max_pages_per_query
            at_cap = pages_q >= cap_q
            if (at_cap and extend is not None and cap_q == max_pages_per_query
                    and pages_q < max(EXTEND_PAGES_PER_QUERY, max_pages_per_query)
                    and pages_total < max_pages_total and not over_budget() and extend(items)):
                at_cap = False
                extended += 1
            if at_cap or pages_total >= max_pages_total or over_budget():
                truncated = True
                capped = True
                break
            nxt = next((n.get("callback_data") for n in page.get("navigation") or []
                        if str(n.get("callback_data", "")).startswith("search#")
                        and _target(n.get("callback_data")) == number + 1), None)
            if nxt is None:
                break
            await page_pause()
            try:
                delay["last_press"] = clock()
                message_id = page["message_id"]
                page = _page_dict(await guarded(
                    lambda: service.navigate(message_id=message_id, callback_data=nxt, query=query)))
                clicked = nxt
                if (page.get("page") or 0) == 2:
                    back = next((n.get("callback_data") for n in page.get("navigation") or []
                                 if _target(n.get("callback_data")) == 1), None)
                    for entry in first_page_items:
                        entry["page_callback"] = back or entry["page_callback"]
            except _FloodStop as exc:
                errors.append({"query": query, "page": number + 1, "error": "flood_wait", "seconds": exc.seconds})
                flood["stopped"] = exc.seconds
                truncated = True
                break
            except Exception as exc:
                errors.append({"query": query, "page": number + 1,
                               "error": "timeout" if isinstance(exc, (asyncio.TimeoutError, TimeoutError))
                               else type(exc).__name__})
                truncated = True
                break
        if flood["stopped"] is not None:
            break
        if done is not None and done(items):
            break
        if capped and hand_over is not None and queue and hand_over(items):
            skipped = list(queue)
            break
    return {"items": items, "queries_attempted": attempted, "queries_ok": ok, "errors": errors,
            "pages_fetched": pages_total, "truncated": truncated, "skipped_variants": skipped,
            "extended_pages": extended, "flood_wait": flood,
            "elapsed_seconds": round(clock() - started, 1)}


def episode_queries(titles: list[str], season: int, episode: int, search_english: bool = False) -> list[str]:
    """Targeted variants for ONE missing episode: Hebrew "<t> עונה S פרק E", then the short "<t> עS פE"; with
    search_english the second one is "<t> SxxEyy" (0014 order). At most two per episode."""
    heb = next((t for t in titles if has_hebrew(t)), None)
    lat = next((t for t in titles if has_latin(t) and not has_hebrew(t)), None) if search_english else None
    out = []
    if heb:
        out.append(f"{heb} עונה {season} פרק {episode}")
    if lat:
        out.append(f"{lat} S{season:02d}E{episode:02d}")
    elif heb:
        out.append(f"{heb} ע{season} פ{episode}")
    return [re.sub(r"\s+", " ", q).strip() for q in out][:2]


def _item_key(item: dict):
    return (norm(str(item.get("title") or "")), str(item.get("size") or ""))


async def find_season(service, *, titles: list[str], season: int, episodes: list[dict] | None,
                      have: list[int] = (), cfg: RankConfig | None = None, clock=time.monotonic,
                      search_english: bool = False, **scan_kwargs) -> dict:
    cfg = cfg or RankConfig.from_env()
    queries = build_queries(titles, season, search_english)
    if not queries:
        raise ValueError("no Hebrew title" if not search_english else "no usable title")
    started = clock()

    quality = {"pass": None}

    def done(items):
        if episodes is None:
            return False
        ranked_now = rank_season(items, season=season, shows=titles, episodes=episodes, have=have, cfg=cfg)
        if not ranked_now["scan_done"]:
            return False
        if quality["pass"] is not None:
            return True
        picks = ranked_now["picks"]
        by_id = {c["id"]: c for c in ranked_now["candidates"]}
        low = [p for p in picks if (by_id.get(p["id"]) or {}).get("tier") == "low"]
        attempted = {i.get("query") for i in items}
        left = [q for q in queries if q not in attempted and has_hebrew(q)]
        if picks and left and len(low) >= QUALITY_PASS_MIN_LOW_SHARE * len(picks):
            quality["pass"] = left[0]          # run exactly one more Hebrew variant, page-capped
            return False
        return True

    def page_cap(query):
        return QUALITY_PASS_PAGES if query == quality["pass"] else None

    def few_missing(limit):
        def check(items):
            if episodes is None or not limit:
                return False
            missing = rank_season(items, season=season, shows=titles, episodes=episodes, have=have,
                                  cfg=cfg)["missing"]
            return 0 < len(missing) <= limit
        return check

    owners = query_owners(titles, season)
    empty_spellings: list[str] = []

    def on_empty(query, remaining):
        """0016 (QA stage 1, Peaky: "כנופיית בירמינגהאם" has 0 results, TMDb's "כנופיית ברמינגהם" 6/6): a Hebrew
        spelling whose first variant has NO results moves its other variants behind the other Hebrew spellings."""
        mine = owners.get(query)
        if mine is None:
            return remaining
        same = [q for q in remaining if owners.get(q) == mine]
        other = [q for q in remaining if owners.get(q) != mine]
        if not same or not any(has_hebrew(q) for q in other):
            return remaining
        empty_spellings.append(query)
        return other + same

    result = await scan(service, queries, done=done, clock=clock, hand_over=few_missing(SKIP_VARIANTS_MAX_MISSING),
                        extend=few_missing(EXTEND_MAX_MISSING), page_cap=page_cap, on_empty=on_empty, **scan_kwargs)
    result["quality_pass"] = quality["pass"]
    result["empty_spellings"] = empty_spellings
    items = result.pop("items")
    ranked = rank_season(items, season=season, shows=titles, episodes=episodes, have=have, cfg=cfg)
    targeted = None
    if result["truncated"] and episodes is not None and ranked["missing"] and result["flood_wait"]["stopped"] is None:
        targeted = await _targeted(service, items, ranked["missing"], titles=titles, season=season,
                                   episodes=episodes, have=have, cfg=cfg, started=started, clock=clock,
                                   sleep=scan_kwargs.get("sleep", asyncio.sleep),
                                   step_timeout=scan_kwargs.get("step_timeout"), search_english=search_english)
        if targeted["added"]:
            ranked = rank_season(items, season=season, shows=titles, episodes=episodes, have=have, cfg=cfg)
        targeted["found"] = [e for e in targeted["episodes"] if e not in ranked["missing"]]
        result["pages_fetched"] += targeted["pages_fetched"]
        result["errors"] += targeted.pop("errors")
        result["elapsed_seconds"] = round(clock() - started, 1)
    return {**result, **ranked, "targeted": targeted}


async def _targeted(service, items, missing, *, titles, season, episodes, have, cfg, started, clock, sleep,
                    step_timeout, search_english=False):
    """Search just the missing episodes; merge new results into ``items`` (deduplicated by callback and by
    normalised title + size)."""
    seen = {i.get("callback_data") for i in items if i.get("callback_data")} | {_item_key(i) for i in items}
    out = {"episodes": list(missing[:TARGETED_MAX_EPISODES]), "queries": [], "pages_fetched": 0, "added": 0,
           "errors": [], "stopped": None}
    for e in out["episodes"]:
        for query in episode_queries(titles, season, e, search_english):
            remaining = HARD_DEADLINE_SECONDS - (clock() - started)
            if len(out["queries"]) >= TARGETED_MAX_QUERIES:
                out["stopped"] = "max_queries"
                return out
            if remaining < TARGETED_MIN_REMAINING_SECONDS:
                out["stopped"] = "deadline"
                return out
            out["queries"].append(query)
            budget = max(1.0, min(TARGETED_BUDGET_SECONDS, remaining - TARGETED_MIN_REMAINING_SECONDS / 2))
            res = await scan(service, [query], sleep=sleep, clock=clock, max_pages_per_query=TARGETED_PAGES_PER_QUERY,
                             max_pages_total=TARGETED_PAGES_PER_QUERY, budget_seconds=budget,
                             step_timeout=min(step_timeout or STEP_TIMEOUT_SECONDS, budget))
            out["pages_fetched"] += res["pages_fetched"]
            out["errors"] += [dict(err, targeted=True) for err in res["errors"]]
            if res["flood_wait"]["stopped"] is not None:
                out["stopped"] = "flood_wait"             # 0016: never keep sending after a long FloodWait
            for item in res["items"]:
                keys = [k for k in (item.get("callback_data"), _item_key(item)) if k]
                if any(k in seen for k in keys):
                    continue
                seen.update(keys)
                items.append(item)
                out["added"] += 1
            ranked = rank_season(items, season=season, shows=titles, episodes=episodes, have=have, cfg=cfg)
            if out["stopped"] == "flood_wait":
                return out
            if e not in ranked["missing"]:
                break           # found: skip this episode's other variant
    return out
