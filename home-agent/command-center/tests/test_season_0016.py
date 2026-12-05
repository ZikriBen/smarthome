"""0016 (QA stage 1, 2026-10-25, Peaky Blinders): identification by TMDb search when Jellyfin's RemoteSearch does
not pin the show - Hebrew exact, then title_en, then the Hebrew SPELLING (consonant skeleton) via the title's words;
tmdb_id identifies directly. Identification only: the SearchGram payload stays Hebrew-first and never asks for
English unless search_english. A user spelling with 0 results is retried with TMDb's Hebrew name.
Offline: synthetic TMDb JSON (ids 99xxxx), no real credential (canary), mocked telegram-browser.
Run: python3 -B tests/test_season_0016.py"""
import inspect
import os
import sys
import unittest
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_season as TS  # noqa: E402  (shared fakes and the in-memory database)

from command_center import season, season_sources as src  # noqa: E402

USER_HE, TMDB_HE, EN = "כנופיית בירמינגהאם", "כנופיית ברמינגהם", "Peaky Blinders"
PEAKY, MAYANS, REAL_PEAKY, OTHER = 990574, 990231, 990690, 990999


def r(tid, name, original, year):
    return {"id": tid, "name": name, "original_name": original, "first_air_date": f"{year}-09-12"}


SEARCH = {   # (query, language) -> results; anything else -> []
    ("כנופיית", "he-IL"): [r(PEAKY, TMDB_HE, EN, 2013), r(MAYANS, "כנופיית המאיה", "Mayans M.C.", 2018)],
    (TMDB_HE, "he-IL"): [r(PEAKY, TMDB_HE, EN, 2013)],
    (EN, "en-US"): [r(PEAKY, EN, EN, 2013), r(REAL_PEAKY, "The Real Peaky Blinders", "The Real Peaky Blinders", 2022)],
}
SHOW = {"id": PEAKY, "name": TMDB_HE, "original_name": EN, "first_air_date": "2013-09-12", "status": "Ended",
        "episode_run_time": [58], "seasons": [{"season_number": n, "episode_count": 6} for n in range(1, 7)],
        "external_ids": {"imdb_id": "tt9900574", "tvdb_id": 9905740},
        "translations": {"translations": [{"iso_639_1": "en", "data": {"name": EN}}]}}
SEASON1 = {"episodes": [{"episode_number": e, "name": f"Episode {e}", "air_date": f"2013-09-{11 + e}",
                         "runtime": 58} for e in range(1, 7)]}


class PeakyWorld(TS.World):
    def __init__(self):
        super().__init__()
        self.search_extra = {}
        self.browser_spellings = {TMDB_HE}          # SearchGram only knows the release groups' spelling
        self.report_attempted = True
        self.attempt_only_first = False

    def http(self, url, headers=None, timeout=15):
        parsed = urllib.parse.urlsplit(url)
        if parsed.netloc == "api.themoviedb.org":
            self.urls.append(url)
            self.headers.append(dict(headers or {}))
            path, q = parsed.path[len("/3"):], dict(urllib.parse.parse_qsl(parsed.query))
            if self.tmdb_status:
                return self.tmdb_status, {"status_message": "x"}
            if path == "/search/tv":
                key = (q["query"], q["language"])
                return 200, {"page": 1, "results": self.search_extra.get(key, SEARCH.get(key, []))}
            if path == f"/tv/{PEAKY}":
                return 200, SHOW
            if path == f"/tv/{PEAKY}/season/1":
                return 200, SEASON1
            return 404, {"status_code": 34}
        return super().http(url, headers, timeout)

    def internal(self, method, base, path, payload=None, timeout=90):
        if path != "/api/search/season":
            return super().internal(method, base, path, payload, timeout)
        self.season_requests.append(payload)
        hebrew = [t for t in payload["titles"] if src.has_hebrew(t)]   # telegram-browser 0015: Hebrew only
        queries = [f"{t} עונה {payload['season']}" for t in hebrew]
        if payload.get("search_english"):
            queries += [f"{t} S{payload['season']:02d}" for t in payload["titles"] if not src.has_hebrew(t)]
        if self.attempt_only_first:
            queries = queries[:1]                     # an older / capped scan that never reached TMDb's spelling
        items = []
        for q in queries:
            spelling = q.rsplit(" עונה ", 1)[0]
            if spelling in self.browser_spellings:
                items = [{"title": f"{spelling} עונה 1 פרק {e} מתורגם", "size": f"{400 + e} MB",
                          "callback_data": f"dl_pk{e}", "message_id": 7001, "page": 1,
                          "page_callback": f"search#{q}#1", "query": q} for e in range(1, 7)]
                break
        out = TS.season_parse.rank_season(items, season=payload["season"], shows=payload["titles"],
                                          episodes=payload["episodes"], have=payload["have"])
        if self.report_attempted:
            out["queries_attempted"] = queries
        return out


