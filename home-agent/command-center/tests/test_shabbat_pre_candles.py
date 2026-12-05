"""push-r1.6: the pre_candles reminder (shabbat_push.pre_candles_tick + hook_tick). 60 min before candle lighting on a Friday / erev chag,
ONLY while the Friday list has open items; once per day via the shabbat store (claimed before the hand-over, like times/shalom); never
after candle lighting; fail closed on an unknown candle time; gated by SHABBAT_PUSH_ENABLED AND SHABBAT_PRE_CANDLES_ENABLED (default on).
Fake transport, fake clock, temp dirs, no network, no HA."""
import ast
import contextlib
import datetime as dt
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shopping_helpers import JsonStoreMixin, shopping  # noqa: F401,E402  (sets up the fake database)
from command_center import hebcal, jewish_cal as J, push, shabbat as S, shabbat_notify as N, shabbat_push as P  # noqa: E402

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402

TZ = J.tz()
REAL_CANDLES = J.candle_lighting                              # r2 B1 tests use the real one (HA unset = down, nothing cached)
DAY = dt.date(2026, 11, 13)                                   # a Friday (no Yom Tov)
CANDLES = dt.datetime(2026, 11, 13, 16, 20, tzinfo=TZ)
START = CANDLES - dt.timedelta(minutes=60)                    # 15:20 = the window opens
SUB = "https://home.example.test"
FCM = "https://fcm.googleapis.com/fcm/send/"
UA, UB = "u_" + "a" * 12, "u_" + "b" * 12


