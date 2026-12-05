"""Smoke test of the adapter glue with every upstream Hermes/telegram import stubbed.

Not a substitute for running the real image; it proves the wiring: markers → prompts, a chat reply is
consumed before the LLM, button → same state machine, edit removes the keyboard.
"""
import asyncio
import importlib.abc
import importlib.machinery
import importlib.util
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
STUB_ROOTS = {"hermes_cli", "agent", "gateway", "plugins", "utils", "telegram", "tools"}


class _Anything(mock.MagicMock):
    pass


class _StubMeta(type):
    def __getattr__(cls, attr):
        if attr.startswith("__"):
            raise AttributeError(attr)
        return _Anything(name=f"{cls.__name__}.{attr}")


def _stub_attr(module_name, attr):
    if attr in ("cc_approvals", "otp_relay", "cc_price_alerts"):  # the real sibling modules must be imported, never stubbed
        raise AttributeError(attr)
    # CamelCase names become real (subclassable) classes; everything else a MagicMock.
    if attr[:1].isupper() and not attr.isupper():
        return _StubMeta(attr, (), {"__init__": lambda self, *a, **k: None})
    return _Anything(name=f"{module_name}.{attr}")


class _StubFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path, target=None):
        if name.split(".")[0] in STUB_ROOTS and name not in ("plugins.platforms.telegram.cc_approvals",
                                                              "plugins.platforms.telegram.otp_relay",
                                                              "plugins.platforms.telegram.cc_price_alerts"):
            return importlib.machinery.ModuleSpec(name, self, is_package=True)
        return None

    def create_module(self, spec):
        module = types.ModuleType(spec.name)
        module.__path__ = []
        cache = {}
        def getattr_(attr):
            if attr not in cache:
                cache[attr] = _stub_attr(spec.name, attr)
            return cache[attr]
        module.__getattr__ = getattr_
        return module

    def exec_module(self, module):
        pass