class Season0016Tests(unittest.TestCase):
    def setUp(self):
        TS.SeasonTests.setUp(self)
        self.w = PeakyWorld()
        src._http_json, TS.jellyfin.get, TS.jellyfin.post_json = self.w.http, self.w.jf_get, self.w.jf_post
        TS.searchgram.internal_json = self.w.internal
        os.environ["TMDB_READ_TOKEN"] = TS.CANARY_V4

    tearDown = TS.SeasonTests.tearDown

    def searches(self):
        return [dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(u).query)) for u in self.w.urls
                if "/search/tv" in u]

    def assert_hebrew_payload(self, payload):
        self.assertNotIn("search_english", payload)                 # English is never requested by default
        self.assertTrue(src.has_hebrew(payload["titles"][0]))
        hebrew = [t for t in payload["titles"] if src.has_hebrew(t)]
        self.assertEqual(payload["titles"][:len(hebrew)], hebrew)    # Hebrew spellings first, Latin only after

    def test_peaky_hebrew_only_identified_by_spelling(self):
        out = season.find_season(USER_HE, 1)                         # stage 1 input: title_en=None
        self.assertIn("identified_by_hebrew_spelling", out["notes"])
        self.assertEqual(out["show"]["tmdb_id"], PEAKY)
        self.assertEqual(out["status"], "COMPLETE")
        self.assertEqual(sorted(p["ep"] for p in out["picks"]), [1, 2, 3, 4, 5, 6])
        payload = self.w.season_requests[0]
        self.assertEqual(payload["titles"][:2], [USER_HE, TMDB_HE])  # the user's spelling, then TMDb's
        self.assert_hebrew_payload(payload)
        self.assertEqual(len(self.w.season_requests), 1)             # TMDb's spelling was in the first scan
        self.assertTrue(all(s["language"] == "he-IL" for s in self.searches()))   # no English lookup needed
        self.assertFalse(any(TS.CANARY_V4 in u for u in self.w.urls))

    def test_title_en_identifies_only(self):
        out = season.find_season(USER_HE, 1, title_en=EN)
        self.assertIn("identified_by_title_en", out["notes"])
        self.assertEqual(out["show"]["tmdb_id"], PEAKY)
        self.assertEqual(out["search_language"], "he")
        payload = self.w.season_requests[0]
        self.assert_hebrew_payload(payload)
        self.assertEqual(payload["titles"][:2], [USER_HE, TMDB_HE])
        self.assertEqual(out["status"], "COMPLETE")
        # exact title_en wins before the (weaker) spelling match is even tried
        self.assertNotIn({"query": "כנופיית", "language": "he-IL"},
                         [{k: s[k] for k in ("query", "language")} for s in self.searches()])

    def test_tmdb_id_identifies_directly(self):
        out = season.find_season(USER_HE, 1, tmdb_id=PEAKY)
        self.assertEqual(self.searches(), [])                        # no name search at all
        self.assertEqual(out["show"]["tmdb_id"], PEAKY)
        self.assert_hebrew_payload(self.w.season_requests[0])
        self.assertEqual(self.w.season_requests[0]["titles"][:2], [USER_HE, TMDB_HE])
        self.assertEqual(out["status"], "COMPLETE")

    def test_search_english_only_when_asked(self):
        season.find_season(USER_HE, 1, title_en=EN, search_english=True)
        self.assertIs(self.w.season_requests[0].get("search_english"), True)

    def test_spelling_retry_when_tmdb_spelling_was_not_searched(self):
        self.w.attempt_only_first = True
        out = season.find_season(USER_HE, 1, title_en=EN)
        self.assertEqual(len(self.w.season_requests), 2)
        retry = self.w.season_requests[1]
        self.assertEqual(retry["titles"], [TMDB_HE, EN])
        self.assert_hebrew_payload(retry)
        self.assertIn("retried_tmdb_hebrew_spelling", out["notes"])
        self.assertEqual(out["status"], "COMPLETE")

    def test_no_retry_when_tmdb_spelling_was_searched_or_unknown(self):
        self.w.browser_spellings = set()                           # nothing anywhere
        out = season.find_season(USER_HE, 1, title_en=EN)
        self.assertEqual(len(self.w.season_requests), 1)
        self.assertEqual(out["status"], "NOT_FOUND")
        self.w.season_requests.clear()
        self.w.report_attempted = False                            # an answer without queries_attempted
        self.w.attempt_only_first = True
        season.find_season(USER_HE, 1, title_en=EN, refresh=True)
        self.assertEqual(len(self.w.season_requests), 1)

    def test_two_spelling_matches_are_ambiguous_not_guessed(self):
        self.w.search_extra[("כנופיית", "he-IL")] = SEARCH[("כנופיית", "he-IL")] + [
            r(OTHER, "כנופית ברמינגהאם", "Birmingham Gang", 2019)]       # same skeleton, another show
        out = season.find_season(USER_HE, 1)
        self.assertEqual(out["status"], "AMBIGUOUS_SHOW")
        self.assertEqual({c["tmdb_id"] for c in out["candidates"]}, {PEAKY, OTHER})
        self.assertEqual(self.w.season_requests, [])

    def test_no_tmdb_credential_keeps_old_behaviour(self):
        os.environ.pop("TMDB_READ_TOKEN")
        out = season.find_season(USER_HE, 1)
        self.assertEqual(self.searches(), [])
        self.assertIn("show_not_identified", out["notes"])

    def test_tmdb_search_error_is_a_note_not_a_crash(self):
        self.w.tmdb_status = 500
        out = season.find_season(USER_HE, 1)
        self.assertIn("tmdb_search_http_500", out["notes"])
        self.assertFalse(any(TS.CANARY_V4 in n for n in out["notes"]))

    def test_skeleton(self):
        self.assertEqual(src.hebrew_skeleton(USER_HE), src.hebrew_skeleton(TMDB_HE))
        self.assertNotEqual(src.hebrew_skeleton("כנופיית המאיה"), src.hebrew_skeleton(TMDB_HE))
        self.assertEqual(src.hebrew_skeleton(EN), "")

    def test_tool_schema_documents_identification_only(self):
        from command_center.mcp_tools import season as tool
        seen = {}

        class FakeMCP:
            def tool(self):
                def deco(fn):
                    seen[fn.__name__] = fn
                    return fn
                return deco
        tool.register(FakeMCP(), client=None)
        fn = seen["media_find_season"]
        params = inspect.signature(fn).parameters
        self.assertIn("title_en", params)
        self.assertIn("tmdb_id", params)
        doc = " ".join(fn.__doc__.split())
        self.assertIn("ONLY to identify the show", doc)
        skill = (TS.REPO / "home-agent" / "hermes" / "skills" / "media" / "searchgram-download" / "SKILL.md").read_text()
        self.assertIn("version: 0.5.0", skill)
        self.assertIn("ALWAYS also pass `title_en`", skill)


if __name__ == "__main__":
    unittest.main()
