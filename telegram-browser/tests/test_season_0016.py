"""0016 (QA stage 1, 2026-10-25): a Hebrew spelling with 0 results hands over to TMDb's Hebrew spelling (Peaky:
"כנופיית בירמינגהאם" 0 results, TMDb's "כנופיית ברמינגהם" 6/6), Hebrew-only queries unless search_english, the
lower page pause (0.5 s + jitter, presses >= 1.2 s apart), FloodWait wait-once + backoff / stop, and the 1.5 s
empty-reply grace. Synthetic pages only (no live data)."""

import asyncio
import os
import subprocess
import sys

from app import season_search as ss
from tests import season_cases as sc

USER_HE, TMDB_HE, EN = "כנופיית בירמינגהאם", "כנופיית ברמינגהם", "Peaky Blinders"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def peaky_case(per_page=10, extra=0):
    items = [sc._f(f"{TMDB_HE} עונה 1 פרק {e} מתורגם", 400 + e) for e in range(1, 7)]
    items += [sc._f(f"{TMDB_HE} עונה 2 פרק {e}", 300 + e) for e in range(1, extra + 1)]
    return {"titles": [USER_HE, TMDB_HE, EN], "episodes": [{"n": n, "runtime": 58} for n in range(1, 7)],
            "pages": {f"{TMDB_HE} עונה 1": sc.paginate(f"{TMDB_HE} עונה 1", items, 6101, per_page=per_page),
                      f"{EN} S01": sc.paginate(f"{EN} S01", [sc._f(f"{EN}.S01E0{e}.1080p", 2000) for e in range(1, 7)],
                                               6102)}}


def run(fake, case, **kw):
    kw.setdefault("sleep", fake.sleep)
    kw.setdefault("clock", fake.clock)
    return asyncio.run(ss.find_season(fake, titles=case["titles"], season=1, episodes=case["episodes"], **kw))


def searches(fake):
    return [c[1] for c in fake.calls if c[0] == "search"]


def test_peaky_user_spelling_empty_goes_to_tmdb_spelling_next():
    case = peaky_case()
    fake = sc.SimSearchGram(case, search_seconds=3.5, nav_seconds=1.4)
    res = run(fake, case)
    # the user's short variant "<user> ע1" is NOT tried before TMDb's spelling: one empty search saved
    assert searches(fake) == [f"{USER_HE} עונה 1", f"{TMDB_HE} עונה 1"]
    assert res["empty_spellings"] == [f"{USER_HE} עונה 1"]
    assert sorted(p["ep"] for p in res["picks"]) == [1, 2, 3, 4, 5, 6] and res["missing"] == []


def test_user_spelling_with_results_is_not_reordered():
    case = peaky_case()
    case["pages"][f"{USER_HE} עונה 1"] = case["pages"].pop(f"{TMDB_HE} עונה 1")
    fake = sc.SimSearchGram(case, search_seconds=3.5, nav_seconds=1.4)
    res = run(fake, case)
    assert searches(fake)[0] == f"{USER_HE} עונה 1" and res["empty_spellings"] == []


def test_all_spellings_empty_still_tries_every_hebrew_variant_and_never_english():
    case = peaky_case()
    case["pages"].pop(f"{TMDB_HE} עונה 1")
    fake = sc.SimSearchGram(case, search_seconds=3.5, nav_seconds=1.4)
    res = run(fake, case)
    assert sorted(searches(fake)) == sorted([f"{USER_HE} עונה 1", f"{USER_HE} ע1", f"{TMDB_HE} עונה 1", f"{TMDB_HE} ע1"])
    assert all(ss.has_hebrew(q) for q in searches(fake))                    # Hebrew only by default
    assert res["picks"] == []


def test_english_only_with_search_english():
    case = peaky_case()
    case["pages"].pop(f"{TMDB_HE} עונה 1")
    fake = sc.SimSearchGram(case, search_seconds=3.5, nav_seconds=1.4)
    run(fake, case, search_english=True)
    assert f"{EN} S01" in searches(fake)


def test_single_spelling_empty_is_unchanged():
    case = peaky_case()
    case["titles"] = [USER_HE, EN]
    fake = sc.SimSearchGram(case, search_seconds=3.5, nav_seconds=1.4)
    res = run(fake, case)
    assert searches(fake) == [f"{USER_HE} עונה 1", f"{USER_HE} ע1"] and res["empty_spellings"] == []


# ------------------------------------------------------------------ page pause / FloodWait

class Recorder(sc.SimSearchGram):
    def __init__(self, case, **kw):
        super().__init__(case, **kw)
        self.sleeps = []
        self.nav_errors = []

    async def sleep(self, seconds):
        self.sleeps.append(round(seconds, 3))
        await super().sleep(seconds)

    async def navigate(self, *, message_id, callback_data, query):
        if self.nav_errors:
            err = self.nav_errors.pop(0)
            if err is not None:
                self.calls.append(("navigate-refused", query))
                raise err
        return await super().navigate(message_id=message_id, callback_data=callback_data, query=query)


class FloodWaitError(Exception):            # duck-typed like telethon.errors.FloodWaitError
    def __init__(self, seconds):
        super().__init__(f"A wait of {seconds} seconds is required")
        self.seconds = seconds


def paged_case():
    return peaky_case(per_page=2)            # 6 episodes on 3 pages -> 2 page presses


