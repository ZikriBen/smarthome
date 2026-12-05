"""hrr3-cal: the monthly Cal reminder (Hermes side: cc_approvals.CalReminder + the adapter task). Pure logic + the real
adapter glue (upstream imports stubbed, like test_adapter_glue) against a local fake Command Center on 127.0.0.1.
Telegram sends are recorded, never made. Placeholders only: no real chat id or token; the home chat is built from
cc_approvals' never-target suffix at runtime. The Hapoalim reminder is re-checked to be unchanged by this round.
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


CB_TOKEN = "cb-" + "q" * 30


def ts(y, m, d, h=12):
    return datetime(y, m, d, h, 0, tzinfo=cca.HR_TZ).timestamp()


class FakeCC:
    """In-process stand-in for Command Center's cal monthly check: accounts in order, one card at a time."""

    def __init__(self, accounts=("cal-main", "cal-2"), missing=("cal-main", "cal-2")):
        self.accounts, self.missing = list(accounts), set(missing)
        self.results, self.cards, self.calls, self.running = {}, {}, [], False
        self.block = None

    def check(self, month):
        self.calls.append(month)
        if self.block:
            return {"status": "deferred", "reason": self.block, "month": month, "retry_today": False}
        for i, a in enumerate(self.accounts):
            r = self.results.get(a)
            if r and r["result"] != "card":
                continue
            if r:
                st = self.cards[r["approval_id"]]
                if st == "pending":
                    return {"status": "card", "month": month, "account": a, "approval_id": r["approval_id"],
                            "missing": ["2026-10"], "next_accounts": self.accounts[i + 1:]}
                if st == "executed" and self.running:
                    return {"status": "deferred", "reason": "run_in_progress", "month": month, "account": a}
                r["result"] = "ran" if st == "executed" else st
                continue
            if a not in self.missing:
                self.results[a] = {"result": "covered"}
                continue
            ident = format(len(self.cards) + 1, "018x")
            self.cards[ident] = "pending"
            self.results[a] = {"result": "card", "approval_id": ident}
            return {"status": "card", "month": month, "account": a, "approval_id": ident,
                    "missing": ["2026-09", "2026-10"], "next_accounts": self.accounts[i + 1:]}
        return {"status": "done", "month": month, "accounts": {a: r["result"] for a, r in self.results.items()}}

    def view(self, ident):
        return {"approval_id": ident, "status": self.cards.get(ident, "unknown"), "expires_at": 9e12,
                "summary": "סנכרון כרטיסי אשראי כאל, חודשי חיוב 2026-09..2026-12 (התחברות אחת; SMS רק אם כאל תבקש)"}


