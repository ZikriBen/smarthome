"""0019: web (api_server) Command Center approvals mirrored to Ben's Telegram DM — state machine unit tests.

Stdlib only. Every chat id here is a PLACEHOLDER (never a real Telegram id). Fakes: Command Center (atomic first
claim wins, like ``approvals.decide``), the api_server session store and the Telegram UI (records every send/edit).
"""
import asyncio
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cc_approvals as cca  # noqa: E402

BEN = "1000000001"          # placeholder for Ben's private chat / user id
HOME = "1000004868"         # placeholder for the home chat (ends like the real one: the hard suffix guard)
HOME_CFG = "3000000003"     # placeholder for a home_channel id found in config.yaml
OTHER = "4000000004"        # placeholder for another allowed user (not Ben)
A1, A2, A3 = "a1" * 9, "b2" * 9, "c3" * 9
ENV = {"HERMES_WEB_APPROVAL_DM_CHAT_ID": BEN, "TELEGRAM_ALLOWED_USERS": f"{BEN},{OTHER},{HOME}"}


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeCC:
    """Command Center: one atomic claim per approval; later deciders get ``already_decided`` + the first decision."""

    def __init__(self, clock):
        self.clock, self.rows, self.decide_calls, self.lock = clock, {}, [], asyncio.Lock()
        self.run_in_background = set()

    def create(self, ident, summary="שליחת מייל לדנה", ttl=900):
        self.rows[ident] = {"status": "pending", "summary": summary, "created": self.clock(), "decided": None}

    def view(self, ident):
        r = self.rows.get(ident)
        if r is None:
            return {"approval_id": ident, "status": "unknown"}
        if r["status"] == "pending" and self.clock() >= r["created"] + 900:
            r["status"] = "expired"
        out = {"approval_id": ident, "status": r["status"], "summary": r["summary"],
               "expires_at": r["created"] + 900, "decided": r["decided"]}
        if r.get("result_text"):
            out["result_text"] = r["result_text"]
        return out

    async def get(self, ident):
        return self.view(ident)

    async def decide(self, ident, decision, via, actor):
        self.decide_calls.append((ident, decision, via))
        async with self.lock:
            await asyncio.sleep(0)                       # yield inside the claim: lets a racing decider interleave
            v = self.view(ident)
            if v["status"] != "pending":
                return dict(v, already_decided=v["status"] != "expired" or v["decided"] is not None)
            r = self.rows[ident]
            r["decided"] = {"decision": decision, "via": via, "actor": actor, "decided_at": self.clock()}
            if decision == "deny":
                r["status"] = "denied"
            else:
                r["status"] = "running" if ident in self.run_in_background else "executed"
            return dict(self.view(ident), already_decided=False)

    async def web_decide(self, ident, decision="approve"):
        return await self.decide(ident, decision, "web", "ben@web")


class FakeUI:
    def __init__(self):
        self.sent, self.edits, self.controls = [], [], []

    async def send_card_for_mirror(self, chat_id, text, rows):
        self.sent.append((str(chat_id), text, rows))
        return str(500 + len(self.sent))

    async def edit_prompt(self, chat_id, message_id, text, keyboard=None):
        self.edits.append((str(chat_id), str(message_id), text, keyboard))

    async def send_control(self, chat_id, text, reply_to):
        self.controls.append((str(chat_id), text, reply_to))

    def chats(self):
        return {c for c, *_ in self.sent} | {c for c, *_ in self.edits} | {c for c, *_ in self.controls}