def keys():
    k = ec.generate_private_key(ec.SECP256R1())
    pub = k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return push.b64u(pub), push.b64u(os.urandom(16))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        kf = Path(self.tmp.name) / "vapid_private.pem"
        kf.write_bytes(ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        env = {"PUSH_ENABLED": "1", "PUSH_VAPID_SUB": SUB, "PUSH_VAPID_KEY_FILE": str(kf), "SHABBAT_PUSH_ENABLED": "1",
               "HA_REST_URL": "", "HA_URL": "", "HA_REST_TOKEN": "", "SHABBAT_TIMES_EREV_CHAG": "1"}
        self.env = mock.patch.dict(os.environ, env)
        self.env.start()
        os.environ.pop("SHABBAT_PRE_CANDLES_ENABLED", None)
        push.load_config(force=True)
        push.init_db()
        push.purge()
        J.reset_cache()
        self.now = START
        self.ts = 1_000_000.0
        for target, attr, fn in ((J, "now_il", lambda: self.now), (S.time, "time", lambda: self.ts)):
            p = mock.patch.object(target, attr, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)
        self.cl = []
        self.candle = (CANDLES, "ha")
        p = mock.patch.object(J, "candle_lighting", side_effect=self.fake_candles)
        p.start()
        self.addCleanup(p.stop)
        self.calls, self.replies, self.plain = [], [], []
        p = mock.patch.object(push, "_post", self.fake_post)
        p.start()
        self.addCleanup(p.stop)
        real_enc = push.encrypt
        p = mock.patch.object(push, "encrypt", side_effect=lambda data, *a, **k: self.plain.append(data) or real_enc(data, *a, **k))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(S, "tick", S.tick)        # hook_tick() rebinds S.tick: always restored after the test
        p.start()
        self.addCleanup(p.stop)
        self.err = io.StringIO()
        self.r1, self.r2 = contextlib.redirect_stderr(self.err), contextlib.redirect_stdout(io.StringIO())
        self.r1.__enter__()
        self.r2.__enter__()
        with P._lock:
            P._seen.clear()
            P._threads.clear()
            P._once.clear()
        N.set_sink(None)
        self.stmp = tempfile.TemporaryDirectory()
        S.setup(self.stmp.name)
        self.template("חלות", "נרות", "פלטה")
        self.instance()

    def tearDown(self):
        self.join()
        self.r2.__exit__(None, None, None)
        self.r1.__exit__(None, None, None)
        N.set_sink(None)
        S.configure(None)
        push.purge()
        self.env.stop()
        push.load_config(force=True)
        J.reset_cache()
        self.stmp.cleanup()
        self.tmp.cleanup()

    # helpers
    def fake_candles(self, d, *a, **k):
        self.cl.append(d)
        c = self.candle
        if isinstance(c, Exception):
            raise c
        return c

    def fake_post(self, endpoint, headers, body):
        self.calls.append((endpoint, dict(headers), body))
        r = self.replies.pop(0) if self.replies else 201
        if isinstance(r, Exception):
            raise r
        return (r, None) if isinstance(r, int) else r

    def join(self):
        for t in list(P._threads):
            t.join(10)
            self.assertFalse(t.is_alive())

    def subscribe(self, user, n):
        eps = []
        for i in range(n):
            p256, auth = keys()
            ep = FCM + "%s-%d-0123456789" % (user[-4:], i)
            push.upsert(user, ep, p256, auth)
            eps.append(ep)
        return eps

    def template(self, *texts):
        def fn(st, rev):
            st["template"] = [{"id": "t_%012x" % i, "text": t} for i, t in enumerate(texts)]
            st["template_rev"] += 1
            return True, None
        S.store().mutate(fn)

    def instance(self, d=DAY):
        S.store().mutate(lambda st, rev: (S.ensure_instance(st, d, rev), None))

    def set_done(self, *idx, done=True):
        def fn(st, rev):
            for i in idx:
                st["instance"]["items"][i]["done"] = done
            return True, None
        S.store().mutate(fn)

    def sched(self):
        return S.store().read().get("sched") or {}

    def at(self, t):
        self.now = t
        r = P.pre_candles_tick(t)
        self.join()
        return r

    def body(self, i=0):
        return json.loads(self.plain[i].decode())["body"]


class Flag(Base):
    def test_default_on_when_unset_or_empty(self):
        self.assertTrue(P.pre_candles_flag())
        with mock.patch.dict(os.environ, {"SHABBAT_PRE_CANDLES_ENABLED": ""}):
            self.assertTrue(P.pre_candles_flag())
        with mock.patch.dict(os.environ, {"SHABBAT_PRE_CANDLES_ENABLED": "  "}):
            self.assertTrue(P.pre_candles_flag())

    def test_off_words(self):
        for v in ("0", "false", "FALSE", " no ", "No", "off", "OFF"):
            with mock.patch.dict(os.environ, {"SHABBAT_PRE_CANDLES_ENABLED": v}):
                self.assertFalse(P.pre_candles_flag(), v)
        for v in ("1", "yes", "true", "on", " TRUE ", "Yes", "ON"):
            with mock.patch.dict(os.environ, {"SHABBAT_PRE_CANDLES_ENABLED": v}):
                self.assertTrue(P.pre_candles_flag(), v)
        self.assertNotIn("flag_unrecognised", self.err.getvalue())

    def test_strict_unknown_values_are_off(self):
        """r2 N2: an off-switch never fails open: garbage / typos / other spellings = OFF (logged once), no send, no claim"""
        self.subscribe(UA, 1)
        for v in ("disabled", "flase", "n", "y", "2", "enable", "o n", "tru", "-1", "שקר", "1.0", "yes please", "\u200f1"):
            with mock.patch.dict(os.environ, {"SHABBAT_PRE_CANDLES_ENABLED": v}):
                self.assertFalse(P.pre_candles_flag(), repr(v))
                self.assertIsNone(self.at(START), repr(v))
        self.assertEqual(self.calls, [])
        self.assertNotIn("pre_candles_date", self.sched())
        self.assertEqual(self.err.getvalue().count("skip reason=flag_unrecognised event=pre_candles"), 1)

    def test_unset_flag_sends(self):
        self.subscribe(UA, 1)
        self.assertEqual(self.at(START), "queued")
        self.assertEqual(len(self.calls), 1)

    def test_flag_off_no_send_no_store_write(self):
        self.subscribe(UA, 1)
        rev = S.store().read()["rev"]
        with mock.patch.dict(os.environ, {"SHABBAT_PRE_CANDLES_ENABLED": "0"}):
            self.assertIsNone(self.at(START))
        self.assertEqual((self.calls, S.store().read()["rev"]), ([], rev))
        self.assertNotIn("pre_candles_date", self.sched())

    def test_needs_shabbat_push_enabled(self):
        self.subscribe(UA, 1)
        for v in ("0", "", "true"):
            with mock.patch.dict(os.environ, {"SHABBAT_PUSH_ENABLED": v, "SHABBAT_PRE_CANDLES_ENABLED": "1"}):
                self.assertIsNone(self.at(START + dt.timedelta(minutes=1)))
        self.assertEqual(self.calls, [])
        self.assertNotIn("pre_candles_date", self.sched())

    def test_push_off_no_claim(self):
        self.subscribe(UA, 1)
        with mock.patch.dict(os.environ, {"PUSH_ENABLED": "0"}):
            push.load_config(force=True)
            self.assertIsNone(self.at(START))
        push.load_config(force=True)
        self.assertEqual(self.calls, [])
        self.assertNotIn("pre_candles_date", self.sched())
        self.assertIn("skip reason=push_off event=pre_candles", self.err.getvalue())


class Window(Base):
    def test_sends_at_window_start(self):
        self.subscribe(UA, 1)
        self.assertEqual(self.at(START), "queued")
        self.assertEqual(self.body(), "עוד שעה הדלקת נרות, נשארו 3 מטלות: חלות, נרות, פלטה")

    def test_nothing_one_second_before_window(self):
        self.subscribe(UA, 1)
        self.assertIsNone(self.at(START - dt.timedelta(seconds=1)))
        self.assertEqual(self.calls, [])
        self.assertNotIn("pre_candles_date", self.sched())

    def test_nothing_at_or_after_candles(self):
        self.subscribe(UA, 1)
        self.assertIsNone(self.at(CANDLES))                       # AT candle lighting = after (not "too close")
        self.assertIn("skip reason=after_candles event=pre_candles", self.err.getvalue())
        self.assertNotIn("too_close", self.err.getvalue())
        for delta in (1, 600, 3 * 3600):
            self.assertIsNone(self.at(CANDLES + dt.timedelta(seconds=delta)))
        self.assertEqual(self.calls, [])
        self.assertNotIn("pre_candles_date", self.sched())
        self.assertEqual(self.err.getvalue().count("skip reason=after_candles event=pre_candles"), 1)   # once per day, not per tick

    def test_last_minute_is_skipped_not_claimed(self):
        """r2 N1: < 60 s before candles = skip (no claim); exactly 60 s left still sends with TTL 60 (never outlives candles)"""
        self.subscribe(UA, 1)
        for left in (1, 30, 59):
            self.assertIsNone(self.at(CANDLES - dt.timedelta(seconds=left)))
        self.assertEqual(self.calls, [])
        self.assertNotIn("pre_candles_date", self.sched())
        self.assertEqual(self.err.getvalue().count("skip reason=too_close event=pre_candles"), 1)
        self.assertEqual(self.at(CANDLES - dt.timedelta(seconds=60)), "queued")
        self.assertTrue(self.body().startswith("עוד דקה הדלקת נרות"))
        self.assertEqual(self.calls[0][1]["TTL"], "60")

    def test_ttl_is_exactly_the_seconds_left(self):
        self.subscribe(UA, 1)
        self.assertEqual(self.at(CANDLES - dt.timedelta(seconds=61)), "queued")
        self.assertEqual(self.calls[0][1]["TTL"], "61")

    def test_sender_rechecks_with_the_verified_time_only(self):
        """r2 N1: the sender thread uses the tick's candle time (no 2nd HA lookup, so never the fallback) and skips < 60 s"""
        self.subscribe(UA, 1)
        self.assertEqual(self.at(START), "queued")
        self.assertEqual(self.cl, [DAY])                         # one lookup: the tick's; deliver did not ask HA again
        ev = P._pre_event(DAY, "t", "b", CANDLES)
        self.assertEqual(P.deliver(ev, now=CANDLES - dt.timedelta(seconds=30)), ("too_close", 0, 0))
        self.assertEqual(P.deliver(ev, now=CANDLES), ("after_candles", 0, 0))
        self.assertEqual(P.deliver(dict(ev, candles="16:20"), now=START), ("candles_unknown", 0, 0))
        self.assertEqual(P.deliver(dict(ev, candles="2026-11-13T16:20:00"), now=START), ("candles_unknown", 0, 0))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(P.pre_ttl(ev, CANDLES - dt.timedelta(hours=5)), (P.TTL_MAX, ""))

    def test_late_start_inside_window_says_minutes(self):
        self.subscribe(UA, 1)
        self.assertEqual(self.at(CANDLES - dt.timedelta(minutes=15)), "queued")
        self.assertTrue(self.body().startswith("עוד 15 דקות הדלקת נרות, נשארו 3 מטלות"))
        self.assertEqual(self.calls[0][1]["TTL"], "900")

    def test_still_an_hour_near_the_start(self):
        self.subscribe(UA, 1)
        self.at(START + dt.timedelta(minutes=5))
        self.assertTrue(self.body().startswith("עוד שעה הדלקת נרות"))

    def test_tick_periods_cannot_skip_the_window(self):
        """The hooked scheduler tick from 14:00 to 17:00 at several periods: exactly one send, always inside [candles-60m, candles)."""
        P.hook_tick()
        self.subscribe(UA, 1)
        for period in (S.TICK_S, 7, 61, 599, 1800, 3599):
            with self.subTest(period=period):
                self.setUp_day()
                t = dt.datetime(2026, 11, 13, 14, 0, 3, tzinfo=TZ)
                sent_at = []
                while t < dt.datetime(2026, 11, 13, 17, 0, tzinfo=TZ):
                    self.now = t
                    out = S.tick(t, self.ts)
                    if ("pre_candles", "queued") in out:
                        sent_at.append(t)
                    t += dt.timedelta(seconds=period)
                self.join()
                self.assertEqual(len(sent_at), 1, (period, sent_at))
                self.assertTrue(START <= sent_at[0] < CANDLES, sent_at)

    def setUp_day(self):
        """a fresh store + process state for the same Friday"""
        S.configure(None)
        self.stmp.cleanup()
        self.stmp = tempfile.TemporaryDirectory()
        S.setup(self.stmp.name)
        self.template("חלות", "נרות", "פלטה")
        with P._lock:
            P._seen.clear()
            P._once.clear()

    def test_before_noon_no_ha_lookup(self):
        self.subscribe(UA, 1)
        self.assertIsNone(self.at(dt.datetime(2026, 11, 13, 11, 59, 59, tzinfo=TZ)))
        self.assertEqual(self.cl, [])

    def test_ttl_ends_at_candles(self):
        self.subscribe(UA, 1)
        self.at(CANDLES - dt.timedelta(minutes=30))
        self.assertEqual(self.calls[0][1]["TTL"], "1800")


class OpenItems(Base):
    def test_no_push_when_complete(self):
        self.subscribe(UA, 1)
        self.set_done(0, 1, 2)
        self.assertIsNone(self.at(START + dt.timedelta(minutes=1)))
        self.assertEqual(self.calls, [])
        self.assertNotIn("pre_candles_date", self.sched())

    def test_complete_or_claimed_list_is_cheap(self):
        """the fast path: a complete list (or a day already claimed) costs no HA candle lookup and no store write"""
        self.subscribe(UA, 1)
        self.set_done(0, 1, 2)
        with mock.patch.object(S.store(), "mutate", side_effect=AssertionError("write")):
            self.assertIsNone(self.at(START + dt.timedelta(minutes=1)))
        self.set_done(0, 1, 2, done=False)
        S.store().mutate(lambda st, rev: (True, st.setdefault("sched", {}).update(pre_candles_date="2026-11-13")))
        with mock.patch.object(S.store(), "mutate", side_effect=AssertionError("write")):
            self.assertIsNone(self.at(START + dt.timedelta(minutes=2)))
        self.assertEqual((self.calls, self.cl), ([], []))

    def test_claim_rechecks_against_a_concurrent_writer(self):
        """between the tick's read and its claim the list may be completed / the day claimed (another process, the UI):
        the claim re-reads inside the store lock and sends nothing"""
        self.subscribe(UA, 1)
        stale = S.store().read()
        self.set_done(0, 1, 2)                                   # 1) the list got completed meanwhile
        with mock.patch.object(S.store(), "read", return_value=json.loads(json.dumps(stale))):
            self.assertIsNone(self.at(START + dt.timedelta(minutes=1)))
        self.assertNotIn("pre_candles_date", self.sched())
        self.set_done(0, 1, 2, done=False)                       # 2) another process claimed the day meanwhile
        S.store().mutate(lambda st, rev: (True, st.setdefault("sched", {}).update(pre_candles_date="2026-11-13", pre_candles_outcome="queued")))
        with mock.patch.object(S.store(), "read", return_value=json.loads(json.dumps(stale))):
            self.assertIsNone(self.at(START + dt.timedelta(minutes=2)))
        self.assertEqual(self.calls, [])

    def test_no_push_when_list_empty(self):
        self.subscribe(UA, 1)
        S.store().mutate(lambda st, rev: (True, st["instance"].update(items=[])))
        self.assertIsNone(self.at(START))
        self.assertEqual(self.calls, [])

    def test_no_push_without_instance(self):
        self.subscribe(UA, 1)
        S.store().mutate(lambda st, rev: (True, st.update(instance=None)))
        self.assertIsNone(self.at(START))
        S.store().mutate(lambda st, rev: (True, st.update(instance=dict(date="2026-11-06", items=[{"id": "t_1", "text": "x", "done": False}]))))
        self.assertIsNone(self.at(START + dt.timedelta(minutes=1)))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.err.getvalue().count("skip reason=no_instance event=pre_candles"), 1)

    def test_reopened_item_inside_window_sends(self):
        self.subscribe(UA, 1)
        self.set_done(0, 1, 2)
        self.assertIsNone(self.at(START + dt.timedelta(minutes=10)))
        self.set_done(1, done=False)
        self.assertEqual(self.at(START + dt.timedelta(minutes=20)), "queued")
        self.assertTrue(self.body().endswith("נשארה מטלה אחת: נרות"))

    def test_count_and_names_only_open(self):
        self.subscribe(UA, 1)
        self.template("א", "ב", "ג", "ד")
        S.store().mutate(lambda st, rev: (True, st.update(instance=None)))
        self.instance()
        self.set_done(1)
        self.at(START)
        self.assertEqual(self.body(), "עוד שעה הדלקת נרות, נשארו 3 מטלות: א, ג, ד")

    def test_one_open_grammar(self):
        self.subscribe(UA, 1)
        self.set_done(0, 2)
        self.at(START)
        self.assertEqual(self.body(), "עוד שעה הדלקת נרות, נשארה מטלה אחת: נרות")

    def test_two_open(self):
        self.subscribe(UA, 1)
        self.set_done(2)
        self.at(START)
        self.assertEqual(self.body(), "עוד שעה הדלקת נרות, נשארו 2 מטלות: חלות, נרות")

    def test_body_clipped_to_limit_with_ellipsis(self):
        self.subscribe(UA, 1)
        texts = ["מטלה %02d " % i + "א" * 50 for i in range(30)]
        self.template(*texts)
        S.store().mutate(lambda st, rev: (True, st.update(instance=None)))
        self.instance()
        self.at(START)
        b = self.body()
        self.assertLessEqual(len(b), P.BODY_MAX)
        self.assertTrue(b.endswith("…"))
        self.assertTrue(b.startswith("עוד שעה הדלקת נרות, נשארו 30 מטלות: " + texts[0] + ", " + texts[1]))
        self.assertNotIn(texts[-1], b)
        listed = b[:-1].split(": ", 1)[1].split(", ")
        self.assertTrue(all(x in texts for x in listed), listed)          # whole items only

    def test_clip_units(self):
        self.assertEqual(P._clip("p: ", ["a", "b"]), "p: a, b")
        one = P._clip("p: ", ["x" * 300])
        self.assertEqual((len(one), one[-1], one[:4]), (P.BODY_MAX, "…", "p: x"))
        exact = P._clip("p: ", ["y" * (P.BODY_MAX - 3)])
        self.assertEqual(len(exact), P.BODY_MAX)
        self.assertFalse(exact.endswith("…"))


