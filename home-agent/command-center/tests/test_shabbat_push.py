"""push-r1.5 (Shabbat part): the shabbat_notify sink. Gates (SHABBAT_PUSH_ENABLED + push-r1 on), validation, stale date, once per
event id, audience = every subscribed device, own Topic, TTL ends at candle lighting / nothing after it, push.send_one's status rules,
the payload the live SW renders, the api.run() order, and the 09:00 scheduler end to end. Fake transport, temp dirs, no network, no HA."""
import ast
import contextlib
import datetime as dt
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shopping_helpers import JsonStoreMixin, shopping  # noqa: F401,E402  (sets up the fake database)
from command_center import jewish_cal as J, push, shabbat as S, shabbat_notify as N, shabbat_push as P  # noqa: E402

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402

TZ = J.tz()
FRI = dt.datetime(2026, 11, 13, 9, 0, 5, tzinfo=TZ)
CANDLES = dt.datetime(2026, 11, 13, 16, 20, tzinfo=TZ)
SUB = "https://home.example.test"
FCM = "https://fcm.googleapis.com/fcm/send/"
UA, UB = "u_" + "a" * 12, "u_" + "b" * 12


def keys():
    k = ec.generate_private_key(ec.SECP256R1())
    pub = k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return push.b64u(pub), push.b64u(os.urandom(16))


