"""hapoalim-fix-r2: relay_health (Telegram liveness file for the Command Center). Offline, no Telegram."""
import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

PLUG = Path(__file__).resolve().parents[1] / "plugins" / "otp-relay"
FORWARD_BOT = "424242"


def load_plugin(name):
    spec = importlib.util.spec_from_file_location(name, PLUG / "__init__.py", submodule_search_locations=[str(PLUG)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class RelayHealth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="hfx-r2-health-")
        self.home = Path(self.tmp.name)
        (self.home / "otp").mkdir()
        self.env = mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home), "OTP_HEALTH_OFF": "1",
                                                "OTP_INBOX_DB": str(self.home / "otp" / "codes.sqlite"),
                                                "OTP_FORWARD_BOT_ID": FORWARD_BOT})
        self.env.start()
        self.plugin = load_plugin("otp_relay_h")
        self.h = sys.modules["otp_relay_h.relay_health"]
        self.h._STATE.stamps.update(last_inbound_at=None, last_relay_at=None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def gateway_state(self, pid, tg):
        (self.home / "gateway_state.json").write_text(json.dumps({
            "pid": pid, "kind": "hermes-gateway", "gateway_state": "running", "updated_at": "2026-12-06T05:00:00Z",
            "platforms": {"telegram": tg}}))

    def read(self):
        return json.loads((self.home / "otp" / "telegram-health.json").read_text())

    def test_writes_only_in_the_gateway_process(self):
        self.gateway_state(os.getpid() + 1, {"state": "connected"})
        self.assertFalse(self.h.write_once())
        self.assertFalse((self.home / "otp" / "telegram-health.json").exists())
        self.gateway_state(os.getpid(), {"state": "connected"})
        self.assertTrue(self.h.write_once())
        rec = self.read()
        self.assertEqual(rec["telegram"]["state"], "connected")
        self.assertTrue(rec["gateway"]["pid_match"])
        self.assertEqual(oct((self.home / "otp" / "telegram-health.json").stat().st_mode & 0o777), "0o644")

    def test_fatal_adapter_is_visible_and_error_message_never_copied(self):
        self.gateway_state(os.getpid(), {"state": "fatal", "error_code": "telegram_network_error",
                                         "error_message": "secret text 1234567 https://x/bot123:ABC",
                                         "needs_attention": True, "retrying_since": "2026-12-06T01:14:29Z",
                                         "updated_at": "2026-12-06T01:14:39Z"})
        self.h.write_once(now=1_765_000_000)
        rec = self.read()
        self.assertEqual(rec["telegram"], {"state": "fatal", "error_code": "telegram_network_error",
                                           "needs_attention": True, "retrying_since": "2026-12-06T01:14:29Z",
                                           "updated_at": "2026-12-06T01:14:39Z"})
        blob = json.dumps(rec)
        for bad in ("secret", "1234567", "bot123", "ABC"):
            self.assertNotIn(bad, blob)

    def test_token_shaped_and_odd_words_are_dropped(self):                  # r3 (r2 review N4)
        tok = "1234567890:" + "A" * 35                       # bot-token SHAPE (synthetic), 46 chars, fit the r2 filter
        for bad in (tok, "Connected", "telegram-network", "a" * 33, "conn ected", "connected:1", "x.y"):
            (self.home / "gateway_state.json").write_text(json.dumps({
                "pid": os.getpid(), "gateway_state": bad, "platforms": {"telegram": {"state": bad, "error_code": bad}}}))
            self.h.write_once()
            rec = self.read()
            self.assertEqual((rec["telegram"]["state"], rec["telegram"]["error_code"], rec["gateway"]["gateway_state"]),
                             (None, None, None), bad)
            self.assertNotIn(bad, json.dumps(rec))
        for good in ("connected", "fatal", "telegram_polling_conflict", "startup_failed"):
            self.gateway_state(os.getpid(), {"state": good, "error_code": good})
            self.h.write_once()
            self.assertEqual(self.read()["telegram"]["state"], good)

    def test_odd_values_are_dropped(self):
        self.gateway_state(os.getpid(), {"state": "connected; rm -rf /", "error_code": "x" * 200, "updated_at": "yesterday"})
        self.h.write_once()
        tg = self.read()["telegram"]
        self.assertEqual((tg["state"], tg["error_code"], tg["updated_at"]), (None, None, None))

    def test_stamps_from_both_entry_points_and_both_module_copies(self):
        self.gateway_state(os.getpid(), {"state": "connected"})
        other = load_plugin("otp_relay_h2")      # the adapter's copy of the plugin in the same process
        # forward-bot message through the adapter copy (dropped: wrong format) -> last_relay_at
        self.assertTrue(other.consume(FORWARD_BOT, FORWARD_BOT, True, "hello"))
        # Ben's own message through the gateway hook -> last_inbound_at
        ev = types.SimpleNamespace(source=types.SimpleNamespace(platform="telegram", user_id="1", chat_id="1",
                                                                chat_type="dm"), text="hi", message_id=1)
        self.assertIsNone(self.plugin.on_pre_gateway_dispatch(event=ev))
        self.h.write_once()
        rec = self.read()
        self.assertRegex(rec["last_relay_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertRegex(rec["last_inbound_at"], r"^\d{4}-\d{2}-\d{2}T")
        self.assertNotIn("hello", json.dumps(rec))

    def test_non_telegram_event_not_stamped(self):
        ev = types.SimpleNamespace(source=types.SimpleNamespace(platform="api_server"), text="x")
        self.plugin.on_pre_gateway_dispatch(event=ev)
        self.assertIsNone(self.h._STATE.stamps["last_inbound_at"])

    def test_start_once_per_process_and_off_switch(self):
        self.assertFalse(self.h.start())                      # OTP_HEALTH_OFF=1
        with mock.patch.dict(os.environ, {"OTP_HEALTH_OFF": "0", "OTP_HEALTH_INTERVAL": "10"}), \
                mock.patch.object(self.h, "_loop", lambda: time.sleep(2)):
            self.assertTrue(self.h.start())
            self.assertFalse(self.h.start())
            self.assertEqual(sum(t.name == self.h.THREAD_NAME for t in threading.enumerate()), 1)

    def test_register_starts_writer_and_relay_still_first(self):
        class Ctx:
            hooks = {}

            def register_hook(self, n, fn):
                self.hooks.setdefault(n, []).append(fn)
        with mock.patch.object(self.h, "start", return_value=True) as st:
            ctx = Ctx()
            self.plugin.register(ctx)
        st.assert_called_once()
        self.assertEqual(list(ctx.hooks)[0], "pre_gateway_dispatch")


if __name__ == "__main__":
    unittest.main()
