"""hapoalim-fix-r1 bug A: clock_context (pre_llm_call) + its registration from the otp-relay plugin.

Unit tests always run. HERMES_SRC=<extracted image source> additionally drives the REAL Hermes v0.21.5
agent/turn_context._collect_pre_llm_call_context with our hook (contract check, offline)."""
import importlib.util
import os
import sys
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

PLUG = Path(__file__).resolve().parents[1] / "plugins" / "otp-relay"
TZ = ZoneInfo("Asia/Jerusalem")


def load_plugin():
    spec = importlib.util.spec_from_file_location("otp_relay_t", PLUG / "__init__.py",
                                                  submodule_search_locations=[str(PLUG)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["otp_relay_t"] = mod
    spec.loader.exec_module(mod)
    return mod


class Ctx:
    def __init__(self):
        self.hooks = {}

    def register_hook(self, name, fn):
        self.hooks.setdefault(name, []).append(fn)


class ClockContext(unittest.TestCase):
    def setUp(self):
        os.environ["OTP_HEALTH_OFF"] = "1"            # no writer thread in these tests (test_relay_health covers it)
        self.plugin = load_plugin()
        self.clock = importlib.import_module("otp_relay_t.clock_context")

    def test_text_for_the_0615_incident(self):
        t = self.clock.clock_text(datetime(2026, 12, 6, 6, 15, tzinfo=TZ))
        self.assertEqual(t, "[Server clock: Sun 2026-12-06 06:15 Asia/Jerusalem (UTC+02:00) = today; overrides older dates]")
        self.assertNotIn("11.11", t)

    def test_line_is_short(self):                      # r2 (review N8): was ~100 tokens per LLM turn
        t = self.clock.clock_text(datetime(2026, 12, 6, 6, 15, tzinfo=TZ))
        self.assertLessEqual(len(t), 100)
        self.assertLessEqual(len(t.split()), 14)

    def test_missing_tz_database_warns_once_and_falls_back_to_utc(self):   # r2 (review B1)
        import zoneinfo
        self.clock._tz_cache.clear()
        self.clock._warned.clear()
        with mock.patch.object(zoneinfo, "ZoneInfo", side_effect=zoneinfo.ZoneInfoNotFoundError("x")), \
                self.assertLogs(self.clock.logger, "WARNING") as logs:
            t1 = self.clock.clock_text(datetime(2026, 12, 6, 4, 15, tzinfo=ZoneInfo("UTC")))
            t2 = self.clock.on_pre_llm_call()["context"]
        self.assertEqual(t1, "[Server clock: Sun 2026-12-06 04:15 UTC (no tz database; Israel is UTC+2/+3, its date "
                             "may be 1 day later); overrides older dates]")
        self.assertNotIn("= today", t1)                                   # r3 (r2 review N6)
        self.assertIn(" UTC (no tz database;", t2)
        # 23:30 Israel = 21:30 UTC on the previous day: the line must not call the UTC date "today"
        t3 = self.clock.clock_text(datetime(2026, 12, 5, 21, 30, tzinfo=ZoneInfo("UTC")))
        self.assertIn("2026-12-05 21:30 UTC", t3)
        self.assertIn("may be 1 day later", t3)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("no tz database", logs.output[0])
        self.clock._tz_cache.clear()
        self.clock._warned.clear()

    def test_summer_offset(self):
        self.assertIn("UTC+03:00", self.clock.clock_text(datetime(2026, 7, 1, 12, 0, tzinfo=TZ)))

    def test_utc_input_is_converted(self):
        t = self.clock.clock_text(datetime(2026, 12, 5, 23, 30, tzinfo=ZoneInfo("UTC")))
        self.assertIn("Sun 2026-12-06 01:30 Asia/Jerusalem", t)

    def test_register_adds_both_hooks_and_relay_still_first(self):
        ctx = Ctx()
        self.plugin.register(ctx)
        self.assertEqual(list(ctx.hooks), ["pre_gateway_dispatch", "pre_llm_call"])
        out = ctx.hooks["pre_llm_call"][0](session_id="s", user_message="hi")
        self.assertIn("[Server clock:", out["context"])

    def test_off_switch(self):
        with mock.patch.dict(os.environ, {"CLOCK_CONTEXT_OFF": "1"}):
            self.assertIsNone(self.clock.on_pre_llm_call())

    def test_clock_failure_never_raises(self):
        with mock.patch.object(self.clock, "clock_text", side_effect=RuntimeError("x")):
            self.assertIsNone(self.clock.on_pre_llm_call())

    def test_registration_failure_keeps_relay(self):
        ctx = Ctx()
        with mock.patch.object(self.clock, "register", side_effect=RuntimeError("boom")):
            # clock registration fails -> warning, relay hook still registered
            self.plugin.register(ctx)
        self.assertIn("pre_gateway_dispatch", ctx.hooks)

    def test_manifest_and_dockerfile(self):
        y = (PLUG / "plugin.yaml").read_text()
        self.assertIn("pre_llm_call", y)
        self.assertIn("version: 1.5.1", y)
        df = (PLUG.parents[1] / "Dockerfile").read_text()
        self.assertIn("plugins/otp-relay/clock_context.py", df)
        self.assertIn("plugins/otp-relay/relay_health.py", df)

    @unittest.skipUnless(os.environ.get("HERMES_SRC"), "HERMES_SRC not set")
    def test_real_hermes_turn_context_contract(self):
        sys.path.insert(0, os.environ["HERMES_SRC"])
        import agent.turn_context as tc          # noqa: E402  (real v0.21.5 source)
        import hermes_cli.lifecycle as lc        # noqa: E402
        ctx = Ctx()
        self.plugin.register(ctx)

        def invoke_hook(name, **kw):
            return [fn(**kw) for fn in ctx.hooks.get(name, [])]

        agent = types.SimpleNamespace(session_id="s1", model="m", platform="telegram", _parent_session_id=None,
                                      _user_id="u", _persist_disabled=False)
        with mock.patch.object(lc, "invoke_hook", invoke_hook):
            text = tc._collect_pre_llm_call_context(agent, effective_task_id="t", turn_id="1",
                                                    original_user_message="עד היום", messages=[],
                                                    conversation_history=[])
        self.assertIn("[Server clock:", text)
        self.assertIn(datetime.now(TZ).strftime("%Y-%m-%d"), text)


if __name__ == "__main__":
    unittest.main()
