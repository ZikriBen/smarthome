"""shabbat-r1: Friday task list (template + per-Friday instance), announce + grace, HTTP auth/actor, scheduler (09:00 once, no catch-up,
«שבת שלום» after 10 s), gated push sink, MCP tools. Fake clock, temp dirs, no HA, no network."""
import asyncio
import contextlib
import datetime as dt
import http.client
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shopping_helpers import JsonStoreMixin, g, shopping  # noqa: F401,E402  (sets up the fake database)
from command_center import api, jewish_cal as J, shabbat as S, shabbat_notify as N, shabbat_store as SST  # noqa: E402
from command_center.router import HTTPResult  # noqa: E402

TZ = J.tz()
FRI = dt.datetime(2026, 11, 13, 8, 0, tzinfo=TZ)
THU = dt.datetime(2026, 11, 12, 20, 0, tzinfo=TZ)
NEXT_FRI = dt.datetime(2026, 11, 20, 8, 0, tzinfo=TZ)
CB = "cb-" + "y" * 30
U_BEN, U_PARTNER = "u_" + "a" * 12, "u_" + "b" * 12


class Clock:
    def __init__(self, t):
        self.t, self.ts = t, 1_000_000.0

    def adv(self, seconds):
        self.t += dt.timedelta(seconds=seconds)
        self.ts += seconds


class Base(unittest.TestCase):
    def setUp(self):
        self.stmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"HA_REST_URL": "", "HA_URL": "", "HA_REST_TOKEN": "", "SHABBAT_PUSH_ENABLED": "0",
                                                "SHABBAT_TIMES_EREV_CHAG": "1"})
        self.env.start()
        J.reset_cache()
        self.clock = Clock(FRI)
        for target, attr, fn in ((J, "now_il", lambda: self.clock.t), (S.time, "time", lambda: self.clock.ts)):
            p = mock.patch.object(target, attr, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)
        self.err = io.StringIO()
        self.r1, self.r2 = contextlib.redirect_stderr(self.err), contextlib.redirect_stdout(self.err)
        self.r1.__enter__()
        self.r2.__enter__()
        S.setup(self.stmp.name)
        N.set_sink(None)

    def tearDown(self):
        self.r2.__exit__(None, None, None)
        self.r1.__exit__(None, None, None)
        N.set_sink(None)
        S.configure(None)
        self.env.stop()
        J.reset_cache()
        self.stmp.cleanup()

    def web(self, fn, user=None, **p):
        return dict(fn(dict(p, _via="web", _user=user), {}))

    def set_template(self, *texts):
        rev = S.w_list({}, {})["template_rev"]
        return S.w_template_save({"base_rev": rev, "items": [{"text": t} for t in texts]}, {})

    def check(self, iid, done=True, user=None, base=None):
        return S._w_set(done)({"id": iid, "_via": "web", "_user": user, **({"base_rev": base} if base is not None else {})}, {})


class Setup(Base):
    def test_unwritable_data_dir_never_breaks_the_server(self):
        """api.run() calls setup() + start(): a read-only / missing /data must log and turn the feature off (503), not crash CC."""
        blocker = Path(self.stmp.name) / "a-file"
        blocker.write_text("x")
        self.assertIsNone(S.setup(blocker / "shabbat"))
        with self.assertRaises(HTTPResult) as cm:
            S._wrap(S.w_list)({}, {})
        self.assertEqual((cm.exception.status, cm.exception.data["error"]), (503, "shabbat_unavailable"))
        self.assertFalse(S.start())