def ev(name="friday_times", date="2026-11-13", title="שבת", body="הדלקת נרות 16:20, צאת שבת 17:16."):
    return N.event(name, date, title, body)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        kf = Path(self.tmp.name) / "vapid_private.pem"
        kf.write_bytes(ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        self.env = mock.patch.dict(os.environ, {"PUSH_ENABLED": "1", "PUSH_VAPID_SUB": SUB, "PUSH_VAPID_KEY_FILE": str(kf),
                                                "SHABBAT_PUSH_ENABLED": "1", "HA_REST_URL": "", "HA_URL": "", "HA_REST_TOKEN": ""})
        self.env.start()
        push.load_config(force=True)
        push.init_db()
        push.purge()
        J.reset_cache()
        self.now = FRI
        for target, attr, fn in ((J, "now_il", lambda: self.now),):
            p = mock.patch.object(target, attr, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)
        self.candles = mock.patch.object(J, "candle_lighting", side_effect=lambda d, *a, **k: (CANDLES, "ha"))
        self.candles.start()
        self.calls, self.replies, self.plain = [], [], []
        self.p_post = mock.patch.object(push, "_post", self.fake_post)
        self.p_post.start()
        real_enc = push.encrypt
        self.p_enc = mock.patch.object(push, "encrypt", side_effect=lambda data, *a, **k: self.plain.append(data) or real_enc(data, *a, **k))
        self.p_enc.start()
        self.err = io.StringIO()
        self.r = contextlib.redirect_stderr(self.err)
        self.r.__enter__()
        with P._lock:
            P._seen.clear()
            P._threads.clear()
        N.set_sink(None)

    def tearDown(self):
        self.join()
        self.r.__exit__(None, None, None)
        for p in (self.p_enc, self.p_post, self.candles):
            p.stop()
        N.set_sink(None)
        push.purge()
        self.env.stop()
        push.load_config(force=True)
        J.reset_cache()
        self.tmp.cleanup()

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


class Sink(Base):
    def test_queued_sends_to_every_device_of_every_user(self):
        a, b = self.subscribe(UA, 2), self.subscribe(UB, 1)
        self.assertEqual(P.sink(ev()), "queued")
        self.join()
        self.assertEqual(sorted(c[0] for c in self.calls), sorted(a + b))
        for _ep, h, _b in self.calls:
            self.assertEqual(h["Topic"], "shabbat")
            self.assertEqual(h["Content-Encoding"], "aes128gcm")
            self.assertTrue(h["Authorization"].startswith("vapid t="))
        self.assertIn("devices_ok=3/3", self.err.getvalue())

    def test_payload_is_what_the_live_sw_renders(self):
        self.subscribe(UA, 1)
        P.sink(ev(title="שבת", body="הדלקת נרות 16:20."))
        self.join()
        j = json.loads(self.plain[0].decode())
        self.assertEqual(j, {"v": 1, "kind": "shopping", "event": "friday_times", "title": "שבת", "body": "הדלקת נרות 16:20.",
                             "tag": "shopping-list"})

    def test_payload_has_no_ids_or_urls(self):
        self.subscribe(UA, 1)
        P.sink(ev())
        self.join()
        raw = self.plain[0].decode()
        for bad in ("u_", "http", "audience", "@", "/#"):
            self.assertNotIn(bad, raw)

    def test_log_has_counts_only(self):
        eps = self.subscribe(UA, 1)
        P.sink(ev())
        self.join()
        log = self.err.getvalue()
        for bad in (eps[0], UA, "שבת", "הדלקת"):
            self.assertNotIn(bad, log)

    def test_same_event_id_only_once(self):
        self.subscribe(UA, 1)
        self.assertEqual(P.sink(ev("shabbat_shalom", title="שבת שלום!", body="כל 2 המטלות של שישי הושלמו.")), "queued")
        self.assertEqual(P.sink(ev("shabbat_shalom", title="שבת שלום!", body="כל 2 המטלות של שישי הושלמו.")), "duplicate")
        self.join()
        self.assertEqual(len(self.calls), 1)

    def test_two_events_same_day_are_two_ids(self):
        self.subscribe(UA, 1)
        self.assertEqual(P.sink(ev("friday_times")), "queued")
        self.assertEqual(P.sink(ev("shabbat_shalom", title="שבת שלום!", body="x")), "queued")
        self.join()
        self.assertEqual(len(self.calls), 2)

    def test_stale_date_refused(self):
        self.subscribe(UA, 1)
        self.assertEqual(P.sink(ev(date="2026-11-06")), "stale_date")
        self.join()
        self.assertEqual(self.calls, [])

    def test_invalid_events_refused(self):
        self.subscribe(UA, 1)
        good = ev()
        bad = [None, "x", dict(good, kind="shopping"), dict(good, event="other"), dict(good, id="shabbat:friday_times:2026-11-14"),
               dict(good, id="shabbat:shabbat_shalom:2026-11-13"), dict(good, title=""), dict(good, body="  "), dict(good, title=5),
               dict(good, id="x" + good["id"])]
        for b in bad:
            self.assertEqual(P.sink(b), "invalid", b)
        self.join()
        self.assertEqual(self.calls, [])

    def test_push_off_sends_nothing(self):
        self.subscribe(UA, 1)
        with mock.patch.dict(os.environ, {"PUSH_ENABLED": "0"}):
            push.load_config(force=True)
            self.assertEqual(P.sink(ev()), "push_off")
        self.join()
        self.assertEqual(self.calls, [])

    def test_push_turned_off_between_queue_and_send(self):
        self.subscribe(UA, 1)
        cfg_off = {"on": False, "reason": "disabled"}
        with mock.patch.object(push, "load_config", return_value=cfg_off):
            self.assertEqual(P.deliver(ev()), ("push_off", 0, 0))
        self.assertEqual(self.calls, [])

    def test_no_subscriptions(self):
        self.assertEqual(P.deliver(ev()), ("no_subs", 0, 0))
        self.assertIn("skip reason=no_subs", self.err.getvalue())

    def test_sink_never_raises(self):
        with mock.patch.object(push, "enabled", side_effect=RuntimeError("boom")):
            self.assertEqual(P.sink(ev()), "error")
        with mock.patch.object(push, "users", side_effect=RuntimeError("boom")):
            self.assertEqual(P.deliver(ev()), ("error", 0, 0))


class Ttl(Base):
    def test_ttl_ends_at_candle_lighting(self):
        self.now = CANDLES - dt.timedelta(minutes=30)
        self.assertEqual(P.ttl_for(CANDLES.date()), 1800)

    def test_ttl_capped_at_4h(self):
        self.now = FRI
        self.assertEqual(P.ttl_for(CANDLES.date()), 4 * 3600)

    def test_ttl_floor_60s(self):
        self.now = CANDLES - dt.timedelta(seconds=10)
        self.assertEqual(P.ttl_for(CANDLES.date()), 60)

    def test_nothing_after_candles(self):
        self.subscribe(UA, 1)
        for delta in (0, 1, 3600):
            self.now = CANDLES + dt.timedelta(seconds=delta)
            self.assertEqual(P.ttl_for(CANDLES.date()), 0)
        self.assertEqual(P.deliver(ev("shabbat_shalom", title="שבת שלום!", body="x")), ("after_candles", 0, 0))
        self.assertEqual(self.calls, [])

    def test_candles_unknown_default_ttl(self):
        with mock.patch.object(J, "candle_lighting", return_value=(None, "fallback")):
            self.assertEqual(P.ttl_for(CANDLES.date()), 4 * 3600)
        with mock.patch.object(J, "candle_lighting", side_effect=OSError("ha down")):   # r2 N5: 09:00 -> the 15:30 fallback, still capped at 4h
            self.assertEqual(P.ttl_for(CANDLES.date()), 4 * 3600)

    def test_candles_error_uses_fallback_not_4h(self):   # r2 N5 (איפכא): an HA error never lets a push outlive candle lighting
        day = CANDLES.date()
        with mock.patch.object(J, "candle_lighting", side_effect=OSError("deadline")):
            self.now = dt.datetime(2026, 11, 13, 15, 0, tzinfo=TZ)
            self.assertEqual(P.ttl_for(day), 1800)                      # winter fallback 15:30
            self.now = dt.datetime(2026, 11, 13, 15, 31, tzinfo=TZ)
            self.assertEqual(P.ttl_for(day), 0)
            self.now = dt.datetime(2026, 6, 12, 18, 0, tzinfo=TZ)
            self.assertEqual(P.ttl_for(dt.date(2026, 6, 12)), 1800)     # summer fallback 18:30

    def test_ttl_header_sent(self):
        self.subscribe(UA, 1)
        self.now = CANDLES - dt.timedelta(minutes=10)
        P.sink(ev())
        self.join()
        self.assertEqual(self.calls[0][1]["TTL"], "600")


class Status(Base):
    def test_404_410_delete(self):
        a = self.subscribe(UA, 2)
        self.replies = [404, 410]
        self.assertEqual(P.deliver(ev()), ("failed", 0, 2))
        self.assertEqual(push.count(), 0)
        self.assertTrue(a)

    def test_429_one_retry(self):
        self.subscribe(UA, 1)
        self.replies = [(429, "0"), 201]
        self.assertEqual(P.deliver(ev(), sleep=lambda s: None), ("sent", 1, 1))
        self.assertEqual(len(self.calls), 2)

    def test_5xx_twice_failed(self):
        self.subscribe(UA, 1)
        self.replies = [500, 503]
        slept = []
        self.assertEqual(P.deliver(ev(), sleep=slept.append), ("failed", 0, 1))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(slept, [1.0])                  # one retry only, no wait after the second answer
        self.assertIn("send failed 503", self.err.getvalue())

    def test_400_bumps_fail(self):
        self.subscribe(UA, 1)
        self.replies = [400]
        P.deliver(ev())
        self.assertEqual(push.subs_of(UA)[0]["fails"], 1)

    def test_transport_error(self):
        self.subscribe(UA, 1)
        self.replies = [OSError("down")]
        self.assertEqual(P.deliver(ev()), ("failed", 0, 1))

    def test_bad_endpoint_deleted_not_sent(self):
        self.subscribe(UA, 1)
        with mock.patch.object(push, "endpoint_ok", return_value=False):
            self.assertEqual(P.deliver(ev()), ("failed", 0, 1))
        self.assertEqual(self.calls, [])
        self.assertEqual(push.count(), 0)

    def test_shopping_send_one_untouched(self):
        """push.py is not modified by this patch: its Topic stays shopping-list."""
        self.assertEqual(push.TOPIC, "shopping-list")
        self.assertIsNot(P.send_one, push.send_one)


class Wiring(Base):
    def test_emit_gate_off_no_send(self):
        self.subscribe(UA, 1)
        P.install()
        with mock.patch.dict(os.environ, {"SHABBAT_PUSH_ENABLED": "0"}):
            self.assertEqual(N.emit("friday_times", "2026-11-13", "שבת", "x"), "disabled")
        self.join()
        self.assertEqual(self.calls, [])

    def test_emit_gate_on_queued(self):
        self.subscribe(UA, 1)
        P.install()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(N.emit("friday_times", "2026-11-13", "שבת", "x"), "queued")
        self.join()
        self.assertEqual(len(self.calls), 1)

    def test_install_logs_state(self):
        P.install()
        self.assertIn("sink on; shabbat push enabled; push on", self.err.getvalue())

    def test_api_run_installs_before_scheduler(self):
        src = (Path(__file__).resolve().parent.parent / "command_center" / "api.py").read_text(encoding="utf-8")
        run = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "run")
        calls = [ast.unparse(s.value.func) for s in run.body if isinstance(s, ast.Expr) and isinstance(s.value, ast.Call)]
        self.assertLess(calls.index("push.start"), calls.index("shabbat_push.install"))
        self.assertLess(calls.index("shabbat_push.install"), calls.index("shabbat.start"))


