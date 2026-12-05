"""0019 integration: the real adapter glue (upstream imports stubbed, like test_adapter_glue) + the real HTTP clients
(_CommandCenterClient, cc_approvals.ApiServerSessions) against local fake servers:

* fake api_server (loopback, checks ``Authorization: Bearer <test key>``): /api/sessions, /api/sessions/{id}/messages
* fake Command Center (checks the callback header): GET /v1/approvals/<id>, POST …/approve|deny (atomic first wins)
* fake Telegram: records every sendMessage / editMessageText / answerCallbackQuery the adapter makes

Placeholders only: no real chat id, token or key appears here. No network beyond 127.0.0.1.
"""
import asyncio
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_adapter_glue import ADAPTER, LOAD_ERROR  # noqa: E402

BEN, HOME, OTHER = "1000000001", "1000004868", "4000000004"     # placeholders
API_KEY, CB_TOKEN = "test-api-key-not-real", "test-callback-not-real"
A1, A2 = "e1" * 9, "f2" * 9


class FakeWorld:
    def __init__(self):
        self.lock = threading.Lock()
        self.approvals, self.sessions, self.messages = {}, [], {}
        self.decisions, self.api_auth, self.cc_auth = [], [], []

    def approval(self, ident, summary="הפעלה מחדש של jellyfin"):
        with self.lock:
            self.approvals[ident] = {"status": "pending", "summary": summary, "created": time.time(), "decided": None}

    def web_session(self, sid, ident, source="api_server"):
        with self.lock:
            self.sessions.append({"id": sid, "source": source, "last_active": time.time(), "title": "x"})
            self.messages[sid] = [{"id": 1, "role": "user", "content": "תפעיל מחדש"},
                                  {"id": 2, "role": "tool", "tool_name": "propose_docker_restart",
                                   "content": json.dumps({"approval_id": ident, "status": "pending"})},
                                  {"id": 3, "role": "assistant", "content": f"צריך אישור. [[CC_APPROVAL:{ident}]]"}]

    def view(self, ident):
        r = self.approvals.get(ident)
        if r is None:
            return {"approval_id": ident, "status": "unknown"}
        if r["status"] == "pending" and time.time() >= r["created"] + 900:
            r["status"] = "expired"
        return {"approval_id": ident, "status": r["status"], "summary": r["summary"],
                "expires_at": r["created"] + 900, "decided": r["decided"]}

    def decide(self, ident, decision, via, actor):
        with self.lock:
            self.decisions.append((ident, decision, via))
            v = self.view(ident)
            if v["status"] != "pending":
                return dict(v, already_decided=v["status"] != "expired" or v["decided"] is not None)
            r = self.approvals[ident]
            r["status"] = "executed" if decision == "approve" else "denied"
            r["decided"] = {"decision": decision, "via": via, "actor": actor, "decided_at": int(time.time())}
            return dict(self.view(ident), already_decided=False)


def make_server(world, kind):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if kind == "api":
                world.api_auth.append(self.headers.get("Authorization"))
                if self.headers.get("Authorization") != f"Bearer {API_KEY}":
                    return self.reply(401, {"error": "unauthorized"})
                if self.path.startswith("/api/sessions?"):
                    assert "source=api_server" in self.path
                    return self.reply(200, {"object": "list", "data": world.sessions})
                m = re.fullmatch(r"/api/sessions/([^/?]+)/messages\?(.*)", self.path)
                if m:
                    return self.reply(200, {"object": "list", "data": world.messages.get(m.group(1), [])})
                return self.reply(404, {})
            world.cc_auth.append(self.headers.get("X-Command-Center-Callback"))
            if self.headers.get("X-Command-Center-Callback") != CB_TOKEN:
                return self.reply(401, {})
            m = re.fullmatch(r"/v1/approvals/([0-9a-f]{18})", self.path)
            if m:
                with world.lock:
                    return self.reply(200, world.view(m.group(1)))
            return self.reply(404, {})

        def do_POST(self):
            if kind != "cc" or self.headers.get("X-Command-Center-Callback") != CB_TOKEN:
                return self.reply(401, {})
            m = re.fullmatch(r"/v1/approvals/([0-9a-f]{18})/(approve|deny)", self.path)
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if not m:
                return self.reply(404, {})
            return self.reply(200, world.decide(m.group(1), m.group(2), body.get("via"), body.get("actor")))

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class FakeTelegram:
    def __init__(self):
        self.sent, self.edits, self.answers = [], [], []

    async def send(self, **kw):
        self.sent.append(kw)
        return types.SimpleNamespace(message_id=700 + len(self.sent))

    async def edit(self, **kw):
        self.edits.append(kw)

    def chats(self):
        return {str(k["chat_id"]) for k in self.sent + self.edits}


