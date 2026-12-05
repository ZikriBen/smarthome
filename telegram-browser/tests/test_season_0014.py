"""0014 season-finder improvements: untagged-SD floor, known-resolution preference, Hebrew-subtitle weight,
one release group per season, extras beyond the list, targeted follow-up for missing episodes after a truncated
scan, and the no-extra-calls guarantee on the fast path. Offline: synthetic pages (tests/season_cases.py)."""

import asyncio

import pytest

from app import season_parse as sp
from app import season_search as ss
from tests import season_cases as sc

SHOWS = ["Money Heist", "בית הנייר"]


def eps(n, runtime=45):
    return [{"n": i, "runtime": runtime} for i in range(1, n + 1)]


def rank(items, episodes, **kw):
    items = [{"callback_data": f"dl_{i}", **it} for i, it in enumerate(items)]
    return sp.rank_season(items, season=1, shows=SHOWS, episodes=episodes, **kw)


def picked(result):
    by_id = {c["id"]: c for c in result["candidates"]}
    return {p["ep"]: by_id[p["id"]] for p in result["picks"]}


def run_case(case, **kw):
    fake = sc.SimSearchGram(case)
    out = asyncio.run(ss.find_season(fake, titles=case["titles"], season=case["season"], episodes=case["episodes"],
                                     sleep=fake.sleep, clock=fake.clock, **kw))
    return out, fake


# ------------------------------------------------------------------ item 3: untagged SD floor / known resolution
def test_untagged_under_6_mb_per_min_is_low_and_likely_sd():
    r = rank([{"title": "Money Heist S01E01", "size": "250 MB"}], eps(1, runtime=58))       # 4.3 MB/min
    c = r["candidates"][0]
    assert c["tier"] == "low" and c["likely_sd"] and "likely SD" in r["picks"][0]["why"]
    r = rank([{"title": "Money Heist S01E01", "size": "300 MB"}], eps(1))                    # 6.7 MB/min
    assert r["candidates"][0]["tier"] == "sufficient" and not r["candidates"][0]["likely_sd"]


def test_known_720p_preferred_up_to_2x_the_untagged_one():
    # 0015: default 2.0 (= deployed .env). 1.95x -> the 720p
    r = rank([{"title": "Money Heist S01E01", "size": "346 MB"},
              {"title": "Money Heist S01E01 720p HebSub", "size": "675 MB"}], eps(1, runtime=43))
    assert picked(r)[1]["res"] == 720 and "preferred over a smaller untagged" in r["picks"][0]["why"]
    # Ben's E21 example (2.33x): the untagged file stays at 2.0 ...
    e21 = [{"title": "Money Heist S01E01", "size": "346 MB"},
           {"title": "Money Heist S01E01 720p HebSub", "size": "806 MB"}]
    assert picked(rank(e21, eps(1, runtime=43)))[1]["res"] is None
    # ... and switches with the 0014 value 2.5
    assert picked(rank(e21, eps(1, runtime=43), cfg=sp.RankConfig(known_res_max_ratio=2.5)))[1]["res"] == 720


def test_known_res_swap_never_loses_hebrew_subs():
    r = rank([{"title": "Money Heist S01E01 מתורגם", "size": "346 MB"},
              {"title": "Money Heist S01E01 720p", "size": "700 MB"}], eps(1, runtime=43))
    assert picked(r)[1]["heb"] and picked(r)[1]["res"] is None


# ------------------------------------------------------------------ item 4: Hebrew subtitles weighted
def test_hebrew_subs_scored_within_30_percent_margin():
    r = rank([{"title": "Money Heist S01E01 1080p", "size": "1.00 GB"},
              {"title": "Money Heist S01E01 1080p מתורגם", "size": "1.40 GB"}], eps(1))      # 1.4/1.3 = 1.08: wins
    assert picked(r)[1]["heb"]
    r = rank([{"title": "Money Heist S01E01 1080p", "size": "1.00 GB"},
              {"title": "Money Heist S01E01 1080p מתורגם", "size": "1.60 GB"}], eps(1))      # 1.23: too big
    assert not picked(r)[1]["heb"]
    cfg = sp.RankConfig(heb_subs_margin_pct=0)                                                # 0 = 0012 tie-break
    r = rank([{"title": "Money Heist S01E01 1080p", "size": "1.00 GB"},
              {"title": "Money Heist S01E01 1080p מתורגם", "size": "1.40 GB"}], eps(1), cfg=cfg)
    assert not picked(r)[1]["heb"]


