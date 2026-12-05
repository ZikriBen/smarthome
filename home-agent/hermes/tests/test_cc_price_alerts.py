"""pricewatch r8: Command Center price outbox -> Ben's DM poller (cc_price_alerts.py). Stdlib only, offline.

Every chat id here is a PLACEHOLDER, never a real Telegram id; the bot token is fake; the "Telegram Bot API" and
"Command Center" are local fake servers on 127.0.0.1. The same file runs in the pricewatch tree
(tests/ -> ../hermes-alerts) and in Hermes (hermes/tests -> ..).
"""
import asyncio
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_here = Path(__file__).resolve()
for _c in (_here.parent, _here.parents[1] / "hermes-alerts", _here.parents[1]):
    if (_c / "cc_price_alerts.py").exists():
        sys.path.insert(0, str(_c))
        break
import cc_price_alerts as cpa  # noqa: E402

BEN = "1000000001"           # placeholder: Ben's private chat
OTHER = "4000000004"         # placeholder: another allowed user
SFX = ("9999",)              # placeholder never-target suffix (the real one comes from cc_approvals at runtime)
HOME = "2000009999"          # placeholder home chat (ends in the placeholder suffix)
HOME_CFG = "3000000003"      # placeholder chat id from config.yaml
CB_TOKEN = "test-callback-not-real"
BOT_TOKEN = "123456:FAKE-not-a-real-bot-token"
ENV = {cpa.DM_ENV: BEN, "TELEGRAM_ALLOWED_USERS": f"{BEN},{OTHER},{HOME}", "TELEGRAM_HOME_CHANNEL": HOME}


def ident(n):
    return "%018x" % (0xabc000 + n)


def item(n, text=None, kind="price_drop"):
    return {"id": ident(n), "kind": kind, "text": text if text is not None else f"ירידת מחיר: מוצר {n} — ₪{100 + n}",
            "item_id": n, "created_at": "2026-10-28T10:00:00Z", "recipient": "ben_dm"}


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeCC:
    """In-memory CC outbox with CC's r8 semantics: pending lists only status 'pending' rows (20 at most); ack {id, status}
    sets delivered or dead, the first terminal status wins (idempotent); 404 for unknown."""

    def __init__(self, items=()):
        self.rows = {i["id"]: dict(i, status="pending") for i in items}
        self.order = [i["id"] for i in items]
        self.pending_calls = 0
        self.acks = []
        self.ack_status = []
        self.fail_pending = 0
        self.fail_ack = 0

    def add(self, *items):
        for i in items:
            self.rows[i["id"]] = dict(i, status="pending")
            self.order.append(i["id"])

    async def pending(self):
        self.pending_calls += 1
        if self.fail_pending:
            self.fail_pending -= 1
            raise OSError("cc down")
        return {"recipient": "ben_dm", "items": [{k: v for k, v in self.rows[i].items() if k != "status"}
                                                 for i in self.order if self.rows[i]["status"] == "pending"][:20]}

    async def ack(self, i, status="delivered"):
        self.acks.append(i)
        self.ack_status.append(status)
        if self.fail_ack:
            self.fail_ack -= 1
            raise OSError("ack lost")
        assert status in ("delivered", "dead"), status
        if self.rows[i]["status"] == "pending":
            self.rows[i]["status"] = status
        return {"id": i, "status": self.rows[i]["status"]}


class Sender:
    def __init__(self):
        self.sent = []
        self.fail = 0

    async def __call__(self, chat_id, text):
        if self.fail:
            self.fail -= 1
            raise OSError("telegram 502")
        self.sent.append((chat_id, text))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "cc_price_alerts.json")
        self.clock = Clock()
        self.logs = []
        self.target = cpa.resolve_target(ENV, [HOME_CFG], SFX)
        self.send = Sender()

    def tearDown(self):
        joined = "\n".join(" ".join(map(str, a)) for a in self.logs)
        for secret in (BEN, HOME, OTHER, HOME_CFG, CB_TOKEN, BOT_TOKEN):
            self.assertNotIn(secret, joined)
        self.tmp.cleanup()

    def poller(self, cc, path=None):
        st = cpa.DeliveryState(path or self.path, clock=self.clock)
        return cpa.PriceAlertPoller(cc, self.send, self.target, st, log=lambda *a: self.logs.append(a))

    def tick(self, p):
        return asyncio.run(p.tick())


