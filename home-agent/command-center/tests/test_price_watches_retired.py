"""pricewatch a7-r1 (Ben 28.10: alerts go to Telegram via Hermes and REPLACE the old price_watches.py).
Phase 1 = the code path is off, the data (watches/alerts tables) is kept, the module file stays (phase 2 deletes it).
pw-hermes-tools (hrr3-cal round): two NEW tools on the NEW tracker (pricewatch_status, propose_pricewatch_add via
pricewatch_watches.py) — not the old three back: other names, other routes, another backend (checked below)."""
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import shopping_helpers  # noqa: F401,E402  (fake database for importing api)
from command_center import api  # noqa: E402

OLD_PATHS = ("/v1/price-watches", "/v1/price-alerts", "/v1/price-watches/quote", "/v1/proposals/price-watch")
OLD_TOOLS = ("price_watch_status", "price_quote", "propose_price_watch")
NEW_TOOLS = ("pricewatch_status", "propose_pricewatch_add")
NEW_PATHS = ("/v1/pricewatch/status", "/v1/proposals/pricewatch-add")
HA = Path(__file__).resolve().parents[2]


class _Stop(Exception):
    pass


class Retired(unittest.TestCase):
    def test_routes_gone(self):
        paths = {p for (_m, p) in api.ROUTER._routes}
        for p in OLD_PATHS:
            self.assertNotIn(p, paths)
            self.assertIsNone(api.ROUTER.dispatch("GET", p))
            self.assertIsNone(api.ROUTER.dispatch("POST", p, {"url": "https://example.invalid/x"}))
        self.assertIn("/v1/notify/price", paths)                 # the pricewatch outbox stays

    def test_api_module_does_not_import_it(self):
        self.assertFalse(hasattr(api, "price_watches"))
        self.assertNotIn("price_watches", api.run.__code__.co_names)

    def test_approval_action_not_registered(self):
        # Static: register_actions() names no price_watches (calling it would depend on other suites' approvals stubs).
        self.assertNotIn("price_watches", api.register_actions.__code__.co_names)
        self.assertNotIn("price_watches", api.build_router.__code__.co_names)

    def test_run_starts_no_watch_loop(self):
        before = set(threading.enumerate())
        with mock.patch.object(api, "register_actions"), \
             mock.patch.object(api.super_hist, "use_persistent_block"), \
             mock.patch.object(api.groceries, "setup"), \
             mock.patch.object(api.google_workspace, "start_oauth_server"), \
             mock.patch.object(api, "ThreadingHTTPServer", side_effect=_Stop):
            with self.assertRaises(_Stop):
                api.run()
        new = [t for t in threading.enumerate() if t not in before]
        self.assertFalse([t for t in new if "watch" in (getattr(t, "_target", None).__name__ if getattr(t, "_target", None) else t.name)])
        self.assertNotIn("command_center.price_watches", sys.modules)

    def test_mcp_registry_has_no_price_tools(self):
        names = []

        class FakeMCP:
            def tool(self, *a, **k):
                def deco(fn):
                    names.append(fn.__name__)
                    return fn
                return deco
        from command_center import mcp_tools
        mcp_tools.register_all(FakeMCP(), object())
        self.assertTrue(names)
        for t in OLD_TOOLS:
            self.assertNotIn(t, names)
        for t in NEW_TOOLS:                                       # the replacements, on the new tracker
            self.assertIn(t, names)

    def test_new_routes_are_not_the_old_ones(self):
        paths = {p for (_m, p) in api.ROUTER._routes}
        for p in NEW_PATHS:
            self.assertIn(p, paths)
            self.assertNotIn(p, OLD_PATHS)
        self.assertIn("pricewatch_watches", api.register_actions.__code__.co_names)
        from command_center import pricewatch_watches
        self.assertEqual(pricewatch_watches.ACTION, "pricewatch_add")
        self.assertNotIn("price_watches", Path(pricewatch_watches.__file__).read_text(encoding="utf-8").replace("price_watches tools", ""))

    def test_hermes_allowlist_has_none_of_the_three(self):
        text = (HA / "hermes" / "config.yaml").read_text(encoding="utf-8")
        for t in OLD_TOOLS:
            self.assertNotIn("- " + t + "\n", text)


if __name__ == "__main__":
    unittest.main()
