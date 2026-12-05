"""Season finder (command_center.season + season_sources): episode-list source order (TMDb primary when a key is
set, by Jellyfin provider id; Jellyfin library; TVmaze strictly by ids; name search -> candidates only), statuses,
queueing (idempotent, cross-page, packs refused without allow_pack, skip already-have), failures and secret
hygiene. Offline: recorded TMDb/TVmaze JSON (auth stripped), synthetic Jellyfin JSON, and the real telegram-browser
ranking (app/season_parse.py) over the synthetic SearchGram pages. Credentials are canaries, never real."""
import collections
import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.parse
from pathlib import Path

os.environ.setdefault("COMMAND_CENTER_TOKEN", "test")
HERE = Path(__file__).resolve().parents[1]
REPO = HERE.parents[1]
FIX = HERE / "tests" / "fixtures" / "season"
TGB_FIX = REPO / "telegram-browser" / "tests" / "fixtures" / "season" / "searchgram_pages.json"
sys.path.insert(0, str(HERE))
if "command_center.database" not in sys.modules:
    fake_db = types.ModuleType("command_center.database")
    fake_db.connection = sqlite3.connect(":memory:", check_same_thread=False)
    fake_db.approval_lock = threading.Lock()
    sys.modules["command_center.database"] = fake_db
_db = sys.modules["command_center.database"]
if not hasattr(_db, "approval_lock"):
    _db.approval_lock = threading.Lock()
_db.connection.execute("CREATE TABLE IF NOT EXISTS searchgram_sessions (id TEXT PRIMARY KEY, query TEXT NOT NULL, "
                       "page_json TEXT NOT NULL, created INTEGER NOT NULL)")
_db.connection.execute("CREATE TABLE IF NOT EXISTS approvals (id TEXT PRIMARY KEY, action TEXT NOT NULL, "
                       "payload TEXT NOT NULL, status TEXT NOT NULL, created INTEGER NOT NULL)")
from command_center import jellyfin, searchgram, season, season_card, season_sources as src  # noqa: E402
import importlib.util  # noqa: E402

# Real approvals.create bound to this test's database, whatever other test modules stubbed in sys.modules.
_ap_src = (HERE / "command_center" / "approvals.py").read_text().replace(
    "from .database import approval_lock, connection", "approval_lock, connection = _db.approval_lock, _db.connection")
REAL_APPROVALS = types.ModuleType("approvals_for_season_tests")
REAL_APPROVALS._db = _db
exec(compile(_ap_src, "approvals.py", "exec"), REAL_APPROVALS.__dict__)

_spec = importlib.util.spec_from_file_location(  # telegram-browser's pure ranking module (no Telegram imports)
    "tgb_season_parse", REPO / "telegram-browser" / "app" / "season_parse.py")
season_parse = importlib.util.module_from_spec(_spec)
sys.modules["tgb_season_parse"] = season_parse
_spec.loader.exec_module(season_parse)

CANARY_V4 = "eyJcanaryV4TokenNotReal." + "A" * 40
CANARY_V3 = "c0ffee" * 5 + "ab"          # 32 chars, v3-shaped, fake


def fx(name):
    return json.loads((FIX / name).read_text())


TMDB = {"/tv/71446": "tmdb_tv_71446_he.json", "/tv/71446/season/1": "tmdb_tv_71446_season_1.json",
        "/tv/100088": "tmdb_tv_100088_he.json", "/tv/100088/season/2": "tmdb_tv_100088_season_2.json"}
TVMAZE = {("/lookup/shows", "imdb=tt3581920"): "tvmaze_lookup_imdb_tt3581920.json",
          ("/lookup/shows", "thetvdb=327417"): "tvmaze_lookup_thetvdb_327417.json",
          ("/shows/46562/seasons", ""): "tvmaze_shows_46562_seasons.json",
          ("/shows/27436/seasons", ""): "tvmaze_shows_27436_seasons.json",
          ("/seasons/148200/episodes", ""): "tvmaze_seasons_148200_episodes.json",
          ("/seasons/184287/episodes", ""): "tvmaze_seasons_184287_episodes.json",
          ("/seasons/66312/episodes", ""): None,
          ("/search/shows", "q=money+heist"): "tvmaze_search_money_heist.json",
          ("/search/shows", "q=the+office"): "tvmaze_search_the_office.json",
          ("/search/shows", "q=%d7%91%d7%99%d7%aa+%d7%94%d7%a0%d7%99%d7%99%d7%a8"):
              "tvmaze_search_hebrew_money_heist.json"}


def tlou_pages(season_no=2):
    q = f"The Last of Us S{season_no:02d}"
    items = [{"title": f"The.Last.of.Us.S0{season_no}E0{e}.720p.WEB-DL", "size": f"{900 + e} MB",
              "callback_data": f"dl_tlou{e}", "message_id": 8001, "page": 1 + (e > 4),
              "page_callback": f"search#{q}#{1 + (e > 4)}", "query": q} for e in range(1, 8)]
    return items


def mh_items():
    data = json.loads(TGB_FIX.read_text())
    out = []
    for name in ("full_3_pages", "short_variant"):
        sc = data[name]
        for p in sc["pages"]:
            for it in p["items"]:
                out.append({**it, "message_id": p["message_id"], "page": p["page"], "query": sc["query"],
                            "page_callback": f"search#{sc['query']}#{p['page']}"})
    return out