class TargetRules(unittest.TestCase):
    def test_only_ben_dm(self):
        t = cpa.resolve_target(ENV, [HOME_CFG], SFX)
        self.assertEqual((t.chat_id, t.reason), (BEN, "ok"))
        self.assertTrue(t.allows(BEN))
        for other in (OTHER, HOME, HOME_CFG, int(BEN) + 1, "", None, "-100" + BEN):
            self.assertFalse(t.allows(other), other)

    def test_refusals_never_name_the_id(self):
        cases = [
            ({}, "not set"),
            ({cpa.DM_ENV: "abc"}, "not a private-chat id"),
            ({cpa.DM_ENV: "-100" + BEN}, "not a private-chat id"),      # groups/channels are negative
            ({cpa.DM_ENV: "0" + BEN}, "not a private-chat id"),
            ({cpa.DM_ENV: HOME}, "home chat"),                           # never-target suffix
            ({cpa.DM_ENV: HOME_CFG}, "home-channel/config"),
            ({cpa.DM_ENV: OTHER, "TELEGRAM_HOME_CHANNEL": OTHER, "TELEGRAM_ALLOWED_USERS": OTHER}, "home-channel/config"),
            ({cpa.DM_ENV: OTHER, "TELEGRAM_ALLOWED_USERS": BEN}, "not in TELEGRAM_ALLOWED_USERS"),
        ]
        for env, why in cases:
            env = dict({"TELEGRAM_ALLOWED_USERS": f"{BEN},{OTHER},{HOME},{HOME_CFG}"}, **env)
            t = cpa.resolve_target(env, [HOME_CFG], SFX)
            self.assertIsNone(t.chat_id, env)
            self.assertIn(why, t.reason)
            for v in env.values():
                for part in str(v).replace(",", " ").split():
                    if part.lstrip("-").isdigit():
                        self.assertNotIn(part.lstrip("-0"), t.reason)

    def test_only_the_dedicated_env_var_names_a_chat(self):
        env = {"HERMES_WEB_APPROVAL_DM_CHAT_ID": BEN, "TELEGRAM_ALLOWED_USERS": BEN}
        self.assertIsNone(cpa.resolve_target(env, [], SFX).chat_id)

    def test_config_home_ids(self):
        y = f"telegram:\n  home_channel:\n    chat_id: '{HOME_CFG}'\n    user_id: {OTHER}  # x\n"
        self.assertEqual(sorted(cpa.config_home_ids(y)), sorted([HOME_CFG, OTHER]))


class HebrewText(unittest.TestCase):
    def test_header_per_kind_and_plain_text(self):
        for kind, head in cpa.KIND_HEADER.items():
            m = cpa.format_message(item(1, "מחיר ירד ל-₪199", kind))
            self.assertEqual(m, head + "\nמחיר ירד ל-₪199")
            self.assertRegex(head, "[\u0590-\u05ff]")
        self.assertTrue(cpa.format_message(item(1))[:30].startswith("🔔 התראת מחיר"))

    def test_controls_and_bidi_overrides_removed_and_capped(self):
        m = cpa.format_message(item(1, "א\u202eב\x00ג\u2066ד\nה"))
        self.assertEqual(m.split("\n", 1)[1], "אבגד\nה")
        self.assertEqual(len(cpa.format_message(item(1, "מ" * 5000))), cpa.MAX_TEXT)

    def test_malformed(self):
        for bad in (item(1, kind="spam"), item(1, text=""), item(1, text=" \u200f "), {"id": ident(1)}, "x",
                    dict(item(1), text=5)):
            self.assertIsNone(cpa.format_message(bad), bad)