def load_adapter():
    sys.meta_path.insert(0, _StubFinder())
    sys.path.insert(0, str(HERE))
    try:
        spec = importlib.util.spec_from_file_location("hermes_tg_adapter_under_test", HERE / "telegram-adapter.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.meta_path.pop(0)


try:
    ADAPTER = load_adapter()
    ADAPTER._redact_telegram_error_text = repr
    assert ADAPTER._cca.__file__.endswith("cc_approvals.py"), ADAPTER._cca
    ADAPTER.InlineKeyboardButton = lambda text, callback_data: (text, callback_data)
    ADAPTER.InlineKeyboardMarkup = lambda rows: rows
    LOAD_ERROR = None
except Exception as exc:  # pragma: no cover - reported by the test
    ADAPTER, LOAD_ERROR = None, exc


class Result:
    def __init__(self, ok=True, mid="99"):
        self.success, self.message_id, self.error = ok, mid, None


class FakeCC:
    def __init__(self):
        self.calls = []
        self.status = {}

    async def get(self, ident):
        return {"approval_id": ident, "status": "pending", "summary": f"פעולה {ident[:4]}", "expires_at": 9e12}

    async def decide(self, ident, decision, via, actor):
        self.calls.append((ident, decision, via))
        if ident in self.status:
            return {"status": self.status[ident], "already_decided": True,
                    "decided": {"via": "button", "actor": "Ben", "decided_at": 1}}
        self.status[ident] = "executed" if decision == "approve" else "denied"
        return {"status": self.status[ident], "decided": {"via": via, "actor": actor, "decided_at": 1}}


@unittest.skipIf(ADAPTER is None, f"adapter import failed: {LOAD_ERROR!r}")
class GlueTests(unittest.TestCase):
    def make(self):
        cls = ADAPTER.TelegramAdapter
        a = object.__new__(cls)
        a.name = "telegram"
        a._bot = mock.MagicMock()
        a._bot.edit_message_text = mock.AsyncMock()
        a._reply_to_mode = None
        a._background_tasks = set()
        sent = []

        async def control(chat_id, text, **kw):
            sent.append((text, kw.get("reply_markup")))
            return types.SimpleNamespace(message_id=100 + len(sent))
        a._send_control_message = control
        a._metadata_thread_id = lambda md: None
        a._send_message_with_thread_fallback = mock.AsyncMock()
        self.cc = FakeCC()
        ui = ADAPTER._TelegramApprovalUI(a)
        a._cc_ctl = ADAPTER._cca.ApprovalController(ADAPTER._cca.Registry(":memory:"), self.cc, ui)
        return a, sent

    def test_send_strips_every_marker_and_sends_labelled_prompts(self):
        a, sent = self.make()
        plain = []

        async def text_locked(chat_id, content, reply_to, metadata):
            plain.append(content)
            return Result()
        a._send_text_locked = text_locked
        a._chat_send_lock = lambda chat_id: _NullLock()
        a._send_path_degraded = False
        ids = ["a1" * 9, "b2" * 9]
        content = f"הכנתי שני אירועים. [[CC_APPROVAL:{ids[0]}]] [[CC_APPROVAL:{ids[1]}]]"
        asyncio.run(a.send("1", content))
        self.assertEqual(plain, ["הכנתי שני אירועים."])
        self.assertEqual(len(sent), 2)
        self.assertIn("#1", sent[0][0])
        self.assertIn("פעולה a1a1", sent[0][0])

    def test_chat_reply_consumed_and_button_then_already_decided(self):
        a, sent = self.make()
        ident = "c3" * 9
        asyncio.run(a._send_command_center_approval_prompts("1", [ident], "99", None))
        msg = types.SimpleNamespace(chat_id=1, text="מאשר", reply_to_message=None,
                                    from_user=types.SimpleNamespace(first_name="Ben"))
        self.assertTrue(asyncio.run(a._cc_consume_chat_decision(msg)))
        self.assertEqual(self.cc.calls, [(ident, "approve", "chat")])
        a._bot.edit_message_text.assert_awaited()
        self.assertIsNone(a._bot.edit_message_text.await_args.kwargs["reply_markup"])
        other = types.SimpleNamespace(chat_id=1, text="מה השעה?", reply_to_message=None,
                                      from_user=types.SimpleNamespace(first_name="Ben"))
        self.assertFalse(asyncio.run(a._cc_consume_chat_decision(other)))

        query = mock.MagicMock()
        query.answer = mock.AsyncMock()
        query.from_user.first_name = "Ben"
        query.message.message_id = 101
        a._callback_authorized = mock.AsyncMock(return_value=True)
        with mock.patch.dict(os.environ, {"COMMAND_CENTER_CALLBACK_TOKEN": "x"}):
            asyncio.run(a._handle_command_center_approval_callback(query, f"cc:a:{ident}", {"chat_id": 1}))
        self.assertIn("כבר הוחלט", query.answer.await_args.kwargs["text"])
        self.assertEqual(len(self.cc.calls), 1)

    def test_many_markers_make_one_batch_prompt(self):
        a, sent = self.make()
        ids = [f"{i:02x}" * 9 for i in range(1, 9)]
        asyncio.run(a._send_command_center_approval_prompts("1", ids, "99", None))
        self.assertEqual(len(sent), 1)
        self.assertIn("8 פעולות", sent[0][0])
        query = mock.MagicMock()
        query.answer = mock.AsyncMock()
        query.from_user.first_name = "Ben"
        a._callback_authorized = mock.AsyncMock(return_value=True)
        batch_id = a._cc_ctl.registry.get(ids[0])["batch_id"]
        with mock.patch.dict(os.environ, {"COMMAND_CENTER_CALLBACK_TOKEN": "x"}):
            asyncio.run(a._handle_command_center_approval_callback(query, f"cc:bd:{batch_id}", {"chat_id": 1}))
        self.assertEqual(len(self.cc.calls), 8)
        self.assertIn("8 פעולות", a._bot.edit_message_text.await_args.kwargs["text"])

    def test_background_write_pushes_result_through_tracked_task(self):
        """Real _cc_controller wiring: running prompt, then the result pushed by a task the adapter tracks.
        Telegram is the mocked bot; Command Center is a fake client (no network, no token use)."""
        import tempfile
        a, sent = self.make()
        del a._cc_ctl
        state = {"status": "pending", "polls": 0}

        class BgCC:
            async def get(self, ident):
                if state["status"] == "running":
                    state["polls"] += 1
                    if state["polls"] >= 2:
                        state.update(status="executed", result_text="✅ העגלה עודכנה: 1/1\nנכתב בעגלה: חלב ×2")
                return {"approval_id": ident, "status": state["status"], "summary": "עגלת הסופר החברתי",
                        "expires_at": 9e12, "result_text": state.get("result_text")}

            async def decide(self, ident, decision, via, actor):
                state["status"] = "running"
                return {"status": "running", "decided": {"via": via, "actor": actor, "decided_at": 1}}
        ident = "d4" * 9
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {"HERMES_HOME": home, "COMMAND_CENTER_CALLBACK_TOKEN": "x"}), \
                mock.patch.object(ADAPTER, "_CommandCenterClient", BgCC):
            async def scenario():
                ctl = a._cc_controller()
                ctl.poll_seconds = 0
                await a._send_command_center_approval_prompts("1", [ident], "99", None)
                query = mock.MagicMock()
                query.answer = mock.AsyncMock()
                query.from_user.first_name = "Ben"
                query.message.message_id = 101
                a._callback_authorized = mock.AsyncMock(return_value=True)
                await a._handle_command_center_approval_callback(query, f"cc:a:{ident}", {"chat_id": 1})
                self.assertEqual(query.answer.await_args.kwargs["text"], "⏳ מאושר, מבצע ברקע…")
                self.assertIn("מאושר, מבצע ברקע…", a._bot.edit_message_text.await_args.kwargs["text"])
                followers = [t for t in a._background_tasks if "follow" in t.get_coro().__qualname__]
                self.assertEqual(len(followers), 1)            # the follower is an adapter-tracked task
                await asyncio.wait_for(asyncio.gather(*followers), 5)
                for t in a._background_tasks:                  # the (far) expiry timer
                    t.cancel()
            asyncio.run(scenario())
        push = a._send_message_with_thread_fallback.await_args.kwargs     # the existing control-message path
        self.assertIn("נכתב בעגלה: חלב ×2", push["text"])
        self.assertEqual(push["reply_to_message_id"], 101)                # under the prompt
        self.assertIn("✅ אושר ובוצע", a._bot.edit_message_text.await_args.kwargs["text"])

    def test_invalid_callback_data_rejected(self):
        a, _ = self.make()
        query = mock.MagicMock()
        query.answer = mock.AsyncMock()
        a._callback_authorized = mock.AsyncMock(return_value=True)
        asyncio.run(a._handle_command_center_approval_callback(query, "cc:x:zz", {"chat_id": 1}))
        self.assertEqual(query.answer.await_args.kwargs["text"], "Invalid approval data.")