def test_default_pause_is_half_a_second_plus_jitter():
    case = paged_case()
    fake = Recorder(case, search_seconds=1.0, nav_seconds=1.4)          # QA stage 1: a page turn takes ~1.4 s
    res = run(fake, case, rng=lambda: 0.5)
    assert fake.sleeps == [0.6, 0.6]                                    # 0.5 + 0.2 * 0.5
    assert res["flood_wait"] == {"waits": 0, "waited_seconds": 0, "stopped": None}


def test_presses_never_closer_than_min_interval():
    case = paged_case()
    fake = Recorder(case, search_seconds=1.0, nav_seconds=0.2)          # a very fast round trip
    run(fake, case, rng=lambda: 0.0)
    assert fake.sleeps[0] == 0.5                                        # first press: the plain pause
    assert fake.sleeps[1] == 1.0                                        # 1.2 s press-to-press - 0.2 s round trip


def test_short_floodwait_is_waited_out_once_then_pause_doubles():
    case = paged_case()
    fake = Recorder(case, search_seconds=1.0, nav_seconds=1.4)
    fake.nav_errors = [FloodWaitError(3)]
    res = run(fake, case, rng=lambda: 0.0)
    assert res["flood_wait"]["waits"] == 1 and res["flood_wait"]["stopped"] is None
    assert 4 in fake.sleeps                                             # 3 s + 1
    assert fake.sleeps[-1] == 1.0                                       # next pause doubled 0.5 -> 1.0
    assert sorted(p["ep"] for p in res["picks"]) == [1, 2, 3, 4, 5, 6]


def test_long_or_repeated_floodwait_stops_the_scan():
    for errors in ([FloodWaitError(60)], [FloodWaitError(2), FloodWaitError(2)]):
        case = paged_case()
        fake = Recorder(case, search_seconds=1.0, nav_seconds=1.4)
        fake.nav_errors = list(errors)
        res = run(fake, case, rng=lambda: 0.0)
        assert res["flood_wait"]["stopped"] is not None
        assert res["truncated"] is True
        assert any(e["error"] == "flood_wait" for e in res["errors"])
        assert not any(c[0] == "search" and c[1] != f"{USER_HE} עונה 1" and c[1] != f"{TMDB_HE} עונה 1"
                       for c in fake.calls)                             # no further variants after the stop
        assert sorted(p["ep"] for p in res["picks"]) == [1, 2]          # page 1 kept


def test_floodwait_on_search_is_handled_too():
    case = peaky_case()

    class SearchFlood(sc.SimSearchGram):
        first = True

        async def search(self, query):
            if self.first:
                self.first = False
                raise FloodWaitError(2)
            return await super().search(query)

    fake = SearchFlood(case, search_seconds=1.0, nav_seconds=1.4)
    res = run(fake, case)
    assert res["flood_wait"]["waits"] == 1 and len(res["picks"]) == 6


def test_flood_wait_seconds_duck_typing():
    assert ss.flood_wait_seconds(FloodWaitError(7)) == 7
    assert ss.flood_wait_seconds(ValueError("x")) is None


# ------------------------------------------------------------------ env defaults (fresh interpreter, no reload)

def _defaults(env):
    code = ("from app import season_search as ss, searchgram as sg; "
            "print(ss.PAGE_DELAY_SECONDS, ss.PAGE_DELAY_JITTER_SECONDS, ss.PAGE_MIN_INTERVAL_SECONDS, "
            "ss.FLOODWAIT_MAX_WAIT_SECONDS, ss.FLOODWAIT_MAX_DELAY_SECONDS, sg.EMPTY_REPLY_GRACE_SECONDS)")
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("SEASON_", "SEARCHGRAM_"))}
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**clean, **env}, capture_output=True,
                         text=True, check=True)
    return [float(x) for x in out.stdout.split()]


def test_delay_defaults_and_env_overrides():
    assert _defaults({}) == [0.5, 0.2, 1.2, 15.0, 3.0, 1.5]
    assert _defaults({"SEASON_PAGE_DELAY_SECONDS": "0.3", "SEASON_PAGE_DELAY_JITTER_SECONDS": "0",
                      "SEASON_PAGE_MIN_INTERVAL_SECONDS": "1", "SEARCHGRAM_EMPTY_REPLY_GRACE_SECONDS": "1.0"}
                     )[:4] == [0.3, 0.0, 1.0, 15.0]
    assert _defaults({"SEARCHGRAM_EMPTY_REPLY_GRACE_SECONDS": "2"})[5] == 2.0
    assert _defaults({"SEASON_PAGE_DELAY_SECONDS": "junk"})[0] == 0.5            # bad value -> default


def test_floodwait_in_targeted_followup_stops_it():
    case = paged_case()

    class TargetFlood(Recorder):
        async def search(self, query):
            if "פרק" in query:
                self.calls.append(("search-refused", query))
                raise FloodWaitError(120)
            return await super().search(query)

    fake = TargetFlood(case, search_seconds=1.0, nav_seconds=1.4)
    res = run(fake, case, rng=lambda: 0.0, max_pages_per_query=1)      # page cap 1 -> truncated, E3-6 missing
    assert res["targeted"]["stopped"] == "flood_wait"
    assert len([c for c in fake.calls if c[0] == "search-refused"]) == 1  # one refused send, then stop