class Template(Base):
    def test_empty_start_and_save(self):
        j = S.w_list({}, {})
        self.assertEqual((j["template"], j["template_rev"], j["is_friday"], j["counts"]), ([], 0, True, {"done": 0, "total": 0}))
        self.assertEqual(j["instance"]["items"], [])
        j = self.set_template("חלות", "  נרות \u200f", "פלטה")["list"]
        self.assertEqual([t["text"] for t in j["template"]], ["חלות", "נרות", "פלטה"])
        self.assertEqual(j["template_rev"], 1)
        self.assertEqual([e["text"] for e in j["instance"]["items"]], ["חלות", "נרות", "פלטה"])   # v0.4: today's list follows
        self.assertTrue(all(e["done"] is False for e in j["instance"]["items"]))
        self.assertIs(j["template_applies_today"], True)

    def test_ids_kept_reorder_and_validation(self):
        t = self.set_template("א", "ב")["list"]["template"]
        j = S.w_template_save({"base_rev": 1, "items": [t[1], t[0], {"text": "ג"}]}, {})["list"]
        self.assertEqual([x["id"] for x in j["template"][:2]], [t[1]["id"], t[0]["id"]])
        for bad in ([{"text": ""}], [{"text": "x" * 61}], [{"text": "א"}, {"text": "א"}], [{"text": "a", "x": 1}],
                    [{"text": str(i)} for i in range(31)], "nope"):
            with self.subTest(bad=bad), self.assertRaises(HTTPResult) as cm:
                S._wrap(S.w_template_save)({"base_rev": 2, "items": bad}, {})
            self.assertEqual(cm.exception.status, 400)

    def test_stale_template_rev_is_409_with_list(self):
        self.set_template("א")
        with self.assertRaises(HTTPResult) as cm:
            S._wrap(S.w_template_save)({"base_rev": 0, "items": [{"text": "ב"}]}, {})
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual(cm.exception.data["conflict"], {"kind": "template"})
        self.assertEqual(cm.exception.data["list"]["template"][0]["text"], "א")