class World:
    """Fake TMDb / TVmaze / Jellyfin / telegram-browser. Records every outbound request."""

    def __init__(self):
        self.urls, self.headers, self.downloads, self.season_requests = [], [], [], []
        self.jobs = {}
        self.library, self.episodes = {"Items": []}, {"Items": []}
        self.remote = {}
        self.tmdb_status = None
        self.jellyfin_down = False
        self.remote_down = False
        self.browser_items = mh_items()
        self.browser_error = None

    # season_sources._http_json
    def http(self, url, headers=None, timeout=15):
        self.urls.append(url)
        self.headers.append(dict(headers or {}))
        parsed = urllib.parse.urlsplit(url)
        if parsed.netloc == "api.themoviedb.org":
            path = parsed.path[len("/3"):]
            if self.tmdb_status:
                return self.tmdb_status, {"status_message": "Invalid API key"}
            name = TMDB.get(path)
            return (200, fx(name)) if name else (404, fx("tmdb_404.json"))
        if parsed.netloc == "api.tvmaze.com":
            key = (parsed.path, parsed.query.lower() if parsed.path == "/search/shows" else parsed.query)
            if key not in TVMAZE:
                return 404, {"name": "Not Found", "status": 404}
            name = TVMAZE[key]
            return (200, fx(name) if name else [])
        raise AssertionError("unexpected host " + parsed.netloc)

    # jellyfin.get / jellyfin.post_json
    def jf_get(self, path, params):
        if self.jellyfin_down:
            raise urllib.error.URLError("down")
        if path == "/Items":
            term = season_sources_key(params["SearchTerm"])
            return {"Items": [i for i in self.library["Items"] if term in season_sources_key(i["Name"])
                              or term in season_sources_key(i.get("OriginalTitle"))]}
        if path.startswith("/Shows/"):
            return self.episodes
        raise AssertionError(path)

    def jf_post(self, path, payload, timeout=20):
        if self.jellyfin_down or self.remote_down:
            raise urllib.error.URLError("down")
        info = payload["SearchInfo"]
        if info.get("ProviderIds"):
            return self.remote.get(("tmdb", info["ProviderIds"]["Tmdb"]), [])
        return self.remote.get(("name", info["Name"].casefold()), [])

    # searchgram.internal_json
    def internal(self, method, base, path, payload=None, timeout=90):
        if path == "/api/search/season":
            self.season_requests.append(payload)
            if self.browser_error:
                raise self.browser_error
            return season_parse.rank_season(self.browser_items, season=payload["season"], shows=payload["titles"],
                                            episodes=payload["episodes"], have=payload["have"])
        if path == "/api/search/download":
            self.downloads.append(payload)
            mid = 9000 + len(self.downloads)
            self.jobs[mid] = "QUEUED"
            return {"status": "queued", "delivery": {"chat_id": 777, "message_id": mid}}
        if path == "/jobs/status":
            return {"jobs": {str(m): {"status": self.jobs[m]} for m in payload["message_ids"] if m in self.jobs}}
        if path == "/jobs/cancel":
            out = {}
            for m in payload["message_ids"]:
                before = self.jobs.get(m)
                if before == "QUEUED":
                    self.jobs[m] = "CANCELLED"
                out[str(m)] = {"cancelled": before == "QUEUED", "status": self.jobs.get(m)}
            return {"jobs": out}
        if path == "/status":
            return {"queue": 0}
        raise AssertionError(path)


def season_sources_key(value):
    return src.title_key(value)