class Delivery(Base):
    def test_sends_to_the_dm_and_acks(self):
        cc = FakeCC([item(1), item(2)])
        p = self.poller(cc)
        self.assertEqual(self.tick(p), 2)
        self.assertEqual([c for c, _ in self.send.sent], [BEN, BEN])
        self.assertEqual(cc.acks, [ident(1), ident(2)])
        self.assertEqual(self.tick(p), 0)
        self.assertEqual(len(self.send.sent), 2)

    def test_idempotent_ack_never_a_second_send(self):
        cc = FakeCC([item(1)])
        cc.fail_ack = 2
        p = self.poller(cc)
        self.tick(p)
        self.assertEqual(len(self.send.sent), 1)
        self.tick(p)                                # ack not due yet (1 min backoff): no ack call, no resend
        self.assertEqual((len(self.send.sent), len(cc.acks)), (1, 1))
        self.clock.t += 61
        self.tick(p)                                # 2nd ack fails -> 2 min
        self.assertEqual((len(self.send.sent), len(cc.acks)), (1, 2))
        self.clock.t += 119
        self.tick(p)
        self.assertEqual(len(cc.acks), 2)
        self.clock.t += 2
        self.tick(p)
        self.assertEqual((len(self.send.sent), len(cc.acks)), (1, 3))
        self.assertEqual(cc.rows[ident(1)]["status"], "delivered")
        asyncio.run(cc.ack(ident(1)))               # CC side: a repeated ack is harmless
        self.assertEqual(cc.rows[ident(1)]["status"], "delivered")

    def test_at_most_once_across_a_restart(self):
        cc = FakeCC([item(1)])
        cc.fail_ack = 1
        self.tick(self.poller(cc))
        self.clock.t += 3600
        self.tick(self.poller(cc))                  # a fresh process reading the same state file
        self.assertEqual(len(self.send.sent), 1)
        self.assertEqual(cc.rows[ident(1)]["status"], "delivered")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_ack_keeps_retrying_and_never_resends(self):
        """r8 (איפכא r7 m-2): no local dead-letter for a SENT id: the ack is retried (max 60 min apart) for as long as
        CC lists it; a warning is logged once at MAX_ACK_FAILS; the message is never sent again."""
        cc = FakeCC([item(1)])
        cc.fail_ack = 99
        p = self.poller(cc)
        for _ in range(12):
            self.tick(p)
            self.clock.t += 3601
        self.assertEqual(len(cc.acks), 12)
        self.assertFalse(p.state.dead(ident(1)))
        self.assertEqual(len(self.send.sent), 1)
        self.assertEqual(sum(1 for a in self.logs if "keeps refusing" in a[0]), 1)
        cc.fail_ack = 0
        self.tick(p)
        self.assertEqual(cc.rows[ident(1)]["status"], "delivered")
        self.assertEqual(len(self.send.sent), 1)

    def test_ack_backoff_doubles(self):
        cc = FakeCC([item(1)])
        cc.fail_ack = 99
        p = self.poller(cc)
        self.tick(p)
        waits = []
        for _ in range(3):
            waits.append(p.state.data["sent"][ident(1)]["next_ack"] - self.clock.t)
            self.clock.t = p.state.data["sent"][ident(1)]["next_ack"]
            self.tick(p)
        self.assertEqual(waits, [60, 120, 240])

    def test_send_failure_keeps_it_pending_and_backs_off(self):
        cc = FakeCC([item(1), item(2)])
        self.send.fail = 1
        p = self.poller(cc)
        self.assertEqual(self.tick(p), 0)
        self.assertTrue(p.send_failed)
        self.assertEqual(cc.acks, [])
        self.assertFalse(p.state.sent(ident(1)))
        self.assertEqual(self.tick(p), 2)
        self.assertFalse(p.send_failed)
        self.assertEqual(sorted(cc.acks), [ident(1), ident(2)])

    def test_loop_backoff_on_cc_and_send_failures(self):
        cc = FakeCC([item(1)])
        cc.fail_pending = 3
        p = self.poller(cc)
        sleeps = []

        async def sleep(s):
            sleeps.append(s)
        asyncio.run(cpa.run_loop(p, sleep=sleep, log=lambda m: self.logs.append((m,)), rounds=5))
        self.assertEqual(sleeps, [120, 240, 480, 60, 60])
        self.assertEqual(len(self.send.sent), 1)
        self.assertEqual([p.delay(n) for n in (0, 1, 4, 5, 50)], [60, 120, 900, 900, 900])
        sleeps.clear()
        cc.add(item(2), item(3))
        self.send.fail = 2
        asyncio.run(cpa.run_loop(p, sleep=sleep, rounds=3))
        self.assertEqual(sleeps, [120, 240, 60])
        self.assertEqual(len(self.send.sent), 3)

    def test_dedupe_same_text(self):
        cc = FakeCC([item(1, "אותו טקסט"), item(2, "אותו טקסט"), item(3, "אחר")])
        p = self.poller(cc)
        self.assertEqual(self.tick(p), 2)
        self.assertEqual([t.split("\n")[1] for _, t in self.send.sent], ["אותו טקסט", "אחר"])
        self.assertEqual(sorted(cc.acks), sorted([ident(1), ident(2), ident(3)]))
        cc.add(item(4, "אותו טקסט"))
        self.clock.t += cpa.DEDUPE_WINDOW_S - 10
        self.assertEqual(self.tick(p), 0)
        cc.add(item(5, "אותו טקסט"))
        self.clock.t += 20
        self.assertEqual(self.tick(p), 1)

    def test_rate_limit_minute_and_day(self):
        cc = FakeCC([item(n) for n in range(7)])
        p = self.poller(cc)
        self.assertEqual(self.tick(p), cpa.PER_MIN)
        self.assertEqual(self.tick(p), 0)
        self.assertEqual(sum(1 for r in cc.rows.values() if r["status"] == "pending"), 2)
        self.clock.t += 61
        self.assertEqual(self.tick(p), 2)
        total = 7
        n = 100
        while total < cpa.PER_DAY + 5:
            cc.add(*[item(n + k) for k in range(5)])
            n += 5
            self.clock.t += 61
            total += self.tick(p)
            if self.tick(p) == 0 and sum(1 for r in cc.rows.values() if r["status"] == "pending") >= 5:
                break
        self.assertEqual(len(self.send.sent), cpa.PER_DAY)
        rate_logs = [a for a in self.logs if "rate limit" in a[0]]
        self.assertGreaterEqual(len(rate_logs), 1)
        self.clock.t += 86400
        self.assertGreater(self.tick(p), 0)

    def test_malformed_wrong_recipient_and_bad_ids(self):
        cc = FakeCC([item(1, kind="spam"), dict(item(2), recipient="home"), dict(item(3), id="../x"), item(4)])
        p = self.poller(cc)
        self.assertEqual(self.tick(p), 1)
        self.assertTrue(p.state.dead(ident(1)))
        self.assertEqual(list(zip(cc.acks, cc.ack_status)), [(ident(1), "dead"), (ident(4), "delivered")])   # r8 m-2
        self.assertEqual(cc.rows[ident(1)]["status"], "dead")

        class Odd(FakeCC):
            async def pending(self):
                return {"recipient": "home_group", "items": [item(9)]}
        self.assertEqual(self.tick(self.poller(Odd())), 0)
        self.assertEqual(len(self.send.sent), 1)

    def test_no_target_means_no_cc_call_and_no_send(self):
        cc = FakeCC([item(1)])
        self.target = cpa.resolve_target({}, [], SFX)
        p = self.poller(cc)
        self.assertEqual(self.tick(p), 0)
        self.assertEqual((cc.pending_calls, self.send.sent), (0, []))

    def test_pins(self):
        """r8 (איפכא r7 n-5): the caps are pinned as literals (a symbolic check survived PER_DAY = 300)."""
        self.assertEqual((cpa.PER_MIN, cpa.PER_DAY, cpa.MAX_TEXT, cpa.MAX_PER_TICK), (5, 30, 1000, 20))
        self.assertEqual((cpa.DEDUPE_WINDOW_S, cpa.MAX_ACK_FAILS, cpa.MEMORY_S, cpa.MAX_PAGES), (6 * 3600, 5, 7 * 86400, 5))
        cc = FakeCC([item(n) for n in range(40)])
        p = self.poller(cc)
        for _ in range(40):
            self.tick(p)
            self.clock.t += 61
        self.assertEqual(len(self.send.sent), 30)                           # the literal day cap, not cpa.PER_DAY

    def test_corrupt_state_file_is_ignored(self):
        with open(self.path, "w") as f:
            f.write("{not json")
        cc = FakeCC([item(1)])
        self.assertEqual(self.tick(self.poller(cc)), 1)


