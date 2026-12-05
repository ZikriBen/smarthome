"""0025 integration: the real adapter glue + the real _CommandCenterClient against a fake Command Center that also serves
GET /v1/approvals/web-origin, a fake api_server and a FAKE Telegram (records every send/edit; the real Bot API is never
reached: sockets are limited to 127.0.0.1). Placeholders only: no real chat id, token or key appears here."""
import asyncio
import json
import os
import re
import socket
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_web_mirror_integration as base  # noqa: E402  (fakes; its tests are not re-collected here)
from test_web_mirror_integration import A1, A2, ADAPTER, BEN, CB_TOKEN, LOAD_ERROR  # noqa: E402

_real_connect = socket.socket.connect


def _loopback_only(self, addr):
    host = addr[0] if isinstance(addr, tuple) else addr
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise AssertionError(f"network call attempted: {host}")
    return _real_connect(self, addr)


def make_cc(world, origin_code):
    """The 0019 fake CC + the 0025a route (origin_code 200 = 0025a installed; 404 = an older Command Center)."""
    inner = base.make_server(world, "cc")
    H0 = inner.RequestHandlerClass
    inner.shutdown()
    inner.server_close()

    class H(H0):
        def do_GET(self):
            if self.path == "/v1/approvals/web-origin":
                world.origin_calls += 1
                if self.headers.get("X-Command-Center-Callback") != CB_TOKEN:
                    return self.reply(401, {})
                code = getattr(world, "origin_code", origin_code)     # tests may flip it (token rotation, 0025a back)
                if code != 200:
                    return self.reply(code, {"error": "not found"})
                with world.lock:
                    ids = [i for i in world.web_created if world.view(i)["status"] == "pending"]
                return self.reply(200, {"ids": ids, "ttl_seconds": 900})
            return H0.do_GET(self)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@unittest.skipIf(ADAPTER is None, f"adapter import failed: {LOAD_ERROR!r}")
class OriginIntegration(base.IntegrationTests.__mro__[0]):
    """Reuses the 0019 setUp/tearDown (tearDown: sends only to Ben's DM; no id, key or token in any log line)."""
    ORIGIN_CODE = 200

    def setUp(self):
        super().setUp()
        self.world.web_created, self.world.origin_calls = [], 0
        self.ccs.shutdown()
        self.ccs = make_cc(self.world, self.ORIGIN_CODE)
        self.more = [mock.patch.object(ADAPTER, "_COMMAND_CENTER_URL", f"http://127.0.0.1:{self.ccs.server_port}"),
                     mock.patch.object(socket.socket, "connect", _loopback_only)]
        for p in self.more:
            p.start()

    def tearDown(self):
        for p in reversed(self.more):
            p.stop()
        super().tearDown()

    def web_card(self, ident=A1):
        self.world.approval(ident, summary="הסופר החברתי: 9 שינויים בעגלה")
        self.world.web_created.append(ident)


# Collect only the 0025 tests below (not the inherited 0019 ones again).
for _name in [n for n in dir(base.IntegrationTests) if n.startswith("test_")]:
    setattr(OriginIntegration, _name, None)


class OriginEndToEnd(OriginIntegration):
    def test_web_route_card_reaches_the_dm_once(self):
        self.web_card()
        a = self.adapter()
        self.assertEqual(self.tick(a)["sent"], 1)
        self.tick(a)
        self.assertEqual(len(self.tg.sent), 1)
        card = self.tg.sent[0]
        self.assertEqual(str(card["chat_id"]), BEN)
        self.assertIn("הסופר החברתי: 9 שינויים בעגלה", card["text"])
        self.assertTrue(all(h == CB_TOKEN for h in self.world.cc_auth))
        self.assertGreaterEqual(self.world.origin_calls, 2)
        self.assertTrue(any("cc web-origin on" in line for line in self.logs))

    def test_web_first_then_late_tap(self):
        self.web_card()
        a = self.adapter()
        self.tick(a)
        self.world.decide(A1, "approve", "web", "ben@web")
        self.tick(a)
        self.assertIn("הוכרע ב-web", self.tg.edits[-1]["text"])
        self.assertIsNone(self.tg.edits[-1]["reply_markup"])
        self.assertIn("כבר הוחלט", self.tap(a, A1))
        self.assertEqual([d[2] for d in self.world.decisions], ["web"])

    def test_telegram_first_then_web_loses(self):
        self.web_card()
        a = self.adapter()
        self.tick(a)
        self.assertEqual(self.tap(a, A1), "✅ אושר ובוצע")
        later = self.world.decide(A1, "deny", "web", "ben@web")
        self.assertTrue(later["already_decided"])
        self.assertEqual(later["decided"]["via"], "button")

    def test_both_sources_one_card(self):
        self.web_card()
        self.world.web_session("weblive_1761400000_aaa111", A1)
        a = self.adapter()
        self.tick(a)
        self.tick(a)
        self.assertEqual(len(self.tg.sent), 1)

    def test_kill_switch(self):
        with mock.patch.dict(os.environ, {"HERMES_WEB_MIRROR_CC_ORIGIN": "0"}):
            self.web_card()
            a = self.adapter()
            self.tick(a)
        self.assertEqual((self.tg.sent, self.world.origin_calls), ([], 0))
        self.assertTrue(any("cc web-origin off" in line for line in self.logs))