def test_hebrew_never_beats_a_better_tier():
    r = rank([{"title": "Money Heist S01E01 720p", "size": "600 MB"},
              {"title": "Money Heist S01E01 480p מתורגם", "size": "300 MB"}], eps(1))
    assert picked(r)[1]["res"] == 720


# ------------------------------------------------------------------ item 5: one release group per season
def _two_groups(a_odd, a_even, b_odd, b_even, n=4):
    items = []
    for e in range(1, n + 1):
        items.append({"title": f"Money Heist S01E0{e} 720p-AAA", "size": f"{a_odd if e % 2 else a_even} MB"})
        items.append({"title": f"Money Heist S01E0{e} 720p-BBB", "size": f"{b_odd if e % 2 else b_even} MB"})
    return items


def test_one_group_for_the_season_within_margin():
    r = rank(_two_groups(900, 1000, 1000, 880), eps(4))
    groups = {c["group"] for c in picked(r).values()}
    assert len(groups) == 1 and r["season_group"]["extra_pct"] <= 15
    assert any("one release group for the season" in p["why"] for p in r["picks"])


def test_no_group_swap_beyond_margin_or_losing_subs():
    r = rank(_two_groups(500, 1000, 1000, 500), eps(4))                  # one group = +50%: keep the mix
    assert len({c["group"] for c in picked(r).values()}) == 2 and r["season_group"] is None
    items = [{"title": "Money Heist S01E01 720p HebSub-AAA", "size": "900 MB"},
             {"title": "Money Heist S01E01 720p-BBB", "size": "950 MB"},
             {"title": "Money Heist S01E02 720p-BBB", "size": "900 MB"},
             {"title": "Money Heist S01E02 720p-AAA", "size": "1000 MB"}]
    r = rank(items, eps(2))                                              # BBB would drop E1's Hebrew subs
    assert picked(r)[1]["heb"]


def test_group_rule_disabled_by_zero_margin():
    r = rank(_two_groups(900, 1000, 1000, 880), eps(4), cfg=sp.RankConfig(group_season_margin_pct=0))
    assert len({c["group"] for c in picked(r).values()}) == 2


# ------------------------------------------------------------------ item 6: extras beyond the list
def test_extras_contiguous_after_list_only():
    items = [{"title": f"Money Heist S01E{e:02d} 720p", "size": "700 MB"} for e in range(1, 15)]
    items.append({"title": "Money Heist S01E30 720p", "size": "700 MB"})
    r = rank(items, eps(11))
    assert [x["ep"] for x in r["extras"]] == [12, 13, 14]
    assert r["outside_list"] == [12, 13, 14, 30] and not r["missing"]
    assert all(x["id"] not in {p["id"] for p in r["picks"]} for x in r["extras"])
    assert rank(items[:11], eps(11))["extras"] == []


# ------------------------------------------------------------------ fast path: 0012 stop rule unchanged
def test_scan_done_matches_0012_rule_for_untagged_sd():
    r = rank([{"title": f"Money Heist S01E0{e}", "size": "250 MB"} for e in (1, 2)], eps(2, runtime=58))
    assert all(c["tier"] == "low" for c in r["candidates"]) and r["scan_done"]     # 0012 would have stopped too
    r = rank([{"title": "Money Heist S01E01 480p", "size": "300 MB"}], eps(1))
    assert not r["scan_done"]                                                       # 0012: low -> keep scanning