class DeadLetters(Base):
    """r8 (איפכא r7 m-2): dead items are closed on CC; CC's state is the source of truth for memory."""

    def test_25_dead_at_the_head_then_a_newer_alert_is_delivered_in_the_same_tick(self):
        cc = FakeCC([item(n, kind="spam") for n in range(25)] + [item(99)])
        p = self.poller(cc)
        self.assertEqual(self.tick(p), 1)
        self.assertEqual(self.send.sent[0][1].split("\n")[1], item(99)["text"])
        self.assertEqual(sum(1 for r in cc.rows.values() if r["status"] == "dead"), 25)
        self.assertEqual(cc.rows[ident(99)]["status"], "delivered")
        self.assertEqual(cc.pending_calls, 2)                                # page 1 (20 dead), page 2 (5 dead + 1)

    def test_a_dead_close_that_fails_is_retried_and_never_sent(self):
        cc = FakeCC([item(1, kind="spam"), item(2)])
        cc.fail_ack = 1
        p = self.poller(cc)
        self.tick(p)
        self.assertEqual(cc.rows[ident(1)]["status"], "pending")
        self.clock.t += 61
        self.tick(p)
        self.assertEqual(cc.rows[ident(1)]["status"], "dead")
        self.assertEqual(len(self.send.sent), 1)
        self.assertEqual(cc.ack_status.count("dead"), 2)

    def test_no_resend_after_seven_days_while_cc_still_lists_it(self):
        cc = FakeCC([item(1)])
        cc.fail_ack = 10 ** 6                                                # CC never accepts the ack: still pending
        p = self.poller(cc)
        self.tick(p)
        for _ in range(9):                                                   # 9 days, polled daily
            self.clock.t += 86400
            self.tick(p)
        self.assertEqual(len(self.send.sent), 1)
        self.clock.t += 8 * 86400                                            # Hermes down 8 days, then a fresh process
        self.tick(self.poller(cc))
        self.assertEqual(len(self.send.sent), 1)

    def test_memory_is_dropped_only_7_days_after_cc_stopped_listing_the_id(self):
        cc = FakeCC([item(1, kind="spam"), item(2)])
        p = self.poller(cc)
        self.tick(p)
        self.assertTrue(p.state.dead(ident(1)) and p.state.sent(ident(2)))
        self.clock.t += 6 * 86400
        self.tick(p)
        self.assertTrue(p.state.dead(ident(1)) and p.state.sent(ident(2)))
        self.clock.t += 2 * 86400
        self.tick(p)
        self.assertFalse(p.state.dead(ident(1)) or p.state.sent(ident(2)))
        with open(self.path) as f:
            self.assertEqual(json.load(f)["sent"], {})