class OlderCommandCenter(OriginIntegration):
    """0025 r1 (t6): a 401/404 PAUSES the origin source with a backoff (150 s -> 300 s -> 600 s cap), never until the
    next restart; logged once per state change. A fake monotonic clock drives the backoff (no real waiting)."""
    ORIGIN_CODE = 404

    def setUp(self):
        super().setUp()
        self.now = [1000.0]
        p = mock.patch.object(ADAPTER._CommandCenterClient, "_origin_clock", staticmethod(lambda: self.now[0]))
        p.start()
        self.more.append(p)

    def paused_logs(self):
        return sum("no web-origin list" in line for line in self.logs)

    def resumed_logs(self):
        return sum("web-origin list is back" in line for line in self.logs)

    def test_404_pauses_the_source_quietly_and_0019_still_works(self):
        self.web_card(A1)
        self.world.approval(A2)
        self.world.web_session("weblive_1761400000_bbb222", A2)
        a = self.adapter()
        for _ in range(3):
            self.tick(a)
        self.assertEqual([str(m["chat_id"]) for m in self.tg.sent], [BEN])     # only the session card (A2)
        self.assertIn("הפעלה מחדש של jellyfin", self.tg.sent[0]["text"])
        self.assertEqual(self.world.origin_calls, 1)                           # asked once, then paused
        self.assertEqual(self.paused_logs(), 1)

    def test_retry_backoff_150_300_600_then_every_600(self):
        a = self.adapter()
        self.tick(a)
        self.assertEqual(self.world.origin_calls, 1)
        expected_calls = 1
        for gap in (150, 300, 600, 600, 600):
            self.now[0] += gap - 1
            self.tick(a)
            self.assertEqual(self.world.origin_calls, expected_calls, f"called before the {gap}s backoff ended")
            self.now[0] += 1
            self.tick(a)
            expected_calls += 1
            self.assertEqual(self.world.origin_calls, expected_calls, f"no retry after {gap}s")
        self.assertEqual(self.paused_logs(), 1)                                # still the same state: one line
        self.assertEqual(self.resumed_logs(), 0)
        self.assertEqual(self.tg.sent, [])

    def test_resumes_by_itself_when_the_route_answers_again(self):
        self.web_card(A1)
        a = self.adapter()
        self.tick(a)
        self.assertEqual((self.tg.sent, self.paused_logs()), ([], 1))
        self.world.origin_code = 200                                           # 0025a back / token fixed
        self.now[0] += 60
        self.tick(a)
        self.assertEqual(self.tg.sent, [])                                     # still inside the 150 s backoff
        self.now[0] += 90
        self.tick(a)
        self.assertEqual([str(m["chat_id"]) for m in self.tg.sent], [BEN])     # the card, once, to the DM
        self.assertEqual(self.resumed_logs(), 1)
        calls = self.world.origin_calls
        for _ in range(3):                                                      # active again: polled every tick
            self.tick(a)
        self.assertEqual(self.world.origin_calls, calls + 3)
        self.assertEqual(len(self.tg.sent), 1)                                 # no duplicate card
        self.assertEqual((self.paused_logs(), self.resumed_logs()), (1, 1))

    def test_token_rotation_401_pauses_again_and_logs_once_per_change(self):
        self.world.origin_code = 200
        a = self.adapter()
        self.tick(a)
        self.assertEqual(self.paused_logs(), 0)
        self.world.origin_code = 401                                           # e.g. the callback token rotated
        for _ in range(4):
            self.tick(a)
        self.assertEqual(self.paused_logs(), 1)
        self.world.origin_code = 200
        self.now[0] += 150
        self.tick(a)
        self.assertEqual((self.paused_logs(), self.resumed_logs()), (1, 1))
        self.world.origin_code = 404
        self.tick(a)
        self.now[0] += 150                                                     # backoff restarts at 150 s
        self.tick(a)
        self.assertEqual((self.paused_logs(), self.resumed_logs()), (2, 1))

    def test_5xx_is_not_a_pause(self):
        self.world.origin_code = 503
        self.web_card(A1)
        a = self.adapter()
        for _ in range(3):
            self.tick(a)
        self.assertEqual(self.world.origin_calls, 3)                           # retried every tick, as before
        self.assertEqual(self.paused_logs(), 0)
        self.world.origin_code = 200
        self.tick(a)
        self.assertEqual(len(self.tg.sent), 1)


if __name__ == "__main__":
    unittest.main()