class SeasonTests(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.saved = (src._http_json, jellyfin.get, jellyfin.post_json, searchgram.internal_json,
                      src.TVMAZE_MIN_INTERVAL, src.today_il)
        src._http_json, jellyfin.get, jellyfin.post_json = self.w.http, self.w.jf_get, self.w.jf_post
        searchgram.internal_json = self.w.internal
        self.saved_approvals = searchgram.approvals, season.approvals
        searchgram.approvals = season.approvals = REAL_APPROVALS
        season.register_actions()                                # season_queue / season_cancel + controls + hold
        season.QUEUE_POLL_SECONDS = 0.01
        src.TVMAZE_MIN_INTERVAL = 0
        import datetime
        src.today_il = lambda: datetime.date(2026, 10, 24)
        for var in ("TMDB_READ_TOKEN", "TMDB_API_KEY", "TMDB_READ_TOKEN_FILE", "TMDB_API_KEY_FILE"):
            os.environ.pop(var, None)
        conn = _db.connection
        for table in ("season_source_cache", "season_sessions", "approvals", "approval_decisions"):
            conn.execute(f"DELETE FROM {table}")
        conn.commit()

    def tearDown(self):
        searchgram.approvals, season.approvals = self.saved_approvals
        (src._http_json, jellyfin.get, jellyfin.post_json, searchgram.internal_json,
         src.TVMAZE_MIN_INTERVAL, src.today_il) = self.saved
        for var in ("TMDB_READ_TOKEN", "TMDB_API_KEY", "TMDB_READ_TOKEN_FILE", "TMDB_API_KEY_FILE"):
            os.environ.pop(var, None)

    def money_heist_library(self, episodes="jellyfin_episodes_files_only.json"):
        self.w.library = fx("jellyfin_library_series.json")
        self.w.episodes = fx(episodes)

    def tlou_remote(self):
        self.w.remote[("name", "the last of us")] = fx("jellyfin_remote_tlou_by_name.json")
        self.w.remote[("tmdb", "100088")] = fx("jellyfin_remote_tlou_by_tmdb.json")
        self.w.browser_items = tlou_pages()

    def wait_deliveries(self, n):
        for _ in range(100):
            if len(self.w.downloads) >= n:
                return
            time.sleep(0.02)
        self.fail(f"expected {n} deliveries, got {len(self.w.downloads)}")

    def approve(self, res, n=None):
        """The user taps approve on the card: the only path that queues (0015)."""
        self.assertEqual(res["status"], "pending_approval")
        outcome = REAL_APPROVALS.decide(res["approval_id"], "approve", via="button", actor="ben")
        self.assertIn(outcome["status"], ("running", "executed"))
        if n is not None:
            self.wait_deliveries(n)
        for _ in range(100):
            if REAL_APPROVALS.get(res["approval_id"])["status"] == "executed":
                break
            time.sleep(0.02)
        time.sleep(0.05)
        return REAL_APPROVALS.get(res["approval_id"])

    # ---------------------------------------------------------------- sources
    def test_tmdb_primary_for_library_series_by_provider_id(self):
        os.environ["TMDB_READ_TOKEN"] = CANARY_V4
        self.money_heist_library()
        out = season.find_season("בית הנייר", 1)
        self.assertEqual(out["episode_source"], "tmdb")
        self.assertEqual(out["episode_count"], 15)
        self.assertEqual(out["have"], [1, 2])
        self.assertIn("jellyfin_has_2_tmdb_says_15", out["notes"])
        self.assertEqual(out["status"], "PARTIAL")
        self.assertEqual(out["missing"], [11, 12, 13, 14, 15])
        self.assertEqual([p["ep"] for p in out["picks"]], list(range(3, 11)))
        self.assertIsNotNone(out["pack"])
        tmdb_urls = [u for u in self.w.urls if "themoviedb" in u]
        self.assertTrue(all("/search/" not in u for u in tmdb_urls))           # by id, never by name
        self.assertTrue(any("/tv/71446/season/1" in u for u in tmdb_urls))
        self.assertTrue(all("api_key" not in u for u in tmdb_urls))
        self.assertTrue(any(h.get("Authorization", "").startswith("Bearer ") for h in self.w.headers))
        self.assertFalse(any("tvmaze" in u for u in self.w.urls))
        # Hebrew titles first, then the English/original names for the SearchGram variants
        titles = self.w.season_requests[0]["titles"]
        self.assertEqual(titles[0], "בית הנייר")
        self.assertIn("Money Heist", titles)

    def test_v3_key_and_file_variants_never_leak(self):
        os.environ["TMDB_API_KEY"] = CANARY_V3
        self.money_heist_library()
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            out = season.find_season("בית הנייר", 1)
        self.assertEqual(out["episode_source"], "tmdb")
        self.assertTrue(any("api_key=" in u for u in self.w.urls if "themoviedb" in u))
        self.assertFalse(any("Authorization" in h for h in self.w.headers))
        dump = "\n".join(map(str, _db.connection.execute("SELECT * FROM season_source_cache"))) + \
               "\n".join(map(str, _db.connection.execute("SELECT * FROM season_sessions")))
        for blob in (json.dumps(out, ensure_ascii=False), dump, stdout.getvalue(), stderr.getvalue()):
            self.assertNotIn(CANARY_V3, blob)
        os.environ.pop("TMDB_API_KEY")
        with tempfile.NamedTemporaryFile("w", delete=False) as handle:
            handle.write(CANARY_V4 + "\n")
        os.environ["TMDB_READ_TOKEN_FILE"] = handle.name
        try:
            self.assertEqual(src.tmdb_auth(), ("bearer", CANARY_V4))
        finally:
            os.unlink(handle.name)
        os.environ["TMDB_READ_TOKEN_FILE"] = "/nonexistent/x"
        self.assertIsNone(src.tmdb_auth())
        os.environ.pop("TMDB_READ_TOKEN_FILE")
        os.environ["TMDB_API_KEY"] = CANARY_V4            # a v4 token in TMDB_API_KEY is sent as Bearer
        self.assertEqual(src.tmdb_auth()[0], "bearer")

    def test_tmdb_errors_never_echo_credentials(self):
        os.environ["TMDB_READ_TOKEN"] = CANARY_V4
        self.w.tmdb_status = 401
        with self.assertRaises(src.SourceError) as ctx:
            src.tmdb_get("/tv/71446")
        self.assertEqual(str(ctx.exception), "tmdb_http_401")
        self.assertNotIn(CANARY_V4, repr(ctx.exception.__dict__))

    def test_no_key_library_with_virtual_episodes_uses_jellyfin_only(self):
        self.money_heist_library("jellyfin_episodes_with_virtual.json")
        out = season.find_season("בית הנייר", 1)
        self.assertEqual(out["episode_source"], "jellyfin_library")
        self.assertEqual(out["episode_count"], 10)
        self.assertEqual(out["status"], "COMPLETE")
        self.assertEqual([p["ep"] for p in out["picks"]], list(range(3, 11)))
        self.assertEqual(out["next_action"], "confirm_then_queue")
        self.assertFalse(any("tvmaze" in u or "themoviedb" in u for u in self.w.urls))

    def test_no_key_files_only_library_cross_checked_by_tvmaze_ids_imdb_then_tvdb(self):
        self.money_heist_library()
        out = season.find_season("בית הנייר", 1)
        self.assertEqual(out["episode_source"], "jellyfin_library+tvmaze")
        self.assertEqual(out["episode_count"], 15)
        self.assertIn("jellyfin_has_2_tvmaze_says_15", out["notes"])
        lookups = [u for u in self.w.urls if "/lookup/shows" in u]
        self.assertEqual(lookups, ["https://api.tvmaze.com/lookup/shows?imdb=tt6468322",
                                   "https://api.tvmaze.com/lookup/shows?thetvdb=327417"])
        self.assertFalse(any("/search/shows" in u for u in self.w.urls))

    def test_not_in_library_tmdb_primary_via_remote_search_id(self):
        os.environ["TMDB_READ_TOKEN"] = CANARY_V4
        self.tlou_remote()
        out = season.find_season("The Last of Us", 2)
        self.assertEqual((out["episode_source"], out["episode_count"], out["status"]), ("tmdb", 7, "COMPLETE"))
        self.assertEqual(out["show"]["tmdb_id"], 100088)
        self.assertFalse(out["show"]["in_library"])
        self.assertIn("האחרונים מבינינו", self.w.season_requests[0]["titles"])    # Hebrew name from TMDb first

    def test_not_in_library_no_key_tvmaze_by_imdb_from_remote_search(self):
        self.tlou_remote()
        out = season.find_season("The Last of Us", 2, search_english=True)
        self.assertEqual((out["episode_source"], out["episode_count"], out["status"]), ("tvmaze", 7, "COMPLETE"))
        self.assertEqual(out["show"]["tvmaze_id"], 46562)
        self.assertIn("https://api.tvmaze.com/lookup/shows?imdb=tt3581920", self.w.urls)
        self.assertFalse(any("/search/shows" in u for u in self.w.urls))

    def test_tmdb_failure_falls_back_to_tvmaze(self):
        os.environ["TMDB_READ_TOKEN"] = CANARY_V4
        self.w.tmdb_status = 503
        self.tlou_remote()
        out = season.find_season("The Last of Us", 2)
        self.assertEqual(out["episode_source"], "tvmaze")
        self.assertIn("tmdb_http_503", out["notes"])

    def test_unaired_announced_season(self):
        os.environ["TMDB_READ_TOKEN"] = CANARY_V4       # TMDb has no season 3 (404) -> TVmaze: episodeOrder null
        self.tlou_remote()
        out = season.find_season("The Last of Us", 3)
        self.assertEqual(out["status"], "NOT_AIRED")
        self.assertEqual(out["next_action"], "tell_not_aired")
        self.assertIsNone(out["episode_count"])
        self.assertIn("tmdb_season_not_found", out["notes"])
        self.assertEqual(self.w.season_requests, [])              # no SearchGram scan for an unaired season

    def test_partly_aired_season_lists_unaired(self):
        self.tlou_remote()
        import datetime
        src.today_il = lambda: datetime.date(2025, 4, 30)          # E1-E3 aired, E4-E7 announced
        out = season.find_season("The Last of Us", 2, search_english=True)   # no TMDb: no Hebrew title
        self.assertEqual(out["unaired"], [4, 5, 6, 7])
        self.assertEqual([p["ep"] for p in out["picks"]], [1, 2, 3])
        self.assertEqual(out["status"], "COMPLETE")

    def test_ambiguous_show_returns_candidates_without_searching(self):
        self.w.remote[("name", "the office")] = fx("jellyfin_remote_the_office.json")
        out = season.find_season("The Office", 2)
        self.assertEqual(out["status"], "AMBIGUOUS_SHOW")
        self.assertEqual({c["tmdb_id"] for c in out["candidates"]}, {2316, 2996, 250000})
        self.assertEqual(self.w.season_requests, [])
        out = season.find_season("The Office", 2, year=2005)
        self.assertEqual(out["show"]["tmdb_id"], 2316)

    def test_no_ids_name_search_is_last_resort_and_never_auto_picks(self):
        self.w.jellyfin_down = True
        out = season.find_season("Money Heist", 1)
        self.assertEqual(out["status"], "AMBIGUOUS_SHOW")
        self.assertIn("identified_by_name_only", out["notes"])
        self.assertEqual(out["candidates"][0]["tvmaze_id"], 59307)      # TVmaze's first hit is the Korea remake
        self.assertEqual(out["candidates"][1]["name"], "La Casa de Papel")
        self.assertEqual(self.w.season_requests, [])

    def test_unknown_episode_list_still_returns_best_candidates(self):
        self.w.jellyfin_down = True                                  # Hebrew-only title: TVmaze search finds nothing
        out = season.find_season("בית הנייר", 1)
        self.assertEqual(out["status"], "UNKNOWN_EPISODE_LIST")
        self.assertEqual(out["next_action"], "ask_episode_count")
        self.assertIn(10, out["observed"])
        self.assertIsNone(self.w.season_requests[0]["episodes"])
        self.assertIn("show_not_identified", out["notes"])

    def test_already_have(self):
        self.money_heist_library("jellyfin_episodes_all_have_multi.json")   # E1 + a two-episode file E2-E3
        self.w.library["Items"][0]["ProviderIds"] = {}                  # no ids: no TVmaze cross-check possible
        out = season.find_season("בית הנייר", 1)
        self.assertEqual(out["have"], [1, 2, 3])
        self.assertEqual(out["status"], "ALREADY_HAVE")

    def test_search_failed(self):
        self.money_heist_library("jellyfin_episodes_with_virtual.json")
        self.w.browser_error = urllib.error.HTTPError("u", 502, "bad", {}, None)
        out = season.find_season("בית הנייר", 1)
        self.assertEqual((out["status"], out["next_action"]), ("SEARCH_FAILED", "tell_search_failed"))

    def test_session_reuse_and_validation(self):
        self.money_heist_library("jellyfin_episodes_with_virtual.json")
        first = season.find_season("בית הנייר", 1)
        again = season.find_season("בית הנייר", 1)
        self.assertTrue(again.get("reused"))
        self.assertEqual(first["search_id"], again["search_id"])
        self.assertEqual(len(self.w.season_requests), 1)
        self.assertNotEqual(season.find_season("בית הנייר", 1, refresh=True)["search_id"], first["search_id"])
        for bad in ({"season": "1"}, {"season": True}, {"season": 1, "tmdb_id": "x"}):
            with self.assertRaises(ValueError):
                season.find_season("x", **bad)
        with self.assertRaises(ValueError):
            season.find_season("   ", 1)

    # ---------------------------------------------------------------- queueing
    def found(self):
        self.money_heist_library("jellyfin_episodes_with_virtual.json")
        return season.find_season("בית הנייר", 1)

    def test_queue_all_idempotent_and_cross_page(self):
        out = self.found()
        res = season_card.propose(out["search_id"])
        n = len({p["id"] for p in out["picks"]})                 # E7-E8 share one two-episode file
        self.assertEqual(len(res["selection"]["candidate_ids"]), n)
        time.sleep(0.1)
        self.assertEqual(self.w.downloads, [])                    # 0015: a proposal only
        view = self.approve(res, n)
        self.assertIn("נכנסו להורדה", view["result_text"])
        pages = {d["page_callback"].rsplit("#", 1)[1] for d in self.w.downloads}
        self.assertTrue({"1", "2"} <= pages)                       # page-1 items queued after paging to page 2
        self.assertTrue(all(d["query"] and d["message_id"] and d["title"] for d in self.w.downloads))
        again = season_card.propose(out["search_id"])
        self.assertEqual(again["status"], "no_change")
        time.sleep(0.1)
        self.assertEqual(len(self.w.downloads), n)
        rows = _db.connection.execute("SELECT action,status FROM approvals").fetchall()
        self.assertEqual(sorted(r[0] for r in rows).count("searchgram_download"), n)
        self.assertEqual([r for r in rows if r[0] == "season_queue"], [("season_queue", "executed")])
        audit = next(iter(season._load(out["search_id"])["queued"].values()))
        status = searchgram.delivery_status(audit)                  # existing follow-up path works unchanged
        self.assertIn(status["delivery"]["status"], ("processing", "executed"))

    def test_delivery_order_is_page_descending_per_message(self):
        out = self.found()
        self.approve(season_card.propose(out["search_id"]), len({p["id"] for p in out["picks"]}))
        seq = [(d["message_id"], int(d["page_callback"].rsplit("#", 1)[1])) for d in self.w.downloads]
        self.assertEqual(seq, sorted(seq, key=lambda x: (x[0], -x[1])))   # one ⬅️ step per page change

    def test_pack_only_with_allow_pack(self):
        out = self.found()
        pack_id = out["pack"]["id"]
        self.assertNotIn(pack_id, {p["id"] for p in out["picks"]})
        with self.assertRaises(ValueError):
            season_card.propose(out["search_id"], allow_pack="true")
        with self.assertRaises(ValueError):                          # never via overrides
            season_card.propose(out["search_id"], overrides={"1": pack_id})
        self.assertEqual(self.w.downloads, [])
        res = season_card.propose(out["search_id"], allow_pack=True)
        self.assertEqual(res["selection"]["candidate_ids"], [pack_id])
        self.approve(res, 1)

    def test_queue_subset_and_errors(self):
        out = self.found()
        res = season_card.propose(out["search_id"], episodes=[3, 4])
        self.assertEqual(res["selection"]["episodes"], [3, 4])
        for bad in ({"episodes": [11]}, {"overrides": {"3": "c999"}}, {"preset": "4k"}, {"res": 480},
                    {"include_extras": "yes"}):
            with self.assertRaises(ValueError):
                season_card.propose(out["search_id"], **bad)
        with self.assertRaises(ValueError):
            season_card.propose("nope")
        alts = season.season_candidates(out["search_id"], 3)
        self.assertEqual(alts["candidates"][0]["id"], alts["pick"])

    def test_session_expiry(self):
        out = self.found()
        _db.connection.execute("UPDATE season_sessions SET created=created-1000")
        with self.assertRaises(ValueError) as ctx:
            season_card.propose(out["search_id"])
        self.assertIn("expired", str(ctx.exception))

    def test_old_queue_tool_refuses_with_guidance(self):
        out = self.found()
        with self.assertRaises(ValueError) as ctx:
            season.queue_season_candidates(out["search_id"], use_default_picks=True)
        self.assertIn("season_propose_queue", str(ctx.exception))
        self.assertEqual(_db.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0], 0)

    def test_legacy_single_result_queue_unchanged(self):
        searchgram.save_session("legacy1", {"query": "q", "message_id": 5, "page": 1, "items": [
            {"title": "t", "size": "1 GB", "callback_data": "dl_a"}]})
        res = searchgram.queue_result("legacy1", 1)
        self.wait_deliveries(1)
        self.assertEqual(self.w.downloads[0], {"message_id": 5, "callback_data": "dl_a"})   # no page fields
        self.assertEqual(res["status"], "processing")

    # ---------------------------------------------------------------- registration
    def test_mcp_tools_and_routes(self):
        from command_center.mcp_tools import searchgram as mcp_searchgram
        from command_center.mcp_tools import season as mcp_season
        tools, calls = {}, []

        class FakeMCP:
            def tool(self):
                def deco(fn):
                    tools[fn.__name__] = fn
                    return fn
                return deco

        class FakeClient:
            def request(self, method, path, payload=None, timeout=30):
                calls.append((method, path, payload, timeout))
                return {}
        mcp_searchgram.register(FakeMCP(), FakeClient())        # season tools ride on the SearchGram module
        self.assertTrue({"media_find_season", "season_propose_queue", "media_season_manifest",
                         "searchgram_search", "queue_searchgram_result"} <= set(tools))
        tools.clear()
        mcp_season.register(FakeMCP(), FakeClient())
        self.assertEqual(set(tools), {"media_find_season", "season_propose_queue", "media_season_manifest",
                                      "media_season_candidates", "media_season_status", "season_hold",
                                      "season_cancel"})
        self.assertNotIn("queue_season_candidates", tools)              # Hermes has no tool that queues
        tools["media_find_season"]("x", 1)
        tools["season_propose_queue"]("sid")
        self.assertEqual(calls[0][1], "/media/find-season")
        self.assertGreater(calls[0][3], season.SEARCH_TIMEOUT)          # MCP waits longer than the scan
        self.assertEqual(calls[1][1], "/media/season-propose")
        self.assertEqual(calls[1][2]["allow_pack"], False)
        tools["season_cancel"]("sid")
        self.assertIs(calls[2][2]["dry_run"], True)
        routes = {}

        class FakeRouter:
            def post(self, path, handler, status=200):
                routes[path] = status

            def get(self, path, handler, status=200):
                routes[path] = status
        season.register_routes(FakeRouter())
        self.assertEqual(set(routes), {"/v1/media/find-season", "/v1/media/queue-season", "/v1/media/season-propose",
                                       "/v1/media/season-manifest", "/v1/media/season-candidates",
                                       "/v1/media/season-status", "/v1/media/season-hold",
                                       "/v1/media/season-cancel", "/v1/media/season-card"})
        routes.clear()
        searchgram.register_routes(FakeRouter())                 # the API wires them through searchgram
        self.assertIn("/v1/media/find-season", routes)
        self.assertIn("/v1/searchgram/search", routes)


