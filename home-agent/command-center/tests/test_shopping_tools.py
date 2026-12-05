"""Telegram face (/v1/grocery/* text in json mode), MCP tool surface + an end-to-end MCP client -> real CC API ->
store, isolation from Google Tasks / current_list.json, empty start, and the price-run/deals list view."""
import json
import os
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shopping_helpers import JsonStoreMixin, g, shopping, tool_text  # noqa: E402
from command_center import api, grocery_list, tasks_store  # noqa: E402
from command_center import super_hist_deals as deals  # noqa: E402
from command_center.mcp_tools import groceries as tools  # noqa: E402
from command_center.mcp_tools.client import CommandCenterClient  # noqa: E402

LEGACY_LIST = {"items": [{"text": "קפה", "item": "קפה", "qty": None, "qty_unit": None, "known": True,
                          "task_ids": ["T1"]}], "tasks": {}, "pending": [], "synced_at": "2026-10-20T10:00:00+03:00"}


class FakeMCP:
    def __init__(self):
        self.fns = {}

    def tool(self):
        def deco(fn):
            self.fns[fn.__name__] = fn
            return fn
        return deco


class TextFace(JsonStoreMixin, unittest.TestCase):
    def before_setup(self):
        g.STATE_DIR.mkdir(parents=True)
        self.legacy = g.STATE_DIR / "current_list.json"
        self.legacy.write_text(json.dumps(LEGACY_LIST, ensure_ascii=False))
        self.legacy_bytes = self.legacy.read_bytes()
        self.no_tasks = mock.patch.object(tasks_store, "TasksStore", side_effect=AssertionError("Tasks used"))
        self.no_tasks.start()
        self.no_gl = [mock.patch.object(grocery_list, n, side_effect=AssertionError(f"legacy {n} used"))
                      for n in ("sync", "add_item", "list_items", "remove_item", "clear", "sync_tool")]
        [p.start() for p in self.no_gl]

    def tearDown(self):
        [p.stop() for p in self.no_gl]
        self.no_tasks.stop()
        self.assertEqual(self.legacy.read_bytes(), self.legacy_bytes)     # never read-modified, never rewritten
        super().tearDown()

    def t(self, route, **p):
        return tool_text(route, p)

    def test_starts_empty_and_ignores_the_legacy_list(self):
        self.assertEqual(self.t(g.list_items), "הרשימה ריקה")
        st = self.store.read()
        self.assertEqual((st["rev"], st["items"]), (0, []))
        self.assertEqual(os.environ["GROCERY_STATE_DIR"], str(g.SHOP_DIR / "list-view"))

    def test_add_list_check_uncheck_cycle(self):
        out = self.t(g.add_item, text="חלב, 2 מלפפון")
        self.assertTrue(out.startswith("נוסף: "), out)
        self.assertIn("מלפפון ×2", out)
        self.assertIn("(לקנות: 2)", out)
        out = self.t(g.check_item, item="חלב")
        self.assertTrue(out.startswith("✓ סומן כנקנה: חלב"), out)
        self.assertIn("grocery_uncheck", out)
        lst = self.t(g.list_items)
        self.assertIn("לקנות (1): 1. מלפפון ×2", lst)
        self.assertIn("(+1 מסומנים כנקנו)", lst)
        self.assertIn("✓ נקנו (1): חלב", self.t(g.list_items, show_checked=True))
        self.assertTrue(self.t(g.uncheck_item, item="חלב").startswith("↩️ הוחזר לרשימה: חלב"))
        self.assertIn("לקנות (2): 1. מלפפון ×2 · 2. חלב", self.t(g.list_items))   # back on top list, at the end

    def test_check_by_index_and_already_states(self):
        self.t(g.add_item, text="חלב, ביצים")
        self.assertIn("ביצים", self.t(g.check_item, item="2"))
        self.assertTrue(self.t(g.check_item, item="ביצים").startswith("כבר מסומן"))
        self.assertTrue(self.t(g.uncheck_item, item="חלב").startswith("כבר ברשימה (לא מסומן)"))
        self.assertTrue(self.t(g.check_item, item="אבטיח").startswith("לא נמצא ברשימה"))
        self.assertTrue(self.t(g.uncheck_item, item="אבטיח").startswith("לא נמצא בין המסומנים"))

    def test_uncheck_fuzzy_among_checked_only(self):
        self.t(g.add_item, text="שוקולד מריר, עגבניות שרי")
        self.t(g.check_item, item="שוקולד מריר")
        self.assertIn("שוקולד", self.t(g.uncheck_item, item="שוקולד מרירר"))    # typo -> close match
        self.t(g.check_item, item="שוקולד")                                       # partial name
        self.t(g.check_item, item="עגבניות שרי")
        self.assertIn("שוקולד", self.t(g.uncheck_item, item="שוקולד"))

    def test_ambiguous_asks(self):
        self.t(g.add_item, text="חלב סויה, חלב שקדים")
        out = self.t(g.check_item, item="חלב")
        self.assertTrue(out.startswith("יש כמה התאמות"), out)

    def test_readding_a_checked_item_rebuys_it(self):
        self.t(g.add_item, text="חלב")
        self.t(g.check_item, item="חלב")
        out = self.t(g.add_item, text="3 חלב")
        self.assertIn("(הוחזר לרשימה)", out)
        self.assertIn("חלב ×3", self.t(g.list_items))
        self.assertIn("(כבר ברשימה)", self.t(g.add_item, text="2 חלב"))      # merge = max, never lower

    def test_remove_clear_and_clear_checked_with_undo(self):
        self.t(g.add_item, text="חלב, ביצים, לחם")
        self.t(g.check_item, item="חלב")
        self.assertTrue(self.t(g.remove_item, item="לחם").startswith("הוסר: לחם"))
        self.assertIn("נוקו 1 מסומנים", self.t(g.clear_checked))
        self.assertEqual(self.t(g.clear_checked), "אין פריטים מסומנים")
        self.assertIn("שוחזרו 1 מסומנים", self.t(g.clear_checked, undo=True))
        self.assertEqual(self.t(g.clear_checked, undo=True), "אין ניקוי מסומנים לשחזר")
        with mock.patch.object(g.grocery_db, "mark_last_ordered") as mark:
            self.assertIn("הרשימה נוקתה (2 פריטים)", self.t(g.clear))
            mark.assert_called_once()
        self.assertEqual(self.t(g.list_items), "הרשימה ריקה")
        self.assertIn("שוחזרו 2 פריטים", self.t(g.clear, undo=True))
        self.assertIn("✓ נקנו (1): חלב", self.t(g.list_items, show_checked=True))
        self.assertTrue(any("-clear-all" in p.name for p in self.store.snapshots()))

    def test_sync_is_local_only(self):
        self.assertIn("רשימה מקומית", self.t(g.sync))

    def test_corrupt_store_is_reported_not_overwritten(self):
        self.store.path.write_text("{bad")
        self.assertIn("⚠️ רשימת הקניות לא נטענה", self.t(g.add_item, text="חלב"))
        self.assertEqual(self.store.path.read_text(), "{bad")

    # ---- price run / deals read the unchecked-only view, never the legacy cache
    def test_price_run_and_deals_read_the_view(self):
        self.t(g.add_item, text="חלב, ביצים")
        self.t(g.check_item, item="חלב")
        self.assertEqual(g._list_for_run(), (1, None))
        from grocery import api as gapi
        self.assertEqual([e["item"] for e in gapi._load()["items"]], ["ביצים"])
        items, _ = deals._cached_list()
        self.assertEqual([e["item"] for e in items], ["ביצים"])

    def test_empty_list_cart_is_refused_without_a_run(self):
        r = g.start_cart({}, {})
        self.assertEqual((r["run_id"], r["message"]), (None, "הרשימה ריקה — אין מה לבנות"))


