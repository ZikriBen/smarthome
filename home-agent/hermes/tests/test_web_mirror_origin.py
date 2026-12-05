"""0025: the web mirror's second source, Command Center's web-origin list (cards created by a web ROUTE, e.g. the קניות
tab's Super-Hist cart). Unit tests on the 0019 fakes: Command Center (atomic first claim wins), session store, Telegram UI.

Stdlib only. Every chat id is a PLACEHOLDER (never a real Telegram id); no network at all."""
import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_web_mirror as base  # noqa: E402  (fakes + placeholders; its tests are not re-collected here)
from test_web_mirror import A1, A2, A3, BEN, ENV, HOME_CFG, cca, run  # noqa: E402


class Origin:
    """Fake GET /v1/approvals/web-origin: returns whatever CC currently lists (ids only)."""

    def __init__(self):
        self.ids, self.calls, self.fail = [], 0, False

    async def __call__(self):
        self.calls += 1
        if self.fail:
            raise OSError("command center down")
        return list(self.ids)


class OriginBase(base.Base):
    def setUp(self):
        super().setUp()
        self.origin = Origin()
        self.mirror = cca.WebMirror(self.ctl, self.sessions, self.target, self.ui.send_card_for_mirror,
                                    clock=self.clock, origin_source=self.origin)

    def web_card(self, ident=A1, summary="הסופר החברתי: 9 שינויים בעגלה"):
        self.cc.create(ident, summary=summary)          # created by POST /v1/shopping/cart (no chat session)
        self.origin.ids.append(ident)