class Season0014Tests(unittest.TestCase):
    """0014: NO_SUCH_SEASON (TMDb authoritative only), COMPLETE_WITH_EXTRAS, quality summary, force_scan."""
    setUp, tearDown = SeasonTests.setUp, SeasonTests.tearDown
    tlou_remote, money_heist_library, wait_deliveries = (SeasonTests.tlou_remote, SeasonTests.money_heist_library,
                                                         SeasonTests.wait_deliveries)
    approve = SeasonTests.approve

    def test_no_such_season_returns_immediately_without_scan(self):
        os.environ["TMDB_READ_TOKEN"] = CANARY_V4
        self.tlou_remote()
        out = season.find_season("The Last of Us", 5)            # TMDb lists seasons 1-2; /season/5 is 404
        self.assertEqual((out["status"], out["next_action"]), ("NO_SUCH_SEASON", "tell_no_such_season"))
        self.assertEqual(out["seasons_available"], [1, 2])
        self.assertIn("tmdb_season_not_found", out["notes"])
        self.assertEqual(self.w.season_requests, [])              # no SearchGram scan at all
        self.assertNotIn("search_id", out)

    def test_force_scan_overrides_no_such_season(self):
        os.environ["TMDB_READ_TOKEN"] = CANARY_V4
        self.tlou_remote()
        out = season.find_season("The Last of Us", 5, force_scan=True)
        self.assertEqual(len(self.w.season_requests), 1)
        self.assertIsNone(self.w.season_requests[0]["episodes"])
        self.assertIn("force_scan_despite_tmdb", out["notes"])
        self.assertIn(out["status"], ("NOT_FOUND", "UNKNOWN_EPISODE_LIST"))
        with self.assertRaises(ValueError):
            season.find_season("The Last of Us", 5, force_scan="yes")

    def test_tmdb_error_or_no_credential_is_never_no_such_season(self):
        os.environ["TMDB_READ_TOKEN"] = CANARY_V4
        self.w.tmdb_status = 503                                  # an HTTP error is not "not found"
        self.tlou_remote()
        out = season.find_season("The Last of Us", 5, search_english=True)
        self.assertNotEqual(out["status"], "NO_SUCH_SEASON")
        self.assertEqual(len(self.w.season_requests), 1)          # 0012 fallback behaviour: it still scans
        os.environ.pop("TMDB_READ_TOKEN")
        self.w.tmdb_status = None
        out = season.find_season("The Last of Us", 5, refresh=True, search_english=True)
        self.assertNotEqual(out["status"], "NO_SUCH_SEASON")
        self.assertEqual(len(self.w.season_requests), 2)

    def test_network_error_is_not_not_found(self):
        os.environ["TMDB_READ_TOKEN"] = CANARY_V4
        self.tlou_remote()
        real = self.w.http

        def flaky(url, headers=None, timeout=15):
            if "/season/5" in url:
                raise src.SourceError("network")
            return real(url, headers, timeout)
        src._http_json = flaky
        out = season.find_season("The Last of Us", 5)
        self.assertNotEqual(out["status"], "NO_SUCH_SEASON")
        self.assertIn("network", out["notes"])

    def test_other_sources_win_over_tmdb_absence(self):
        os.environ["TMDB_READ_TOKEN"] = CANARY_V4
        self.tlou_remote()
        out = season.find_season("The Last of Us", 3)            # TMDb 404, TVmaze knows the season (unaired)
        self.assertEqual(out["status"], "NOT_AIRED")
        self.money_heist_library()                               # library files for the season: never NO_SUCH
        out = season.find_season("בית הנייר", 9)
        self.assertNotEqual(out["status"], "NO_SUCH_SEASON")

    def _tlou_with_extras(self):
        self.tlou_remote()
        q = "The Last of Us S02"
        self.w.browser_items += [{"title": f"The.Last.of.Us.S02E0{e}.720p.WEB-DL", "size": "905 MB",
                                  "callback_data": f"dl_tlou{e}", "message_id": 8001, "page": 2,
                                  "page_callback": f"search#{q}#2", "query": q} for e in (8, 9)]

    def test_complete_with_extras_is_backward_compatible_and_not_queued(self):
        os.environ["TMDB_READ_TOKEN"] = CANARY_V4
        self._tlou_with_extras()
        out = season.find_season("The Last of Us", 2)
        self.assertEqual(out["status"], "COMPLETE_WITH_EXTRAS")
        self.assertTrue(out["complete"])
        self.assertEqual(out["next_action"], "confirm_then_queue")       # same action as COMPLETE
        self.assertEqual([x["ep"] for x in out["extras"]], [8, 9])
        self.assertIn("extras: 8–9", out["instruction"])
        self.assertEqual([p["ep"] for p in out["picks"]], list(range(1, 8)))
        self.assertIn("קבצים נוספים מעבר לרשימה: 8–9", out["quality"]["line_he"])
        res = season_card.propose(out["search_id"])
        self.assertEqual(len(res["selection"]["candidate_ids"]), 7)       # extras not queued
        self.approve(res, 7)
        res = season_card.propose(out["search_id"], include_extras=True)  # only when asked explicitly
        self.assertEqual(len(res["selection"]["candidate_ids"]), 2)       # the 7 are already queued
        self.approve(res, 9)
        time.sleep(0.1)                                                  # let the delivery thread finish

    def test_plain_complete_unchanged(self):
        os.environ["TMDB_READ_TOKEN"] = CANARY_V4
        self.tlou_remote()
        out = season.find_season("The Last of Us", 2)
        self.assertEqual((out["status"], out["next_action"]), ("COMPLETE", "confirm_then_queue"))
        self.assertTrue(out["complete"])
        self.assertNotIn("extras", out)

    def test_unaired_listed_episodes_are_not_extras(self):
        self.tlou_remote()
        import datetime
        src.today_il = lambda: datetime.date(2025, 4, 30)                # E4-E7 listed but not aired
        out = season.find_season("The Last of Us", 2, search_english=True)
        self.assertEqual(out["status"], "COMPLETE")
        self.assertNotIn("extras", out)

    def test_quality_summary(self):
        os.environ["TMDB_READ_TOKEN"] = CANARY_V4
        self.tlou_remote()
        q = season.find_season("The Last of Us", 2)["quality"]
        self.assertEqual(q["res_mix"], {"720p": 7})
        self.assertEqual((q["episodes_found"], q["episodes_total"], q["heb_subs"]), (7, 7, "0/7"))
        self.assertEqual(q["missing"], [])
        self.assertTrue(q["line_he"].startswith("7/7 פרקים · 6.2GB · 720p×7"))
        self.money_heist_library()
        self.w.browser_items = mh_items()
        out = season.find_season("בית הנייר", 1)                         # PARTIAL: 11-15 missing
        q = out["quality"]
        self.assertEqual(q["missing"], [11, 12, 13, 14, 15])
        self.assertIn("חסרים: 11–15", q["line_he"])
        self.assertIn("כתוביות עברית", q["line_he"])
        self.assertLess(len(q["line_he"]), 200)                            # compact

    def test_quality_helpers(self):
        self.assertEqual(season._ep_ranges([1, 2, 3, 5, 7, 8]), "1–3, 5, 7–8")
        cands = {"a": {"id": "a", "res": None, "size_mb": 250, "mb_per_min": 4.3, "heb": True, "group": None,
                       "tier": "low", "likely_sd": True}}
        q = season._quality([{"ep": 1, "id": "a"}], cands, [], [], hebrew_original=True)
        self.assertIn("כנראה SD", q["line_he"])
        self.assertIn("דובר עברית", q["line_he"])
        self.assertNotIn("כתוביות", q["line_he"])

    def test_mcp_and_route_pass_force_scan(self):
        from command_center.mcp_tools import season as mcp_season
        tools, calls = {}, []

        class FakeMCP:
            def tool(self):
                def deco(fn):
                    tools[fn.__name__] = fn
                    return fn
                return deco

        class FakeClient:
            def request(self, method, path, payload=None, timeout=30):
                calls.append(payload)
                return {}
        mcp_season.register(FakeMCP(), FakeClient())
        tools["media_find_season"]("x", 1)
        tools["media_find_season"]("x", 1, force_scan=True)
        self.assertEqual([c["force_scan"] for c in calls], [False, True])
        handlers = {}

        class FakeRouter:
            def post(self, path, handler, status=200):
                handlers[path] = handler
        season.register_routes(FakeRouter())
        seen = {}
        saved = season.find_season
        season.find_season = lambda *a: seen.setdefault("args", a)
        try:
            handlers["/v1/media/find-season"]({"title": "x", "season": 1, "force_scan": True}, {})
        finally:
            season.find_season = saved
        self.assertEqual(seen["args"][-2:], (True, False))         # force_scan, search_english


