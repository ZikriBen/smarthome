"""0026 r6: a Rami Levy basket link REPLACES the existing cart (Ben's report 2026-10-27, incl. a manual test via
private window + login; not independently verified by us). Offline, no network."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shopping_helpers import JsonStoreMixin  # noqa: E402  (fake database)
from command_center import shopping_web as sw  # noqa: E402
from grocery import links, report  # noqa: E402
import test_rami_0026 as R0  # noqa: E402  (module import: its classes are not re-collected here)

R6_TEXT = "פתיחת הקישור תחליף את העגלה הקיימת"
OLD_TEXTS = ("כדאי לרוקן", "המוצרים נוספים לעגלה הקיימת", "חלון פרטי", "התחבר")
SHUF_NOTE = "נפתחת רשימה מסומנת; לוחצים \"הוסף לסל\" פעם אחת (מתווסף לעגלה הקיימת)"
SHUF_REPORT = ("פתח רשימה בשופרסל", "לחץ \"הוסף לסל\"; מוסיף לעגלה הקיימת")


class R6Text(unittest.TestCase):
    def test_one_exact_text_everywhere(self):
        self.assertEqual(links.RAMI_REPLACE_WARNING, R6_TEXT)
        self.assertEqual(sw.RAMI_REPLACE_WARNING, R6_TEXT)
        self.assertEqual(report.LINK_TEXT["rami_levy"][1], R6_TEXT)
        for t in (links.RAMI_REPLACE_WARNING, sw.RAMI_REPLACE_WARNING, report.LINK_TEXT["rami_levy"][1]):
            for old in OLD_TEXTS:
                self.assertNotIn(old, t)

    def test_codes_and_flags(self):
        self.assertEqual(sw.WARNING_REPLACES, "replaces_existing_cart")
        self.assertIs(links.RAMI_REPLACES_CART, True)
        self.assertFalse(hasattr(links, "RAMI_FLOW"))
        self.assertFalse(hasattr(sw, "WARNING_MERGES"))
        self.assertFalse(hasattr(sw, "RAMI_MERGE_WARNING"))

    def test_links_docstring_is_bens_report(self):
        doc = " ".join(links.__doc__.split())          # wrapped lines -> one line
        self.assertIn("Opening the link replaces the existing cart (Ben's report 2026-10-27, incl. a manual test "
                      "via private window + login; not independently verified by us).", doc)
        self.assertNotIn("merges its saved cart", doc)
        self.assertNotIn("guest browser cart only", doc)

    def test_shufersal_unchanged(self):
        self.assertEqual(report.LINK_TEXT["shufersal"], SHUF_REPORT)

    def test_telegram_line_carries_text(self):
        text, note = report.LINK_TEXT["rami_levy"]
        line = f"[{text}](https://www.rami-levy.co.il/he/basket?items=1,1)  ← {note}"
        self.assertTrue(line.endswith("← " + R6_TEXT))


class R6Compare(unittest.TestCase):
    def test_compare_flags(self):
        res, _ = R0.Shape().result()
        self.assertIs(res["sites"]["rami_levy"]["cart"]["replaces_cart"], True)
        self.assertIs(res["sites"]["shufersal"]["cart"]["replaces_cart"], False)
        self.assertNotIn("rami_flow", res["sites"]["rami_levy"]["cart"])


class R6CartResponse(JsonStoreMixin, unittest.TestCase):
    def _cart(self, site, carts, ok=("rami_levy",)):
        extra = {"web": {"sites": {s: {"status": "ok"} for s in ok}}, "web_carts": carts}
        with mock.patch.object(sw, "_enabled", lambda: None), \
                mock.patch.object(sw, "_row", lambda j: {"job_id": j}), \
                mock.patch.object(sw, "_run", lambda j: ("done", None, {"extra": extra})):
            return sw.cart({"job_id": "a" * 12, "site": site}, {})

    def test_rami(self):
        _res, carts = R0.Shape().result()
        j = self._cart("rami_levy", carts)
        self.assertIs(j["replaces_cart"], True)
        self.assertEqual(j["warning_code"], "replaces_existing_cart")
        self.assertEqual(j["warning"], R6_TEXT)
        self.assertEqual(j["note"], R6_TEXT)
        self.assertNotIn("rami_flow", j)

    def test_shufersal_unchanged(self):
        _res, carts = R0.Shape().result()
        carts = dict(carts)
        carts["shufersal"] = carts["rami_levy"]
        j = self._cart("shufersal", carts, ok=("shufersal",))
        self.assertIs(j["replaces_cart"], False)
        self.assertEqual(j["note"], SHUF_NOTE)
        for k in ("warning_code", "warning", "rami_flow"):
            self.assertNotIn(k, j)


if __name__ == "__main__":
    unittest.main()