class AsyncCC:
    def __init__(self, fake):
        self.fake = fake

    async def check(self, month):
        return self.fake.check(month)

    async def get(self, ident):
        return self.fake.view(ident)

    async def decide(self, ident, decision, via, actor):
        self.fake.cards[ident] = "executed" if decision == "approve" else "denied"
        if decision == "approve":
            self.fake.running = True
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
        self.now = ts(2026, 11, 11, 10)
        env = {cca.MIRROR_TARGET_ENV: BEN, "TELEGRAM_ALLOWED_USERS": f"{BEN},{OTHER}"}
        self.target = cca.resolve_mirror_target(env, [])
        self.assertEqual(self.target.chat_id, BEN)
        self.state = cca.CalReminderState(os.path.join(self.tmp.name, cca.CR_STATE_FILE))
        self.off = os.path.join(self.tmp.name, cca.CR_OFF_FILE)
        self.rem = self.make()

    def tearDown(self):
        joined = "\n".join(self.logs)
        for secret in (BEN, OTHER, CB_TOKEN):
            self.assertNotIn(secret, joined)
        for ident in self.fake.cards:
            self.assertNotIn(ident, joined)
        self.assertTrue({c for c, _t, _r in self.sent} <= {BEN})
        self.tmp.cleanup()

    def make(self):
        async def send(chat, text, rows):
            self.sent.append((chat, text, rows))
            return str(500 + len(self.sent))
        return cca.CalReminder(self.cc, self.ctl, self.target, send, self.state, off_file=self.off,
                               clock=lambda: self.now, on_card=self.cards.append, log=self.logs.append)

    def tick(self, rem=None):
        return asyncio.run((rem or self.rem).tick())

    def later(self, s):
        self.now += s

    def test_due_window(self):
        self.assertIsNone(cca.cr_due_month(ts(2026, 11, 1, 10)))         # the 1st is Hapoalim's day, not Cal's
        self.assertIsNone(cca.cr_due_month(ts(2026, 11, 10, 23)))
        self.assertIsNone(cca.cr_due_month(ts(2026, 11, 11, 9)))
        self.assertEqual(cca.cr_due_month(ts(2026, 11, 11, 10)), "2026-11")
        self.assertEqual(cca.cr_due_month(ts(2026, 11, 20, 23)), "2026-11")
        self.assertIsNone(cca.cr_due_month(ts(2026, 11, 21, 0)))
        self.assertEqual(cca.cr_next_day(ts(2026, 11, 11, 15)), ts(2026, 11, 12, 10))

    def test_not_due_no_call(self):
        self.now = ts(2026, 11, 5, 12)
        self.assertEqual(self.tick(), "idle")
        self.assertEqual(self.fake.calls, [])

    def test_all_covered_no_card(self):
        self.fake.missing = set()
        self.assertEqual(self.tick(), "done")
        self.assertEqual(self.sent, [])
        self.later(400)
        self.assertEqual(self.tick(), "idle")
        self.assertEqual(len(self.fake.calls), 1)

    def test_one_account_at_a_time_second_only_after_first_run(self):
        self.assertEqual(self.tick(), "sent")
        self.assertEqual(len(self.sent), 1)
        self.assertIn("כאל (cal-main)", self.sent[0][1])
        self.assertIn("כרטיס נפרד ל-cal-2", self.sent[0][1])
        self.assertIn("SMS יגיע רק אם כאל תבקש", self.sent[0][1])
        self.assertEqual(self.sent[0][2][0][0]["data"], "cc:a:" + format(1, "018x"))
        # before the follow-up time: no call at all
        self.later(60)
        self.assertEqual(self.tick(), "waiting")
        self.later(300)
        self.assertEqual(self.tick(), "exists")              # still pending: the same card, not resent
        self.assertEqual(len(self.sent), 1)
        asyncio.run(self.ctl.on_button(format(1, "018x"), "approve", "Ben"))
        for _ in range(3):
            self.later(301)
            self.assertEqual(self.tick(), "waiting_run")     # the run of cal-main: cal-2 waits
        self.assertEqual(len(self.sent), 1)
        self.fake.running = False
        self.later(301)
        self.assertEqual(self.tick(), "sent")
        self.assertEqual(len(self.sent), 2)
        self.assertIn("כאל (cal-2)", self.sent[1][1])
        self.assertNotIn("כרטיס נפרד", self.sent[1][1])
        asyncio.run(self.ctl.on_button(format(2, "018x"), "deny", "Ben"))
        self.later(301)
        self.assertEqual(self.tick(), "done")
        self.later(301)
        self.assertEqual(self.tick(), "idle")
        self.assertEqual(len(self.sent), 2)

    def test_day_block_no_retry_same_day(self):
        self.fake.block = "PROVIDER_STOPPED_TODAY"
        self.assertEqual(self.tick(), "deferred")
        self.assertTrue(any("no card and no retry today" in m for m in self.logs))
        n = len(self.fake.calls)
        for h in range(1, 14):                                 # the rest of the day: not even a call
            self.now = ts(2026, 11, 11, 10) + h * 3600
            self.assertEqual(self.tick(), "waiting")
        self.assertEqual(len(self.fake.calls), n)
        self.fake.block = None
        self.now = ts(2026, 11, 12, 10)
        self.assertEqual(self.tick(), "sent")

    def test_daily_limit_and_stopped_today_are_day_blocks(self):
        for reason in ("DAILY_LIMIT", "stopped_today"):
            self.fake.block = reason
            self.now = ts(2026, 11, 13, 11)
            rem = self.make()
            self.assertEqual(self.tick(rem), "deferred")
            self.now += 7200
            self.assertEqual(self.tick(rem), "waiting")
        self.assertEqual(self.sent, [])

    def test_cc_unreachable_defers_hourly(self):
        class Down:
            async def check(self, month):
                raise ConnectionRefusedError()
        rem = cca.CalReminder(Down(), self.ctl, self.target, None, self.state, clock=lambda: self.now, log=self.logs.append)
        self.assertEqual(self.tick(rem), "deferred")
        self.later(1800)
        self.assertEqual(self.tick(rem), "waiting")

    def test_send_failure_retries_not_marked(self):
        async def broken(chat, text, rows):
            return None
        rem = cca.CalReminder(self.cc, self.ctl, self.target, broken, self.state, clock=lambda: self.now,
                              log=self.logs.append)
        self.assertEqual(self.tick(rem), "deferred")
        self.assertFalse(self.state.done("2026-11"))
        self.later(3601)
        self.assertEqual(self.tick(), "sent")

    def test_soft_off_file(self):
        open(self.off, "w").close()
        self.assertEqual(self.tick(), "off")
        self.assertEqual(self.fake.calls, [])

    def test_home_chat_never_a_target(self):
        home = "200000" + cca.NEVER_TARGET_SUFFIXES[0]
        env = {cca.MIRROR_TARGET_ENV: home, "TELEGRAM_ALLOWED_USERS": f"{BEN},{home}"}
        self.assertIsNone(cca.resolve_mirror_target(env, [home]).chat_id)

    def test_bad_ids_never_rendered(self):
        text = cca.cr_head_text({"account": "cal-2; rm -rf", "missing": ["x", "2026-09"], "next_accounts": ["BAD ID", "cal-3"]})
        self.assertIn("(cal-main)", text)
        self.assertIn("2026-09", text)
        self.assertNotIn("BAD ID", text)
        self.assertIn("cal-3", text)

    def test_hapoalim_reminder_independent(self):
        # the Hapoalim reminder keeps its own path, schedule, state and off file
        self.assertEqual(cca.HR_PATH, "/v1/hapoalim/monthly-check")
        self.assertEqual((cca.HR_DUE_HOUR, cca.HR_GRACE_DAYS), (10, 7))
        self.assertEqual(cca.hr_due_month(ts(2026, 11, 1, 10)), "2026-11")
        self.assertIsNone(cca.hr_due_month(ts(2026, 11, 11, 10)))
        self.assertNotEqual(cca.HR_STATE_FILE, cca.CR_STATE_FILE)
        self.assertNotEqual(cca.HR_OFF_FILE, cca.CR_OFF_FILE)
        open(self.off, "w").close()                                     # Cal off does not switch Hapoalim off
        self.assertNotEqual(os.path.basename(self.off), cca.HR_OFF_FILE)

    def test_no_otp_or_llm_path(self):
        src = Path(cca.__file__).read_text(encoding="utf-8")
        block = src[src.index("hrr3-cal monthly reminder"):]
        for bad in ("otp_", "OTP_", "#OTP", "codes.sqlite", "run_conversation", "agent.", ".approve(", ".decide("):
            self.assertNotIn(bad, block)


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
        if self.headers.get("X-Command-Center-Callback") != CB_TOKEN or self.path != cca.CR_PATH:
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
                        mock.patch.object(ADAPTER._cca, "cr_due_month", lambda now: "2026-11")]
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
            task = asyncio.ensure_future(a._cal_reminder_loop())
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
        self.assertIn("cal-main", self.sent[0]["text"])
        self.assertTrue(any("cal reminder on (DM only" in m for m in self.logs))
        a2 = self.adapter()
        a2._cc_ctl = a._cc_ctl
        self.run_loop(a2, lambda: False)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.fake.cards), 1)          # cal-2 never got a card while cal-main's is pending

    def test_off_when_target_missing_or_home(self):
        for value in ("", self.home):
            with mock.patch.dict(os.environ, {ADAPTER._cca.MIRROR_TARGET_ENV: value}):
                self.logs.clear()
                a = self.adapter()
                self.assertIsNone(a._cal_reminder())
                self.assertTrue(any("cal reminder off:" in m for m in self.logs))
        with mock.patch.dict(os.environ, {"COMMAND_CENTER_CALLBACK_TOKEN": ""}):
            self.assertIsNone(self.adapter()._cal_reminder())
        self.assertEqual(self.fake.calls, [])

    def test_send_gate_refuses_other_chat(self):
        a = self.adapter()
        self.assertIsNotNone(a._cal_reminder())
        out = asyncio.run(a._cal_reminder_send(OTHER, "x", []))
        self.assertIsNone(out)
        self.assertEqual(self.sent, [])

    def test_both_tasks_wired(self):
        src = Path(ADAPTER.__file__).read_text(encoding="utf-8") if getattr(ADAPTER, "__file__", None) else ""
        if src:
            self.assertIn('_restart_task_attr("_hapoalim_reminder_task"', src)
            self.assertIn('_restart_task_attr("_cal_reminder_task"', src)
            self.assertIn('_cancel_task_attr("_cal_reminder_task"', src)


class contextlib_suppress:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return True


if __name__ == "__main__":
    unittest.main()
