"""0015 pick quality (QA 2026-10-25 finding 4): low-tier ranking, the Hebrew-only quality pass, heb_source."""
import asyncio

from app import season_search as ss
from app.season_parse import heb_source, rank_season
from tests import season_cases as sc
from tests.test_season_0014 import run_case


def eps(n, runtime=50):
    return [{"n": e, "runtime": runtime} for e in range(1, n + 1)]


def test_low_tier_prefers_the_better_file_within_2x():
    """Shtisel S3 live: E1 149 MB picked while 258 MB existed; E2 220 vs 296 (both low / likely SD)."""
    items = [{"title": "שטיסל עונה 3 פרק 1", "size": "149 MB"}, {"title": "שטיסל עונה 3 פרק 1", "size": "258 MB"},
             {"title": "שטיסל עונה 3 פרק 2", "size": "220 MB"}, {"title": "שטיסל עונה 3 פרק 2", "size": "296 MB"}]
    r = rank_season(items, season=3, shows=["שטיסל"], episodes=eps(2), have=[])
    by_id = {c["id"]: c for c in r["candidates"]}
    assert [by_id[p["id"]]["size"] for p in r["picks"]] == ["258 MB", "296 MB"]
    assert all(by_id[p["id"]]["tier"] == "low" for p in r["picks"])


def test_low_tier_never_takes_an_outlier_above_2x():
    items = [{"title": "שטיסל עונה 3 פרק 1", "size": "149 MB"}, {"title": "שטיסל עונה 3 פרק 1", "size": "320 MB"}]
    r = rank_season(items, season=3, shows=["שטיסל"], episodes=eps(1, runtime=80), have=[])
    by_id = {c["id"]: c for c in r["candidates"]}
    assert by_id[r["picks"][0]["id"]]["size"] == "149 MB"          # 320 > 2.0 x 149


def test_sufficient_still_beats_any_low_file():
    items = [{"title": "שטיסל עונה 3 פרק 1", "size": "258 MB"}, {"title": "שטיסל עונה 3 פרק 1 720p", "size": "600 MB"}]
    r = rank_season(items, season=3, shows=["שטיסל"], episodes=eps(1), have=[])
    by_id = {c["id"]: c for c in r["candidates"]}
    assert by_id[r["picks"][0]["id"]]["res"] == 720


def test_quality_pass_runs_one_more_hebrew_variant_never_english():
    out, fake = run_case(sc.peaky_s1())
    searches = [c for c in fake.calls if c[0] == "search"]
    assert out["quality_pass"] and all("Peaky" not in c[1] for c in searches)      # Hebrew only
    assert len(searches) == 2


def test_quality_pass_off_when_picks_are_good():
    out, fake = run_case(sc.pitt_s2())
    assert out["quality_pass"] is None


def test_heb_source_labels():
    assert heb_source("לולו_סרטים_המנטליסט_ע6פ2_ת.מ_720P") == "marker"
    assert heb_source("המנטליסט עונה 6 פרק 1") == "name"
    assert heb_source("The.Mentalist.S06E01.720p.HDTV") == "none"
    assert heb_source("The.Mentalist.S06E01.HebSub") == "marker"
    r = rank_season([{"title": "המנטליסט עונה 6 פרק 1", "size": "340 MB"}], season=6, shows=["המנטליסט"],
                    episodes=eps(1, 43), have=[])
    assert r["candidates"][0]["heb_source"] == "name" and r["candidates"][0]["heb"] is True