@unittest.skipIf(ADAPTER is None, f"adapter import failed: {LOAD_ERROR!r}")
class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.world = FakeWorld()
        self.api = make_server(self.world, "api")
        self.ccs = make_server(self.world, "cc")
        self.tmp = tempfile.TemporaryDirectory()
        with open(os.path.join(self.tmp.name, "config.yaml"), "w", encoding="utf-8") as fh:
            fh.write(f"platforms:\n  telegram:\n    home_channel:\n      platform: telegram\n      chat_id: '{HOME}'\n"
                     f"      user_id: '{HOME}'\n")
        self.env = {"HERMES_HOME": self.tmp.name, "API_SERVER_KEY": API_KEY, "API_SERVER_PORT": str(self.api.server_port),
                    "COMMAND_CENTER_CALLBACK_TOKEN": CB_TOKEN, "HERMES_WEB_APPROVAL_DM_CHAT_ID": BEN,
                    "TELEGRAM_ALLOWED_USERS": f"{BEN},{OTHER},{HOME}", "TELEGRAM_HOME_CHANNEL": HOME}
        self.patches = [mock.patch.dict(os.environ, self.env),
                        mock.patch.object(ADAPTER, "_COMMAND_CENTER_URL", f"http://127.0.0.1:{self.ccs.server_port}"),
                        mock.patch.object(ADAPTER, "normalize_telegram_chat_id", lambda c: str(c))]
        for p in self.patches:
            p.start()
        self.tg = FakeTelegram()
        self.logs = []
        handler = logging.Handler()
        handler.emit = lambda rec: self.logs.append(rec.getMessage())
        ADAPTER.logger.addHandler(handler)
        ADAPTER.logger.setLevel(logging.INFO)
        self.handler = handler

    def tearDown(self):
        ADAPTER.logger.removeHandler(self.handler)
        for p in reversed(self.patches):
            p.stop()
        self.api.shutdown()
        self.ccs.shutdown()
        self.tmp.cleanup()
        # Never: a send/edit to anything but Ben's DM; never a chat id, key or token in a log line.
        self.assertTrue(self.tg.chats() <= {BEN}, self.tg.chats())
        joined = "\n".join(self.logs)
        for secret in (BEN, HOME, OTHER, API_KEY, CB_TOKEN):
            self.assertNotIn(secret, joined)

    def adapter(self):
        a = object.__new__(ADAPTER.TelegramAdapter)
        a.name = "telegram"
        a._bot = mock.MagicMock()
        a._bot.edit_message_text = self.tg.edit
        a._background_tasks = set()
        a._send_message_with_thread_fallback = self.tg.send
        a.config = types.SimpleNamespace(home_channel=types.SimpleNamespace(chat_id=HOME, user_id=HOME))
        return a

    def query(self, user, chat, mid):
        q = mock.MagicMock()
        q.from_user.id = int(user)
        q.from_user.first_name = "Ben" if user == BEN else "Partner"
        q.message.message_id = mid

        async def answer(text=None, **kw):
            self.tg.answers.append(text)
        q.answer = answer
        return q, {"chat_id": int(chat), "chat_type": "private", "thread_id": None, "user_name": "x"}

    def tap(self, a, ident, user=BEN, chat=BEN, decision="a"):
        q, cb = self.query(user, chat, 701)
        a._callback_authorized = mock.AsyncMock(return_value=True)     # the allowlist gate itself is upstream code
        asyncio.run(a._handle_command_center_approval_callback(q, f"cc:{decision}:{ident}", cb))
        return self.tg.answers[-1]

    def tick(self, a):
        return asyncio.run(a._cc_web_mirror().tick())

    def test_web_first_end_to_end(self):
        self.world.approval(A1)
        self.world.web_session("weblive_1761400000_aaa111", A1)
        a = self.adapter()
        self.assertEqual(self.tick(a)["sent"], 1)
        self.assertEqual(len(self.tg.sent), 1)
        card = self.tg.sent[0]
        self.assertEqual(str(card["chat_id"]), BEN)
        self.assertIn("הפעלה מחדש של jellyfin", card["text"])
        self.assertTrue(all(h == f"Bearer {API_KEY}" for h in self.world.api_auth))
        self.assertTrue(all(h == CB_TOKEN for h in self.world.cc_auth))
        self.world.decide(A1, "approve", "web", "ben@web")           # the kit decides on the web
        self.tick(a)
        self.assertIn("הוכרע ב-web", self.tg.edits[-1]["text"])
        self.assertIsNone(self.tg.edits[-1]["reply_markup"])
        self.assertIn("כבר הוחלט", self.tap(a, A1))
        self.assertEqual([d[2] for d in self.world.decisions], ["web"])   # the late tap never reaches CC
        self.assertEqual(self.world.approvals[A1]["decided"]["via"], "web")
        self.assertTrue(any("web approval mirror on" in line for line in self.logs))

    def test_telegram_first_end_to_end(self):
        self.world.approval(A1)
        self.world.web_session("weblive_1761400000_aaa111", A1)
        a = self.adapter()
        self.tick(a)
        self.assertEqual(self.tap(a, A1), "✅ אושר ובוצע")
        self.assertIn("הוכרע בטלגרם", self.tg.edits[-1]["text"])
        self.assertIsNone(self.tg.edits[-1]["reply_markup"])
        later = self.world.decide(A1, "deny", "web", "ben@web")
        self.assertTrue(later["already_decided"])
        self.assertEqual(later["decided"]["via"], "button")

    def test_race_threads(self):
        self.world.approval(A1)
        self.world.web_session("weblive_1761400000_aaa111", A1)
        a = self.adapter()
        self.tick(a)
        results = {}
        t = threading.Thread(target=lambda: results.update(web=self.world.decide(A1, "deny", "web", "ben@web")))
        t.start()
        toast = self.tap(a, A1)
        t.join()
        self.tick(a)
        winners = [r for r in (results["web"],) if not r.get("already_decided")]
        final = self.world.approvals[A1]
        self.assertIn(final["status"], ("executed", "denied"))
        self.assertEqual(len(self.world.decisions), 2)
        expect = "הוכרע ב-web" if final["decided"]["via"] == "web" else "הוכרע בטלגרם"
        self.assertIn(expect, self.tg.edits[-1]["text"])
        self.assertEqual(bool(winners), final["decided"]["via"] == "web")
        if final["decided"]["via"] == "web":
            self.assertIn("כבר הוחלט", toast)

    def test_expiry_end_to_end(self):
        self.world.approval(A1)
        self.world.approvals[A1]["created"] -= 890                  # 10 s left
        self.world.web_session("weblive_1761400000_aaa111", A1)
        a = self.adapter()
        self.tick(a)
        self.world.approvals[A1]["created"] -= 20                   # 15 min are over (CC and the local clock agree)
        a._cc_controller().registry._db.execute("UPDATE cc_prompts SET expires_at=expires_at-20")
        self.tick(a)
        self.assertEqual(a._cc_controller().registry.get(A1)["status"], "expired")
        self.assertIn("⌛ פג תוקף", self.tg.edits[-1]["text"])
        self.assertIsNone(self.tg.edits[-1]["reply_markup"])

    def test_non_ben_clicker(self):
        self.world.approval(A1)
        self.world.web_session("weblive_1761400000_aaa111", A1)
        a = self.adapter()
        self.tick(a)
        self.assertEqual(self.tap(a, A1, user=OTHER), "רק בן יכול להחליט על בקשה מהאתר.")
        self.assertEqual(self.tap(a, A1, user=BEN, chat=OTHER), "רק בן יכול להחליט על בקשה מהאתר.")
        self.assertEqual(self.world.decisions, [])
        self.assertEqual(self.world.approvals[A1]["status"], "pending")

    def test_telegram_sessions_ignored(self):
        self.world.approval(A1)
        self.world.web_session("tg_session_1", A1, source="telegram")
        a = self.adapter()
        self.tick(a)
        self.assertEqual(self.tg.sent, [])

    def test_home_chat_never_even_if_configured(self):
        for dm in (HOME, "-100" + BEN):
            with self.subTest(dm=dm), mock.patch.dict(os.environ, {"HERMES_WEB_APPROVAL_DM_CHAT_ID": dm}):
                self.world.approval(A1)
                self.world.web_session("weblive_1761400000_aaa111", A1)
                a = self.adapter()
                self.assertIsNone(a._cc_web_mirror())
                asyncio.run(a._cc_web_mirror_loop())                # returns at once: off
                self.assertEqual(self.tg.sent, [])
        self.assertTrue(any("web approval mirror off" in line for line in self.logs))

    def test_missing_config_fails_closed_with_warning_without_ids(self):
        for var, empty in (("HERMES_WEB_APPROVAL_DM_CHAT_ID", False), ("HERMES_WEB_APPROVAL_DM_CHAT_ID", True),
                           ("API_SERVER_KEY", False), ("API_SERVER_KEY", True)):
            with self.subTest(var=var, empty=empty):
                env = dict(self.env)
                env.pop(var)
                if empty:
                    env[var] = ""                                  # the line is there but blank: still off
                env["HERMES_HOME"] = tempfile.mkdtemp(dir=self.tmp.name)    # a fresh registry per case
                with mock.patch.dict(os.environ, env, clear=True):
                    self.world.approval(A2)
                    self.world.web_session("weblive_1761400000_bbb222", A2)
                    a = self.adapter()
                    with self.assertLogs(ADAPTER.logger, "WARNING") as cm:
                        self.assertIsNone(a._cc_web_mirror())
                    self.assertEqual(sum("web approval mirror off" in m for m in cm.output), 1)   # one warning
                    with self.assertNoLogs(ADAPTER.logger, "WARNING"):
                        self.assertIsNone(a._cc_web_mirror())              # asked again: no second warning
                    self.assertFalse(any(re.search(r"\d{5,}", m) for m in cm.output))
                    self.assertEqual(self.tg.sent, [])
                    # a tap on an old mirrored card with no config: refused (fail closed)
                    a._cc_controller().registry.add(A2, BEN, "1", None, "s", time.time() + 900, mirror="web")
                    self.assertEqual(self.tap(a, A2), "רק בן יכול להחליט על בקשה מהאתר.")
                    self.assertEqual(self.world.decisions, [])

    def test_send_gate_refuses_other_chats(self):
        a = self.adapter()
        self.assertIsNotNone(a._cc_web_mirror())
        for chat in (HOME, OTHER, "-100" + BEN):
            self.assertIsNone(asyncio.run(a._cc_mirror_send(chat, "x", [])))
        self.assertEqual(self.tg.sent, [])

    def test_loop_task_sends_and_cancels(self):
        self.world.approval(A1)
        self.world.web_session("weblive_1761400000_aaa111", A1)
        a = self.adapter()

        async def scenario():
            task = asyncio.ensure_future(a._cc_web_mirror_loop())
            for _ in range(100):
                await asyncio.sleep(0.02)
                if self.tg.sent:
                    break
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        asyncio.run(scenario())
        self.assertEqual(len(self.tg.sent), 1)


if __name__ == "__main__":
    unittest.main()