class Season0015Tests(unittest.TestCase):
    """0015 consent (button only), frozen files, presets, hold + cancel card, one-call status."""
    setUp, tearDown = SeasonTests.setUp, SeasonTests.tearDown
    money_heist_library, wait_deliveries, approve, found = (SeasonTests.money_heist_library,
                                                            SeasonTests.wait_deliveries, SeasonTests.approve,
                                                            SeasonTests.found)

    def test_text_reply_can_never_approve_a_season_card(self):
        out = self.found()
        res = season_card.propose(out["search_id"])
        r = REAL_APPROVALS.decide(res["approval_id"], "approve", via="chat", actor="ben")
        self.assertEqual((r["status"], r.get("refused")), ("pending", "button_only"))
        self.assertEqual(REAL_APPROVALS.get(res["approval_id"])["status"], "pending")
        time.sleep(0.1)
        self.assertEqual(self.w.downloads, [])
        self.assertEqual(REAL_APPROVALS.decide(res["approval_id"], "deny", via="chat")["status"], "denied")  # Ben

    def test_proposal_never_queues_and_deny_or_expiry_queues_nothing(self):
        out = self.found()
        res = season_card.propose(out["search_id"])
        self.assertIn(f"[[CC_APPROVAL:{res['approval_id']}]]", res["instruction"])
        view = REAL_APPROVALS.get(res["approval_id"])
        self.assertTrue(view["button_only"])
        self.assertEqual(view["keyboard"][0][0]["data"], f"cc:a:{res['approval_id']}")
        self.assertEqual(REAL_APPROVALS.decide(res["approval_id"], "deny")["status"], "denied")
        res2 = season_card.propose(out["search_id"])
        _db.connection.execute("UPDATE approvals SET created=created-1000 WHERE id=?", (res2["approval_id"],))
        self.assertEqual(REAL_APPROVALS.decide(res2["approval_id"], "approve")["status"], "expired")
        time.sleep(0.15)
        self.assertEqual(self.w.downloads, [])

    def test_same_selection_returns_the_same_card_and_a_change_supersedes(self):
        out = self.found()
        sid = out["search_id"]
        a = season_card.propose(sid)
        self.assertEqual(season_card.propose(sid)["approval_id"], a["approval_id"])     # idempotent re-render
        eps = sorted(int(e) for e in season._load(sid)["picks"])
        b = season_card.propose(sid, episodes=eps[:3])
        self.assertNotEqual(b["approval_id"], a["approval_id"])
        self.assertEqual(b["supersedes"], a["approval_id"])
        self.assertEqual(REAL_APPROVALS.get(a["approval_id"])["status"], "superseded")
        r = REAL_APPROVALS.decide(a["approval_id"], "approve", via="button")
        self.assertTrue(r["already_decided"])
        self.approve(b, 3)
        time.sleep(0.1)
        self.assertEqual(len(self.w.downloads), 3)                  # exactly the frozen files of card b

    def test_override_queues_exactly_the_chosen_file(self):
        out = self.found()
        sid = out["search_id"]
        data = season._load(sid)
        ep, other = next((int(e), c) for e in sorted(data["picks"], key=int)
                         for c in season_card.ep_cands(data, int(e), data["picks"][e])
                         if c["id"] != data["picks"][e] and c.get("kind") == "episode")
        res = season_card.propose(sid, overrides={str(ep): other["id"]})
        self.assertIn(other["id"], res["selection"]["candidate_ids"])
        self.assertNotIn(data["picks"][str(ep)], res["selection"]["candidate_ids"])
        self.approve(res, len(res["selection"]["candidate_ids"]))
        sent = {d["callback_data"] for d in self.w.downloads}
        self.assertIn(other["callback_data"], sent)
        self.assertNotIn(data["candidates"][data["picks"][str(ep)]]["callback_data"], sent)

    def test_double_tap_is_idempotent(self):
        out = self.found()
        a = season_card.propose(out["search_id"])
        n = len(a["selection"]["candidate_ids"])
        self.approve(a, n)
        again = REAL_APPROVALS.decide(a["approval_id"], "approve", via="button")
        self.assertTrue(again["already_decided"])
        time.sleep(0.1)
        self.assertEqual(len(self.w.downloads), n)

    def test_hold_then_cancel_card_then_button_cancels_not_started(self):
        out = self.found()
        sid = out["search_id"]
        gate = threading.Event()
        real = self.w.internal

        def slow(method, base, path, payload=None, timeout=90):
            if path == "/api/search/download":
                gate.wait(3)                                          # deliveries are serialized: 1 in flight
            return real(method, base, path, payload, timeout)
        searchgram.internal_json = slow
        res = season_card.propose(sid)
        n = len(res["selection"]["candidate_ids"])
        REAL_APPROVALS.decide(res["approval_id"], "approve", via="button", actor="ben")
        for _ in range(100):
            st = season.season_status(sid)
            if st["total"] == n and st["counts"].get("in_delivery") == 1:
                break
            time.sleep(0.02)
        self.assertEqual(st["counts"].get("waiting"), n - 1)
        held = season_card.hold(sid)
        self.assertTrue(held["held"])
        self.assertEqual(season.season_status(sid)["counts"].get("held"), n - 1)
        card = season_card.season_cancel(sid)                         # the LLM path: a card, nothing cancelled
        self.assertEqual(card["counts"].get("not_started"), n - 1)
        self.assertEqual(card["counts"].get("running"), 1)
        self.assertIn("עצרתי", card["card_he"])
        self.assertEqual(season.season_status(sid)["counts"].get("cancelled"), None)
        with self.assertRaises(ValueError):
            season_card.season_cancel(sid, dry_run=False)            # executing is button-only
        gate.set()
        time.sleep(0.3)
        self.assertEqual(len(self.w.downloads), 1)                   # held: nothing new reached SearchGram
        resp = season_card.handle_callback(sid, season._load_any(sid)["draft"]["v"], "K", "n", actor="ben")
        self.assertIn("בוטלו", resp["text"])
        self.assertEqual(resp["resolved"][0]["status"], "executed")
        st = season.season_status(sid)
        # the one in flight reached the downloader as QUEUED (= not started) before K: cancelled there as well
        self.assertEqual(st["counts"].get("cancelled"), n)
        self.assertEqual(set(self.w.jobs.values()), {"CANCELLED"})
        time.sleep(0.2)
        self.assertEqual(len(self.w.downloads), 1)                   # cancelled ones never reach SearchGram
        requeue = resp["keyboard"][0][0]["data"]
        self.assertTrue(requeue.endswith(":Q"))
        q = season_card.handle_callback(sid, 0, "Q", actor="ben")    # a NEW card, nothing queued
        self.assertTrue(q["attach"])
        time.sleep(0.1)
        self.assertEqual(len(self.w.downloads), 1)

    def test_resume_releases_held_deliveries(self):
        out = self.found()
        sid = out["search_id"]
        season_card.hold(sid)                                         # held before approve: approve resumes
        res = season_card.propose(sid)
        n = len(res["selection"]["candidate_ids"])
        self.approve(res, n)
        self.assertFalse(season._load_any(sid).get("held"))

    def test_cancel_never_touches_running_or_finished_downloads(self):
        out = self.found()
        sid = out["search_id"]
        res = season_card.propose(sid)
        n = len(res["selection"]["candidate_ids"])
        self.approve(res, n)
        time.sleep(0.2)
        mids = sorted(self.w.jobs)
        self.w.jobs[mids[0]] = "DOWNLOADING"
        self.w.jobs[mids[1]] = "AVAILABLE"
        season_card.season_cancel(sid)
        r = season_card.execute_cancel(sid)
        self.assertEqual(r["cancelled"], n - 2)
        self.assertEqual(self.w.jobs[mids[0]], "DOWNLOADING")
        self.assertEqual(self.w.jobs[mids[1]], "AVAILABLE")

    def test_needs_hebrew_title_without_search_english(self):
        os.environ["TMDB_READ_TOKEN"] = CANARY_V4
        self.w.remote[("name", "the last of us")] = fx("jellyfin_remote_tlou_by_name.json")
        self.w.remote[("tmdb", "100088")] = fx("jellyfin_remote_tlou_by_tmdb.json")
        self.w.browser_items = tlou_pages()
        out = season.find_season("The Last of Us", 2)
        if out["status"] == "NEEDS_HEBREW_TITLE":                    # TMDb fixture without a Hebrew name
            self.assertEqual(out["next_action"], "ask_hebrew_title")
            self.assertEqual(self.w.season_requests, [])
        else:                                                         # TMDb gave a Hebrew name: Hebrew-only scan
            self.assertNotIn("search_english", self.w.season_requests[0])
        out = season.find_season("The Last of Us", 2, search_english=True, refresh=True)
        self.assertEqual(self.w.season_requests[-1].get("search_english"), True)
        self.assertEqual(out["search_language"], "he+en")


if __name__ == "__main__":
    unittest.main()
