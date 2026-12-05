"""0015 season cards in Hermes (UX spec §2.3-§2.4, Ben's decision 2026-10-25 08:10): approval is button-only.

- "כן" / "סבבה" / "בסדר" / "מאשר" / "✅" in text never approve (also as a reply to the card, also long after it):
  a nudge + the card re-sent at the bottom, the LLM is not called, Command Center is not asked.
- "לא" / "בטל" in text DENY a season_queue card (HERMES_SEASON_TEXT_DENY, default on); never a season_cancel card.
- The ⬇️ button approves; a second tap / a tap on a superseded card -> toast, nothing new.
- Deny after approve or after expiry is idempotent.
- sq: taps edit the message from Command Center's answer and keep the registry in step.
Run: python -B tests/test_cc_approvals_season.py"""
import asyncio
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cc_approvals as ca  # noqa: E402

A, B, K = "a1" * 9, "b2" * 9, "c3" * 9
SUMMARY = "📺 המנטליסט · עונה 6\n✅ 22/22 פרקים · \u20667.4 GB\u2069"


def kb(ident, sid="f" * 18, v=1):
    return [[{"label": "⬇️ הורד כמוצע · 7.4 GB", "data": f"cc:a:{ident}"}],
            [{"label": "🔀 בחר חלופות", "data": f"sq:{sid}:{v}:o"}, {"label": "✖️ בטל", "data": f"cc:d:{ident}"}]]


class FakeCC:
    def __init__(self, clock):
        self.clock, self.rows, self.calls, self.card_calls, self.card_reply = clock, {}, [], [], None

    def add(self, ident, action="season_queue", ttl=900):
        self.rows[ident] = {
            "status": "pending", "summary": SUMMARY, "expires_at": self.clock() + ttl, "decided": None,
            "action": action, "button_only": True, "keyboard": kb(ident), "footer": f"(קוד {ident[:4]} · אישור רק בכפתור)",
            "display": {"running": "⏳ מאושר · מכניס להורדה 22 פרקים…", "denied": "❌ בוטל · לא הורד כלום",
                        "expired": "⌛ פג תוקף — לא הורד כלום", "superseded": "🔁 הוחלף בכרטיס חדש ↓"},
            "keyboards": {"running": [[{"label": "✖️ בטל הורדה", "data": "sq:" + "f" * 18 + ":1:C"}]],
                          "expired": [[{"label": "🔄 חפש שוב", "data": "sq:" + "f" * 18 + ":1:R"}]]},
            "toasts": {"expired": "פג תוקף — לחץ 🔄 חפש שוב", "superseded": "הכרטיס הזה ישן — השתמש בחדש ↓"}}

    async def get(self, ident):
        row = self.rows.get(ident)
        return {"approval_id": ident, "status": "unknown"} if row is None else dict(row, approval_id=ident)

    async def decide(self, ident, decision, via, actor):
        self.calls.append((ident, decision, via))
        row = self.rows[ident]
        if row["status"] == "pending" and self.clock() >= row["expires_at"]:
            row["status"] = "expired"
        if row["status"] != "pending":
            return dict(row, approval_id=ident, already_decided=row["status"] != "expired" or bool(row["decided"]))
        if decision == "approve" and via == "chat":            # Command Center's own refusal (defence in depth)
            return dict(row, approval_id=ident, status="pending", refused="button_only", already_decided=False)
        row["status"] = "running" if decision == "approve" else "denied"
        row["decided"] = {"decision": decision, "via": via, "actor": actor, "decided_at": self.clock()}
        return dict(row, approval_id=ident, already_decided=False)

    async def season_card(self, body):
        self.card_calls.append(body)
        return self.card_reply(body) if self.card_reply else {"toast": "x", "text": None}


class FakeUI:
    def __init__(self):
        self.edits, self.sent, self.cards, self.next_mid = [], [], [], 500

    async def edit_prompt(self, chat_id, message_id, text, keyboard=None):
        self.edits.append((str(chat_id), str(message_id), text, keyboard))

    async def send_control(self, chat_id, text, reply_to):
        self.sent.append((str(chat_id), text, reply_to))

    async def send_card(self, chat_id, text, keyboard):
        self.next_mid += 1
        self.cards.append((str(chat_id), str(self.next_mid), text, keyboard))
        return str(self.next_mid)