# 0015: Peaky's picks are all LOW/likely SD -> the quality pass runs ONE more Hebrew variant (+1 search).
@pytest.mark.parametrize("make,calls", [(sc.ginny_georgia_s2, 4), (sc.peaky_s1, 2), (sc.pitt_s2, 3),
                                        (sc.shtisel_s3, 3), (sc.firefly_s1, 2)])
def test_fast_path_cases_make_no_extra_calls(make, calls):
    out, fake = run_case(make())
    assert len(fake.calls) == calls and out["targeted"] is None and not out["missing"]


def test_case_statuses():
    out, _ = run_case(sc.peaky_s1())
    assert all(c["likely_sd"] for c in out["candidates"] if c["id"] in {p["id"] for p in out["picks"]})
    out, _ = run_case(sc.firefly_s1())
    assert [x["ep"] for x in out["extras"]] == [12, 13, 14]
    out, _ = run_case(sc.ginny_georgia_s2())
    assert out["season_group"]["group"] == "בטא"
    out, _ = run_case(sc.pitt_s2())
    by_id = {c["id"]: c for c in out["candidates"]}
    assert all(by_id[p["id"]]["res"] for p in out["picks"])          # untagged E11-15 -> known 720p (1.95x)


# ------------------------------------------------------------------ item 2: targeted follow-up (0015: Hebrew-only)
def test_episode_queries():
    assert ss.episode_queries(["המנטליסט", "The Mentalist"], 6, 22) == ["המנטליסט עונה 6 פרק 22", "המנטליסט ע6 פ22"]
    assert ss.episode_queries(["המנטליסט", "The Mentalist"], 6, 22, search_english=True) == [
        "המנטליסט עונה 6 פרק 22", "The Mentalist S06E22"]
    assert ss.episode_queries(["שטיסל"], 3, 4) == ["שטיסל עונה 3 פרק 4", "שטיסל ע3 פ4"]
    assert ss.episode_queries(["Firefly"], 1, 2) == []
    assert ss.episode_queries(["Firefly"], 1, 2, search_english=True) == ["Firefly S01E02"]


def _drop_e22_from_long_query(case):
    query = "המנטליסט עונה 6"
    flat = [it for page in case["pages"][query] for it in page["items"] if "פרק 22" not in it["title"]]
    flat += [{"title": f"המנטליסט עונה 7 פרק {e}", "size": "350 MB"} for e in range(1, 21)]   # > 8 pages
    case["pages"][query] = sc.paginate(query, [{"title": i["title"], "size": i["size"]} for i in flat], 5101)
    return case


def test_live_mentalist_replay_extends_one_page_instead_of_targeted_search():
    out, fake = run_case(sc.mentalist_s6())
    assert out["missing"] == [] and out["extended_pages"] == 1 and out["targeted"] is None
    assert fake.calls[0] == ("search", "המנטליסט עונה 6") and fake.calls[-1] == ("navigate", "המנטליסט עונה 6", 7)
    assert len(fake.calls) == 7                                       # 0014 live: 6 pages + ע6 + English + targeted
    by_id = {c["id"]: c for c in out["candidates"]}
    picks = [by_id[p["id"]] for p in out["picks"]]
    assert len(picks) == 22 and all(c["heb"] for c in picks)          # live 0/22 -> 22/22 (Hebrew title rule)
    assert all(c["res"] is None and c["size_mb"] < 400 for c in picks)  # ratio 2.0: the ת.מ 720p files stay out


def test_truncated_scan_skips_variants_and_searches_only_the_missing_episode(monkeypatch):
    monkeypatch.setattr(ss, "EXTEND_PAGES_PER_QUERY", 6)              # extension off: the skip rule alone
    out, fake = run_case(sc.mentalist_s6())
    assert out["truncated"] and out["missing"] == [] and out["skipped_variants"] == ["המנטליסט ע6"]
    assert out["targeted"]["episodes"] == [22] and out["targeted"]["found"] == [22]
    assert out["targeted"]["queries"] == ["המנטליסט עונה 6 פרק 22"]           # found: short variant skipped
    searches = [c for c in fake.calls if c[0] == "search"]
    assert searches == [("search", "המנטליסט עונה 6"), ("search", "המנטליסט עונה 6 פרק 22")]


