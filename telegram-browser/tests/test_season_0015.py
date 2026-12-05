"""0015: Hebrew-title rule for Hebrew subtitles, Hebrew-only queries by default (search_english opt-in), proven on
the sanitized live Mentalist S6 session (tests/fixtures/mentalist_s6_live.json)."""

import asyncio
import json
import os

from app import season_parse as sp
from app import season_search as ss
from tests import season_cases as sc

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "mentalist_s6_live.json")


def test_hebrew_letters_in_title_mean_hebrew_subs():
    assert sp.hebrew_subs("המנטליסט עונה 6 פרק 3")
    assert sp.hebrew_subs("לולו_סרטים_המנטליסט_ע6פ3_ת.מ_720P")
    assert sp.hebrew_subs("Money Heist S01E01 HebSub")                    # the old markers still count
    assert not sp.hebrew_subs("The.Mentalist.S06E03.720p.HDTV.x264-KILLERS")
    assert not sp.hebrew_subs("")


def test_live_fixture_every_season_file_is_labelled_hebrew():
    with open(FIXTURE, encoding="utf-8") as f:
        pages = json.load(f)["pages"]
    rows = [it for chunks in pages.values() for chunk in chunks for it in chunk if not it.get("synthetic_noise")]
    assert len(rows) == 64                                                 # 62 exported (+2 assumed page-7 rows)
    items = [{"title": r["title"], "size": r["size"], "callback_data": f"dl_{i}"} for i, r in enumerate(rows)]
    res = sp.rank_season(items, season=6, shows=["המנטליסט", "The Mentalist"],
                         episodes=[{"n": n, "runtime": 43} for n in range(1, 23)])
    assert all(c["heb"] for c in res["candidates"])
    by_id = {c["id"]: c for c in res["candidates"]}
    picks = [by_id[p["id"]] for p in res["picks"]]
    assert len(picks) == 22 and sum(c["heb"] for c in picks) == 22       # live summary said 0/22
    tm = [c for c in res["candidates"] if "ת.מ" in c["title"]]
    assert len(tm) == 20 and all(c["res"] == 720 and c["heb"] for c in tm)
    assert not any(c["id"] in {p["id"] for p in res["picks"]} for c in tm)  # 2.33x-3.2x: excluded at 2.0


def test_search_english_flag_adds_the_english_variant():
    case = sc.mentalist_s20()                                              # nothing Hebrew matches: all variants
    fake = sc.SimSearchGram(case)
    asyncio.run(ss.find_season(fake, titles=case["titles"], season=20, episodes=None, sleep=fake.sleep,
                               clock=fake.clock))
    assert not any("S20" in c[1] for c in fake.calls)
    fake = sc.SimSearchGram(case)
    asyncio.run(ss.find_season(fake, titles=case["titles"], season=20, episodes=None, sleep=fake.sleep,
                               clock=fake.clock, search_english=True))
    assert ("search", "The Mentalist S20") in fake.calls


def test_no_hebrew_title_raises_unless_search_english():
    case = sc.firefly_s1()
    fake = sc.SimSearchGram(case)
    try:
        asyncio.run(ss.find_season(fake, titles=["Firefly"], season=1, episodes=case["episodes"],
                                   sleep=fake.sleep, clock=fake.clock))
        raise AssertionError("expected ValueError")
    except ValueError as exc:
        assert "no Hebrew title" in str(exc)
    assert fake.calls == []