def run(coro):
    return asyncio.run(coro)


class H:
    def __init__(self):
        self.now = 1_000_000.0
        self.cc, self.ui = FakeCC(lambda: self.now), FakeUI()
        self.reg = ca.Registry(":memory:")
        self.ctl = ca.ApprovalController(self.reg, self.cc, self.ui, clock=lambda: self.now,
                                         spawn=lambda coro: coro.close())

    def card(self, ident=A, action="season_queue", chat="1"):
        self.cc.add(ident, action)
        sent = []

        async def send(text, rows):
            sent.append((text, rows))
            return str(100 + len(sent) + len(self.reg.pending(chat)) * 10)
        infos = {ident: run(self.ctl.summary_for(ident))}
        handled = run(self.ctl.present_button_only(chat, [ident], infos, "99", send))
        return handled, sent

    def text(self, text, reply_to=None):
        return run(self.ctl.on_text("1", text, reply_to, "Ben"))


class ButtonOnlyTests(unittest.TestCase):
    def setUp(self):
        os.environ.pop("HERMES_SEASON_TEXT_DENY", None)

    def test_card_is_sent_alone_with_command_center_keyboard_and_footer(self):
        h = H()
        handled, sent = h.card()
        self.assertEqual(handled, [A])
        text, rows = sent[0]
        self.assertTrue(text.endswith("(קוד a1a1 · אישור רק בכפתור)"))
        self.assertNotIn("מאשר", text)                                   # no "ענה מאשר" hint on a season card
        self.assertEqual(rows, kb(A))
        self.assertEqual(h.reg.get(A)["button_only"], 1)

    def test_text_yes_never_approves_nudges_and_resends_the_card(self):
        for yes in ("כן", "סבבה", "בסדר", "מאשר", "✅", "כן מאשר", "approve", "אוקיי", "👍"):
            h = H()
            h.card()
            old_mid = h.reg.get(A)["prompt_message_id"]
            res = h.text(yes)
            self.assertTrue(res.handled, yes)                              # the LLM never sees it
            self.assertEqual(res.reply, ca.NUDGE_TEXT, yes)
            self.assertEqual(h.cc.calls, [], yes)                          # Command Center not even asked
            self.assertEqual(h.cc.rows[A]["status"], "pending", yes)
            self.assertEqual(len(h.ui.cards), 1, yes)                      # the same card re-sent at the bottom
            self.assertEqual(h.ui.cards[0][3], kb(A))
            self.assertEqual(h.reg.get(A)["prompt_message_id"], h.ui.cards[0][1])
            self.assertEqual(h.ui.edits[-1][1], old_mid)                   # the old copy loses its buttons
            self.assertIsNone(h.ui.edits[-1][3])

    def test_text_yes_as_reply_to_the_card_or_long_after_it_still_never_approves(self):
        h = H()
        h.card()
        mid = h.reg.get(A)["prompt_message_id"]
        self.assertEqual(h.text("כן", reply_to=mid).reply, ca.NUDGE_TEXT)
        h.text("מה שלומך?")                                              # conversation moved on
        res = h.text("כן")
        self.assertEqual(res.reply, ca.NUDGE_TEXT)
        self.assertEqual(h.cc.calls, [])

    def test_text_no_or_cancel_denies_a_season_queue_card(self):
        for no in ("לא", "בטל", "לא תודה", "❌"):
            h = H()
            h.card()
            res = h.text(no)
            self.assertTrue(res.handled, no)
            self.assertEqual(h.cc.calls, [(A, "deny", "chat")], no)
            self.assertEqual(h.reg.get(A)["status"], "denied")
            self.assertIn("❌ בוטל · לא הורד כלום", h.ui.edits[-1][2])
            self.assertIn("בצ׳אט", h.ui.edits[-1][2])

    def test_text_deny_flag_off_nudges_instead(self):
        os.environ["HERMES_SEASON_TEXT_DENY"] = "0"
        try:
            h = H()
            h.card()
            self.assertEqual(h.text("לא").reply, ca.NUDGE_TEXT)
            self.assertEqual(h.cc.calls, [])
        finally:
            os.environ.pop("HERMES_SEASON_TEXT_DENY", None)

    def test_text_never_decides_a_cancel_card(self):
        h = H()
        h.card(K, action="season_cancel")
        for t in ("כן", "לא", "בטל"):
            self.assertEqual(h.text(t).reply, ca.CANCEL_NUDGE_TEXT if t != "כן" else ca.NUDGE_TEXT)
        self.assertEqual(h.cc.calls, [])

    def test_button_approves_and_second_tap_is_a_toast(self):
        h = H()
        h.card()
        toast = run(h.ctl.on_button(A, "approve", "Ben", chat_id="1"))
        self.assertEqual(toast, "⏳ מאושר")
        self.assertEqual(h.cc.calls, [(A, "approve", "button")])
        chat, mid, text, keyboard = h.ui.edits[-1]
        self.assertIn("⏳ מאושר · מכניס להורדה", text)
        self.assertIn("בכפתור", text)
        self.assertEqual(keyboard, h.cc.rows[A]["keyboards"]["running"])    # [✖️ בטל הורדה]
        h.reg.finish(A, "running")                                           # still running in CC
        self.assertEqual(run(h.ctl.on_button(A, "approve", "Ben")), "כבר אושר")
        self.assertEqual(len(h.cc.calls), 1)

    def test_deny_after_approve_or_expiry_is_idempotent(self):
        h = H()
        h.card()
        run(h.ctl.on_button(A, "approve", "Ben"))
        mid = h.reg.get(A)["prompt_message_id"]
        res = h.text("לא", reply_to=mid)                                  # after approve: nothing changes
        self.assertTrue(res.handled)
        self.assertIn("כבר לא ממתין", h.ui.sent[-1][1])
        self.assertEqual(h.cc.rows[A]["status"], "running")
        self.assertEqual(h.text("לא").handled, False)                       # no pending card: just for the LLM
        h2 = H()
        h2.card()
        h2.now += 1000
        run(h2.ctl.expire_due())
        self.assertIn("⌛ פג תוקף — לא הורד כלום", h2.ui.edits[-1][2])
        self.assertEqual(h2.ui.edits[-1][3], h2.cc.rows[A]["keyboards"]["expired"])   # [🔄 חפש שוב]
        self.assertEqual(h2.text("לא").handled, False)
        self.assertEqual(run(h2.ctl.on_button(A, "deny", "Ben")), "פג תוקף — לחץ 🔄 חפש שוב")
        self.assertEqual(h2.cc.calls, [])

    def test_superseded_card_tap_gets_the_stale_toast_and_is_rendered_closed(self):
        h = H()
        h.card(A)
        h.cc.rows[A]["status"] = "superseded"
        h.card(B)                                                          # the newer card syncs the old one
        self.assertEqual(h.reg.get(A)["status"], "superseded")
        self.assertIn("🔁 הוחלף בכרטיס חדש", [e for e in h.ui.edits if e[1] == h.reg.get(A)["prompt_message_id"]][-1][2])
        self.assertEqual(run(h.ctl.on_button(A, "approve", "Ben")), "הכרטיס הזה ישן — השתמש בחדש ↓")

    def test_same_card_emitted_again_moves_to_the_bottom(self):
        h = H()
        h.card(A)
        first = h.reg.get(A)["prompt_message_id"]
        _handled, sent = h.card(A)                                         # Hermes re-emits the marker (T2)
        self.assertEqual(len(sent), 1)
        self.assertNotEqual(h.reg.get(A)["prompt_message_id"], first)
        self.assertEqual(h.ui.edits[-1][1], first)
        self.assertIn(ca.MOVED_TEXT, h.ui.edits[-1][2])

    def test_follow_result_edits_the_card_and_pushes_only_if_detached(self):
        h = H()
        h.card()
        run(h.ctl.on_button(A, "approve", "Ben"))
        h.cc.rows[A].update(status="executed", result_text="✅ נכנסו להורדה 22/22 · 19.1 GB")
        h.ctl.sleep = lambda _s: asyncio.sleep(0)
        self.assertEqual(run(h.ctl.follow(A)), "executed")
        self.assertTrue(h.ui.edits[-1][2].startswith("✅ נכנסו להורדה 22/22"))
        self.assertEqual(h.ui.sent, [])                                     # the card was the last thing: no push
        h2 = H()
        h2.card()
        run(h2.ctl.on_button(A, "approve", "Ben"))
        h2.text("מה עוד?")                                                 # chat moved on
        h2.cc.rows[A].update(status="executed", result_text="✅ נכנסו להורדה 22/22 · 19.1 GB")
        h2.ctl.sleep = lambda _s: asyncio.sleep(0)
        run(h2.ctl.follow(A))
        self.assertEqual(h2.ui.sent[-1][1], "✅ נכנסו להורדה 22/22 · 19.1 GB")

    def test_sq_tap_edits_message_and_tracks_attach_supersede_resolve(self):
        h = H()
        h.card(A)
        mid = h.reg.get(A)["prompt_message_id"]
        h.cc.card_reply = lambda body: {"text": "🔀 חלופות", "keyboard": [[{"label": "↩️", "data": "sq:" + "f" * 18 + ":1:b"}]],
                                        "attach": None}
        toast = run(h.ctl.on_season_tap("1", mid, {"search_id": "f" * 18, "v": 1, "op": "o"}))
        self.assertEqual(toast, "")
        self.assertEqual(h.ui.edits[-1][1:3], (mid, "🔀 חלופות"))
        self.assertIsNone(h.reg.get(A)["prompt_message_id"])                 # this message shows a screen now
        h.cc.add(B)
        h.cc.rows[A]["status"] = "superseded"
        h.cc.card_reply = lambda body: {"text": SUMMARY, "keyboard": kb(B), "attach": B,
                                        "approval": dict(h.cc.rows[B], approval_id=B), "superseded": [A]}
        run(h.ctl.on_season_tap("1", mid, {"search_id": "f" * 18, "v": 2, "op": "b"}))
        self.assertEqual(h.reg.get(B)["prompt_message_id"], mid)
        self.assertEqual(h.reg.get(B)["button_only"], 1)
        self.assertEqual(h.reg.get(A)["status"], "superseded")
        h.cc.card_reply = lambda body: {"toast": "הכרטיס הזה ישן — השתמש בחדש ↓", "text": None}
        self.assertEqual(run(h.ctl.on_season_tap("1", mid, {"op": "o"})), "הכרטיס הזה ישן — השתמש בחדש ↓")
        self.assertEqual(len(h.ui.edits), 2)                                 # a toast edits nothing

    def test_registry_upgrades_an_old_database_in_place(self):
        import sqlite3
        import tempfile
        path = os.path.join(tempfile.mkdtemp(), "cc.db")
        db = sqlite3.connect(path)
        db.executescript("CREATE TABLE cc_prompts (approval_id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, "
                         "prompt_message_id TEXT, carrier_message_id TEXT, batch_id TEXT, label INTEGER, summary TEXT "
                         "NOT NULL DEFAULT '', seq INTEGER NOT NULL, expires_at REAL NOT NULL, status TEXT NOT NULL "
                         "DEFAULT 'pending', outcome TEXT, decided_via TEXT, decided_by TEXT, decided_at REAL, detail TEXT);"
                         "INSERT INTO cc_prompts (approval_id,chat_id,summary,seq,expires_at) VALUES ('x','1','s',1,9);")
        db.commit()
        db.close()
        reg = ca.Registry(path)
        self.assertEqual(reg.get("x")["button_only"], 0)                     # old prompts keep the old behaviour


if __name__ == "__main__":
    unittest.main()
