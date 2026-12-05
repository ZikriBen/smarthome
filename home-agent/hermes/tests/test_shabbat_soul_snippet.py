"""shabbat-r1 OPTIONAL (SOUL): the Shabbat bullet is in SOUL.md exactly once, right after the Groceries bullet, names the 5 tools."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ShabbatSoul(unittest.TestCase):
    def test_snippet_pasted_once_in_place(self):
        doc = (ROOT / "docs" / "SOUL_SHABBAT_SNIPPET.md").read_text(encoding="utf-8")
        body = "\n".join(l for l in doc.splitlines() if not l.startswith("#")).strip("\n")
        soul = (ROOT / "hermes" / "SOUL.md").read_text(encoding="utf-8")
        self.assertEqual(soul.count(body), 1)
        self.assertLess(soul.index("- Groceries:"), soul.index(body))
        for name in ("shabbat_tasks_view", "shabbat_task_check", "shabbat_task_uncheck", "shabbat_template_edit", "get_zmanim_and_hebrew_date"):
            self.assertIn(name, body)
        self.assertNotIn("telegram", body.lower())
        self.assertNotIn("טלגרם", body)


if __name__ == "__main__":
    unittest.main()