class SchedulerEndToEnd(Base):
    def setUp(self):
        super().setUp()
        self.stmp = tempfile.TemporaryDirectory()
        S.setup(self.stmp.name)
        self.ts = 1_000_000.0
        p = mock.patch.object(S.time, "time", side_effect=lambda: self.ts)
        p.start()
        self.addCleanup(p.stop)
        P.install()
        self.out = contextlib.redirect_stdout(io.StringIO())
        self.out.__enter__()

    def tearDown(self):
        self.out.__exit__(None, None, None)
        S.configure(None)
        self.stmp.cleanup()
        super().tearDown()

    def test_0900_times_reach_devices_once(self):
        self.subscribe(UA, 1)
        self.subscribe(UB, 1)
        self.now = FRI.replace(hour=8, minute=59)
        self.assertEqual(S.tick(self.now, self.ts), [])
        self.now = FRI
        self.assertEqual(S.tick(self.now, self.ts), [("friday_times", "queued")])
        self.join()
        self.assertEqual(len(self.calls), 2)
        for minute in (1, 5, 29):
            self.now = FRI.replace(minute=minute)
            self.assertEqual(S.tick(self.now, self.ts), [])
        S.setup(self.stmp.name)        # restart: a new store object over the same file, a new process' empty _seen
        with P._lock:
            P._seen.clear()
        self.now = FRI.replace(minute=40)
        self.assertEqual(S.tick(self.now, self.ts), [])
        self.join()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(S.store().read()["sched"], {"times_date": "2026-11-13", "times_outcome": "queued"})

    def test_late_start_no_catch_up(self):
        self.subscribe(UA, 1)
        self.now = FRI.replace(hour=9, minute=31)
        self.assertEqual(S.tick(self.now, self.ts), [("friday_times", "skipped_late")])
        self.join()
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
