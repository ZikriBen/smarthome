"""0028 e1: taxonomy (API-r5 §2 + r6 §2) and the keyword matcher (API-r6 §8: the 18 + 24 r6 cases, plus build checks)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import keywords_r6_cases as K  # noqa: E402
from command_center import expenses_taxonomy as T  # noqa: E402


class Keywords(unittest.TestCase):
    def test_r6_positive(self):
        self.assertEqual(len(K.POS), 18)
        K.test_positive()

    def test_r6_negative(self):
        self.assertEqual(len(K.NEG), 24)
        K.test_negative()

    def test_bit_only_on_checking(self):
        self.assertEqual(T.keyword("bit העברה", "checking"), "people.transfer")
        self.assertIsNone(T.keyword("bit העברה", "credit"))

    def test_loan_fee_words_word_boundary(self):
        self.assertTrue(T.is_loan_or_fee("פרעון הלוואה"))
        self.assertFalse(T.is_loan_or_fee("עמלותיים"))
        self.assertFalse(T.is_loan_or_fee("כאל חיוב חודשי"))

    def test_generic_descriptors(self):
        for d in ("הוראת קבע", "העברה לחשבון", "bit", "paybox"):
            self.assertTrue(T.is_generic(d), d)
        self.assertFalse(T.is_generic("מכבי שירותי בריאות"))


class Taxonomy(unittest.TestCase):
    def test_ben_decisions(self):
        c = T.categories()
        g = {x["id"]: x for x in c["groups"]}
        self.assertEqual(g["food"]["label"], "מזון ואוכל בחוץ")
        self.assertEqual([s["id"] for s in g["food"]["subcategories"]], ["food.groceries", "food.eating_out", "food.fast_food"])
        self.assertIn("housing.mortgage", [s["id"] for s in g["housing"]["subcategories"]])
        self.assertIn("housing.rent", [s["id"] for s in g["housing"]["subcategories"]])
        self.assertEqual([s["id"] for s in g["loans"]["subcategories"]], ["loans.loan"])
        self.assertEqual(g["donations"]["label"], "תרומות ומעשרות")
        self.assertEqual(g["kids"]["label"], "ילדים וחינוך")
        self.assertNotIn("dining", g)
        self.assertTrue(all(x["in_spend"] for x in c["groups"]))          # r6 §2: loans count (Ben 19:22)
        self.assertEqual(c["group_in_spend"], {"loans": True})
        self.assertEqual(c["system_groups"], ["cards_unitemized"])           # r3.4: «לא מסווג» is not a system group
        self.assertEqual(T.GROUP_LABEL["other"], "לא מסווג")

    def test_loans_flag_off_is_auditable_only(self):
        c = T.categories({"loans": False})
        self.assertFalse(next(x for x in c["groups"] if x["id"] == "loans")["in_spend"])
        self.assertIn("x_loan_repayment", [x["id"] for x in c["excluded"]])
        self.assertNotEqual(c["version"], T.categories()["version"])

    def test_sub_ids_unique_and_issuer_map_valid(self):
        ids = [s for s in T.SUBS]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(T.ISSUER_MAP), 19)                              # r3.4: Cal's «שונות» sector maps to nothing
        self.assertNotIn("שונות", T.ISSUER_MAP)
        for sec, sub in T.ISSUER_MAP.items():
            self.assertIn(sub, T.SUBS, sec)
        self.assertNotIn("housing.mortgage", T.ISSUER_MAP.values())
        self.assertNotIn("housing.rent", T.ISSUER_MAP.values())

    def test_hard_and_assignable(self):
        for h in ("x_card_settlement", "x_refund_card", "cards_unitemized.cal_delta", "cards_unitemized.cal_no_detail"):
            self.assertNotIn(h, T.ASSIGNABLE)
        self.assertIn("x_savings", T.ASSIGNABLE)
        self.assertIn("x_own_transfer", T.ASSIGNABLE)


if __name__ == "__main__":
    unittest.main()