class OriginTests(OriginBase):
    def test_one_card_to_the_dm_and_idempotent(self):
        self.web_card()
        self.assertEqual(run(self.mirror.tick())["sent"], 1)
        chat, text, rows = self.ui.sent[0]
        self.assertEqual(chat, BEN)
        self.assertIn("🌐 בקשה מהאתר", text)
        self.assertIn("הסופר החברתי: 9 שינויים בעגלה", text)
        self.assertEqual([b["data"] for b in rows[0]], [f"cc:a:{A1}", f"cc:d:{A1}"])
        self.assertEqual(self.reg.get(A1)["mirror"], "web")
        for _ in range(3):
            run(self.mirror.tick())
        self.assertEqual(len(self.ui.sent), 1)
        self.assertEqual(self.cc.decide_calls, [])       # the mirror never decides by itself

    def test_dedupe_against_the_session_scan(self):
        self.web_card()
        self.sessions.add("weblive_1761400000_abc123", [A1])   # the same id also in a web chat session
        run(self.mirror.tick())
        run(self.mirror.tick())
        self.assertEqual(len(self.ui.sent), 1)

    def test_dedupe_against_a_telegram_card(self):
        self.web_card()
        self.reg.add(A1, BEN, "77", None, "s", self.clock() + 900)  # a card the chat flow already sent
        run(self.mirror.tick())
        self.assertEqual(self.ui.sent, [])

    def test_dedupe_after_restart(self):
        self.web_card()
        run(self.mirror.tick())
        again = cca.WebMirror(cca.ApprovalController(self.reg, self.cc, self.ui, clock=self.clock), self.sessions,
                              self.target, self.ui.send_card_for_mirror, clock=self.clock, origin_source=self.origin)
        run(again.tick())
        self.assertEqual(len(self.ui.sent), 1)

    def test_web_first_resolves_the_telegram_card(self):
        self.web_card()
        run(self.mirror.tick())
        run(self.cc.web_decide(A1, "approve"))           # Ben approves on the web card
        self.origin.ids.clear()                          # CC lists pending only
        run(self.mirror.tick())
        chat, mid, text, kb = self.ui.edits[-1]
        self.assertEqual((chat, kb), (BEN, None))        # buttons gone
        self.assertIn("הוכרע ב-web", text)
        self.assertIn("כבר", self.tap(A1))               # a late tap decides nothing
        self.assertEqual([c[2] for c in self.cc.decide_calls], ["web"])

    def test_telegram_first_resolves_the_web_card(self):
        self.web_card()
        run(self.mirror.tick())
        self.assertEqual(self.tap(A1), "✅ אושר ובוצע")
        self.assertIn("הוכרע בטלגרם", self.ui.edits[-1][2])
        late = run(self.cc.web_decide(A1, "deny"))       # the web card then reads CC: already decided
        self.assertTrue(late["already_decided"])
        self.assertEqual(late["decided"]["via"], "button")

    def test_race_first_claim_wins(self):
        self.web_card()
        run(self.mirror.tick())

        async def both():
            return await asyncio.gather(self.cc.web_decide(A1, "deny"),
                                        self.ctl.on_button(A1, "approve", "Ben", chat_id=BEN, message_id="501",
                                                           user_id=BEN))
        _web, toast = run(both())
        run(self.mirror.tick())
        self.assertEqual(self.cc.view(A1)["status"], "denied")
        self.assertIn("כבר הוחלט", toast)
        self.assertIn("הוכרע ב-web", self.ui.edits[-1][2])

    def test_not_pending_or_expired_is_skipped(self):
        self.web_card(A1)
        self.web_card(A2)
        run(self.cc.web_decide(A1, "deny"))
        self.cc.rows[A2]["created"] -= 901
        run(self.mirror.tick())
        self.assertEqual(self.ui.sent, [])

    def test_bad_ids_and_shapes_ignored_and_capped(self):
        self.origin.ids = ["x", A1.upper(), A1 + "0", 12, None]
        run(self.mirror.tick())
        self.assertEqual(self.ui.sent, [])
        for bad in ({"ids": [A1]}, "nope", None):
            async def odd(v=bad):
                return v
            self.mirror.origin_source = odd
            self.assertEqual(run(self.mirror.tick())["sent"], 0)
        ids = ["%018x" % (k + 1) for k in range(cca.ORIGIN_MAX_PER_TICK + 5)]
        for i in ids:
            self.cc.create(i)
        self.mirror.origin_source = self.origin
        self.origin.ids = ids
        self.assertEqual(run(self.mirror.tick())["sent"], cca.ORIGIN_MAX_PER_TICK)

    def test_cc_down_does_not_stop_the_session_scan(self):
        self.origin.fail = True
        self.web_approval(A3)                            # a normal 0019 web chat approval
        self.assertEqual(run(self.mirror.tick())["sent"], 1)
        self.origin.fail = False
        self.web_card(A1)
        self.assertEqual(run(self.mirror.tick())["sent"], 1)

    def test_api_server_down_does_not_hold_back_origin_cards(self):
        self.web_card()
        self.sessions.fail = True
        with self.assertRaises(OSError):                 # the loop logs it and keeps going (0019 behaviour)
            run(self.mirror.tick())
        self.assertEqual(len(self.ui.sent), 1)

    def test_send_failure_retries_then_gives_up(self):
        self.web_card()

        async def down(*_a):
            return None
        self.mirror.send_card = down
        for _ in range(cca.MIRROR_MAX_SEND_ATTEMPTS + 2):
            run(self.mirror.tick())
        self.assertEqual(self.mirror._attempts[A1], cca.MIRROR_MAX_SEND_ATTEMPTS)
        self.mirror.send_card = self.ui.send_card_for_mirror
        run(self.mirror.tick())
        self.assertEqual(self.ui.sent, [])               # never a burst after an outage

    def test_without_origin_source_unchanged(self):
        m = cca.WebMirror(self.ctl, self.sessions, self.target, self.ui.send_card_for_mirror, clock=self.clock)
        self.web_card()
        self.assertEqual(run(m.tick())["sent"], 0)

    def test_only_ben_in_his_dm_decides(self):
        self.web_card()
        run(self.mirror.tick())
        self.assertIn("רק בן", self.tap(A1, user=base.OTHER, chat=BEN))
        self.assertEqual(self.cc.decide_calls, [])

    def test_mirror_off_sends_nothing(self):
        for env in ({}, {"HERMES_WEB_APPROVAL_DM_CHAT_ID": base.HOME, "TELEGRAM_ALLOWED_USERS": base.HOME}):
            t = cca.resolve_mirror_target(env, [HOME_CFG])
            m = cca.WebMirror(self.ctl, self.sessions, t, self.ui.send_card_for_mirror, clock=self.clock,
                              origin_source=self.origin)
            self.web_card()
            self.assertEqual(run(m.tick())["sent"], 0)
        self.assertEqual(self.origin.calls, 0)           # off = CC is not even asked
        self.assertEqual(self.ui.sent, [])


if __name__ == "__main__":
    unittest.main()
