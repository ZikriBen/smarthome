"""HRR1: the monthly Hapoalim reminder (Hermes side: cc_approvals.HapoalimReminder + the adapter task). Pure logic + the real adapter glue (upstream imports stubbed,
like test_adapter_glue) against a local fake Command Center on 127.0.0.1. Telegram sends are recorded, never made.

Placeholders only: no real chat id or token; the home chat is built from cc_approvals' never-target suffix at runtime.
"""
import asyncio
import json
import logging
import os
import sys
import tempfile
import threading
import types
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cc_approvals as cca  # noqa: E402
from test_adapter_glue import ADAPTER, LOAD_ERROR  # noqa: E402

BEN, OTHER = "100000001", "100000002"
_REAL_CONNECT = __import__("socket").socket.connect
NET = []


def _guard_connect(self, address):
    host = address[0] if isinstance(address, tuple) else str(address)
    if host not in ("127.0.0.1", "::1"):
        NET.append(host)
        raise OSError("network disabled in tests")
    return _REAL_CONNECT(self, address)


def setUpModule():
    __import__("socket").socket.connect = _guard_connect


def tearDownModule():
    __import__("socket").socket.connect = _REAL_CONNECT
    assert not NET, f"non-loopback connects: {len(NET)}"
CB_TOKEN = "cb-" + "r" * 30
IDENT = "ab" * 9


def ts(y, m, d, h=12):
    return datetime(y, m, d, h, 0, tzinfo=cca.HR_TZ).timestamp()


class FakeCC:
    """In-process stand-in for Command Center: one monthly record, one approval table."""

    def __init__(self, coverage="missing"):
        self.coverage, self.months, self.cards, self.calls = coverage, {}, {}, []

    def check(self, month):
        self.calls.append(month)
        if month in self.months:
            r = self.months[month]
            out = {"status": "already_done", "month": month, "result": r["result"]}
            if r.get("approval_id"):
                out.update(approval_id=r["approval_id"], approval_status=self.cards[r["approval_id"]])
            return out
        if self.coverage == "covered":
            self.months[month] = {"result": "covered"}
            return {"status": "covered", "month": month}
        if self.coverage == "stopped":
            return {"status": "deferred", "reason": "stopped_today", "month": month}
        ident = format(len(self.cards) + 1, "018x")
        self.cards[ident] = "pending"
        self.months[month] = {"result": "card", "approval_id": ident}
        return {"status": "card", "month": month, "approval_id": ident, "gaps": 1,
                "missing": [{"from": "2026-10-16", "to": "2026-10-31"}]}

    def view(self, ident):
        return {"approval_id": ident, "status": self.cards.get(ident, "unknown"), "expires_at": 9e12,
                "summary": "סנכרון עו״ש בנק הפועלים 2026-10-16..היום (התחברות אחת; SMS רק אם הבנק יבקש)"}


class AsyncCC:
    def __init__(self, fake):
        self.fake = fake

    async def check(self, month):
        return self.fake.check(month)

    async def get(self, ident):
        return self.fake.view(ident)

    async def decide(self, ident, decision, via, actor):
        self.fake.cards[ident] = "executed" if decision == "approve" else "denied"
        return {"status": self.fake.cards[ident], "decided": {"via": via, "actor": actor, "decided_at": 1}}


class FakeUI:
    def __init__(self):
        self.edits = []

    async def edit_prompt(self, chat_id, message_id, text, keyboard=None):
        self.edits.append((chat_id, message_id, text))

    async def send_control(self, chat_id, text, reply_to_message_id=None):
        pass


