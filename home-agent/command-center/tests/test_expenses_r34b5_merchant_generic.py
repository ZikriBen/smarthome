"""expenses-insights r3.4b-r5 (b6 root cause; Ben's answers relayed via בלבוסטע: A = per-charge classification of a generic merchant,
B = a manual «לא מסווג» stays manual, C = the people.transfer label «העברה לאדם"). GET transactions items carry merchant_generic: the
merchant's generic flag, the same on every charge of the merchant_id. A generic merchant (card BIT with charges in two amount bands) is
classified per charge through POST transactions/<tx_id>/category: every charge leaves «לא מסווג», undo (newest first) brings each back.
A merchant-wide rule on it stays 400. An ordinary multi-charge merchant still gets one retroactive merchant rule. A charge set by hand to
«לא מסווג» is left alone by a rule and counted in skipped_manual_count (unchanged). Synthetic data only: invented merchants, no real digits."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import expenses_insights_fixtures as fx  # noqa: E402
from test_expenses_insights import Base  # noqa: E402
from command_center import expenses_rules as RS  # noqa: E402
from command_center import expenses_taxonomy as T  # noqa: E402
from command_center import expenses_v2 as V  # noqa: E402
from command_center.router import HTTPResult  # noqa: E402

_ORIG = fx.cal_purchases
GEN = "BIT"
ORD = "מכולת בדויה"


def cal_b6(bm):
    rows = list(_ORIG(bm))
    pm = fx._pm(bm)
    if bm == "2026-11":
        rows += [(f"{pm}-11", GEN, -300.00, "שונות"), (f"{pm}-19", GEN, -45.00, "שונות"),      # generic card merchant, two bands
                 (f"{pm}-06", ORD, -80.00, "שונות"), (f"{pm}-21", ORD, -95.00, "שונות"),      # ordinary merchant, two unclassified
                 (f"{pm}-07", "BIT.LY", -12.00, "שונות"), (f"{pm}-08", "BIT LY", -14.00, "שונות")]   # ONE merchant_id: a link + a generic text
    return rows


def unc(i):
    return (i.get("category_ref") or {}).get("group") in (None, "other")


class Label(unittest.TestCase):
    def test_people_transfer_label(self):
        g = next(g for g in T.GROUPS if g[0] == "people")
        self.assertEqual(dict(g[2])["transfer"], "העברה לאדם")
        self.assertNotIn("לא מסווג", dict(g[2])["transfer"])

    def test_taxonomy_version_bumped(self):
        self.assertEqual(T.VERSION, "r7-3")


class MerchantGeneric(Base):
    M = "2026-11"

    def setUp(self):
        p = mock.patch.object(fx, "cal_purchases", cal_b6)
        p.start()
        self.addCleanup(p.stop)
        super().setUp()

    def items(self):
        return self.tx(self.M)["items"]

    def rows(self, name):
        return [i for i in self.items() if i["merchant"] == name]

    def n_unc(self, name):
        return sum(1 for i in self.rows(name) if i["editable"] and unc(i))

    def write(self, path, body, want):
        try:
            st, env = V.handle_write(path, body)
        except HTTPResult as e:
            self.fail(f"{path}: refused {e.status} {e.data}")
        self.assertEqual(st, want, env)
        return env

    def test_categories_label(self):
        c = V.categories()
        g = next(g for g in c["groups"] if g["id"] == "people")
        self.assertEqual([s["label"] for s in g["subcategories"]], ["העברה לאדם"])

    def test_merchant_generic_on_every_item(self):
        its = self.items()
        self.assertTrue(its)
        for i in its:
            self.assertIn("merchant_generic", i)
            self.assertIsInstance(i["merchant_generic"], bool)
        by = {}
        for i in its:
            if i.get("merchant_id"):
                by.setdefault(i["merchant_id"], set()).add(i["merchant_generic"])
        self.assertTrue(all(len(v) == 1 for v in by.values()), "merchant_generic differs within a merchant")
        g = self.rows(GEN)
        self.assertEqual(len(g), 2)
        self.assertTrue(all(i["merchant_generic"] and i["generic"] for i in g))
        self.assertNotEqual(g[0]["amount_band"], g[1]["amount_band"])
        self.assertFalse(any(i["merchant_generic"] for i in self.rows(ORD)))
        for i in its:
            if not i.get("merchant_id"):
                self.assertFalse(i["merchant_generic"], i)

    def test_merchant_generic_mixed_merchant_via_the_route(self):
        # «BIT.LY» (not generic) and «BIT LY» (generic) share one merchant_id: both charges say merchant_generic = true
        its = [i for i in self.items() if i["merchant"] in ("BIT.LY", "BIT LY")]
        self.assertEqual(len(its), 2)
        self.assertEqual(len({i["merchant_id"] for i in its}), 1)
        self.assertEqual(sorted(i["generic"] for i in its), [False, True])
        self.assertEqual([i["merchant_generic"] for i in its], [True, True])

    def test_merchant_generic_is_any_generic_row_of_the_merchant(self):
        # a merchant with ONE generic row and one non-generic row (same merchant_id) is generic on both
        ds = V.require()
        V.annotate(ds)
        r0 = next(r for r in ds["rows"] if r.get("merchant_id") and not r.get("generic"))
        mid = r0["merchant_id"]
        self.assertNotIn(mid, V._generic_mids(ds))
        r0["generic"] = True
        ds["rows"].append({**r0, "tx_id": "tx_" + "0" * 16})   # row count changes -> the cache is rebuilt
        self.assertIn(mid, V._generic_mids(ds))
        self.assertEqual(V._generic_mids(ds), frozenset(r["merchant_id"] for r in ds["rows"] + ds["pending"] if r.get("generic") and r.get("merchant_id")))

    def test_generic_per_charge_chain_classifies_all_and_undo_restores(self):
        self.assertEqual(self.n_unc(GEN), 2)
        aids = []
        for i in [i for i in self.rows(GEN) if i["editable"] and unc(i)]:   # FE r8.2 GENERIC_MODE: one write per unclassified charge
            env = self.write(f"/v1/expenses/transactions/{i['tx_id']}/category", {"category": "people.transfer"}, 200)
            self.assertTrue(env.get("audit_id"))
            aids.append(env["audit_id"])
        self.assertEqual(self.n_unc(GEN), 0)
        self.assertEqual({i["category_ref"]["id"] for i in self.rows(GEN)}, {"people.transfer"})
        self.assertEqual({i["category_source"] for i in self.rows(GEN)}, {"user_tx"})
        self.assertEqual(RS.store().rules(), [])                     # no rule was created
        for a in reversed(aids):                                     # undo, newest first
            self.write("/v1/expenses/undo", {"audit_id": a}, 200)
        self.assertEqual(self.n_unc(GEN), 2)

    def test_generic_merchant_wide_rule_still_400(self):
        mid = self.rows(GEN)[0]["merchant_id"]
        with self.assertRaises(HTTPResult) as cm:
            V.handle_write("/v1/expenses/rules", {"merchant_id": mid, "category": "people.transfer", "scope": "merchant"})
        self.assertEqual((cm.exception.status, cm.exception.data["code"]), (400, "generic_descriptor_needs_amount"))
        with self.assertRaises(HTTPResult) as cm:
            V.handle_write("/v1/expenses/rules", {"merchant_id": mid, "is_fixed": True})
        self.assertEqual((cm.exception.status, cm.exception.data["code"]), (400, "generic_descriptor_no_fixed"))
        self.assertEqual(self.n_unc(GEN), 2)

    def test_ordinary_merchant_rule_applies_to_all_and_undo(self):
        self.assertEqual(self.n_unc(ORD), 2)
        t = {k: v for k, v in self.rows(ORD)[0]["rule_template"].items() if k != "existing_rule_id" and v is not None}
        self.assertEqual(t["scope"], "merchant")
        env = self.write("/v1/expenses/rules", {**t, "category": "food.groceries"}, 201)
        self.assertEqual(env["affected"]["rows"], 2)
        self.assertEqual(self.n_unc(ORD), 0)
        self.write("/v1/expenses/undo", {"audit_id": env["audit_id"]}, 200)
        self.assertEqual(self.n_unc(ORD), 2)

    def test_manual_unclassified_stays_manual_under_a_rule(self):
        # Ben's answer B (via בלבוסטע): a charge set by hand to «לא מסווג» stays manual; the rule skips it and counts it
        rs = sorted(self.rows(ORD), key=lambda i: abs(i["amount"]))
        self.write(f"/v1/expenses/transactions/{rs[0]['tx_id']}/category", {"category": "other.uncategorized"}, 200)
        t = {k: v for k, v in rs[1]["rule_template"].items() if k != "existing_rule_id" and v is not None}
        env = self.write("/v1/expenses/rules", {**t, "category": "food.groceries"}, 201)
        self.assertEqual(env["affected"]["rows"], 1)
        self.assertEqual(env["skipped_manual_count"], 1)
        self.assertEqual([x["tx_id"] for x in env["skipped_manual"]], [rs[0]["tx_id"]])
        now = {i["tx_id"]: i for i in self.rows(ORD)}
        self.assertEqual((now[rs[0]["tx_id"]]["category_source"], now[rs[0]["tx_id"]]["category_ref"]["id"]), ("user_tx", "other.uncategorized"))
        self.assertEqual(self.n_unc(ORD), 1)


if __name__ == "__main__":
    unittest.main()