# ------------------------------------------------- loopback end to end: real CCPriceClient + fake Telegram Bot API
class _World:
    def __init__(self, items):
        self.cc = FakeCC(items)
        self.cc_auth = []
        self.tg = []


def _server(world, kind):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _reply(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            world.cc_auth.append(self.headers.get("X-Command-Center-Callback"))
            if kind != "cc" or self.path != cpa.PENDING_PATH or self.headers.get("X-Command-Center-Callback") != CB_TOKEN:
                return self._reply(401, {"error": "no"})
            self._reply(200, asyncio.run(world.cc.pending()))

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if kind == "tg":
                if self.path != f"/bot{BOT_TOKEN}/sendMessage":
                    return self._reply(404, {"ok": False})
                world.tg.append(body)
                return self._reply(200, {"ok": True, "result": {"message_id": len(world.tg)}})
            if self.path != cpa.ACK_PATH or self.headers.get("X-Command-Center-Callback") != CB_TOKEN:
                return self._reply(401, {"error": "no"})
            i = body.get("id")
            if i not in world.cc.rows:
                return self._reply(404, {"error": "not found"})
            self._reply(200, asyncio.run(world.cc.ack(i, body.get("status", "delivered"))))

    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


class LoopbackEndToEnd(Base):
    def setUp(self):
        super().setUp()
        self.world = _World([item(1), item(2, "🎯 הגיע למחיר היעד", "target_hit")])
        self.ccs, self.tgs = _server(self.world, "cc"), _server(self.world, "tg")

    def tearDown(self):
        for s in (self.ccs, self.tgs):
            s.shutdown()
            s.server_close()
        super().tearDown()

    def tg_send(self):
        base = f"http://127.0.0.1:{self.tgs.server_port}/bot{BOT_TOKEN}/sendMessage"

        async def send(chat_id, text):
            assert self.target.allows(chat_id)
            data = json.dumps({"chat_id": chat_id, "text": text, "link_preview_options": {"is_disabled": True}}).encode()
            req = urllib.request.Request(base, data=data, headers={"Content-Type": "application/json"})
            await asyncio.to_thread(lambda: urllib.request.urlopen(req, timeout=5).read())
        return send

    def test_end_to_end(self):
        self.send = self.tg_send()
        cc = cpa.CCPriceClient(f"http://127.0.0.1:{self.ccs.server_port}", env={"COMMAND_CENTER_CALLBACK_TOKEN": CB_TOKEN})
        p = self.poller(cc)
        self.assertEqual(self.tick(p), 2)
        self.assertEqual(self.tick(p), 0)
        self.assertEqual([m["chat_id"] for m in self.world.tg], [BEN, BEN])
        self.assertTrue(all("parse_mode" not in m and m["link_preview_options"] == {"is_disabled": True}
                            for m in self.world.tg))
        self.assertEqual(self.world.tg[1]["text"], "🎯 התראת מחיר: הגיע ליעד\n🎯 הגיע למחיר היעד")
        self.assertEqual({r["status"] for r in self.world.cc.rows.values()}, {"delivered"})
        self.assertEqual(set(self.world.cc_auth), {CB_TOKEN})
        self.assertEqual(asyncio.run(cc.ack("f" * 18))["status"], "gone")     # CC 404 counts as acknowledged

    def test_wrong_token_is_a_failure_not_a_send(self):
        self.send = self.tg_send()
        cc = cpa.CCPriceClient(f"http://127.0.0.1:{self.ccs.server_port}", env={"COMMAND_CENTER_CALLBACK_TOKEN": "wrong"})
        with self.assertRaises(Exception):
            self.tick(self.poller(cc))
        cc_none = cpa.CCPriceClient(f"http://127.0.0.1:{self.ccs.server_port}", env={})
        with self.assertRaises(RuntimeError):
            self.tick(self.poller(cc_none))
        self.assertEqual(self.world.tg, [])


if __name__ == "__main__":
    unittest.main()