class Dedupe(Base):
    def test_once_per_day_and_restart_safe(self):
        self.subscribe(UA, 1)
        self.subscribe(UB, 1)
        self.assertEqual(self.at(START + dt.timedelta(minutes=1)), "queued")
        self.assertIsNone(self.at(START + dt.timedelta(minutes=2)))
        S.setup(self.stmp.name)                      # restart: a new store object over the same file, a new process' empty _seen
        with P._lock:
            P._seen.clear()
        self.assertIsNone(self.at(START + dt.timedelta(minutes=30)))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.sched(), {"pre_candles_date": "2026-11-13", "pre_candles_outcome": "queued"})

    def test_failed_send_keeps_the_claim(self):
        """Documented choice = the existing times/shalom pattern: claimed before the hand-over, so a failed send is not retried."""
        self.subscribe(UA, 1)
        self.replies = [500, 503]
        with mock.patch.object(P.time, "sleep"):
            self.assertEqual(self.at(START), "queued")
        self.assertIn("devices_ok=0/1", self.err.getvalue())
        self.assertIsNone(self.at(START + dt.timedelta(minutes=1)))
        self.assertEqual(len(self.calls), 2)          # the first send + its one 5xx retry, nothing on the next tick
        self.assertEqual(self.sched()["pre_candles_date"], "2026-11-13")

    def test_crash_after_claim_never_doubles(self):
        self.subscribe(UA, 1)
        with mock.patch.object(P, "_queue", side_effect=RuntimeError("boom")):
            self.assertEqual(self.at(START), "error")
        self.assertIsNone(self.at(START + dt.timedelta(minutes=1)))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.sched()["pre_candles_outcome"], "claimed")

    def test_next_friday_is_a_new_slot(self):
        self.subscribe(UA, 1)
        self.at(START)
        nxt = dt.date(2026, 11, 20)
        self.now = START + dt.timedelta(days=7)
        self.instance(nxt)
        self.candle = (CANDLES + dt.timedelta(days=7), "ha")
        self.assertEqual(self.at(START + dt.timedelta(days=7)), "queued")
        self.assertEqual(len(self.calls), 2)

    def test_times_and_shalom_marks_kept(self):
        self.subscribe(UA, 1)
        S.store().mutate(lambda st, rev: (True, st.setdefault("sched", {}).update(times_date="2026-11-13", times_outcome="queued")))
        self.at(START)
        self.assertEqual(self.sched(), {"times_date": "2026-11-13", "times_outcome": "queued",
                                        "pre_candles_date": "2026-11-13", "pre_candles_outcome": "queued"})