class Instance(Base):
    def prepare(self, *texts):
        self.clock.t = THU
        self.set_template(*texts)
        self.clock.t = FRI
        return S.w_list({}, {})

    def test_friday_instance_from_template_and_reset_next_friday(self):
        j = self.prepare("חלות", "נרות")
        self.assertEqual([e["text"] for e in j["instance"]["items"]], ["חלות", "נרות"])
        self.check(j["instance"]["items"][0]["id"])
        self.clock.t = NEXT_FRI
        j2 = S.w_list({}, {})
        self.assertEqual(j2["instance"]["date"], "2026-11-20")
        self.assertEqual(j2["counts"], {"done": 0, "total": 2})
        st = S.store().read()
        self.assertEqual(st["archive"][-1]["date"], "2026-11-13")

    def test_not_friday_no_instance_and_check_refused(self):
        self.clock.t = THU
        self.set_template("חלות")
        j = S.w_list({}, {})
        self.assertIsNone(j["instance"])
        self.assertFalse(j["is_friday"])
        self.assertIsNone(j["candle_lighting"])
        with self.assertRaises(HTTPResult) as cm:
            S._wrap(S._w_set(True))({"id": "t_x"}, {})
        self.assertEqual((cm.exception.status, cm.exception.data["error"]), (409, "not_friday"))
        self.assertIn("list", cm.exception.data)

    def test_template_edit_on_friday_applies_today(self):   # v0.4 (Ben 5.12): was ..._applies_next_friday
        j = self.prepare("חלות")
        S.w_template_save({"base_rev": j["template_rev"], "items": [{"text": "חלות"}, {"text": "יין"}]}, {})
        self.assertEqual(S.w_list({}, {})["counts"]["total"], 2)
        self.clock.t = NEXT_FRI
        self.assertEqual(S.w_list({}, {})["counts"]["total"], 2)

    def test_candle_lighting_fallback_and_issur(self):
        j = self.prepare("חלות")
        self.assertEqual((j["candle_lighting_hm"], j["candle_lighting_source"]), ("15:30", "fallback"))
        self.assertIs(j["issur_melacha"], False)

    def test_check_actor_me_and_conflict(self):
        j = self.prepare("חלות", "נרות")
        a, b = (e["id"] for e in j["instance"]["items"])
        r = self.check(a, user=U_PARTNER, base=j["rev"])
        e = r["list"]["instance"]["items"][0]
        self.assertTrue(e["done"])
        self.assertEqual(e["done_by"], {"kind": "web", "me": True})     # Partner's own response
        other = S.w_list({"_user": U_BEN}, {})["instance"]["items"][0]["done_by"]
        self.assertEqual(other, {"kind": "web", "me": False})          # Ben's view of Partner's check
        self.assertFalse(r["announced_now"])
        with self.assertRaises(HTTPResult) as cm:      # stale base_rev on the same item
            S._wrap(S._w_set(False))({"id": a, "base_rev": j["rev"]}, {})
        self.assertEqual((cm.exception.status, cm.exception.data["conflict"]), (409, {"kind": "changed", "id": a}))
        self.assertEqual(cm.exception.data["list"]["instance"]["items"][0]["id"], a)
        self.check(b, base=j["rev"])                    # an unrelated item with the old rev: fine
        with self.assertRaises(HTTPResult) as cm:
            S._wrap(S._w_set(True))({"id": "t_nope"}, {})
        self.assertEqual((cm.exception.status, cm.exception.data["error"]), (404, "not_found"))
        self.assertIn("list", cm.exception.data)

    def test_no_names_next_to_checked_items(self):
        """v0.3 (Ben, Q2): done_by carries only kind + me. No name key, no env mapping, a client 'name' is never stored or echoed."""
        j = self.prepare("חלות", "נרות")
        a, b = (e["id"] for e in j["instance"]["items"])
        with mock.patch.dict(os.environ, {"SHABBAT_DISPLAY_NAMES": '{"%s": "פלונית"}' % U_PARTNER}):    # a leftover env var: ignored
            self.check(a, user=U_PARTNER)
            S._w_set(True)({"id": b, "_via": "web", "_user": U_BEN, "name": "מישהו"}, {})
            items = S.w_list({"_user": U_BEN}, {})["instance"]["items"]
        self.assertEqual(items[0]["done_by"], {"kind": "web", "me": False})
        self.assertEqual(items[1]["done_by"], {"kind": "web", "me": True})
        raw = (Path(self.stmp.name) / "shabbat.json").read_text(encoding="utf-8")
        self.assertNotIn("מישהו", raw)
        self.assertNotIn("פלונית", raw + json.dumps(items, ensure_ascii=False))
        self.assertFalse(hasattr(S, "display_names"))

    def test_announce_once_and_grace_undo(self):
        j = self.prepare("חלות", "נרות")
        a, b = (e["id"] for e in j["instance"]["items"])
        self.check(a)
        r = self.check(b, user=U_BEN)
        self.assertTrue(r["announced_now"])
        self.assertTrue(r["list"]["instance"]["announced"])
        self.clock.adv(3)
        r = self.check(b, done=False)                   # «ביטול» within 10 s: never announced
        self.assertFalse(r["list"]["instance"]["announced"])
        r = self.check(b)
        self.assertTrue(r["announced_now"])
        self.clock.adv(11)
        r = self.check(b, done=False)                   # after the grace: sticky
        self.assertTrue(r["list"]["instance"]["announced"])
        r = self.check(b)
        self.assertFalse(r["announced_now"])            # never announced twice
        self.assertFalse(self.check(b)["announced_now"])   # repeat = no change

    def test_concurrent_checks_lose_nothing_and_announce_once(self):
        """12 web/Hermes clients check 12 different items at the same moment, then 8 race on ONE item: no lost update, one rev per
        real change, exactly one announce (store lock + flock serialise the read-modify-write)."""
        names = ["מטלה %d" % i for i in range(12)]
        j = self.prepare(*names)
        ids, rev0 = [e["id"] for e in j["instance"]["items"]], j["rev"]
        start, res, errs = threading.Barrier(12), [], []

        def run(i):
            try:
                start.wait(5)
                p = {"id": ids[i], "_via": "web", "_user": U_BEN if i % 2 else U_PARTNER} if i % 3 else {"id": ids[i]}   # every 3rd = Hermes
                res.append(S._w_set(True)(p, {}))
            except Exception as exc:   # noqa: BLE001
                errs.append(exc)
        ts = [threading.Thread(target=run, args=(i,)) for i in range(12)]
        [t.start() for t in ts]
        [t.join(10) for t in ts]
        self.assertEqual(errs, [])
        final = S.w_list({}, {})
        self.assertTrue(all(e["done"] for e in final["instance"]["items"]))
        self.assertEqual(final["rev"], rev0 + 12)                                   # 12 changes, 12 revs, none lost
        self.assertEqual(sorted(r["rev"] for r in res), list(range(rev0 + 1, rev0 + 13)))
        self.assertEqual(sum(1 for r in res if r["announced_now"]), 1)
        # 8 clients race to UNcheck the same item: exactly one change
        self.clock.adv(30)                                                          # past the grace: un-announce is sticky
        start2, res2 = threading.Barrier(8), []

        def run2(i):
            start2.wait(5)
            res2.append(S._w_set(False)({"id": ids[5], "_via": "web", "_user": U_BEN} if i % 2 else {"id": ids[5]}, {}))
        ts = [threading.Thread(target=run2, args=(i,)) for i in range(8)]
        [t.start() for t in ts]
        [t.join(10) for t in ts]
        self.assertEqual(len(res2), 8)
        self.assertEqual(S.w_list({}, {})["rev"], rev0 + 13)
        self.assertEqual(len({r["rev"] for r in res2}), 1)

    def test_corrupt_file_is_never_overwritten(self):
        p = Path(self.stmp.name) / "shabbat.json"
        p.write_text("{broken", encoding="utf-8")
        with self.assertRaises(HTTPResult) as cm:
            S._wrap(S.w_list)({}, {})
        self.assertEqual(cm.exception.status, 503)
        self.assertEqual(p.read_text(encoding="utf-8"), "{broken")

    def test_modes(self):
        self.prepare("חלות")
        p = Path(self.stmp.name) / "shabbat.json"
        self.assertEqual(p.stat().st_mode & 0o777, 0o640)
        self.assertEqual(p.with_name("shabbat.json.lock").stat().st_mode & 0o777, 0o600)