class LegacyModeTests(unittest.TestCase):
    def test_new_text_routes_explain_in_legacy_mode(self):
        shopping.configure(None, None)
        for route in (g.check_item, g.uncheck_item):
            self.assertEqual(tool_text(route, {"item": "x"}), g.LEGACY_ONLY)
        self.assertEqual(tool_text(g.clear_checked), g.LEGACY_ONLY)

    def test_bad_mode_value_is_refused(self):
        with mock.patch.dict(os.environ, {"GROCERY_LIST_STORE": "tasks"}):
            with self.assertRaises(ValueError):
                g.list_store()


class McpTools(unittest.TestCase):
    def test_new_tools_forward_exact_paths(self):
        sent = []

        class Client:
            def request(self, method, path, payload=None, timeout=30):
                sent.append((method, path, payload))
                return {"text": "ok"}
        m = FakeMCP()
        tools.register(m, Client())
        f = m.fns
        f["grocery_check"]("חלב")
        f["grocery_uncheck"]("חלב")
        f["grocery_clear_checked"]()
        f["grocery_clear_checked"](undo=True)
        f["grocery_list"]()
        f["grocery_list"](show_checked=True)
        self.assertEqual(sent, [
            ("POST", "/grocery/check", {"item": "חלב"}), ("POST", "/grocery/uncheck", {"item": "חלב"}),
            ("POST", "/grocery/clear-checked", {"undo": False}), ("POST", "/grocery/clear-checked", {"undo": True}),
            ("POST", "/grocery/list", {}), ("POST", "/grocery/list", {"show_checked": True})])
        for name, fn in f.items():
            self.assertLess(len(fn.__doc__), 600, name)
            self.assertNotIn("Google Tasks", fn.__doc__, name)


