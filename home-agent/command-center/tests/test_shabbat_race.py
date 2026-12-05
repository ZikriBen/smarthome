"""r1b: איפכא's Thursday->Friday midnight races (adopted from /workspace/ifcha/shabbat-r1-scratch, logging turned into assertions):
a template save in flight across midnight, the scheduler crossing, 3 threads crossing, and the grace edge (N4, behaviour held for Ben)."""
import datetime as dt, sys, threading, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_shabbat import Base, TZ, FRI  # noqa
import os
from command_center import shabbat as S, shabbat_notify as N
from command_center.router import HTTPResult

THU_LATE = dt.datetime(2026, 11, 12, 23, 59, 59, 900000, tzinfo=TZ)
FRI_0 = dt.datetime(2026, 11, 13, 0, 0, 1, tzinfo=TZ)
NOTES = []

class Midnight(Base):
    def setUp(self):
        super().setUp(); self.clock.t = THU_LATE
        r = S.w_list({}, {})["template_rev"]
        S.w_template_save({"base_rev": r, "items": [{"text": "A"}, {"text": "B"}]}, {})
        self.rev = S.w_list({}, {})["template_rev"]

    def test_tick_wins_lock_then_stale_thursday_save(self):
        # save read today()=Thu, then midnight passes and the scheduler creates Friday's instance before the save takes the lock
        real_today = S.today
        calls = {"n": 0}
        def fake_today(now=None):
            calls["n"] += 1
            if calls["n"] == 1:
                self.clock.t = FRI_0; S.tick()        # tick runs "between" today() and mutate
                return THU_LATE.date()
            return real_today(now)
        with mock.patch.object(S, "today", side_effect=fake_today):
            out = S.w_template_save({"base_rev": self.rev, "items": [{"text": "A"}, {"text": "C"}]}, {})
        NOTES.append(("resp", out["list"]["is_friday"], out["list"]["instance"] is not None))
        self.assertFalse(out["list"]["is_friday"])          # the save's own response is computed for ITS day (Thursday)
        lst = S.w_list({}, {})
        self.assertEqual([i["text"] for i in lst["instance"]["items"]], ["A", "B"])   # today's list from the OLD template
        self.assertEqual([t["text"] for t in lst["template"]], ["A", "C"])
        self.assertEqual(lst["template_rev"], self.rev + 1)

    def test_save_wins_lock_on_thursday_then_friday(self):
        S.w_template_save({"base_rev": self.rev, "items": [{"text": "A"}, {"text": "C"}]}, {})
        self.clock.t = FRI_0; S.tick()
        lst = S.w_list({}, {})
        self.assertEqual([i["text"] for i in lst["instance"]["items"]], ["A", "C"])

    def test_stale_base_rev_after_crossing_is_409_with_list(self):
        S.w_template_save({"base_rev": self.rev, "items": [{"text": "X"}]}, {})
        self.clock.t = FRI_0
        h = S._wrap(S.w_template_save)
        with self.assertRaises(HTTPResult) as cm:
            h({"base_rev": self.rev, "items": [{"text": "Y"}]}, {})
        self.assertEqual(cm.exception.status, 409)
        self.assertTrue(cm.exception.data["list"]["is_friday"])
        NOTES.append(("409", cm.exception.data["list"]["instance"]))
        self.assertIsNotNone(cm.exception.data["list"]["instance"])        # r1b N3 (was null on the first Friday touch)
        self.assertEqual([i["text"] for i in cm.exception.data["list"]["instance"]["items"]], ["X"])
        self.assertEqual([i["text"] for i in S.w_list({}, {})["instance"]["items"]], ["X"])

    def test_threads_cross_midnight(self):
        errs, stop = [], threading.Event()
        def saver():
            k = 0
            while not stop.is_set():
                try:
                    r = S.w_list({}, {})["template_rev"]
                    S._wrap(S.w_template_save)({"base_rev": r, "items": [{"text": "A"}, {"text": "s%d" % k}]}, {}); k += 1
                except HTTPResult as e:
                    if e.status != 409: errs.append(e.status)
                except Exception as e:  # noqa
                    errs.append(repr(e))
        def ticker():
            for _ in range(200):
                try: S.tick()
                except Exception as e: errs.append(repr(e))
        ts = [threading.Thread(target=saver) for _ in range(3)]
        for t in ts: t.start()
        self.clock.t = FRI_0
        tk = threading.Thread(target=ticker); tk.start(); tk.join(); stop.set()
        for t in ts: t.join()
        st = S.store().read()
        self.assertEqual(errs, [])
        inst = st["instance"]; self.assertEqual(inst["date"], "2026-11-13")
        self.assertEqual(inst["items"][0]["text"], "A"); self.assertEqual(len(inst["items"]), 2)
        self.assertEqual(st["archive"], [])

