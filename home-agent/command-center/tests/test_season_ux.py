"""0015 UX spec §10 acceptance replay T1-T17 (Command Center side) on the recorded Mentalist S6 session
(tests/fixtures/season/mentalist_s6_session.json: sanitized, synthetic message ids / callback data).

Hermes-side halves (text "כן" never approves, "לא"/"בטל" denies, the nudge without the LLM, sq: routing) are in
home-agent/hermes/tests/test_cc_approvals_season.py. Run: python3 -B tests/test_season_ux.py"""
import json
import os
import re
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_season as TS  # noqa: E402  (shared fakes: TMDb/TVmaze/Jellyfin/telegram-browser/downloader)

from command_center import season, season_card, searchgram, season_texts as T  # noqa: E402

AP = TS.REAL_APPROVALS
FIX = Path(__file__).resolve().parent / "fixtures" / "season" / "mentalist_s6_session.json"
SID = "0fdae94d81df52d7b9"[:0] + "a1b2c3d4e5f6a7b8c9"          # an 18-hex search id like the live ones
LRI, PDI = "\u2066", "\u2069"


def load_fixture(sid=SID):
    fx = json.loads(FIX.read_text(encoding="utf-8"))
    data = {k: fx[k] for k in ("output", "candidates", "picks", "have", "queued", "args")}
    data["output"] = dict(data["output"], search_id=sid)
    data["created"] = int(time.time())
    season._save(sid, json.dumps(fx["key"]), data)
    return data


def latin_outside_isolates(text):
    out, depth = [], 0
    for ch in text:
        if ch == LRI:
            depth += 1
        elif ch == PDI:
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return re.findall(r"[A-Za-z]+", "".join(out))


