"""expenses-insights r3.4b-r4 (after איפכא's reviews of the r8.1 FE and of pkg-b4): card BIT / PAYBOX / העברה rows are GENERIC like
the checking generic texts (an amount band on the row, the rule template and the series; a merchant-wide rule -> 400
generic_descriptor_needs_amount, also on update, also when the update names another merchant). Server-side defense: setting is_fixed /
fixed_kind on a generic merchant -> 400 generic_descriptor_no_fixed (create, update incl. a body merchant_id, fixed-only update);
clearing stays allowed. Ordinary card merchants (incl. «ביטוח…», card «הו"ק <merchant>», «bit.ly», fee texts) stay ordinary.
generic_audit: the read-only counts of READ-ONLY-NUC-CHECKS F. Synthetic data only: invented merchants and payees, no real digits."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import expenses_insights_fixtures as fx  # noqa: E402
from test_expenses_insights import Base  # noqa: E402
from command_center import expenses  # noqa: E402
from command_center import expenses_r34 as R34  # noqa: E402
from command_center import expenses_rules as RS  # noqa: E402
from command_center import expenses_taxonomy as T  # noqa: E402
from command_center import expenses_v2 as V  # noqa: E402
from command_center.router import HTTPResult  # noqa: E402

CARD_GENERIC = ["BIT", "bit", "Bit", "PAYBOX", "paybox", "PayBox", "ביט", "פייבוקס", "העברה ב-BIT לפלוני בדוי", "bit העברה", "PAYBOX*בדוי",
                "ביט - בדוי", "ביט: בדוי", "פייבוקס בדוי", "  BIT  ", "BIT 0500000000", "העברה ב ביט בדוי", "העברה בנקאית בדויה", "העברה",
                # r3.4b-r4 (איפכא pkg-b4 review §3): glued Hebrew prefix, digits after BIT, the spaced forms
                "בביט", "לביט", "וביט", "תשלום בביט", "העברה בביט לפלוני בדוי", "BIT123", "BIT-123", "BIT*1234", "PAY BOX", "pay box בדוי",
                "פיי בוקס", "פיי בוקס בדוי", "BIT."]
CARD_ORDINARY = ["ביטוח דירה בדוי", 'הו"ק ביטוח בדוי', "הוראת קבע ספק בדוי", "ORBIT בדוי", "HABIT STORE", "BITCOIN EXCHANGE",
                 "PAYBOXES", "העברת כספים בדויה", "בהעברה", "משיכה בדויה", "שיק בדוי", "ביטול עסקה", "סופר הדמיה", "BITE CAFE", "ביטים בדוי",
                 # r3.4b-r4: a link shortener, fees, more words with «ביט…» inside
                 "BIT.LY", "bit.ly/בדוי", "BIT.LY*SUBSCRIPTION", "עמלת העברה", "עמלת העברה בדויה", "עמלה העברה בביט", "ביטוח ישיר בדוי",
                 "לביטוח בדוי", "בביטול", "BITPAY", "BITDEFENDER", "PAYBOXX", "פייבוקסים"]

_ORIG = fx.cal_purchases


def cal_purchases_p2p(bm):
    rows = list(_ORIG(bm))
    pm = fx._pm(bm)
    if "2026-08" <= bm <= "2026-11":
        rows.append((f"{pm}-11", "BIT", -300.00, "שונות"))                          # the same transfer every month (one band)
        rows.append((f"{pm}-16", "ביטוח דירה בדוי", -80.00, "ביטוח"))               # ordinary merchant with «ביט…» inside a word
    if bm == "2026-09":
        rows.append((f"{pm}-19", "BIT", -45.00, "שונות"))
    if bm == "2026-10":
        rows += [(f"{pm}-21", "BIT", -1500.00, "שונות"), (f"{pm}-23", "העברה ב-BIT לפלוני בדוי", -63.00, "שונות"),
                 (f"{pm}-24", "PAYBOX", -20.00, "שונות"), (f"{pm}-26", 'הו"ק ספק בדוי', -55.00, "שונות")]
    if bm == "2026-11":
        rows.append((f"{pm}-24", "PAYBOX", -30.00, "שונות"))
    return rows


class Words(unittest.TestCase):
    def test_card_p2p_texts_are_generic(self):
        for d in CARD_GENERIC:
            self.assertTrue(T.is_generic_row("credit", d), d)

    def test_ordinary_card_merchants_are_not_generic(self):
        for d in CARD_ORDINARY:
            self.assertFalse(T.is_generic_row("credit", d), d)

    def test_checking_unchanged_and_system_never(self):
        for d in CARD_GENERIC + CARD_ORDINARY + ["העב' לאחר-נייד", 'הו"ק הלואה', "משיכה מבנקט", "המחאה בדויה"]:
            self.assertEqual(T.is_generic_row("checking", d), T.is_generic(d), d)
            self.assertFalse(T.is_generic_row("system", d), d)

    def test_fee_texts_stay_loan_or_fee_not_generic(self):
        for d in ("עמלת העברה", "עמלת העברה בדויה", "עמלה העברה בביט"):
            self.assertTrue(T.is_loan_or_fee(d), d)
            self.assertFalse(T.is_generic_row("credit", d), d)

    def test_the_old_card_forms_still_match_the_checking_words(self):
        for d in ("ביט", "bit", "paybox", "פייבוקס", "העברה"):
            self.assertTrue(T.is_generic(d), d)
            self.assertTrue(T.is_generic_row("credit", d), d)


class CardP2P(Base):
    def setUp(self):
        p = mock.patch.object(fx, "cal_purchases", cal_purchases_p2p)
        p.start()
        self.addCleanup(p.stop)
        super().setUp()

    def rows(self, month, merchant):
        return [i for i in self.tx(month)["items"] if i["merchant"] == merchant]

    def test_card_bit_rows_are_generic_with_their_own_band(self):
        rs = sorted(self.rows("2026-10", "BIT"), key=lambda i: i["amount"])
        self.assertEqual(len(rs), 2)
        for i in rs:
            self.assertEqual(i["source"], "credit")
            self.assertTrue(i["generic"], i)
            self.assertEqual(i["rule_template"]["scope"], "merchant_amount")
            b = i["amount_band"]
            self.assertTrue(b["min_ils"] <= abs(i["amount"]) <= b["max_ils"], (b, i["amount"]))
            self.assertEqual((i["rule_template"]["amount_min_ils"], i["rule_template"]["amount_max_ils"]), (b["min_ils"], b["max_ils"]))
        self.assertNotEqual(rs[0]["amount_band"], rs[1]["amount_band"])
        for m in ("PAYBOX", "העברה ב-BIT לפלוני בדוי"):
            self.assertTrue(all(i["generic"] for i in self.rows("2026-10", m)), m)

    def test_ordinary_card_rows_stay_ordinary(self):
        for m in ("ביטוח דירה בדוי", 'הו"ק ספק בדוי', "סופר הדמיה"):
            rs = self.rows("2026-10", m)
            self.assertTrue(rs, m)
            for i in rs:
                self.assertFalse(i["generic"], m)
                self.assertIsNone(i["amount_band"], m)
                self.assertEqual(i["rule_template"]["scope"], "merchant", m)

    def test_merchant_wide_rule_on_card_bit_is_400(self):
        i = self.rows("2026-10", "BIT")[0]
        with self.assertRaises(HTTPResult) as cm:
            V.handle_write("/v1/expenses/rules", {"merchant_id": i["merchant_id"], "scope": "merchant", "category": "people.transfer"})
        self.assertEqual((cm.exception.status, cm.exception.data["code"]), (400, "generic_descriptor_needs_amount"))

    def test_band_rule_moves_only_its_band(self):
        rs = {abs(i["amount"]): i for i in self.rows("2026-10", "BIT")}
        t = rs[300.0]["rule_template"]
        body = {k: v for k, v in t.items() if k != "existing_rule_id" and v is not None}
        body["category"] = "people.transfer"
        self._ok("/v1/expenses/rules", body, 201)
        after = {abs(i["amount"]): i for i in self.rows("2026-10", "BIT")}
        self.assertEqual(after[300.0]["category_ref"]["id"], "people.transfer")
        self.assertNotEqual(after[1500.0]["category_ref"]["id"], "people.transfer")
        self.assertNotEqual(self.rows("2026-10", "PAYBOX")[0]["category_ref"]["id"], "people.transfer")
        self.assertEqual(self.rows("2026-10", "BIT")[0]["rule_template"]["existing_rule_id"] is None,
                         abs(self.rows("2026-10", "BIT")[0]["amount"]) != 300.0)

    def test_series_are_per_band(self):
        ds = expenses._build()
        V.annotate(ds)
        bit = [r for r in ds["rows"] if r["source"] == "credit" and r["desc"] == "BIT"]
        by_amt = {}
        for r in bit:
            by_amt.setdefault(abs(r["amount"]), set()).add(r["series_id"])
        self.assertEqual(len(by_amt[300.0]), 1)                                   # the monthly transfer: one series
        self.assertEqual(len({s for v in by_amt.values() for s in v}), 3)        # 45 / 300 / 1500: three bands, three series
        self.assertTrue(all(r["generic"] and r["band"] is not None for r in bit))

    def test_monthly_same_amount_bit_is_its_own_recurrence_others_not(self):
        rs = {abs(i["amount"]): i for i in self.rows("2026-10", "BIT")}
        self.assertEqual((rs[300.0]["is_fixed"], rs[300.0]["fixed_origin"]), (True, "recurrence"))
        self.assertFalse(rs[1500.0]["is_fixed"])
        rec = V.recurring(query={"status": ["all"]})["items"]
        bitrec = [x for x in rec if x["merchant"] == "BIT"]
        self.assertEqual(len(bitrec), 1, bitrec)
        self.assertEqual(bitrec[0]["amount_band"], rs[300.0]["amount_band"])

    def test_existing_merchant_wide_rule_is_kept_not_rewritten(self):
        """A merchant-wide rule saved before r3.4b-r3 on a card BIT merchant keeps applying to every BIT row (no silent rewrite);
        it stays as it is in the store and in GET /rules. Ben decides what to do with such rules (PACKAGE-CARD / OPEN-QUESTIONS)."""
        i = self.rows("2026-10", "BIT")[0]
        st = RS.store()
        f = {"merchant_id": i["merchant_id"], "merchant_key": "bit", "key_version": 1, "source": "credit", "sub_key": "people.transfer",
             "scope": "merchant", "amount_min_ag": None, "amount_max_ag": None, "account_id": None}
        _, _, rule = st.create_rule(f)
        V.GEN[0] += 1
        for m in ("2026-09", "2026-10", "2026-11"):
            self.assertTrue(all(x["category_ref"]["id"] == "people.transfer" for x in self.rows(m, "BIT")), m)
        self.assertEqual({k: st.rule(rule["rule_id"])[k] for k in ("scope", "amount_min_ag", "amount_max_ag")}, {"scope": "merchant", "amount_min_ag": None, "amount_max_ag": None})
        self.assertIn(rule["rule_id"], {r["rule_id"] for r in V.rules_list()["items"]})
        # a category-only update of that rule still works (no scope in the body) and keeps it merchant-wide
        rv = st.rules_version()
        self._ok(f"/v1/expenses/rules/{rule['rule_id']}/update", {"rules_version": rv, "category": "donations.regular"}, 200)
        self.assertEqual(st.rule(rule["rule_id"])["scope"], "merchant")
        self.assertTrue(all(x["category_ref"]["id"] == "donations.regular" for x in self.rows("2026-10", "BIT")))
        # widening to merchant-wide on update is refused too (r3.4b-r3; before, only a body with merchant_id was checked)
        band = self.rows("2026-10", "BIT")[0]["amount_band"]
        self.assertIsNotNone(band)
        env = self._ok("/v1/expenses/rules", {"merchant_id": i["merchant_id"], "scope": "merchant_amount", "category": "people.transfer",
                                              "amount_min_ils": band["min_ils"], "amount_max_ils": band["max_ils"]}, 201)
        with self.assertRaises(HTTPResult) as cm:
            V.handle_write(f"/v1/expenses/rules/{env['rule']['rule_id']}/update", {"rules_version": st.rules_version(), "scope": "merchant"})
        self.assertEqual((cm.exception.status, cm.exception.data["code"]), (400, "generic_descriptor_needs_amount"))
        self.assertEqual(st.rule(env["rule"]["rule_id"])["scope"], "merchant_amount")

    def _ok(self, path, body, want):
        """A write that must succeed: a refusal is an assertion failure (not a test error)."""
        try:
            st, env = V.handle_write(path, body)
        except HTTPResult as e:
            self.fail(f"{path}: refused {e.status} {e.data}")
        self.assertEqual(st, want, env)
        return env

    # ---- server-side defense (איפכא r8.1 review): no merchant-wide «קבוע» on a generic merchant
    def _bit(self):
        return self.rows("2026-10", "BIT")[0]

    def _400_no_fixed(self, path, body):
        n_rules, n_flags, rv = len(RS.store().rules()), len(R34.flags()), RS.store().rules_version()
        with self.assertRaises(HTTPResult) as cm:
            V.handle_write(path, body)
        self.assertEqual((cm.exception.status, cm.exception.data["code"]), (400, "generic_descriptor_no_fixed"), body)
        self.assertEqual((len(RS.store().rules()), len(R34.flags()), RS.store().rules_version()), (n_rules, n_flags, rv))   # nothing written

    def test_fixed_only_on_generic_card_merchant_is_400(self):
        mid = self._bit()["merchant_id"]
        for body in ({"merchant_id": mid, "is_fixed": True}, {"merchant_id": mid, "is_fixed": True, "fixed_kind": "other"},
                     {"merchant_id": mid, "is_fixed": False}):
            self._400_no_fixed("/v1/expenses/rules", body)
        self.assertNotEqual(self._bit()["fixed_origin"], "manual")
        for m in ("PAYBOX", "העברה ב-BIT לפלוני בדוי"):
            self._400_no_fixed("/v1/expenses/rules", {"merchant_id": self.rows("2026-10", m)[0]["merchant_id"], "is_fixed": True})

    def test_band_rule_with_is_fixed_on_generic_is_400(self):
        i = self._bit()
        t = {k: v for k, v in i["rule_template"].items() if k != "existing_rule_id" and v is not None}
        self._400_no_fixed("/v1/expenses/rules", {**t, "category": "people.transfer", "is_fixed": True})

    def test_update_with_is_fixed_on_generic_is_400(self):
        i = self._bit()
        t = {k: v for k, v in i["rule_template"].items() if k != "existing_rule_id" and v is not None}
        env = self._ok("/v1/expenses/rules", {**t, "category": "people.transfer"}, 201)
        rid = env["rule"]["rule_id"]
        self._400_no_fixed(f"/v1/expenses/rules/{rid}/update", {"rules_version": RS.store().rules_version(), "is_fixed": True})
        self._400_no_fixed(f"/v1/expenses/rules/{rid}/update", {"rules_version": RS.store().rules_version(), "category": "leisure.fun", "is_fixed": True})

    def test_a_flag_saved_before_can_be_cleared_not_set(self):
        """A merchant flag saved before r3.4b-r3 on a now-generic merchant keeps applying (no silent rewrite); setting it again is
        refused, clearing it (null / null = auto) or deleting it works."""
        mid = self._bit()["merchant_id"]
        R34.set_flag(mid, True, "other")
        V.GEN[0] += 1
        self.assertEqual((self._bit()["is_fixed"], self._bit()["fixed_origin"]), (True, "manual"))
        fid = next(r["rule_id"] for r in V.rules_list()["items"] if r["merchant_id"] == mid)
        self._400_no_fixed(f"/v1/expenses/rules/{fid}/update", {"rules_version": RS.store().rules_version(), "is_fixed": False})
        self._ok(f"/v1/expenses/rules/{fid}/update", {"rules_version": RS.store().rules_version(), "is_fixed": None, "fixed_kind": None}, 200)
        self.assertNotEqual(self._bit()["fixed_origin"], "manual")
        R34.set_flag(mid, True, None)
        V.GEN[0] += 1
        fid = next(r["rule_id"] for r in V.rules_list()["items"] if r["merchant_id"] == mid)
        self._ok(f"/v1/expenses/rules/{fid}/delete", {"rules_version": RS.store().rules_version()}, 200)

    def test_checking_generic_merchant_is_400_too_and_ordinary_still_works(self):
        real = T.is_generic
        with mock.patch.object(T, "is_generic", lambda d: d.startswith("משכנתא") or real(d)):
            expenses._cache.update(sig=None, data=None)
            mid = self.row("2026-10", "משכנתא בנק בדוי")["merchant_id"]
            self.assertTrue(self.row("2026-10", "משכנתא בנק בדוי")["generic"])
            self._400_no_fixed("/v1/expenses/rules", {"merchant_id": mid, "is_fixed": True})
        expenses._cache.update(sig=None, data=None)
        ok = self.rows("2026-10", "ביטוח דירה בדוי")[0]["merchant_id"]
        self._ok("/v1/expenses/rules", {"merchant_id": ok, "is_fixed": True, "fixed_kind": "insurance"}, 201)
        self.assertEqual(self.rows("2026-10", "ביטוח דירה בדוי")[0]["fixed_origin"], "manual")

    # ---- r3.4b-r4 (איפכא pkg-b4 review N1): the update checks the EFFECTIVE merchant / scope, incl. a body merchant_id
    def _ordinary_rule(self, scope="merchant"):
        ok = self.rows("2026-10", "ביטוח דירה בדוי")[0]
        body = {"merchant_id": ok["merchant_id"], "scope": scope, "category": "leisure.fun"}
        if scope == "merchant_amount":
            body.update(amount_min_ils=70, amount_max_ils=90)
        return self._ok("/v1/expenses/rules", body, 201)["rule"]

    def _400_any(self, path, body, code):
        n_rules, n_flags, rv = len(RS.store().rules()), len(R34.flags()), RS.store().rules_version()
        snap = [dict(r) for r in RS.store().rules()]
        with self.assertRaises(HTTPResult) as cm:
            V.handle_write(path, body)
        self.assertEqual((cm.exception.status, cm.exception.data["code"]), (400, code), body)
        self.assertEqual((len(RS.store().rules()), len(R34.flags()), RS.store().rules_version()), (n_rules, n_flags, rv))
        self.assertEqual([dict(r) for r in RS.store().rules()], snap)      # nothing written

    def test_probe_a_update_moves_ordinary_rule_onto_bit_with_is_fixed_is_400(self):
        rule = self._ordinary_rule("merchant_amount")
        bit = {abs(i["amount"]): i for i in self.rows("2026-10", "BIT")}[300.0]
        b = bit["amount_band"]
        self.assertIsNotNone(b, "card BIT must be banded")
        self._400_any(f"/v1/expenses/rules/{rule['rule_id']}/update",
                      {"rules_version": RS.store().rules_version(), "merchant_id": bit["merchant_id"], "scope": "merchant_amount",
                       "amount_min_ils": b["min_ils"], "amount_max_ils": b["max_ils"], "is_fixed": True}, "generic_descriptor_no_fixed")
        self.assertTrue(all(i["fixed_origin"] != "manual" for i in self.rows("2026-10", "BIT")))
        self._400_any(f"/v1/expenses/rules/{rule['rule_id']}/update",
                      {"rules_version": RS.store().rules_version(), "merchant_id": bit["merchant_id"], "is_fixed": True}, "generic_descriptor_no_fixed")

    def test_probe_b_update_moves_merchant_wide_rule_onto_bit_is_400(self):
        rule = self._ordinary_rule("merchant")
        mid = self._bit()["merchant_id"]
        self._400_any(f"/v1/expenses/rules/{rule['rule_id']}/update", {"rules_version": RS.store().rules_version(), "merchant_id": mid},
                      "generic_descriptor_needs_amount")
        self._400_any(f"/v1/expenses/rules/{rule['rule_id']}/update",
                      {"rules_version": RS.store().rules_version(), "merchant_id": mid, "scope": "merchant"}, "generic_descriptor_needs_amount")
        for m in ("PAYBOX", "העברה ב-BIT לפלוני בדוי"):
            self._400_any(f"/v1/expenses/rules/{rule['rule_id']}/update",
                          {"rules_version": RS.store().rules_version(), "merchant_id": self.rows("2026-10", m)[0]["merchant_id"]},
                          "generic_descriptor_needs_amount")

    def test_update_moves_a_rule_onto_one_bit_band_is_allowed(self):
        rule = self._ordinary_rule("merchant_amount")
        bit = {abs(i["amount"]): i for i in self.rows("2026-10", "BIT")}
        b = bit[300.0]["amount_band"]
        self.assertIsNotNone(b, "card BIT must be banded")
        self._ok(f"/v1/expenses/rules/{rule['rule_id']}/update",
                 {"rules_version": RS.store().rules_version(), "merchant_id": bit[300.0]["merchant_id"], "scope": "merchant_amount",
                  "amount_min_ils": b["min_ils"], "amount_max_ils": b["max_ils"]}, 200)
        after = {abs(i["amount"]): i for i in self.rows("2026-10", "BIT")}
        self.assertEqual(after[300.0]["category_ref"]["id"], "leisure.fun")
        self.assertNotEqual(after[1500.0]["category_ref"]["id"], "leisure.fun")

    def test_ordinary_update_with_is_fixed_still_works(self):
        rule = self._ordinary_rule("merchant")
        self._ok(f"/v1/expenses/rules/{rule['rule_id']}/update", {"rules_version": RS.store().rules_version(), "is_fixed": True,
                                                                  "fixed_kind": "insurance"}, 200)
        self.assertEqual(self.rows("2026-10", "ביטוח דירה בדוי")[0]["fixed_origin"], "manual")

    # ---- r3.4b-r4: generic_audit (READ-ONLY-NUC-CHECKS F; איפכא pkg-b4 review N3 / N6)
    def test_generic_audit_counts_read_only(self):
        import hashlib
        import os
        import sqlite3
        st = RS.store()
        bit = {abs(i["amount"]): i for i in self.rows("2026-10", "BIT")}
        pay = self.rows("2026-10", "PAYBOX")[0]
        named = self.rows("2026-10", "העברה ב-BIT לפלוני בדוי")[0]
        ins = self.rows("2026-10", "ביטוח דירה בדוי")[0]
        # an older merchant-wide rule on BIT (grandfathered) + an ordinary rule
        st.create_rule({"merchant_id": bit[300.0]["merchant_id"], "merchant_key": "bit", "key_version": 1, "source": "credit",
                        "sub_key": "people.transfer", "scope": "merchant", "amount_min_ag": None, "amount_max_ag": None, "account_id": None})
        self._ordinary_rule("merchant")
        # flags saved before: on BIT (has a rule), on PAYBOX (no rule), on the ordinary merchant
        R34.set_flag(bit[300.0]["merchant_id"], True, None)
        R34.set_flag(pay["merchant_id"], True, "other")
        R34.set_flag(ins["merchant_id"], True, "insurance")
        # dismissals saved under pkg-b3's key (card rows had no band): BIT (3 bands -> ambiguous), the named transfer (1 row -> mappable)
        salt = st.salt()
        ds = expenses.dataset()
        V.annotate(ds)
        raw = {r["tx_id"]: r for r in ds["rows"] + ds["pending"] if r.get("tx_id")}
        def old_sid(i):
            r = raw[i["tx_id"]]
            return V._series_id(salt, r, r["mkey"], None)
        self.assertNotEqual(old_sid(bit[300.0]), bit[300.0]["series_id"])
        for sid in (old_sid(bit[300.0]), old_sid(named), ins["series_id"], "s_000000000000"):
            st.set_dismissed(sid, True)
        V.GEN[0] += 1
        db = os.environ["EXPENSES_RULES_DB"]
        h0 = hashlib.sha256(open(db, "rb").read()).hexdigest()
        a = V.generic_audit(expenses._build())
        self.assertEqual(hashlib.sha256(open(db, "rb").read()).hexdigest(), h0)          # read-only
        self.assertTrue(a["salt"])
        self.assertEqual(a["rules_on_generic"], {"credit/merchant": 1})
        self.assertEqual(a["rules_total"], 2)
        self.assertEqual((a["flags_total"], a["flags_set"]), (3, 3))
        self.assertEqual((a["flags_on_generic_with_rule"], a["flags_on_generic_without_rule"], a["flags_set_on_generic"]), (1, 1, 2))
        self.assertEqual((a["dismissed_total"], a["dismissed_matching_now"], a["dismissed_old_card_series"]), (4, 1, 2))
        self.assertEqual((a["dismissed_old_mappable"], a["dismissed_old_ambiguous"]), (1, 1))
        self.assertGreater(a["generic_rows"]["credit"], 0)
        self.assertNotIn(bit[300.0]["merchant_id"], repr(a))                               # counts only, no ids
        # the DB stays openable read-only only: the audit never creates a missing DB
        with self.assertRaises(sqlite3.OperationalError):
            V.generic_audit(expenses._build(), db_path=os.path.join(os.path.dirname(db), "missing.sqlite3"))

    def test_checking_generic_rows_unchanged(self):
        ds = expenses._build()
        V.annotate(ds)
        for r in ds["rows"]:
            if r["source"] == "checking":
                self.assertEqual(r["generic"], T.is_generic(r["desc"]), r["desc"])
            if r["source"] == "system":
                self.assertFalse(r["generic"])


if __name__ == "__main__":
    unittest.main()