class Grace(Base):
    def setUp(self):
        super().setUp()
        os.environ["SHABBAT_PUSH_ENABLED"] = "1"
        self.sent = []
        N.set_sink(lambda ev: self.sent.append(ev) or "queued")

    def test_recheck_before_claim_still_sends_once(self):
        """איפכא's grace edge: uncheck at +11 s (after the grace), RE-CHECK at +12 s, before the scheduler's claim -> still sent once."""
        r = S.w_list({}, {})["template_rev"]
        S.w_template_save({"base_rev": r, "items": [{"text": "A"}]}, {})
        # template edits apply next Friday -> move to next Friday
        self.clock.t = FRI + dt.timedelta(days=7)
        iid = S.w_list({}, {})["instance"]["items"][0]["id"]
        self.assertTrue(self.check(iid)["announced_now"])
        self.clock.adv(11); self.check(iid, done=False)   # 11 s: after grace, before a tick that would claim
        self.clock.adv(1); self.check(iid)                 # re-done
        self.clock.adv(20); S.tick()
        NOTES.append(("shalom", S.store().read()["instance"]["shalom"]))
        self.assertEqual(NOTES[-1][1], "queued")
        self.clock.adv(60); S.tick()
        self.assertEqual(len([e for e in self.sent if e["event"] == "shabbat_shalom"]), 1)

    def test_n4_uncheck_after_grace_claimed_incomplete_is_final(self):
        """N4 CLOSED (Ben 11:17: at most once per Friday, never re-sent): behaviour kept. Uncheck after the 10 s grace and the next tick (<= 5 s later)
        claims while incomplete -> shalom = skipped_incomplete for the whole Friday; re-checking later sends nothing (and no re-announce)."""
        r = S.w_list({}, {})["template_rev"]
        S.w_template_save({"base_rev": r, "items": [{"text": "A"}]}, {})
        self.clock.t = FRI + dt.timedelta(days=7)
        iid = S.w_list({}, {})["instance"]["items"][0]["id"]
        self.assertTrue(self.check(iid)["announced_now"])
        self.clock.adv(11); self.check(iid, done=False)
        self.clock.adv(2); S.tick()                          # the 5 s scheduler claims while incomplete
        self.assertEqual(S.store().read()["instance"]["shalom"], "skipped_incomplete")
        self.clock.adv(30)
        self.assertFalse(self.check(iid)["announced_now"])   # re-checked: no new announce
        self.clock.adv(60); S.tick()
        self.assertEqual([e for e in self.sent if e["event"] == "shabbat_shalom"], [])

    def test_n4_sent_once_never_resent_after_recompletion(self):
        """N4 CLOSED (Ben 11:17): «שבת שלום» at most once per Friday, never re-sent. After it was sent, uncheck + re-check cycles
        (each re-completing the list) and later ticks send nothing more, and do not re-announce."""
        r = S.w_list({}, {})["template_rev"]
        S.w_template_save({"base_rev": r, "items": [{"text": "A"}, {"text": "B"}]}, {})
        self.clock.t = FRI + dt.timedelta(days=7)
        ids = [x["id"] for x in S.w_list({}, {})["instance"]["items"]]
        self.check(ids[0]); self.assertTrue(self.check(ids[1])["announced_now"])
        self.clock.adv(20); S.tick()
        self.assertEqual(S.store().read()["instance"]["shalom"], "queued")
        for _ in range(3):                                   # re-completion cycles later the same Friday
            self.clock.adv(600); self.check(ids[1], done=False)
            self.clock.adv(30); S.tick()
            self.assertFalse(self.check(ids[1])["announced_now"])
            self.clock.adv(30); S.tick()
        self.assertEqual(len([e for e in self.sent if e["event"] == "shabbat_shalom"]), 1)
        self.assertEqual(S.store().read()["instance"]["shalom"], "queued")