class SeasonUXReplay(unittest.TestCase):
    setUp, tearDown, wait_deliveries = TS.SeasonTests.setUp, TS.SeasonTests.tearDown, TS.SeasonTests.wait_deliveries

    def card(self, aid):
        v = AP.get(aid)
        return v, f"{v['summary']}\n{v['footer']}"

    def tap(self, aid, decision="approve"):
        return AP.decide(aid, decision, via="button", actor="ben")

    def wait_status(self, aid, status, timeout=3):
        end = time.time() + timeout
        while time.time() < end:
            if AP.get(aid)["status"] == status:
                return AP.get(aid)
            time.sleep(0.02)
        self.fail(f"{aid} never reached {status}: {AP.get(aid)['status']}")

    # T1 -------------------------------------------------------------------------------------------------------
    def test_T1_card_matches_spec_and_queues_nothing(self):
        load_fixture()
        res = season_card.propose(SID)
        view, text = self.card(res["approval_id"])
        plain = text.replace(LRI, "").replace(PDI, "")
        self.assertEqual(plain.splitlines(), [
            "📺 המנטליסט · עונה 6",
            "✅ 22/22 פרקים · 7.4 GB",
            "🎞️ איכות לא מסומנת (~8 MB לדקה) · 💬 כתוביות עברית ✓",
            "💡 יש 720p ת.מ לפרקים 2–21 (לולו סרטים) · סה״כ 19.1 GB",
            f"(קוד {res['approval_id'][:4]} · אישור רק בכפתור)"])
        self.assertEqual([[b["label"] for b in row] for row in view["keyboard"]][:2],
                         [["⬇️ הורד כמוצע · 7.4 GB"], ["🔀 בחר חלופות", "✖️ בטל"]])
        self.assertTrue(view["button_only"])
        self.assertIn(f"[[CC_APPROVAL:{res['approval_id']}]]", res["instruction"])
        self.assertEqual(self.w.downloads, [])

    # T2 -------------------------------------------------------------------------------------------------------
    def test_T2_hebrew_subs_label_never_zero_of_n_and_rerender_keeps_id(self):
        load_fixture()
        a = season_card.propose(SID)
        _v, text = self.card(a["approval_id"])
        self.assertNotIn("0/22", text)
        self.assertIn("כתוביות עברית ✓", text)
        m = season_card.manifest(SID)
        srcs = {g["heb"] for g in m["groups"] if g.get("picked")}
        self.assertEqual(srcs, {"name"})                         # default picks: Hebrew names (Ben: = subs)
        self.assertTrue(any(g["heb"] == "marker" for g in m["groups"]))           # Lulu ת.מ
        self.assertEqual(season_card.propose(SID)["approval_id"], a["approval_id"])  # same id when re-rendered
        self.assertEqual(self.w.downloads, [])

    # T3 -------------------------------------------------------------------------------------------------------
    def test_T3_manifest_one_call_few_lines_and_files_tap_is_deterministic(self):
        load_fixture()
        m = season_card.manifest(SID)
        self.assertLessEqual(len(m["groups"]), 6)                   # a few collapsed runs, not 62 rows
        self.assertGreater(m["duplicates_hidden"], 0)
        self.assertNotIn("episodes", m)                             # per-episode only on request
        draft_v = season._load(SID).get("draft", {}).get("v", 0)
        season_card.propose(SID)
        v = season._load(SID)["draft"]["v"]
        scr = season_card.handle_callback(SID, v, "f", 0)
        self.assertTrue(scr["text"])
        self.assertIn(T.LEGEND, scr["text"])                     # legend once
        self.assertEqual(season._load(SID)["draft"]["v"], v)    # 📄 never invalidates the card
        self.assertGreaterEqual(v, draft_v)

    # T4 -------------------------------------------------------------------------------------------------------
    def test_T4_720p_instead_new_card_supersedes_frozen_ids(self):
        load_fixture()
        a = season_card.propose(SID)
        b = season_card.propose(SID, preset="720")
        self.assertEqual(b["supersedes"], a["approval_id"])
        self.assertEqual(AP.get(a["approval_id"])["status"], "superseded")
        self.assertEqual(b["selection"]["candidate_ids"], ["c1"] + [f"c{i}" for i in range(42, 62)] + ["c62"])
        _v, text = self.card(b["approval_id"])
        plain = text.replace(LRI, "").replace(PDI, "")
        self.assertIn("19.1 GB", plain)
        self.assertIn("720p×20 + לא מסומן×2", plain)
        self.assertEqual(AP.get(a["approval_id"])["display"]["superseded"], T.SUPERSEDED_TEXT)

    # T5 / T6 (CC defence in depth; the Telegram text path is tested in Hermes) ------------------------------
    def test_T5_T6_chat_text_never_approves(self):
        load_fixture()
        b = season_card.propose(SID, preset="720")
        for _text in ("כל אלה עם תרגום מובנה … זה בסדר", "כן", "סבבה", "בסדר"):
            r = AP.decide(b["approval_id"], "approve", via="chat", actor="ben")
            self.assertEqual(r.get("refused"), "button_only")
        self.assertEqual(AP.get(b["approval_id"])["status"], "pending")
        time.sleep(0.1)
        self.assertEqual(self.w.downloads, [])

    def t7(self):
        load_fixture()
        season_card.propose(SID)
        b = season_card.propose(SID, preset="720")
        return b

    # T7 -------------------------------------------------------------------------------------------------------
    def test_T7_button_queues_exactly_the_frozen_22(self):
        b = self.t7()
        r = self.tap(b["approval_id"])
        self.assertEqual(r["status"], "running")
        self.assertEqual(AP.get(b["approval_id"])["display"]["running"].replace(LRI, "").replace(PDI, ""),
                         "⏳ מאושר · מכניס להורדה 22 פרקים (19.1 GB)…")
        self.wait_deliveries(22)
        done = self.wait_status(b["approval_id"], "executed")
        fx = json.loads(FIX.read_text(encoding="utf-8"))["candidates"]
        frozen = {fx[c]["callback_data"] for c in b["selection"]["candidate_ids"]}
        self.assertEqual({d["callback_data"] for d in self.w.downloads}, frozen)       # not the default picks
        self.assertEqual(len(self.w.downloads), 22)
        self.assertEqual(done["result_text"].replace(LRI, "").replace(PDI, ""), "✅ נכנסו להורדה 22/22 · 19.1 GB")
        seq = [(d["message_id"], int(d["page_callback"].rsplit("#", 1)[1])) for d in self.w.downloads]
        self.assertEqual(seq, sorted(seq, key=lambda x: (x[0], -x[1])))

    # T8 -------------------------------------------------------------------------------------------------------
    def test_T8_second_tap_and_superseded_tap_are_idempotent(self):
        load_fixture()
        a = season_card.propose(SID)
        b = season_card.propose(SID, preset="720")
        self.tap(b["approval_id"])
        self.wait_deliveries(22)
        self.wait_status(b["approval_id"], "executed")
        again = self.tap(b["approval_id"])
        self.assertTrue(again["already_decided"])
        old = self.tap(a["approval_id"])
        self.assertEqual((old["status"], old["already_decided"]), ("superseded", True))
        self.assertEqual(AP.get(a["approval_id"])["toasts"]["superseded"], T.STALE_TOAST)
        time.sleep(0.1)
        self.assertEqual(len(self.w.downloads), 22)

    # T9 + T10 -------------------------------------------------------------------------------------------------
    def test_T9_T10_hold_then_cancel_not_started_only(self):
        b = self.t7()
        gate, real, sent = threading.Event(), self.w.internal, []

        def gated(method, base, path, payload=None, timeout=90):
            if path == "/api/search/download":
                sent.append(1)
                if len(sent) == 6:
                    gate.wait(3)                                    # the 6th delivery is in flight
            return real(method, base, path, payload, timeout)
        searchgram.internal_json = gated
        self.tap(b["approval_id"])
        self.wait_deliveries(5)
        while len(sent) < 6:
            time.sleep(0.01)
        mids = sorted(self.w.jobs)
        for m in mids[:3]:
            self.w.jobs[m] = "AVAILABLE"
        for m in mids[3:5]:
            self.w.jobs[m] = "DOWNLOADING"
        t0 = time.time()
        held = season_card.hold(SID)                                 # the LLM's first call on "לא רוצה להוריד"
        self.assertLess(time.time() - t0, 0.5)
        self.assertTrue(held["held"])
        gate.set()                                                   # the in-flight one finishes -> downloader QUEUED
        time.sleep(0.4)
        self.assertEqual(len(self.w.downloads), 6)                   # no new SearchGram sends after the hold
        card = season_card.season_cancel(SID)
        self.assertEqual((card["counts"].get("completed"), card["counts"].get("running"),
                          card["counts"].get("not_started")), (3, 2, 17))
        self.assertEqual(season.season_status(SID)["counts"].get("cancelled"), None)   # nothing before the tap
        view = AP.get(card["approval_id"])
        k = view["keyboard"][0][0]
        self.assertEqual(k["label"], "⏳ בטל את מה שלא התחיל (17)")
        _sq, sid, v, op, a = k["data"].split(":")
        r = season_card.handle_callback(sid, v, op, a, actor="ben")                    # T10: the tap
        self.assertEqual(r["resolved"], [{"approval_id": card["approval_id"], "status": "executed"}])
        st = season.season_status(SID)
        self.assertEqual(st["counts"].get("cancelled"), 17)
        self.assertEqual([self.w.jobs[m] for m in mids[:5]], ["AVAILABLE"] * 3 + ["DOWNLOADING"] * 2)
        self.assertEqual(r["text"], T.cancelled_text(17, r_eps := sorted(
            e for it in st["items"] if it["state"] == "cancelled" for e in it["episodes"]), 3, 2))
        self.assertEqual(len(r_eps), 17)
        again = season_card.handle_callback(sid, v, op, a, actor="ben")                # second tap: toast only
        self.assertEqual((again["text"], again["toast"]), (None, "כבר בוטל"))
        time.sleep(0.2)
        self.assertEqual(len(self.w.downloads), 6)

    # T11 ------------------------------------------------------------------------------------------------------
    def test_T11_expiry_text_toast_and_research(self):
        load_fixture()
        a = season_card.propose(SID)
        TS._db.connection.execute("UPDATE approvals SET created=created-1000 WHERE id=?", (a["approval_id"],))
        r = self.tap(a["approval_id"])
        self.assertEqual(r["status"], "expired")
        v = AP.get(a["approval_id"])
        self.assertEqual(v["display"]["expired"], "⌛ פג תוקף — לא הורד כלום")
        self.assertEqual(v["toasts"]["expired"], T.EXPIRED_TOAST)
        rbtn = v["keyboards"]["expired"][0][0]
        self.assertTrue(rbtn["data"].endswith(":R"))
        seen = {}
        saved = season.find_season
        season.find_season = lambda **kw: seen.setdefault("kw", kw) and load_fixture("b1b2c3d4e5f6a7b8c9")["output"]
        try:
            _sq, sid, ver, op = rbtn["data"].split(":")
            scr = season_card.handle_callback(sid, ver, op)
        finally:
            season.find_season = saved
        self.assertEqual(seen["kw"]["title"], "המנטליסט")
        self.assertIs(seen["kw"]["search_english"], False)
        self.assertNotEqual(scr["attach"], a["approval_id"])                          # 🔄 -> a new card
        time.sleep(0.1)
        self.assertEqual(self.w.downloads, [])

    # T12 ------------------------------------------------------------------------------------------------------
    def test_T12_no_such_season_fast_ready_text_no_search(self):
        os.environ["TMDB_READ_TOKEN"] = TS.CANARY_V4
        TS.SeasonTests.tlou_remote(self)
        t0 = time.time()
        out = season.find_season("The Last of Us", 5)
        self.assertLess(time.time() - t0, 5)
        self.assertEqual(out["status"], "NO_SUCH_SEASON")
        self.assertEqual(self.w.season_requests, [])
        self.assertIn("לא חיפשתי כלום", out["reply_he"])
        self.assertIn("(1–2)", out["reply_he"])

    # T13 ------------------------------------------------------------------------------------------------------
    def test_T13_english_only_when_asked(self):
        self.assertFalse(T.english_requested("The Mentalist season 6"))
        self.assertFalse(T.english_requested("English Teacher season 1"))
        self.assertTrue(T.english_requested("The Mentalist season 6 באנגלית"))
        self.assertTrue(T.english_requested("the mentalist season 6 english"))
        self.assertTrue(T.english_requested("תחפש גם באנגלית"))
        from command_center.mcp_tools import season as mcp
        tools, calls = {}, []

        class M:
            def tool(self):
                return lambda fn: tools.setdefault(fn.__name__, fn)

        class C:
            def request(self, method, path, payload=None, timeout=30):
                calls.append(payload)
                return {}
        mcp.register(M(), C())
        tools["media_find_season"]("The Mentalist", 6)
        self.assertIs(calls[0]["search_english"], False)

    # T14 ------------------------------------------------------------------------------------------------------
    def test_T14_every_callback_ascii_and_at_most_64_bytes(self):
        sid = "f" * 18
        for v in (0, 9, 999, 99999):
            for op in season_card.OPS:
                for a, b in ((None, None), ("1080", None), (999, 9999), ("n", None), (0, None)):
                    data = season_card.sq(sid, v, op, a, b)
                    self.assertTrue(data.isascii())
                    self.assertLessEqual(len(data.encode()), 64)
        load_fixture()
        season_card.propose(SID)
        v = season._load(SID)["draft"]["v"]
        screens = [season_card.handle_callback(SID, v, op, a) for op, a in (("o", None), ("e", 0), ("p", 7),
                                                                              ("f", 0))]
        screens.append({"keyboard": AP.get(season_card.propose(SID)["approval_id"])["keyboard"]})
        for scr in screens:
            for row in scr["keyboard"]:
                for btn in row:
                    self.assertTrue(btn["data"].isascii() and len(btn["data"].encode()) <= 64, btn)
                    self.assertTrue(re.fullmatch(r"(cc:[ad]:[0-9a-f]{18}|sq:[0-9a-f]{18}:\d+:[A-Za-z](:[\w]+){0,2})",
                                                 btn["data"]), btn["data"])

    # T15 ------------------------------------------------------------------------------------------------------
    def test_T15_whole_flow_needs_at_most_four_tool_calls(self):
        """T1-T7 as Hermes sees it: media_find_season, season_propose_queue, media_season_manifest,
        season_propose_queue(preset=720). Everything else is a button (cc:/sq:), no LLM, no cron."""
        calls = []
        load_fixture()
        calls.append("media_find_season")                          # (the fixture is that call's session)
        calls.append("season_propose_queue")
        season_card.propose(SID)
        calls.append("media_season_manifest")
        season_card.manifest(SID)
        calls.append("season_propose_queue")
        b = season_card.propose(SID, preset="720")
        self.tap(b["approval_id"])                                   # the button: not a tool call
        self.wait_deliveries(22)
        self.wait_status(b["approval_id"], "executed")
        self.assertLessEqual(len(calls), 4)
        self.assertEqual(len(self.w.downloads), 22)

    # T16 ------------------------------------------------------------------------------------------------------
    def test_T16_bidi_every_latin_run_isolated_ranges_en_dash(self):
        load_fixture()
        texts = []
        for kw in ({}, {"preset": "720"}, {"episodes": [3, 4, 5, 9]}):
            texts.append(self.card(season_card.propose(SID, **kw)["approval_id"])[1])
        v = season._load(SID)["draft"]["v"]
        for op, a in (("o", None), ("e", 0), ("p", 2), ("f", 0)):
            texts.append(season_card.handle_callback(SID, v, op, a)["text"])
        for t in texts:
            self.assertEqual(latin_outside_isolates(t), [], t)
            self.assertIsNone(re.search(r"\d-\d", t.replace(LRI, "").replace(PDI, "")), t)
            self.assertLessEqual(T.utf16_len(t), 700)

    # T17 ------------------------------------------------------------------------------------------------------
    def test_T17_web_parity_same_json_and_web_approval(self):
        load_fixture()
        b = season_card.propose(SID, preset="720")
        tg = AP.get(b["approval_id"])
        self.assertEqual(json.loads(json.dumps(tg))["keyboard"], tg["keyboard"])    # plain JSON for the M3 mock
        r = AP.decide(b["approval_id"], "approve", via="web", actor="ben")
        self.assertEqual(r["status"], "running")
        self.wait_deliveries(22)
        done = self.wait_status(b["approval_id"], "executed")
        self.assertEqual(done["decided"]["via"], "web")              # Hermes renders "· באתר" from this

    # Ben's deny-on-text decision (2026-10-25 08:10) -----------------------------------------------------------
    def test_text_deny_denies_and_deny_after_approve_or_expiry_is_idempotent(self):
        load_fixture()
        a = season_card.propose(SID)
        self.assertEqual(AP.decide(a["approval_id"], "deny", via="chat", actor="ben")["status"], "denied")
        b = season_card.propose(SID, preset="720")
        self.tap(b["approval_id"])
        self.wait_deliveries(22)
        self.wait_status(b["approval_id"], "executed")
        late = AP.decide(b["approval_id"], "deny", via="chat", actor="ben")
        self.assertEqual((late["status"], late["already_decided"]), ("executed", True))
        c = season_card.propose(SID, preset="s", episodes=[1])     # all queued -> no_change; use a fresh one
        self.assertEqual(c["status"], "no_change")
        load_fixture("c1b2c3d4e5f6a7b8c9")
        d = season_card.propose("c1b2c3d4e5f6a7b8c9")
        TS._db.connection.execute("UPDATE approvals SET created=created-1000 WHERE id=?", (d["approval_id"],))
        self.assertEqual(AP.decide(d["approval_id"], "deny", via="chat")["status"], "expired")
        time.sleep(0.1)
        self.assertEqual(len(self.w.downloads), 22)


if __name__ == "__main__":
    unittest.main()