class FakeSessions:
    def __init__(self, clock):
        self.clock, self.sessions, self.msgs, self.fail = clock, [], {}, False

    def add(self, sid, ids, source="api_server", role="assistant", tool_json=False, **extra):
        self.sessions.append(dict({"id": sid, "source": source, "last_active": self.clock()}, **extra))
        content = " ".join(f'{{"approval_id": "{i}", "status": "pending"}}' if tool_json else f"[[CC_APPROVAL:{i}]]"
                           for i in ids)
        self.msgs[sid] = [{"role": "user", "content": "תשלח מייל"}, {"role": role, "content": "הכנתי. " + content}]

    def touch(self, sid):
        for s in self.sessions:
            if s["id"] == sid:
                s["last_active"] = self.clock() + 0.001

    async def list_sessions(self):
        if self.fail:
            raise OSError("api_server down")
        return [dict(s) for s in self.sessions]

    async def messages(self, sid):
        return list(self.msgs.get(sid, []))


def run(coro):
    return asyncio.run(coro)


class Base(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.cc = FakeCC(self.clock)
        self.ui = FakeUI()
        self.sessions = FakeSessions(self.clock)
        self.reg = cca.Registry(":memory:", clock=self.clock)
        self.ctl = cca.ApprovalController(self.reg, self.cc, self.ui, clock=self.clock,
                                          spawn=lambda coro: asyncio.get_running_loop().create_task(coro),
                                          sleep=lambda s: asyncio.sleep(0), poll_seconds=0)
        self.target = cca.resolve_mirror_target(ENV, [HOME_CFG])
        self.mirror = cca.WebMirror(self.ctl, self.sessions, self.target, self.ui.send_card_for_mirror,
                                    clock=self.clock)

    def tearDown(self):
        # Never, in any scenario: a send/edit/control to anything but Ben's DM.
        self.assertTrue(self.ui.chats() <= {BEN}, self.ui.chats())
        for chat in (HOME, HOME_CFG, OTHER):
            self.assertNotIn(chat, self.ui.chats())

    def web_approval(self, ident=A1, sid="weblive_1761400000_abc123", **kw):
        self.cc.create(ident)
        self.sessions.add(sid, [ident], **kw)

    def tap(self, ident, decision="approve", user=BEN, chat=BEN):
        return run(self.ctl.on_button(ident, decision, "Ben", chat_id=chat, message_id=self.reg.get(ident)
                                      and self.reg.get(ident)["prompt_message_id"], user_id=user))


class TargetTests(unittest.TestCase):
    def test_ok(self):
        t = cca.resolve_mirror_target(ENV, [HOME_CFG])
        self.assertEqual((t.chat_id, t.reason), (BEN, "ok"))
        self.assertTrue(t.allows(BEN))
        self.assertFalse(t.allows(HOME))
        self.assertFalse(t.allows(int(OTHER)))

    def test_fail_closed_cases_and_reasons_carry_no_ids(self):
        cases = {
            "missing": {},
            "empty": {"HERMES_WEB_APPROVAL_DM_CHAT_ID": "  "},
            "group": {"HERMES_WEB_APPROVAL_DM_CHAT_ID": "-100" + BEN},
            "text": {"HERMES_WEB_APPROVAL_DM_CHAT_ID": "ben"},
            "leading zero": {"HERMES_WEB_APPROVAL_DM_CHAT_ID": "0" + BEN},
            "home suffix": {"HERMES_WEB_APPROVAL_DM_CHAT_ID": HOME},
            "home env": {"HERMES_WEB_APPROVAL_DM_CHAT_ID": OTHER, "TELEGRAM_HOME_CHANNEL": OTHER},
            "home cfg": {"HERMES_WEB_APPROVAL_DM_CHAT_ID": HOME_CFG},
            "not allowed": {"HERMES_WEB_APPROVAL_DM_CHAT_ID": "5000000005"},
            "no allowlist": {"HERMES_WEB_APPROVAL_DM_CHAT_ID": BEN, "TELEGRAM_ALLOWED_USERS": ""},
        }
        for name, extra in cases.items():
            env = dict(ENV)
            env.pop("HERMES_WEB_APPROVAL_DM_CHAT_ID")
            env.update(extra)
            if name == "home cfg":
                env["TELEGRAM_ALLOWED_USERS"] += "," + HOME_CFG
            t = cca.resolve_mirror_target(env, [HOME_CFG])
            self.assertIsNone(t.chat_id, name)
            self.assertFalse(t.allows(BEN), name)
            for secret in (BEN, HOME, HOME_CFG, OTHER, "5000000005"):
                self.assertNotIn(secret, t.reason, name)
            self.assertFalse(any(ch.isdigit() for ch in t.reason), (name, t.reason))

    def test_forged_target_ending_like_home_never_allows(self):
        self.assertFalse(cca.MirrorTarget(HOME, "ok").allows(HOME))

    def test_config_home_ids(self):
        cfg = f"platforms:\n  telegram:\n    home_channel:\n      platform: telegram\n      chat_id: '{HOME}'\n" \
              f"      user_id: \"{HOME_CFG}\"  # x\n    other: 12\n"
        self.assertEqual(cca.config_home_ids(cfg), [HOME, HOME_CFG])

    def test_ids_from_messages(self):
        msgs = [{"role": "user", "content": f"[[CC_APPROVAL:{A1}]]"},
                {"role": "tool", "content": f'{{"approval_id": "{A2}", "status": "pending"}}'},
                {"role": "assistant", "content": [{"type": "text", "text": f"x [[CC_APPROVAL:{A3}]] [[CC_APPROVAL:{A2}]]"}]},
                {"role": "assistant", "content": "[[CC_APPROVAL:abcdefabcdef]]"}]       # 12 hex: not a CC id
        self.assertEqual(cca.web_approval_ids(msgs), [A2, A3])


class MirrorTests(Base):
    def test_web_approval_sent_once_to_dm_with_two_buttons(self):
        self.web_approval()
        stats = run(self.mirror.tick())
        self.assertEqual(stats["sent"], 1)
        chat, text, rows = self.ui.sent[0]
        self.assertEqual(chat, BEN)
        self.assertIn("🌐 בקשה מהאתר", text)
        self.assertIn("שליחת מייל לדנה", text)
        self.assertEqual([b["data"] for b in rows[0]], [f"cc:a:{A1}", f"cc:d:{A1}"])
        self.assertEqual(self.reg.get(A1)["mirror"], "web")
        run(self.mirror.tick())
        self.sessions.touch("weblive_1761400000_abc123")
        run(self.mirror.tick())
        self.assertEqual(len(self.ui.sent), 1)                    # idempotent across ticks
        self.assertEqual(self.cc.decide_calls, [])                # never decided by the mirror itself

    def test_restart_does_not_duplicate(self):
        self.web_approval()
        run(self.mirror.tick())
        again = cca.WebMirror(cca.ApprovalController(self.reg, self.cc, self.ui, clock=self.clock), self.sessions,
                              self.target, self.ui.send_card_for_mirror, clock=self.clock)
        run(again.tick())
        self.assertEqual(len(self.ui.sent), 1)

    def test_tool_result_json_is_enough(self):
        self.web_approval(role="tool", tool_json=True)
        run(self.mirror.tick())
        self.assertEqual(len(self.ui.sent), 1)

    def test_web_first(self):
        self.web_approval()
        run(self.mirror.tick())
        run(self.cc.web_decide(A1, "approve"))
        run(self.mirror.tick())
        chat, mid, text, kb = self.ui.edits[-1]
        self.assertEqual((chat, mid, kb), (BEN, "501", None))     # buttons removed
        self.assertIn("הוכרע ב-web", text)
        self.assertIn("✅ אושר ובוצע", text)
        self.assertNotIn("ben@web", text)
        n = len(self.ui.edits)
        run(self.mirror.tick())
        self.assertEqual(len(self.ui.edits), n)                   # settled once
        toast = self.tap(A1)                                      # a late tap: nothing decided again
        self.assertIn("כבר", toast)
        self.assertEqual(sum(1 for c in self.cc.decide_calls if c[2] == "button"), 0)

    def test_web_first_deny(self):
        self.web_approval()
        run(self.mirror.tick())
        run(self.cc.web_decide(A1, "deny"))
        run(self.mirror.tick())
        self.assertIn("❌ נדחה", self.ui.edits[-1][2])
        self.assertIn("הוכרע ב-web", self.ui.edits[-1][2])

    def test_telegram_first(self):
        self.web_approval()
        run(self.mirror.tick())
        self.assertEqual(self.tap(A1), "✅ אושר ובוצע")
        chat, mid, text, kb = self.ui.edits[-1]
        self.assertEqual((chat, kb), (BEN, None))
        self.assertIn("הוכרע בטלגרם", text)
        res = run(self.cc.web_decide(A1, "deny"))                # the web loses
        self.assertTrue(res["already_decided"])
        self.assertEqual(res["decided"]["via"], "button")
        n = len(self.ui.edits)
        run(self.mirror.tick())
        self.assertEqual(len(self.ui.edits), n)

    def test_race_web_and_telegram_resolve_to_one(self):
        self.web_approval()
        run(self.mirror.tick())

        async def both():
            return await asyncio.gather(self.cc.web_decide(A1, "deny"),
                                        self.ctl.on_button(A1, "approve", "Ben", chat_id=BEN, message_id="501",
                                                           user_id=BEN))
        web, toast = run(both())
        run(self.mirror.tick())
        effective = [c for c in self.cc.decide_calls]
        self.assertEqual(len(effective), 2)
        final = self.cc.view(A1)
        self.assertEqual(final["status"], "denied")               # the first claim (web) won
        self.assertIn("כבר הוחלט", toast)
        row = self.reg.get(A1)
        self.assertEqual((row["status"], row["decided_via"]), ("denied", "web"))
        self.assertIn("הוכרע ב-web", self.ui.edits[-1][2])
        self.assertIsNone(self.ui.edits[-1][3])

    def test_race_telegram_wins_when_it_claims_first(self):
        self.web_approval()
        run(self.mirror.tick())

        async def both():
            return await asyncio.gather(self.ctl.on_button(A1, "approve", "Ben", chat_id=BEN, message_id="501",
                                                           user_id=BEN), self.cc.web_decide(A1, "deny"))
        toast, web = run(both())
        run(self.mirror.tick())
        self.assertEqual(self.cc.view(A1)["status"], "executed")
        self.assertTrue(web["already_decided"])
        self.assertEqual(toast, "✅ אושר ובוצע")
        self.assertIn("הוכרע בטלגרם", self.ui.edits[-1][2])

    def test_race_two_taps_one_decision(self):
        self.web_approval()
        run(self.mirror.tick())

        async def taps():
            return await asyncio.gather(*[self.ctl.on_button(A1, d, "Ben", chat_id=BEN, message_id="501", user_id=BEN)
                                          for d in ("approve", "deny")])
        t1, t2 = run(taps())
        self.assertEqual(len(self.cc.decide_calls), 1)            # the local claim stopped the second tap
        self.assertEqual(self.cc.view(A1)["status"], "executed")
        self.assertIn("כבר הוחלט", t2)

    def test_race_tick_while_tap_in_flight_never_reopens(self):
        self.web_approval()
        run(self.mirror.tick())
        self.assertTrue(self.reg.claim(A1))                       # a tap is "deciding"
        run(self.cc.web_decide(A1, "approve"))
        run(self.mirror.tick())                                   # settle only from pending/running: no-op
        self.assertEqual(self.reg.get(A1)["status"], "deciding")

    def test_expiry_by_clock(self):
        self.web_approval()
        run(self.mirror.tick())
        self.clock.t += 901
        stats = run(self.mirror.tick())
        self.assertEqual(stats["expired"] + stats["synced"], 1)
        chat, mid, text, kb = self.ui.edits[-1]
        self.assertIn("⌛ פג תוקף", text)
        self.assertIsNone(kb)
        self.assertNotIn("הוכרע", text)
        self.assertIn("פג", self.tap(A1))
        self.assertEqual(self.cc.decide_calls, [])

    def test_expiry_reported_by_command_center(self):
        self.web_approval()
        run(self.mirror.tick())
        self.cc.rows[A1]["status"] = "expired"
        run(self.mirror.tick())
        self.assertIn("⌛ פג תוקף", self.ui.edits[-1][2])
        self.assertEqual(self.reg.get(A1)["status"], "expired")

    def test_background_run_decided_on_web(self):
        self.cc.run_in_background.add(A1)
        self.web_approval()
        run(self.mirror.tick())
        run(self.cc.web_decide(A1))
        run(self.mirror.tick())
        self.assertIn("⏳ מאושר, מבצע ברקע", self.ui.edits[-1][2])
        self.assertIn("הוכרע ב-web", self.ui.edits[-1][2])
        n = len(self.ui.edits)
        run(self.mirror.tick())
        self.assertEqual(len(self.ui.edits), n)                   # still running: no churn
        self.cc.rows[A1].update(status="executed", result_text="✅ נשלח לדנה\nפרטים")
        run(self.mirror.tick())
        self.assertIn("✅ נשלח לדנה", self.ui.edits[-1][2])
        self.assertEqual(self.ui.controls, [])                    # web-decided: the card only, no push

    def test_non_ben_clicker_refused(self):
        self.web_approval()
        run(self.mirror.tick())
        self.assertEqual(self.tap(A1, user=OTHER), cca.MIRROR_NOT_OWNER)
        self.assertEqual(self.tap(A1, user=BEN, chat=OTHER), cca.MIRROR_NOT_OWNER)
        self.assertEqual(self.tap(A1, user=None), cca.MIRROR_NOT_OWNER)
        self.assertEqual(self.cc.decide_calls, [])
        self.assertEqual(self.reg.get(A1)["status"], "pending")

    def test_no_owner_check_fails_closed(self):
        self.web_approval()
        run(self.mirror.tick())
        self.ctl.mirror_owner_check = None
        self.assertEqual(self.tap(A1), cca.MIRROR_NOT_OWNER)
        self.assertEqual(self.cc.decide_calls, [])

    def test_text_never_decides_a_mirrored_card(self):
        self.web_approval()
        run(self.mirror.tick())
        res = run(self.ctl.on_text(BEN, "מאשר", "501", "Ben"))   # reply to the card
        self.assertTrue(res.handled)
        self.assertEqual(res.reply, cca.MIRROR_TEXT_NUDGE)
        res = run(self.ctl.on_text(BEN, "כן", None, "Ben"))      # a bare yes goes to the LLM
        self.assertFalse(res.handled)
        res = run(self.ctl.on_text(BEN, f"מאשר {A1[:4]}", None, "Ben"))
        self.assertFalse(res.handled)
        self.assertEqual(self.cc.decide_calls, [])

    def test_only_web_sessions(self):
        self.cc.create(A1)
        self.cc.create(A2)
        self.cc.create(A3)
        self.sessions.add("20261025_telegram_x", [A1], source="telegram")
        self.sessions.add("weblive_preflight", [A2])
        self.sessions.add("api_other_client", [A3])
        run(self.mirror.tick())
        self.assertEqual(self.ui.sent, [])
        self.sessions.add("weblive_1_bound", [A3], chat_id=BEN)
        run(self.mirror.tick())
        self.assertEqual(self.ui.sent, [])

    def test_already_registered_telegram_approval_is_skipped(self):
        self.web_approval()
        self.reg.add(A1, "9", "77", None, "x", self.clock() + 900)  # Telegram already shows it somewhere
        run(self.mirror.tick())
        self.assertEqual(self.ui.sent, [])

    def test_not_pending_or_stale_not_mirrored(self):
        self.web_approval()
        run(self.cc.web_decide(A1))
        run(self.mirror.tick())
        self.assertEqual(self.ui.sent, [])
        self.cc.create(A2)
        self.sessions.add("weblive_old", [A2])
        self.sessions.sessions[-1]["last_active"] = self.clock() - 3600
        run(self.mirror.tick())
        self.assertEqual(self.ui.sent, [])

    def test_send_failure_retries_then_gives_up(self):
        self.web_approval()
        calls = []

        async def broken(chat, text, rows):
            calls.append(chat)
            return None
        self.mirror.send_card = broken
        for _ in range(5):
            self.sessions.touch("weblive_1761400000_abc123")
            run(self.mirror.tick())
        self.assertEqual(len(calls), cca.MIRROR_MAX_SEND_ATTEMPTS)
        self.assertFalse(self.reg.has(A1))

    def test_unreachable_api_server_raises_for_the_loop(self):
        self.sessions.fail = True
        with self.assertRaises(OSError):
            run(self.mirror.tick())


class HomeAndConfigTests(Base):
    def test_home_chat_is_never_targeted(self):
        for env in ({"HERMES_WEB_APPROVAL_DM_CHAT_ID": HOME, "TELEGRAM_ALLOWED_USERS": HOME},
                    {"HERMES_WEB_APPROVAL_DM_CHAT_ID": HOME_CFG, "TELEGRAM_ALLOWED_USERS": HOME_CFG},
                    {"HERMES_WEB_APPROVAL_DM_CHAT_ID": OTHER, "TELEGRAM_ALLOWED_USERS": OTHER,
                     "TELEGRAM_HOME_CHANNEL": OTHER}):
            self.setUp()
            self.web_approval()
            mirror = cca.WebMirror(self.ctl, self.sessions, cca.resolve_mirror_target(env, [HOME_CFG]),
                                   self.ui.send_card_for_mirror, clock=self.clock)
            self.assertFalse(mirror.enabled)
            run(mirror.tick())
            self.assertEqual(self.ui.sent, [])

    def test_forged_home_target_never_sends(self):
        self.web_approval()
        mirror = cca.WebMirror(self.ctl, self.sessions, cca.MirrorTarget(HOME, "ok"), self.ui.send_card_for_mirror,
                               clock=self.clock)
        run(mirror.tick())
        self.assertEqual(self.ui.sent, [])

    def test_no_config_no_send(self):
        self.web_approval()
        mirror = cca.WebMirror(self.ctl, self.sessions, cca.resolve_mirror_target({}, []),
                               self.ui.send_card_for_mirror, clock=self.clock)
        self.assertEqual(run(mirror.tick()), {"sent": 0, "synced": 0, "expired": 0})
        self.assertEqual(self.ui.sent, [])


class RegistryMigrationTests(unittest.TestCase):
    def test_old_db_gains_mirror_column(self):
        import sqlite3
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "cc_approvals.db")
            db = sqlite3.connect(p)
            db.executescript(cca._SCHEMA.replace(", button_only INTEGER NOT NULL DEFAULT 0, action TEXT, display TEXT, "
                                                 "keyboards TEXT, toasts TEXT, footer TEXT,\n  result_text TEXT", ""))
            db.execute("INSERT INTO cc_prompts (approval_id,chat_id,summary,seq,expires_at) VALUES ('x','1','s',1,2)")
            db.commit()
            db.close()
            reg = cca.Registry(p)
            self.assertIsNone(reg.get("x")["mirror"])
            self.assertTrue(reg.add(A1, BEN, "1", None, "s", 9e9, mirror="web"))
            self.assertFalse(reg.add(A1, BEN, "2", None, "s", 9e9, mirror="web"))
            self.assertEqual([r["approval_id"] for r in reg.mirror_open()], [A1])


if __name__ == "__main__":
    unittest.main()