def test_extension_then_skip_then_targeted_when_the_episode_is_not_on_the_extra_pages():
    case = _drop_e22_from_long_query(sc.mentalist_s6())
    out, fake = run_case(case)
    assert out["extended_pages"] == 2 and out["skipped_variants"] == ["המנטליסט ע6"]
    assert out["targeted"]["found"] == [22] and out["missing"] == []
    assert ("navigate", "המנטליסט עונה 6", 8) in fake.calls and ("search", "המנטליסט ע6") not in fake.calls


def test_skip_rule_off_reads_the_other_variants(monkeypatch):
    monkeypatch.setattr(ss, "SKIP_VARIANTS_MAX_MISSING", 0)
    monkeypatch.setattr(ss, "EXTEND_PAGES_PER_QUERY", 6)
    out, fake = run_case(sc.mentalist_s6())
    assert ("search", "המנטליסט ע6") in fake.calls and out["skipped_variants"] == []
    assert out["targeted"]["found"] == [22]


def test_targeted_bounded_and_merged_without_duplicates():
    case = _drop_e22_from_long_query(sc.mentalist_s6())
    case["pages"].pop("המנטליסט עונה 6 פרק 22")
    out, fake = run_case(case)
    assert out["missing"] == [22] and out["targeted"]["found"] == []
    assert out["targeted"]["queries"] == ["המנטליסט עונה 6 פרק 22", "המנטליסט ע6 פ22"]
    assert not any("S06" in c[1] for c in fake.calls)                  # Hebrew-only: no English query at all
    out, fake = run_case(_drop_e22_from_long_query(sc.mentalist_s6()) | {"pages": case["pages"]},
                         search_english=True)
    assert out["targeted"]["queries"] == ["המנטליסט עונה 6 פרק 22", "The Mentalist S06E22"]
    assert out["targeted"]["found"] == [22]


def test_targeted_caps(monkeypatch):
    case = sc.mentalist_s6()
    case["episodes"] = [{"n": n, "runtime": 43} for n in range(1, 31)]      # 9 missing
    monkeypatch.setattr(ss, "TARGETED_MAX_QUERIES", 3)
    out, _ = run_case(case)
    assert out["targeted"]["episodes"] == [22, 23, 24, 25]                  # TARGETED_MAX_EPISODES
    assert len(out["targeted"]["queries"]) == 3 and out["targeted"]["stopped"] == "max_queries"


def test_targeted_respects_hard_deadline(monkeypatch):
    monkeypatch.setattr(ss, "EXTEND_PAGES_PER_QUERY", 6)
    monkeypatch.setattr(ss, "HARD_DEADLINE_SECONDS", 60.0)                # main scan ends ~56 s (simulated)
    out, fake = run_case(sc.mentalist_s6())
    assert out["targeted"]["queries"] == [] and out["targeted"]["stopped"] == "deadline"
    assert len([c for c in fake.calls if c[0] == "search"]) == 1


def test_no_targeted_when_not_truncated_or_unknown_list():
    case = sc.mentalist_s6()
    case["pages"]["המנטליסט עונה 6"] = sc.paginate("המנטליסט עונה 6", [
        {"title": f"המנטליסט עונה 6 פרק {e} מתורגם", "size": "340 MB"} for e in range(1, 22)], 5101)
    case["pages"]["המנטליסט ע6"] = sc.paginate("המנטליסט ע6", [], 5102)
    case["pages"]["The Mentalist S06"] = sc.paginate("The Mentalist S06", [], 5103)
    out, fake = run_case(case)                                     # all pages read, E22 just does not exist
    assert not out["truncated"] and out["missing"] == [22] and out["targeted"] is None
    assert not any("פרק 22" in c[1] for c in fake.calls)
    out, _ = run_case(sc.mentalist_s20())                          # episode list unknown: never targeted
    assert out["targeted"] is None