class Scheduler(Base):
    def setUp(self):
        super().setUp()
        self.sent = []
        os.environ["SHABBAT_PUSH_ENABLED"] = "1"
        N.set_sink(lambda ev: self.sent.append(ev) or "queued")
        self.clock.t = THU
        self.set_template("חלות", "נרות")

    def at(self, t):
        self.clock.t = t
        return S.tick(self.clock.t, self.clock.ts)

    def test_0900_once_restart_safe(self):
        self.assertEqual(self.at(FRI.replace(hour=8, minute=59)), [])
        out = self.at(FRI.replace(hour=9, minute=0, second=3))
        self.assertEqual(out, [("friday_times", "queued")])
        ev = self.sent[0]
        self.assertEqual((ev["kind"], ev["event"], ev["tag"], ev["url"], ev["audience"]),
                         ("shabbat", "friday_times", "shabbat-2026-11-13", "/#home", "household"))
        self.assertEqual(ev["title"], "שבת")
        self.assertIn("2 מטלות לשישי מחכות לסימון", ev["body"])
        self.assertEqual(self.at(FRI.replace(hour=9, minute=5)), [])
        S.setup(self.stmp.name)                          # "restart": a new store object over the same file
        self.assertEqual(self.at(FRI.replace(hour=9, minute=6)), [])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(S.store().read()["sched"], {"times_date": "2026-11-13", "times_outcome": "queued"})

    def test_concurrent_ticks_send_the_times_once(self):
        """Two schedulers (restart overlap / second process) racing between the read and the claim: the claim inside the lock wins once."""
        real, nested = J.day, []

        def racing_day(*a, **k):
            if not nested:
                nested.append(None)
                nested[0] = S.tick(self.clock.t, self.clock.ts)   # the other ticker runs to completion first
            return real(*a, **k)
        with mock.patch.object(J, "day", racing_day):
            out = self.at(FRI.replace(hour=9, minute=0, second=3))
        self.assertEqual(nested, [[("friday_times", "queued")]])
        self.assertEqual(out, [])
        self.assertEqual(len(self.sent), 1)

    def test_times_message_uses_ha_calendar_times(self):
        import test_jewish_cal as TJ
        with mock.patch.dict(os.environ, TJ.ENV), mock.patch.object(J, "_get", TJ.FakeHA(TJ.ha_states(), TJ.ha_calendars())):
            J.reset_cache()
            out = self.at(FRI.replace(hour=9, minute=0, second=3))
            J.reset_cache()
        self.assertEqual(out, [("friday_times", "queued")])
        self.assertEqual(self.sent[0]["title"], "שבת פרשת תולדות")
        self.assertTrue(self.sent[0]["body"].startswith("הדלקת נרות 16:16, צאת שבת 17:19."), self.sent[0]["body"])

    def test_no_catch_up_after_0930(self):
        out = self.at(FRI.replace(hour=11, minute=0))
        self.assertEqual(out, [("friday_times", "skipped_late")])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.at(NEXT_FRI.replace(hour=9, minute=1)), [("friday_times", "queued")])   # next week: normal

    def test_not_on_ordinary_days_but_on_erev_chag(self):
        self.assertEqual(self.at(THU.replace(hour=9, minute=1)), [])
        erev = dt.datetime(2027, 4, 21, 9, 1, tzinfo=TZ)     # ערב פסח, Wednesday
        out = self.at(erev)
        self.assertEqual(out, [("friday_times", "queued")])
        self.assertEqual(self.sent[-1]["title"], "ערב פסח")
        self.assertNotIn("מטלות", self.sent[-1]["body"])
        os.environ["SHABBAT_TIMES_EREV_CHAG"] = "0"
        self.assertEqual(self.at(dt.datetime(2027, 6, 10, 9, 1, tzinfo=TZ)), [])   # ערב שבועות, switched off

    def test_disabled_or_no_sink_is_recorded_not_retried(self):
        os.environ["SHABBAT_PUSH_ENABLED"] = "0"
        self.assertEqual(self.at(FRI.replace(hour=9, minute=1)), [("friday_times", "disabled")])
        self.assertEqual(self.at(FRI.replace(hour=9, minute=2)), [])
        self.assertEqual(self.sent, [])
        self.assertIn("push skip reason=disabled event=friday_times date=2026-11-13", self.err.getvalue())
        os.environ["SHABBAT_PUSH_ENABLED"] = "1"
        N.set_sink(None)
        self.assertEqual(self.at(NEXT_FRI.replace(hour=9, minute=1)), [("friday_times", "no_sink")])

    def test_sink_error_never_raises(self):
        N.set_sink(lambda ev: 1 / 0)
        self.assertEqual(self.at(FRI.replace(hour=9, minute=1)), [("friday_times", "error")])
        self.assertEqual(self.at(FRI.replace(hour=9, minute=2)), [])

    def test_shabbat_shalom_after_grace_once(self):
        self.clock.t = FRI.replace(hour=10)
        ids = [e["id"] for e in S.w_list({}, {})["instance"]["items"]]
        S.store().mutate(lambda st, rev: (st.setdefault("sched", {}).update(times_date="2026-11-13") or True, None))
        for i in ids:
            self.check(i)
        self.assertEqual(S.tick(self.clock.t, self.clock.ts + 5), [])          # still inside the 10 s grace
        out = S.tick(self.clock.t, self.clock.ts + 11)
        self.assertEqual(out, [("shabbat_shalom", "queued")])
        ev = self.sent[-1]
        self.assertEqual((ev["event"], ev["title"], ev["tag"], ev["renotify"]), ("shabbat_shalom", "שבת שלום!", "shabbat-2026-11-13", True))
        self.assertTrue(ev["body"].startswith("כל 2 המטלות של שישי הושלמו."))
        self.assertEqual(S.tick(self.clock.t, self.clock.ts + 30), [])
        self.assertEqual(len([e for e in self.sent if e["event"] == "shabbat_shalom"]), 1)

    def test_undo_inside_grace_sends_nothing(self):
        self.clock.t = FRI.replace(hour=10)
        S.store().mutate(lambda st, rev: (st.setdefault("sched", {}).update(times_date="2026-11-13") or True, None))
        ids = [e["id"] for e in S.w_list({}, {})["instance"]["items"]]
        for i in ids:
            self.check(i)
        self.clock.adv(4)
        self.check(ids[1], done=False)
        self.assertEqual(S.tick(self.clock.t, self.clock.ts + 60), [])
        self.assertEqual(self.sent, [])

    def test_friday_yomtov_skips_times(self):
        from command_center import hebcal
        d = next(d for d in (dt.date(2026, 11, 20) + dt.timedelta(days=7 * i) for i in range(400)) if hebcal.is_yomtov(d))
        out = self.at(dt.datetime.combine(d, dt.time(9, 1), tzinfo=TZ))
        self.assertEqual(out, [("friday_times", "skipped_issur_melacha")])   # HA down -> local Yom Tov rule
        self.assertEqual(self.sent, [])