class SoulSnippet(unittest.TestCase):
    def test_snippet_names_the_new_tools_and_patch_never_touches_soul(self):
        root = Path(__file__).resolve().parents[2]
        text = (root / "docs" / "SOUL_SHOPPING_LIST_SNIPPET.md").read_text(encoding="utf-8")
        for name in ("grocery_check", "grocery_uncheck", "grocery_clear_checked", "show_checked=true", "קניתי"):
            self.assertIn(name, text)
        self.assertNotIn("Google Tasks \"קניות\" (he", text.split("# with the lines below")[1])
        # hermes/SOUL.md is pasted by hand at deploy time and stays dirty on the NUC, so it may be in either state:
        # before the paste (the old Google Tasks lines) or after it (the snippet body). Exactly one must hold.
        soul = (root / "hermes" / "SOUL.md").read_text(encoding="utf-8")
        body = "\n".join(l for l in text.splitlines() if not l.startswith("#")).strip("\n")
        pre = 'The list lives in Google Tasks "קניות"' in soul
        post = body in soul
        self.assertTrue(body.startswith("  The list is ONE local list"))
        self.assertNotEqual(pre, post, "SOUL.md must be either pre-paste (Google Tasks) or post-paste (snippet body)")


class EndToEnd(JsonStoreMixin, unittest.TestCase):
    """MCP tool -> CommandCenterClient -> real CC HTTP handler -> json store, and the web route sees the same list."""

    def setUp(self):
        super().setUp()
        self.p_tok = mock.patch.object(api, "TOKEN", "full-test-token")
        self.p_tok.start()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), api.API)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{self.srv.server_address[1]}/v1"
        self.m = FakeMCP()
        tools.register(self.m, CommandCenterClient(base=base, token="full-test-token"))
        self.client = CommandCenterClient(base=base, token="full-test-token")

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.p_tok.stop()
        super().tearDown()

    def test_telegram_and_web_share_one_list(self):
        f = self.m.fns
        self.assertIn("נוסף", f["grocery_add_item"]("חלב, ביצים"))
        self.assertIn("✓ סומן כנקנה", f["grocery_check"]("חלב"))
        web = self.client.request("GET", "/shopping/list")
        self.assertEqual([e["item"] for e in web["unchecked"]], ["ביצים"])
        self.assertEqual([e["item"] for e in web["checked"]], ["חלב"])
        self.assertEqual(web["checked"][0]["added_by"], "telegram")
        self.assertIn("↩️ הוחזר לרשימה", f["grocery_uncheck"]("חלב"))
        self.assertIn("נוקו", f["grocery_check"]("ביצים") and f["grocery_clear_checked"]())


if __name__ == "__main__":
    unittest.main()
