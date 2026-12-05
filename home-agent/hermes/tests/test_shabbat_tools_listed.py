"""shabbat-r1 (patch 0002): Hermes' command_center tool include list names exactly the 5 shabbat tools CC registers
(the CC side is checked by command-center tests/test_shabbat.py Mcp). Never prints config.yaml: only matched tool names are compared."""
import re
import unittest
from pathlib import Path

CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"
SHABBAT_TOOLS = sorted(["shabbat_tasks_view", "shabbat_task_check", "shabbat_task_uncheck", "shabbat_template_edit",
                        "get_zmanim_and_hebrew_date"])


class HermesIncludeTests(unittest.TestCase):
    def test_config_lists_exactly_the_shabbat_tools(self):
        cfg = CONFIG.read_text(encoding="utf-8")
        listed = sorted(set(re.findall(r"^\s*- ((?:shabbat_|get_zmanim)\w*)\s*$", cfg, re.M)))
        self.assertEqual(listed, SHABBAT_TOOLS)

    def test_no_telegram_wording_in_the_new_lines(self):
        cfg = CONFIG.read_text(encoding="utf-8")
        new = [l for l in cfg.splitlines() if "shabbat" in l or "get_zmanim" in l]
        self.assertTrue(new)
        self.assertFalse(any("telegram" in l.lower() for l in new))


if __name__ == "__main__":
    unittest.main()