class Candles(Base):
    def test_unknown_candle_time_fails_closed(self):
        self.subscribe(UA, 1)
        self.candle = (None, "fallback")
        self.assertIsNone(self.at(START))
        self.assertIsNone(self.at(START + dt.timedelta(minutes=1)))
        self.assertEqual(self.calls, [])
        self.assertNotIn("pre_candles_date", self.sched())
        self.assertEqual(self.err.getvalue().count("skip reason=candles_unknown event=pre_candles"), 1)

    def test_candle_error_fails_closed(self):
        self.subscribe(UA, 1)
        self.candle = OSError("deadline")
        self.assertIsNone(self.at(START))
        self.assertEqual(self.calls, [])
        self.assertIn("pre_candles candles error OSError", self.err.getvalue())

    def test_invalid_candle_times_fail_closed(self):
        self.subscribe(UA, 1)
        for bad in (CANDLES.replace(tzinfo=None), CANDLES + dt.timedelta(days=1), CANDLES - dt.timedelta(days=1),
                    CANDLES.replace(hour=11, minute=59), CANDLES.replace(hour=21, minute=0), "16:20"):
            with P._lock:
                P._once.clear()
            self.err.seek(0)
            self.err.truncate()
            self.candle = (bad, "ha")
            self.assertIsNone(self.at(START), bad)
            self.assertIn("skip reason=candles_unknown event=pre_candles", self.err.getvalue(), bad)
        self.assertEqual(self.calls, [])
        self.assertNotIn("pre_candles_date", self.sched())

    def test_other_zone_is_converted(self):
        self.subscribe(UA, 1)
        self.candle = (CANDLES.astimezone(dt.timezone.utc), "ha")
        self.assertEqual(self.at(START), "queued")

    def test_fallback_guess_is_not_a_known_time(self):
        """r2 B1: jewish_cal's 'fallback' (HA down, nothing cached) = unknown: no send, no claim; HA back later the same day -> sends"""
        self.subscribe(UA, 1)
        self.candle = (dt.datetime(2026, 11, 13, 15, 30, tzinfo=TZ), "fallback")
        for t in (dt.datetime(2026, 11, 13, 14, 45, tzinfo=TZ), START):
            self.assertIsNone(self.at(t))
        self.assertEqual(self.calls, [])
        self.assertNotIn("pre_candles_date", self.sched())
        self.assertEqual(self.err.getvalue().count("skip reason=candles_unknown event=pre_candles"), 1)
        self.candle = (CANDLES, "cache")                         # the same-day cache (or HA) is a known time
        self.assertEqual(self.at(START + dt.timedelta(minutes=1)), "queued")

    def _ha_down_no_cache(self, friday, at, guess):
        """the REAL jewish_cal.candle_lighting with HA unset (= down) and nothing remembered for that Friday"""
        S.store().mutate(lambda st, rev: (True, st.update(instance=None)))
        self.instance(friday)
        self.subscribe(UA, 1)
        self.assertIsNone(J.remembered_candles(friday))
        self.assertEqual(REAL_CANDLES(friday), (guess, "fallback"))   # what r1 would have used
        with mock.patch.object(J, "candle_lighting", side_effect=REAL_CANDLES), mock.patch.object(hebcal, "is_yomtov", return_value=False):
            for t in (at, guess - dt.timedelta(minutes=60), guess - dt.timedelta(seconds=61)):
                self.assertIsNone(self.at(t), t)
        self.assertEqual(self.calls, [])
        self.assertNotIn("pre_candles_date", self.sched())
        self.assertIn("skip reason=candles_unknown event=pre_candles date=%s" % friday.isoformat(), self.err.getvalue())

    def test_b1_october_ha_down_no_cache_no_send(self):
        """the review's repro: Fri 23.10.2026 (still DST): guess 18:30, real candles ~17:10 (Jerusalem) -> r1 sent at 17:40, after candles"""
        d = dt.date(2026, 10, 23)
        self._ha_down_no_cache(d, dt.datetime(2026, 10, 23, 17, 40, tzinfo=TZ), dt.datetime(2026, 10, 23, 18, 30, tzinfo=TZ))

    def test_b1_summer_ha_down_no_cache_no_send(self):
        d = dt.date(2026, 7, 10)
        self._ha_down_no_cache(d, dt.datetime(2026, 7, 10, 17, 45, tzinfo=TZ), dt.datetime(2026, 7, 10, 18, 30, tzinfo=TZ))

    def test_b1_winter_ha_down_no_cache_no_send(self):
        d = dt.date(2026, 12, 18)
        self._ha_down_no_cache(d, dt.datetime(2026, 12, 18, 14, 45, tzinfo=TZ), dt.datetime(2026, 12, 18, 15, 30, tzinfo=TZ))