class Notify(unittest.TestCase):
    def test_event_shape_and_validation(self):
        ev = N.event("friday_times", "2026-11-13", "ש" * 200, "ב" * 500)
        self.assertEqual(len(ev["title"]), 80)
        self.assertEqual(len(ev["body"]), 240)
        self.assertEqual(ev["id"], "shabbat:friday_times:2026-11-13")
        with self.assertRaises(ValueError):
            N.event("telegram", "2026-11-13", "x", "y")

    def test_odd_sink_outcome_is_normalised(self):
        with mock.patch.dict(os.environ, {"SHABBAT_PUSH_ENABLED": "1"}), contextlib.redirect_stdout(io.StringIO()):
            N.set_sink(lambda ev: "Bad Outcome With Spaces\n")
            try:
                self.assertEqual(N.emit("friday_times", "2026-11-13", "t", "b"), "sent")
            finally:
                N.set_sink(None)


class Http(JsonStoreMixin, Base):
    def setUp(self):
        Base.setUp(self)
        JsonStoreMixin.setUp(self)
        for name, val in (("CALLBACK_TOKEN", CB), ("TOKEN", "full-test-token")):
            p = mock.patch.object(api, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), api.API)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        JsonStoreMixin.tearDown(self)
        Base.tearDown(self)

    def call(self, method, path, body=None, auth="cb", user=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        h = {"Content-Type": "application/json"}
        if auth == "cb":
            h["X-Command-Center-Callback"] = CB
        elif auth == "full":
            h["Authorization"] = "Bearer full-test-token"
        if user:
            h["X-Kit-User"] = user
        c.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
        r = c.getresponse()
        out = (r.status, json.loads(r.read() or b"null"), r.getheader("Cache-Control"))
        c.close()
        return out

    def test_callback_token_reaches_exactly_the_kit_rows(self):
        for m, p in (("GET", "/v1/jewish/day"), ("GET", "/v1/jewish/day?date=2026-11-27"), ("GET", "/v1/shabbat/tasks")):
            st, j, cc = self.call(m, p)
            self.assertEqual((st, cc), (200, "no-store"), (p, j))
        for m, p in (("POST", "/v1/shabbat/hermes/check"), ("POST", "/v1/shabbat/hermes/template"), ("POST", "/v1/shabbat/hermes/view"),
                     ("GET", "/v1/shabbat/tasks/check"), ("POST", "/v1/shabbat/tasks"), ("POST", "/v1/jewish/day"),
                     ("GET", "/v1/shabbat/template/save"), ("POST", "/v1/shabbat/tasks/check/../../hermes/check")):
            self.assertEqual(self.call(m, p, {} if m == "POST" else None)[0], 401, (m, p))
        self.assertEqual(self.call("GET", "/v1/shabbat/tasks", auth=None)[0], 401)
        self.assertEqual(self.call("POST", "/v1/shabbat/hermes/view", {}, auth="full")[0], 200)

    def test_actor_is_server_side(self):
        self.clock.t = THU
        self.set_template("חלות")
        self.clock.t = FRI
        iid = self.call("GET", "/v1/shabbat/tasks")[1]["instance"]["items"][0]["id"]
        st, j, _ = self.call("POST", "/v1/shabbat/tasks/check", {"id": iid, "_via": "api", "_user": U_PARTNER}, user=U_BEN)
        self.assertEqual(st, 200, j)
        self.assertEqual(j["list"]["instance"]["items"][0]["done_by"], {"kind": "web", "me": True})
        self.assertTrue(j["announced_now"])
        raw = (Path(self.stmp.name) / "shabbat.json").read_text(encoding="utf-8")
        self.assertIn(U_BEN, raw)
        self.assertNotIn(U_PARTNER, raw)
        st, j, _ = self.call("POST", "/v1/shabbat/tasks/uncheck", {"id": iid}, user="u_bad")
        self.assertEqual(st, 200)
        st, j, _ = self.call("POST", "/v1/shabbat/tasks/check", {"id": iid}, auth="full", user=U_BEN)
        self.assertEqual(j["list"]["instance"]["items"][0]["done_by"]["kind"], "hermes")

    def test_bad_requests(self):
        self.assertEqual(self.call("GET", "/v1/jewish/day?date=bad")[0], 400)
        self.assertEqual(self.call("POST", "/v1/shabbat/tasks/check", {"id": "x", "base_rev": "1"})[0], 400)
        self.assertEqual(self.call("POST", "/v1/shabbat/tasks/check", [1])[0], 400)


class FakeClient:
    def __init__(self):
        self.calls = []

    def request(self, method, path, payload=None, timeout=30):
        self.calls.append((method, path, payload))
        return {"text": "ok"} if path.startswith("/shabbat/") else {"date": "x"}


class Mcp(Base):
    def test_tools_register_and_call_the_right_routes(self):
        try:
            from mcp.server.fastmcp import FastMCP
        except ImportError:
            self.skipTest("mcp not installed")
        from command_center.mcp_tools import shabbat as T
        mcp, c = FastMCP("t"), FakeClient()
        T.register(mcp, c)
        names = sorted(t.name for t in asyncio.run(mcp.list_tools()))
        self.assertEqual(names, sorted(["shabbat_tasks_view", "shabbat_task_check", "shabbat_task_uncheck", "shabbat_template_edit",
                                        "get_zmanim_and_hebrew_date"]))
        asyncio.run(mcp.call_tool("get_zmanim_and_hebrew_date", {"date": "2026-11-13"}))
        asyncio.run(mcp.call_tool("shabbat_task_check", {"item": "חלות"}))
        self.assertEqual(c.calls, [("GET", "/jewish/day?date=2026-11-13", None), ("POST", "/shabbat/hermes/check", {"item": "חלות"})])
        c.calls.clear()
        asyncio.run(mcp.call_tool("get_zmanim_and_hebrew_date", {"date": "2026-11-13&x=1#y"}))
        self.assertEqual(c.calls, [("GET", "/jewish/day?date=2026-11-13%26x%3D1%23y", None)])   # one param, encoded; CC then 400s it

    def test_hermes_text_face(self):
        self.clock.t = THU
        r = S.t_template({"action": "add", "item": "חלות"}, {})
        self.assertEqual(r["text"], "נוסף לתבנית: חלות")
        S.t_template({"action": "add", "item": "נרות שבת"}, {})
        self.assertIn("כבר בתבנית", S.t_template({"action": "add", "item": "חלות"}, {})["text"])
        self.assertEqual(S.t_template({"action": "move", "item": "נרות", "position": 1}, {})["text"], "נרות שבת: מקום 1 מתוך 2")
        self.assertIn("רק בשישי", S.t_view()["text"])
        self.assertIn("פעילה רק בשישי", S._t_set(True)({"item": "חלות"}, {})["text"])
        self.clock.t = FRI
        self.assertIn("1. נרות שבת · 2. חלות", S.t_view()["text"])
        self.assertEqual(S._t_set(True)({"item": "חלות"}, {})["text"], "✓ סימנתי חלות. סומנו 1 מתוך 2.")
        self.assertIn("כבר מסומן", S._t_set(True)({"item": "2"}, {})["text"])
        self.assertIn("שבת שלום", S._t_set(True)({"item": "נרות"}, {})["text"])
        self.assertIn("לא נמצאה", S._t_set(True)({"item": "יין"}, {})["text"])
        r = S.t_template({"action": "rename", "item": "חלות", "new_text": "חלות ויין"}, {})
        self.assertEqual(r["text"], "שונה בתבנית: חלות ויין")          # v0.4: no «חל משישי הבא» suffix
        self.assertIn("1. ✓ נרות שבת · 2. ✓ חלות ויין", S.t_view()["text"])   # v0.4: rename reaches today's list, ✓ kept
        self.assertEqual(S.t_template({"action": "remove", "item": "1"}, {})["text"], "הוסר מהתבנית: נרות שבת")
        self.assertNotIn("נרות שבת", S.t_view()["text"])
        with self.assertRaises(HTTPResult):
            S.t_template({"action": "nuke"}, {})


class ErrorBodyR1b(Base):
    """r1b N3: an error on the FIRST touch of a Friday used to return list.instance=null (the instance fn created was rolled back)."""
    def first_touch(self):
        self.clock.t = THU
        tid = self.set_template("חלות", "נרות")["list"]["template"][0]["id"]
        self.assertIsNone(S.w_list({}, {})["instance"])
        self.clock.t = FRI
        self.assertIsNone(S.current(S.store().read(), FRI.date()))     # no instance for this Friday yet
        return tid

    def test_409_first_touch_carries_today_instance(self):
        tid = self.first_touch()
        with self.assertRaises(HTTPResult) as cm:          # base_rev older than the instance it creates -> changed
            S._wrap(S._w_set(True))({"id": tid, "base_rev": 0, "_via": "web"}, {})
        self.assertEqual((cm.exception.status, cm.exception.data["conflict"]["kind"]), (409, "changed"))
        inst = cm.exception.data["list"]["instance"]
        self.assertIsNotNone(inst)
        self.assertEqual([e["text"] for e in inst["items"]], ["חלות", "נרות"])
        self.assertEqual(cm.exception.data["list"]["rev"], S.w_list({}, {})["rev"])   # the body's rev is the real store rev

    def test_404_first_touch_carries_today_instance(self):
        self.first_touch()
        with self.assertRaises(HTTPResult) as cm:
            S._wrap(S._w_set(True))({"id": "t_nope", "_via": "web"}, {})
        self.assertEqual(cm.exception.status, 404)
        self.assertIsNotNone(cm.exception.data["list"]["instance"])

    def test_wrap_and_tick_set_one_ha_deadline(self):
        seen = []

        def fn(p, q):
            seen.append(J.remaining())
            return {"ok": True}
        S._wrap(fn)({}, {})
        self.assertTrue(seen[0] is not None and 0 < seen[0] <= J.REQUEST_BUDGET_S)
        with mock.patch.object(S, "_tick", side_effect=lambda *a: seen.append(J.remaining())):
            S.tick(FRI, 1.0)
        self.assertTrue(seen[1] is not None and 0 < seen[1] <= J.REQUEST_BUDGET_S)
        self.assertIsNone(J.remaining())


if __name__ == "__main__":
    unittest.main()