class Logic(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = FakeCC()
        self.cc = AsyncCC(self.fake)
        self.ctl = cca.ApprovalController(cca.Registry(":memory:"), self.cc, FakeUI())
        self.sent, self.logs, self.cards = [], [], []
        self.now = ts(2026, 11, 1, 10)
        env = {cca.MIRROR_TARGET_ENV: BEN, "TELEGRAM_ALLOWED_USERS": f"{BEN},{OTHER}"}
        self.target = cca.resolve_mirror_target(env, [])
        self.assertEqual(self.target.chat_id, BEN)
        self.state = cca.HapoalimReminderState(os.path.join(self.tmp.name, cca.HR_STATE_FILE))
        self.off = os.path.join(self.tmp.name, cca.HR_OFF_FILE)
        self.rem = self.make()

    def tearDown(self):
        joined = "\n".join(self.logs)
        for secret in (BEN, OTHER, CB_TOKEN):
            self.assertNotIn(secret, joined)
        self.assertTrue({c for c, _t, _r in self.sent} <= {BEN})
        self.tmp.cleanup()

    def make(self):
        async def send(chat, text, rows):
            self.sent.append((chat, text, rows))
            return str(500 + len(self.sent))
        return cca.HapoalimReminder(self.cc, self.ctl, self.target, send, self.state, off_file=self.off,
                                   clock=lambda: self.now, on_card=self.cards.append, log=self.logs.append)

    def tick(self, rem=None):
        return asyncio.run((rem or self.rem).tick())

    def test_due_window(self):
        self.assertIsNone(cca.hr_due_month(ts(2026, 11, 1, 9)))
        self.assertEqual(cca.hr_due_month(ts(2026, 11, 1, 10)), "2026-11")
        self.assertEqual(cca.hr_due_month(ts(2026, 11, 7, 23)), "2026-11")
        self.assertIsNone(cca.hr_due_month(ts(2026, 11, 8, 0)))
        self.assertIsNone(cca.hr_due_month(ts(2026, 10, 29, 15)))
        self.assertEqual(cca.hr_due_month(ts(2027, 1, 3)), "2027-01")

    def test_not_due_no_call(self):
        self.now = ts(2026, 10, 29, 15)
        self.assertEqual(self.tick(), "idle")
        self.assertEqual(self.fake.calls, [])

    def test_full_coverage_no_card(self):
        self.fake.coverage = "covered"
        self.assertEqual(self.tick(), "covered")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.tick(), "idle")
        self.assertEqual(self.fake.calls, ["2026-11"])
        self.assertTrue(any("covered, no card" in m for m in self.logs))

    def test_missing_month_exactly_one_card(self):
        self.assertEqual(self.tick(), "sent")
        self.assertEqual(len(self.sent), 1)
        chat, text, rows = self.sent[0]
        self.assertEqual(chat, BEN)
        self.assertIn("תזכורת חודשית", text)
        self.assertIn("2026-10-16", text)
        self.assertIn("SMS", text)
        ident = format(1, "018x")
        self.assertEqual(rows, [[{"label": "✅ אשר", "data": f"cc:a:{ident}"}, {"label": "❌ דחה", "data": f"cc:d:{ident}"}]])
        self.assertTrue(self.ctl.registry.has(ident))
        self.assertEqual(len(self.cards), 1)

    def test_second_run_same_month_no_duplicate(self):
        self.tick()
        for h in (11, 15, 20):
            self.now = ts(2026, 11, 1, h)
            self.assertEqual(self.tick(), "idle")
        # a fresh process (Hermes restarted): state file says done; even without it, CC + registry dedupe
        self.assertEqual(self.tick(self.make()), "idle")
        os.unlink(self.state.path)
        self.assertEqual(self.tick(self.make()), "exists")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.fake.cards), 1)

    def test_next_month_new_card(self):
        self.tick()
        self.now = ts(2026, 12, 1, 10)
        self.assertEqual(self.tick(), "sent")
        self.assertEqual(len(self.sent), 2)

    def test_deferred_retries_after_backoff(self):
        self.fake.coverage = "stopped"
        self.assertEqual(self.tick(), "deferred")
        self.assertEqual(self.tick(), "waiting")
        self.now += cca.HR_RETRY_SECONDS + 1
        self.fake.coverage = "missing"
        self.assertEqual(self.tick(), "sent")
        self.assertEqual(len(self.sent), 1)

    def test_cc_unreachable_defers(self):
        class Down:
            async def check(self, month):
                raise ConnectionRefusedError("x")
        rem = self.make()
        rem.cc = Down()
        self.assertEqual(self.tick(rem), "deferred")
        self.assertEqual(self.sent, [])
        self.assertFalse(self.state.done("2026-11"))

    def test_send_failure_retries_not_marked(self):
        async def fail(chat, text, rows):
            return None
        rem = self.make()
        rem.send_card = fail
        self.assertEqual(self.tick(rem), "deferred")
        self.assertFalse(self.state.done("2026-11"))
        self.now += cca.HR_RETRY_SECONDS + 1
        self.assertEqual(self.tick(), "sent")
        self.assertEqual(len(self.fake.cards), 1)

    def test_decided_card_not_resent(self):
        self.tick()
        os.unlink(self.state.path)
        ident = format(1, "018x")
        self.fake.cards[ident] = "denied"
        ctl2 = cca.ApprovalController(cca.Registry(":memory:"), self.cc, FakeUI())   # registry lost too
        rem = self.make()
        rem.ctl = ctl2
        self.assertEqual(self.tick(rem), "not_pending")
        self.assertEqual(len(self.sent), 1)

    def test_soft_off_file(self):
        open(self.off, "w").close()
        self.assertEqual(self.tick(), "off")
        self.assertEqual(self.fake.calls, [])

    def test_home_chat_never_a_target(self):
        home = "200000" + cca.NEVER_TARGET_SUFFIXES[0]
        t = cca.resolve_mirror_target({cca.MIRROR_TARGET_ENV: home, "TELEGRAM_ALLOWED_USERS": home}, [])
        self.assertIsNone(t.chat_id)
        rem = self.make()
        rem.target = cca.MirrorTarget(home, "forced")       # even a forced target is refused at send time
        self.assertEqual(self.tick(rem), "refused")
        self.assertEqual(self.sent, [])

    def test_same_module_as_adapter(self):
        if ADAPTER is not None:
            self.assertIs(ADAPTER._cca, cca)

    def test_tap_approve_goes_through_controller(self):
        self.tick()
        ident = format(1, "018x")
        asyncio.run(self.ctl.on_button(ident, "approve", "Ben"))
        self.assertEqual(self.fake.cards[ident], "executed")