class Days(Base):
    def test_not_friday_no_push_no_lookup(self):
        """even with a (planted) list dated today, a plain Thursday is not a reminder day"""
        self.subscribe(UA, 1)
        thu = START - dt.timedelta(days=1)
        S.store().mutate(lambda st, rev: (True, st["instance"].update(date="2026-11-12")))
        with mock.patch.object(hebcal, "is_erev_yomtov", return_value=False):
            self.assertIsNone(self.at(thu))
        self.assertEqual((self.calls, self.cl), ([], []))

    def test_erev_chag_without_friday_list(self):
        self.subscribe(UA, 1)
        thu = START - dt.timedelta(days=1)
        with mock.patch.object(hebcal, "is_erev_yomtov", return_value=True):
            self.assertIsNone(self.at(thu))
        self.assertEqual(self.calls, [])
        self.assertIn("skip reason=no_instance event=pre_candles date=2026-11-12", self.err.getvalue())

    def test_erev_chag_with_open_list_sends(self):
        """an erev chag that is a Friday (the list exists): same rule"""
        self.subscribe(UA, 1)
        with mock.patch.object(hebcal, "is_erev_yomtov", return_value=True):
            self.assertEqual(self.at(START), "queued")

    def test_yom_tov_day_no_push(self):
        self.subscribe(UA, 1)
        with mock.patch.object(hebcal, "is_yomtov", return_value=True):
            self.assertIsNone(self.at(START))
        self.assertEqual(self.calls, [])
        self.assertNotIn("pre_candles_date", self.sched())