class SeasonCC(FakeCC):
    """A season_queue card (button_only, own keyboard) next to ordinary approvals."""
    SEASON = "e5" * 9

    def __init__(self):
        super().__init__()
        self.card_bodies = []

    async def get(self, ident):
        base = await super().get(ident)
        if ident == self.SEASON:
            base.update(action="season_queue", button_only=True, summary="📺 המנטליסט · עונה 6",
                        footer="(קוד e5e5 · אישור רק בכפתור)",
                        keyboard=[[{"label": "⬇️ הורד כמוצע · 7.4 GB", "data": f"cc:a:{ident}"}],
                                  [{"label": "🔀 בחר חלופות", "data": "sq:" + "f" * 18 + ":1:o"},
                                   {"label": "evil", "data": "https://x"}]])
        return base

    async def season_card(self, body):
        self.card_bodies.append(body)
        return {"text": "🔀 חלופות", "keyboard": [[{"label": "↩️ חזרה", "data": "sq:" + "f" * 18 + ":1:b"}]]}


@unittest.skipIf(ADAPTER is None, f"adapter import failed: {LOAD_ERROR!r}")
class SeasonGlueTests(unittest.TestCase):
    make = GlueTests.make

    def season(self):
        a, sent = self.make()
        a._cc_ctl.cc = self.cc = SeasonCC()
        return a, sent

    def test_season_card_is_never_batched_and_uses_command_center_keyboard(self):
        a, sent = self.season()
        ids = [f"{i:02x}" * 9 for i in range(1, 9)] + [SeasonCC.SEASON]
        asyncio.run(a._send_command_center_approval_prompts("1", ids, "99", None))
        self.assertEqual(len(sent), 2)                                   # the season card + one batch for 8
        card_text, markup = sent[0]
        self.assertTrue(card_text.endswith("(קוד e5e5 · אישור רק בכפתור)"))
        self.assertEqual(markup, [[("⬇️ הורד כמוצע · 7.4 GB", f"cc:a:{SeasonCC.SEASON}")],
                                  [("🔀 בחר חלופות", "sq:" + "f" * 18 + ":1:o")]])   # foreign data dropped
        self.assertIn("8 פעולות", sent[1][0])

    def test_text_yes_is_consumed_never_approves_and_resends_card(self):
        a, sent = self.season()
        asyncio.run(a._send_command_center_approval_prompts("1", [SeasonCC.SEASON], "99", None))
        a._send_message_with_thread_fallback = mock.AsyncMock(return_value=types.SimpleNamespace(message_id=555))
        for t in ("כן", "סבבה", "בסדר"):
            msg = types.SimpleNamespace(chat_id=1, text=t, reply_to_message=None,
                                        from_user=types.SimpleNamespace(first_name="Ben"))
            self.assertTrue(asyncio.run(a._cc_consume_chat_decision(msg)), t)     # never reaches the LLM
        self.assertEqual(self.cc.calls, [])
        texts = [c.kwargs["text"] for c in a._send_message_with_thread_fallback.await_args_list]
        self.assertIn(ADAPTER._cca.NUDGE_TEXT, texts)
        self.assertTrue(any(t.endswith("אישור רק בכפתור)") for t in texts))         # the card at the bottom
        msg = types.SimpleNamespace(chat_id=1, text="לא", reply_to_message=None,
                                    from_user=types.SimpleNamespace(first_name="Ben"))
        self.assertTrue(asyncio.run(a._cc_consume_chat_decision(msg)))
        self.assertEqual(self.cc.calls, [(SeasonCC.SEASON, "deny", "chat")])        # Ben: text "לא" denies

    def test_sq_callback_routes_to_command_center_and_edits_with_keyboard(self):
        a, _ = self.season()
        query = mock.MagicMock()
        query.answer = mock.AsyncMock()
        query.from_user.first_name = "Ben"
        query.message.message_id = 101
        query.data = "sq:" + "f" * 18 + ":1:o"
        a._callback_authorized = mock.AsyncMock(return_value=True)
        with mock.patch.dict(os.environ, {"COMMAND_CENTER_CALLBACK_TOKEN": "x"}):
            asyncio.run(a._handle_season_card_callback(query, query.data, {"chat_id": 1}))
        self.assertEqual(self.cc.card_bodies[0]["op"], "o")
        self.assertEqual(self.cc.card_bodies[0]["search_id"], "f" * 18)
        kw = a._bot.edit_message_text.await_args.kwargs
        self.assertEqual((kw["text"], kw["message_id"]), ("🔀 חלופות", 101))
        self.assertEqual(kw["reply_markup"], [[("↩️ חזרה", "sq:" + "f" * 18 + ":1:b")]])
        query.answer.assert_awaited()

    def test_sq_invalid_or_unauthorized_is_refused_without_command_center(self):
        a, _ = self.season()
        query = mock.MagicMock()
        query.answer = mock.AsyncMock()
        a._callback_authorized = mock.AsyncMock(return_value=True)
        with mock.patch.dict(os.environ, {"COMMAND_CENTER_CALLBACK_TOKEN": "x"}):
            for bad in ("sq:zz:1:o", "sq:" + "f" * 18 + ":1:oo", "sq:" + "f" * 18 + ":x:o",
                        "sq:" + "f" * 18 + ":1:o:" + "a" * 13):
                asyncio.run(a._handle_season_card_callback(query, bad, {"chat_id": 1}))
                self.assertEqual(query.answer.await_args.kwargs["text"], "Invalid season data.", bad)
            a._callback_authorized = mock.AsyncMock(return_value=False)
            asyncio.run(a._handle_season_card_callback(query, "sq:" + "f" * 18 + ":1:o", {"chat_id": 1}))
        self.assertEqual(self.cc.card_bodies, [])


class _NullLock:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


if __name__ == "__main__":
    unittest.main()
