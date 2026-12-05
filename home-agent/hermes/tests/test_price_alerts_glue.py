"""pricewatch r7 glue: the real adapter (upstream imports stubbed, like test_adapter_glue) + the real
cc_price_alerts.CCPriceClient against a local fake Command Center; Telegram sends are recorded, never made.

Placeholders only: no real chat id or token. The home chat is built from cc_approvals' own never-target suffix at
runtime, so no home-chat digits are written here. No network beyond 127.0.0.1.
"""
import asyncio
import logging
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_adapter_glue import ADAPTER, LOAD_ERROR  # noqa: E402
import test_cc_price_alerts as t  # noqa: E402

BEN, OTHER = t.BEN, t.OTHER


@unittest.skipIf(ADAPTER is None, f"adapter import failed: {LOAD_ERROR!r}")
class PriceAlertGlue(unittest.TestCase):
    def setUp(self):
        self.home = "200000" + ADAPTER._cca.NEVER_TARGET_SUFFIXES[0]
        self.world = t._World([t.item(1), t.item(2, "📦 חזר למלאי", "back_in_stock")])
        self.ccs = t._server(self.world, "cc")
        self.tmp = tempfile.TemporaryDirectory()
        with open(os.path.join(self.tmp.name, "config.yaml"), "w", encoding="utf-8") as fh:
            fh.write(f"platforms:\n  telegram:\n    home_channel:\n      chat_id: '{self.home}'\n")
        self.env = {"HERMES_HOME": self.tmp.name, "COMMAND_CENTER_CALLBACK_TOKEN": t.CB_TOKEN,
                    "HERMES_PRICE_ALERT_DM_CHAT_ID": BEN, "TELEGRAM_ALLOWED_USERS": f"{BEN},{OTHER},{self.home}",
                    "TELEGRAM_HOME_CHANNEL": self.home}
        self.patches = [mock.patch.dict(os.environ, self.env, clear=False),
                        mock.patch.object(ADAPTER, "_COMMAND_CENTER_URL", f"http://127.0.0.1:{self.ccs.server_port}"),
                        mock.patch.object(ADAPTER, "normalize_telegram_chat_id", lambda c: str(c)),
                        mock.patch.object(ADAPTER, "LinkPreviewOptions", lambda is_disabled: ("lpo", is_disabled))]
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
        self.ccs.shutdown()
        self.ccs.server_close()
        self.tmp.cleanup()
        self.assertTrue({str(k["chat_id"]) for k in self.sent} <= {BEN})
        joined = "\n".join(self.logs)
        for secret in (BEN, OTHER, self.home, t.CB_TOKEN):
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

    def run_loop_until_sent(self, a, n):
        async def scenario():
            task = asyncio.ensure_future(a._cc_price_alerts_loop())
            for _ in range(150):
                await asyncio.sleep(0.02)
                if len(self.sent) >= n and all(r["status"] == "delivered" for r in self.world.cc.rows.values()):
                    break
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        asyncio.run(scenario())

    def test_loop_sends_plain_text_to_the_dm_only_and_acks(self):
        self.run_loop_until_sent(self.adapter(), 2)
        self.assertEqual([k["chat_id"] for k in self.sent], [BEN, BEN])
        for k in self.sent:
            self.assertNotIn("parse_mode", k)
            self.assertNotIn("reply_markup", k)
            self.assertEqual(k["link_preview_options"], ("lpo", True))
        self.assertEqual(self.sent[1]["text"], "📦 התראת מלאי\n📦 חזר למלאי")
        self.assertEqual({r["status"] for r in self.world.cc.rows.values()}, {"delivered"})
        self.assertTrue(any("price alerts on" in m for m in self.logs))
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "cc_price_alerts.json")))

    def test_home_chat_is_never_a_target(self):
        for dm in (self.home, "300000" + ADAPTER._cca.NEVER_TARGET_SUFFIXES[0]):
            with mock.patch.dict(os.environ, {"HERMES_PRICE_ALERT_DM_CHAT_ID": dm,
                                              "TELEGRAM_ALLOWED_USERS": f"{BEN},{dm}"}):
                a = self.adapter()
                asyncio.run(asyncio.wait_for(a._cc_price_alerts_loop(), 5))   # returns at once: off (a hang fails)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.world.cc_auth, [])
        self.assertTrue(any("price alerts off" in m for m in self.logs))

    def test_off_without_env_or_token(self):
        for drop in ("HERMES_PRICE_ALERT_DM_CHAT_ID", "COMMAND_CENTER_CALLBACK_TOKEN"):
            env = dict(os.environ)
            env.pop(drop)
            with mock.patch.dict(os.environ, env, clear=True):
                asyncio.run(asyncio.wait_for(self.adapter()._cc_price_alerts_loop(), 5))
        self.assertEqual((self.sent, self.world.cc_auth), ([], []))

    def test_web_mirror_dm_var_alone_does_not_enable_price_alerts(self):
        env = dict(os.environ)
        env.pop("HERMES_PRICE_ALERT_DM_CHAT_ID")
        env["HERMES_WEB_APPROVAL_DM_CHAT_ID"] = BEN
        with mock.patch.dict(os.environ, env, clear=True):
            asyncio.run(asyncio.wait_for(self.adapter()._cc_price_alerts_loop(), 5))
        self.assertEqual(self.sent, [])

    def test_send_gate_refuses_other_chats(self):
        a = self.adapter()
        self.assertIsNotNone(a._cc_price_alerts())
        for other in (OTHER, self.home):
            with self.assertRaises(PermissionError):
                asyncio.run(a._cc_price_alert_send(other, "x"))
        asyncio.run(a._cc_price_alert_send(BEN, "שלום"))
        self.assertEqual(len(self.sent), 1)

    def test_task_wiring(self):
        src = (Path(ADAPTER.__file__)).read_text(encoding="utf-8")
        self.assertIn('self._restart_task_attr("_cc_price_alerts_task", self._cc_price_alerts_loop())', src)
        self.assertIn('await self._cancel_task_attr("_cc_price_alerts_task", "price alerts cancel")', src)
        self.assertTrue(ADAPTER._cpa.__file__.endswith("cc_price_alerts.py"), ADAPTER._cpa)


if __name__ == "__main__":
    unittest.main()