class Delivery(Base):
    def test_every_device_topic_and_payload(self):
        a, b = self.subscribe(UA, 2), self.subscribe(UB, 1)
        self.at(START)
        self.assertEqual(sorted(c[0] for c in self.calls), sorted(a + b))
        for _ep, h, _b in self.calls:
            self.assertEqual(h["Topic"], "shabbat")
        j = json.loads(self.plain[0].decode())
        self.assertEqual(j, {"v": 1, "kind": "shopping", "event": "pre_candles", "title": "תזכורת לפני הדלקת נרות",
                             "body": "עוד שעה הדלקת נרות, נשארו 3 מטלות: חלות, נרות, פלטה", "tag": "shopping-list"})
        self.assertIn("devices_ok=3/3", self.err.getvalue())

    def test_no_subscribers(self):
        self.assertEqual(self.at(START), "queued")
        self.assertIn("skip reason=no_subs event=pre_candles", self.err.getvalue())

    def test_log_has_counts_only(self):
        eps = self.subscribe(UA, 1)
        self.at(START)
        log = self.err.getvalue()
        self.assertIn("pre_candles queued date=2026-11-13 open=3", log)
        for bad in (eps[0], UA, "חלות", "הדלקת"):
            self.assertNotIn(bad, log)

    def test_never_raises(self):
        with mock.patch.object(S, "store", side_effect=RuntimeError("x")):
            self.assertIsNone(self.at(START))
        with mock.patch.object(P, "pre_candles_time", side_effect=RuntimeError("x")):
            self.assertEqual(self.at(START), "error")