class _CCHandler(BaseHTTPRequestHandler):
    fake = None

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        if self.headers.get("X-Command-Center-Callback") != CB_TOKEN or self.path != cca.HR_PATH:
            return self._send(401, {"error": "unauthorized"})
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
        self._send(200, self.fake.check(body.get("month")))

    def do_GET(self):
        if self.headers.get("X-Command-Center-Callback") != CB_TOKEN or not self.path.startswith("/v1/approvals/"):
            return self._send(401, {"error": "unauthorized"})
        self._send(200, self.fake.view(self.path.rsplit("/", 1)[1]))


@unittest.skipIf(ADAPTER is None, f"adapter import failed: {LOAD_ERROR!r}")
class Glue(unittest.TestCase):
    def setUp(self):
        self.home = "200000" + ADAPTER._cca.NEVER_TARGET_SUFFIXES[0]
        self.fake = FakeCC()
        handler = type("H", (_CCHandler,), {"fake": self.fake})
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        self.env = {"HERMES_HOME": self.tmp.name, "COMMAND_CENTER_CALLBACK_TOKEN": CB_TOKEN,
                    ADAPTER._cca.MIRROR_TARGET_ENV: BEN, "TELEGRAM_ALLOWED_USERS": f"{BEN},{OTHER},{self.home}",
                    "TELEGRAM_HOME_CHANNEL": self.home}
        self.patches = [mock.patch.dict(os.environ, self.env, clear=False),
                        mock.patch.object(ADAPTER, "_COMMAND_CENTER_URL", f"http://127.0.0.1:{self.srv.server_port}"),
                        mock.patch.object(ADAPTER, "normalize_telegram_chat_id", lambda c: str(c)),
                        mock.patch.object(ADAPTER._cca, "hr_due_month", lambda now: "2026-11")]
        for p in self.patches:
            p.start()
        self.sent, self.logs = [], []
        h = logging.Handler()
        h.emit = lambda rec: self.logs.append(rec.getMessage())
        ADAPTER.logger.addHandler(h)
        ADAPTER.logger.setLevel(logging.INFO)
        self.handler = h

    def tearDown(self):
        ADAPTER.logger.removeHandler(self.handler)
        for p in reversed(self.patches):
            p.stop()
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()
        self.assertTrue({str(k["chat_id"]) for k in self.sent} <= {BEN})
        joined = "\n".join(self.logs)
        for secret in (BEN, OTHER, self.home, CB_TOKEN):
            self.assertNotIn(secret, joined)

    def adapter(self):
        a = object.__new__(ADAPTER.TelegramAdapter)
        a.name = "telegram"
        a._bot = mock.MagicMock()
        a._background_tasks = set()
        a.config = types.SimpleNamespace(home_channel=types.SimpleNamespace(chat_id=self.home, user_id=self.home))

        async def send(**kw):
            self.sent.append(kw)
            return types.SimpleNamespace(message_id=len(self.sent))
        a._send_message_with_thread_fallback = send
        return a

    def run_loop(self, a, until):
        async def scenario():
            task = asyncio.ensure_future(a._hapoalim_reminder_loop())
            for _ in range(150):
                await asyncio.sleep(0.02)
                if until():
                    break
            await asyncio.sleep(0.1)
            task.cancel()
            with contextlib_suppress():
                await task
        asyncio.run(scenario())

    def test_loop_sends_one_card_to_dm_only(self):
        a = self.adapter()
        self.run_loop(a, lambda: len(self.sent) >= 1)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(str(self.sent[0]["chat_id"]), BEN)
        self.assertIn("תזכורת חודשית", self.sent[0]["text"])
        self.assertTrue(any("hapoalim reminder on (DM only" in m for m in self.logs))
        # same process, more ticks / a reconnect: no second card
        a2 = self.adapter()
        a2._cc_ctl = a._cc_ctl
        self.run_loop(a2, lambda: False)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.fake.cards), 1)

    def test_off_when_target_missing_or_home(self):
        for value in ("", self.home):
            with mock.patch.dict(os.environ, {ADAPTER._cca.MIRROR_TARGET_ENV: value}):
                self.logs.clear()
                a = self.adapter()
                self.assertIsNone(a._hapoalim_reminder())
                self.assertTrue(any("hapoalim reminder off:" in m for m in self.logs))
        self.assertEqual(self.fake.calls, [])

    def test_send_gate_refuses_other_chat(self):
        a = self.adapter()
        self.assertIsNotNone(a._hapoalim_reminder())
        out = asyncio.run(a._hapoalim_reminder_send(OTHER, "x", []))
        self.assertIsNone(out)
        self.assertEqual(self.sent, [])


class contextlib_suppress:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return True


if __name__ == "__main__":
    unittest.main()