class Wiring(Base):
    def test_hook_chains_after_the_original_once(self):
        order = []
        orig = mock.Mock(side_effect=lambda now=None, ts=None: order.append("orig") or [("friday_times", "skipped_late")])
        with mock.patch.object(S, "tick", orig), mock.patch.object(P, "pre_candles_tick", side_effect=lambda now=None: order.append("pre") or "queued"):
            P.hook_tick()
            P.hook_tick()
            self.assertEqual(S.tick(START, 1.0), [("friday_times", "skipped_late"), ("pre_candles", "queued")])
            self.assertEqual(order, ["orig", "pre"])
            self.assertIs(S.tick._orig, orig)

    def test_hook_runs_even_if_the_original_raises(self):
        seen = []
        with mock.patch.object(S, "tick", mock.Mock(side_effect=OSError("x"))), \
             mock.patch.object(P, "pre_candles_tick", side_effect=lambda now=None: seen.append(now)):
            P.hook_tick()
            with self.assertRaises(OSError):
                S.tick(START, 1.0)
        self.assertEqual(seen, [START])

    def test_hook_logs_state(self):
        P.hook_tick()
        self.assertIn("pre_candles hooked; on lead=60m", self.err.getvalue())
        with mock.patch.dict(os.environ, {"SHABBAT_PRE_CANDLES_ENABLED": "no"}):
            P.hook_tick()
        self.assertIn("pre_candles hooked; off", self.err.getvalue())

    def test_scheduler_loop_runs_the_hook(self):
        """shabbat._loop (the existing 5 s loop) reaches pre_candles_tick through the hooked name."""
        hit = threading.Event()
        with mock.patch.object(S, "TICK_S", 0.01), mock.patch.object(P, "pre_candles_tick", side_effect=lambda now=None: hit.set()):
            P.hook_tick()
            stop = threading.Event()
            th = threading.Thread(target=S._loop, args=(stop,), daemon=True)
            th.start()
            try:
                self.assertTrue(hit.wait(5))
            finally:
                stop.set()
                th.join(5)

    def test_api_run_hooks_before_scheduler(self):
        src = (Path(__file__).resolve().parent.parent / "command_center" / "api.py").read_text(encoding="utf-8")
        run = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "run")
        calls = [ast.unparse(s.value.func) for s in run.body if isinstance(s, ast.Expr) and isinstance(s.value, ast.Call)]
        self.assertLess(calls.index("shabbat_push.install"), calls.index("shabbat_push.hook_tick"))
        self.assertLess(calls.index("shabbat_push.hook_tick"), calls.index("shabbat.start"))

    def test_end_to_end_through_the_scheduler(self):
        """real shabbat.tick + hook: 15:19 nothing, 15:20 the reminder, a 15:30 «שבת שלום» path untouched."""
        P.hook_tick()
        self.subscribe(UA, 1)
        self.assertNotIn(("pre_candles", "queued"), S.tick(START - dt.timedelta(minutes=1), self.ts))
        self.assertIn(("pre_candles", "queued"), S.tick(START, self.ts))
        self.join()
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn(("pre_candles", "queued"), S.tick(START + dt.timedelta(minutes=10), self.ts))


if __name__ == "__main__":
    unittest.main()
