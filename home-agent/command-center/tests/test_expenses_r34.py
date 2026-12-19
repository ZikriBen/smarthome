"""expenses-insights r3.4 LOGIC (plan/LOGIC-PLAN-r3.4.md, CONTRACT-ANSWERS-he.md; Ben 2026-12-07). Synthetic data only: invented
merchants, accounts and references (the r1 fixtures + a few extra October checking rows below). No real digits.

Covers: read-time dedup (REPORT #3: twins + re-pull variants), the reversed 2x debit = net 0 (Ben via בלבוסטע's card, 22:51), savings outside the spend
(קופ"ג / ני"ע), fixed origins (הו"ק / הרשאה by memo / recurrence incl. installments / category; manual false beats הו"ק), the
merchant flag API (create / update / delete / undo / expired / superseded / stale version), the additive merchant_flags migration,
source_ref + labels without digits, «לא מסווג» by merchant, the distribution invariant, lapsed out of the main view."""
import json
import re
import csv
import io
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import expenses_insights_fixtures as fx  # noqa: E402
from test_expenses_insights import Base, q  # noqa: E402
from command_center import expenses  # noqa: E402
from command_center import expenses_insights as I  # noqa: E402
from command_center import expenses_r34 as R34  # noqa: E402
from command_center import hapoalim_archive as HA  # noqa: E402
from command_center import expenses_rules as RS  # noqa: E402
from command_center import expenses_taxonomy as T  # noqa: E402
from command_center import expenses_v2 as V  # noqa: E402
from command_center.router import HTTPResult  # noqa: E402

# extra October checking rows: (day, desc, amount, memo) -- all invented
EXTRA = {"2026-10": [
    ("2026-10-03", 'הו"ק ועד בית בדוי', -250.00, ""),                                  # standing order (desc prefix)
    ("2026-10-04", "מכללה בדויה", -400.00, "עבור: שכר לימוד בדוי"),                     # direct debit (memo «עבור:» only)
    ("2026-10-06", "העב' לאחר-נייד", -180.00, "לטובת: פלוני אלמוני עבור: מתנה"),       # a transfer: NOT a direct debit
    ("2026-10-08", "ביטוח רכב בדוי", -1200.00, ""),                                     # debited twice ...
    ("2026-10-08", "ביטוח רכב בדוי", -1200.00, ""),
    ("2026-10-09", "החזר חיוב-טכני", 1200.00, ""),                                      # ... and both returned
    ("2026-10-09", "החזר חיוב-טכני", 1200.00, ""),
    ("2026-10-13", 'הפקדה לקופ"ג בדויה', -500.00, ""),                                  # savings
    ("2026-10-14", 'ני"ע- קניה', -300.00, ""),                                          # investment
    ("2026-10-15", "השתלמות מורים בדויה", -350.00, ""),                                # r3.4b-r1: a course = spend, NOT savings
]}


_ORIG_BUILD = fx.build


def build_extra(root):
    memo = {}
    orig_rows, orig_h = fx.checking_rows, fx._h

    def rows(ym):
        out = orig_rows(ym)
        for day, desc, amt, m in EXTRA.get(ym, []):
            memo[(day, desc, amt)] = m
            out.append((day, desc, amt))
        return out

    def h(day, desc, amount, i):
        r = orig_h(day, desc, amount, i)
        r["memo"] = memo.get((day, desc, amount), "")
        return r
    with mock.patch.object(fx, "checking_rows", rows), mock.patch.object(fx, "_h", h):
        return _ORIG_BUILD(root)


class R34Base(Base):
    def setUp(self):
        with mock.patch.object(fx, "build", build_extra):
            super().setUp()

    def items(self, month="2026-10", **kw):
        return self.tx(month, **kw)["items"]

    def by_merchant(self, month="2026-10"):
        out = {}
        for i in self.items(month):
            out.setdefault(i["merchant"], []).append(i)
        return out


# ------------------------------------------------------------------------------------------------ dedup (pure)
def _r(key, ref, desc="קפה בדוי", amount=-10.0, day="2026-10-01", acct="a1"):
    return {"key": key, "ref": ref, "desc": desc, "amount": amount, "date": day, "account_id": acct}


class Dedup(Base):
    def dd(self, rows):
        return R34.dedup_rows(rows, R34.checking_k3, lambda r: r["ref"])

    def test_real_twins_keep_every_occurrence(self):
        rows = [_r("k1:0", "11"), _r("k1:1", "11")]
        kept, dropped = self.dd(rows)
        self.assertEqual((len(kept), dropped), (2, 0))

    def test_a_repull_variant_with_fewer_rows_is_dropped(self):
        # pull 1 saw the twin pair under key variant kA, pull 2 saw one of them under kB (description re-spaced)
        rows = [_r("kA:0", "11"), _r("kA:1", "11"), _r("kB:0", "11", desc="קפה  בדוי ")]
        kept, dropped = self.dd(rows)
        self.assertEqual((len(kept), dropped), (2, 1))
        self.assertEqual({r["key"] for r in kept}, {"kA:0", "kA:1"})

    def test_different_references_are_different_transactions(self):
        kept, dropped = self.dd([_r("kA:0", "11"), _r("kB:0", "12")])
        self.assertEqual((len(kept), dropped), (2, 0))

    def test_rows_without_reference_only_add_beyond_the_referenced_ones(self):
        kept, dropped = self.dd([_r("kA:0", "11"), _r("kN:0", ""), _r("kN:1", "")])
        self.assertEqual((len(kept), dropped), (2, 1))
        kept, dropped = self.dd([_r("kA:0", "11"), _r("kN:0", "")])
        self.assertEqual((len(kept), dropped), (1, 1))

    def test_eighteen_twins_in_two_variants(self):
        # REPORT #3 repro shape: one pull with 18 identical charges, a later pull with 17 of them under a new key variant
        rows = [_r(f"kA:{i}", "77") for i in range(18)] + [_r(f"kB:{i}", "77", desc="קפה בדוי ") for i in range(17)]
        kept, dropped = self.dd(rows)
        self.assertEqual((len(kept), dropped), (18, 17))
        self.assertTrue(all(r["key"].startswith("kA:") for r in kept))

    def test_other_amount_day_or_account_never_merges(self):
        rows = [_r("k:0", "1"), _r("k2:0", "1", amount=-11.0), _r("k3:0", "1", day="2026-10-02"), _r("k4:0", "1", acct="a2")]
        self.assertEqual(self.dd(rows), (rows, 0))

    def test_card_key_uses_the_identifier_and_installment(self):
        a = {"key": "c:0", "ident": "x1", "desc": "חנות בדויה", "amount": -50.0, "date": "2026-09-01", "account_id": "cal-main",
             "card": "c", "billing_month": "2026-10", "charge_date": "2026-10-10", "installment": {"n": 1, "of": 3}}
        b = dict(a, key="d:0", installment={"n": 2, "of": 3})
        self.assertNotEqual(R34.card_k3(a), R34.card_k3(b))
        kept, dropped = R34.dedup_rows([a, dict(a, key="e:0", desc="חנות  בדויה")], R34.card_k3, lambda r: r["ident"])
        self.assertEqual((len(kept), dropped), (1, 1))


# ------------------------------------------------------------------------------------------------ labels / source_ref
class Labels(Base):
    def test_clean_label_never_ends_in_a_long_number(self):
        for s in ("כאל 0000", "כאל-1111", "Cal #0000", "כאל 0000 1111", "123456"):
            out = R34.clean_label(s)
            self.assertFalse(re.search(r"\d{3,}", out), s)
            self.assertFalse(out.endswith("…"), s)

    def test_source_ref_of_card_rows_and_bank_rows(self):
        items = self.tx("2026-10")["items"]
        cards = [i for i in items if i["source"] == "credit"]
        bank = [i for i in items if i["source"] == "checking"]
        self.assertTrue(cards and bank)
        self.assertEqual({i["source_ref"]["label"] for i in cards}, {"כאל A"})
        self.assertTrue(all(re.fullmatch(r"cd_[0-9a-f]{12}", i["source_ref"]["card_id"]) for i in cards))
        self.assertTrue(all(i["source_ref"] == {"kind": "bank", "card_id": None, "label": None, "issuer": None} for i in bank))

    def test_no_synthetic_secret_digits_anywhere(self):
        out = json.dumps([expenses.month(query=q(month=m)) for m in ("2026-09", "2026-10", "2026-11")] +
                         [self.tx(m) for m in ("2026-09", "2026-10")] + [V.categories(), V.rules_list()], ensure_ascii=False)
        for d in fx.SECRET_DIGITS:
            self.assertNotIn(d, out)


# ------------------------------------------------------------------------------------------------ the October extras
class ReversalSavings(R34Base):
    def test_reversed_pair_is_net_zero_and_not_income_or_savings(self):
        m = expenses.month(query=q(month="2026-10"))
        rows = self.by_merchant()
        ins = rows["ביטוח רכב בדוי"]
        self.assertEqual(len(ins), 2)
        for i in ins + rows["החזר חיוב-טכני"]:
            self.assertEqual(i["category_ref"]["id"], "x_reversed")
            self.assertTrue(i["excluded_from_total"])
            self.assertFalse(i["editable"])
        self.assertNotIn("x_reversed", [s["category"] for s in m["savings"]["items"]])
        base = 11177.9 + 250 + 400 + 180 + 350     # r1 October + the four extra counted debits (r3.4b-r1: + the 350 course)
        self.assertAlmostEqual(m["total_ils"], base, 2)

    def test_a_lone_refund_far_away_does_not_cancel(self):
        chk = [{"amount": -100.0, "ils": True, "status": "completed", "kind": "spend", "account_id": "a", "date": "2026-10-01",
                "key": "1", "desc": "x"},
               {"amount": 100.0, "ils": True, "status": "completed", "kind": "income", "account_id": "a", "date": "2026-10-09",
                "key": "2", "desc": "החזר חיוב-טכני"}]
        self.assertEqual(R34.mark_reversals(chk), 0)
        chk[1]["date"] = "2026-10-04"
        self.assertEqual(R34.mark_reversals(chk), 1)
        self.assertEqual({r["kind"] for r in chk}, {"reversed"})
        other = dict(chk[0], amount=-50.0, date="2026-10-03", key="0", kind="spend")      # closer, but another amount
        chk = [other, dict(chk[0], kind="spend"), dict(chk[1], kind="income")]
        self.assertEqual(R34.mark_reversals(chk), 1)
        self.assertEqual([r["kind"] for r in chk], ["spend", "reversed", "reversed"])

    def test_a_course_is_spend_not_savings(self):
        # r3.4b-r1 (איפכא): «השתלמות» alone is a course; only «קרן השתלמות» is savings
        self.assertFalse(expenses._is_transfer("השתלמות מורים בדויה"))
        self.assertTrue(expenses._is_transfer("הפקדה קרן השתלמות בדויה"))
        rows = self.by_merchant()
        c = rows["השתלמות מורים בדויה"][0]
        self.assertEqual((c["kind"], c["excluded_from_total"]), ("spend", False))
        self.assertNotIn(c["category"], ("x_savings", "x_investments"))
        m = expenses.month(query=q(month="2026-10"))
        self.assertEqual(m["savings"]["total_ils"], 800.0)              # 500 קופ"ג + 300 ני"ע only

    def test_savings_are_separate_from_the_spend(self):
        m = expenses.month(query=q(month="2026-10"))
        sav = {s["category"]: s["amount_ils"] for s in m["savings"]["items"]}
        self.assertEqual(sav, {"x_savings": 500.0, "x_investments": 300.0})
        self.assertEqual(m["savings"]["total_ils"], 800.0)
        self.assertNotIn("savings", [d.get("id") for d in m["distribution"]["rows"]])

    def test_distribution_sums_to_the_total(self):
        for ym in ("2026-09", "2026-10", "2026-11"):
            m = expenses.month(query=q(month=ym))
            self.assertAlmostEqual(sum(d["amount_ils"] for d in m["distribution"]["rows"]), m["total_ils"], 2)
            self.assertAlmostEqual(m["distribution"]["total_ils"], m["total_ils"], 2)
            self.assertNotIn("other", [d.get("id") for d in m["distribution"]["rows"] if d["kind"] == "group"])


class FixedOrigins(R34Base):
    def test_markers_by_description_and_memo(self):
        rows = self.by_merchant()
        so = rows['הו"ק ועד בית בדוי'][0]
        self.assertEqual((so["is_fixed"], so["fixed_origin"]), (True, "standing_order"))
        dd = rows["מכללה בדויה"][0]
        self.assertEqual((dd["is_fixed"], dd["fixed_origin"]), (True, "direct_debit"))
        tr = next(v[0] for k, v in rows.items() if k and k.startswith("העב"))
        self.assertNotEqual(tr["fixed_origin"], "direct_debit")       # «לטובת:» = a transfer, even with «עבור:»

    def test_system_rows_are_never_marked(self):
        # r3.4b-r1 (איפכא): a Max debit with «עבור:» in the memo is a system row, never «direct_debit»
        mx = {"source": "checking", "kind": "card_not_itemized", "cat": "cards_unitemized.other_issuer",
              "desc": "מקס איט פיננסים", "memo": "עבור: חיוב כרטיס בדוי"}
        self.assertIsNone(R34.checking_marker(mx))
        self.assertEqual(R34.fixed_of(mx, None, set())[:2], (False, None))
        self.assertEqual(R34.checking_marker({**mx, "kind": "spend", "cat": "health.hmo"}), "direct_debit")   # control
        for k in V.HARD_KINDS:
            self.assertIn(k, R34.NOT_MARKER_KINDS)
            self.assertIsNone(R34.checking_marker({**mx, "kind": k, "cat": "x"}))
        self.assertIsNone(R34.checking_marker({"source": "checking", "kind": "spend", "cat": "x_card_settlement",
                                               "desc": 'הו"ק כאל', "memo": ""}))

    def test_a_system_row_in_a_fixed_series_is_never_recurrence(self):
        # r3.4b-r2 (איפכא nit 2): the same Max debit every month forms a fixed-amount checking series; it must not be «קבוע»
        mx = {"source": "checking", "kind": "card_not_itemized", "cat": "cards_unitemized.other_issuer", "desc": "מקס איט פיננסים",
              "memo": "", "series_id": "s_000000000001", "amount": -500.0}
        self.assertEqual(R34.fixed_of(mx, None, {"s_000000000001"}), (False, None, None))
        self.assertEqual(R34.fixed_of(mx, {"is_fixed": True, "fixed_kind": "loan"}, {"s_000000000001"}), (False, None, None))
        for k in R34.NOT_MARKER_KINDS:
            self.assertEqual(R34.fixed_of({**mx, "kind": k, "cat": "x"}, None, {"s_000000000001"})[0], False, k)
        ctl = {**mx, "kind": "spend", "cat": "health.hmo"}                       # control: a normal row in that series is fixed
        self.assertEqual(R34.fixed_of(ctl, None, {"s_000000000001"})[:2], (True, "recurrence"))

    def test_card_installment_and_fixed_series_are_recurrence(self):
        it = self.by_merchant("2026-10")
        gym = it["חדר כושר בדוי"][0]
        self.assertEqual((gym["is_fixed"], gym["fixed_origin"]), (True, "recurrence"))
        fuel = it["דלק פיקטיבי"][0]
        self.assertFalse(fuel["is_fixed"])                             # a variable series is «חוזר», not «קבוע»
        r = {"source": "credit", "cat": "shopping.other", "installment": {"n": 2, "of": 3}}
        self.assertEqual(R34.fixed_of(r, None, set()), (True, "recurrence", "installment"))

    def test_by_origin_sums_to_fixed_total(self):
        m = expenses.month(query=q(month="2026-10"))
        f = m["fixed"]
        self.assertEqual(set(f["by_origin"]), set(R34.FIXED_ORIGINS))
        self.assertAlmostEqual(sum(f["by_origin"].values()), f["total_ils"], 2)
        self.assertEqual(f["by_origin"]["standing_order"], 250.0)
        self.assertEqual(f["by_origin"]["direct_debit"], 400.0)

    def test_precedence_manual_false_beats_a_standing_order(self):
        r = {"source": "checking", "desc": 'הו"ק משהו', "memo": "", "cat": "housing.mortgage"}
        self.assertEqual(R34.fixed_of(r, None, set())[1], "standing_order")
        self.assertEqual(R34.fixed_of(r, {"is_fixed": False, "fixed_kind": None}, set()), (False, None, None))
        self.assertEqual(R34.fixed_of(r, {"is_fixed": True, "fixed_kind": "loan"}, set()), (True, "manual", "loan"))
        self.assertEqual(R34.fixed_of(r, {"is_fixed": None, "fixed_kind": None}, set())[1], "standing_order")

    def test_standing_order_prefix_is_a_whole_word(self):
        for s, want in (('הו"ק הלוואה', True), ("הו״ק ועד", True), ("הוראת קבע ביטוח", True), ("הוקרה בדויה", False), ("x הו\"ק", False)):
            self.assertEqual(bool(R34.STANDING_ORDER_RX.search(s)), want, s)


# ------------------------------------------------------------------------------------------------ merchant flag API
class Flags(R34Base):
    def mid(self, merchant="דלק פיקטיבי", month="2026-10"):
        return self.row(month, merchant)["merchant_id"]

    def rv(self):
        return RS.store().rules_version()

    def test_fixed_only_create_update_delete_undo(self):
        mid = self.mid()
        st, env = V.handle_write("/v1/expenses/rules", {"merchant_id": mid, "is_fixed": True, "fixed_kind": "other"})
        self.assertEqual(st, 201, env)
        self.assertTrue(env["rule"]["fixed_only"])
        self.assertIsNone(env["rule"]["category_ref"])
        self.assertEqual(env["affected"]["rows"], 6)              # the fuel merchant's charges (Jul..Dec), no category change
        self.assertEqual(env["affected"]["category_rows"], 0)
        fuel = self.row("2026-10", "דלק פיקטיבי")
        self.assertEqual((fuel["is_fixed"], fuel["fixed_origin"], fuel["fixed_kind"]), (True, "manual", "other"))
        self.assertEqual(fuel["category_ref"]["id"], "transport.fuel")                # a flag never re-classifies
        listed = [r for r in V.rules_list()["items"] if r["merchant_id"] == mid]
        self.assertEqual(len(listed), 1)
        rid = listed[0]["rule_id"]
        st, env2 = V.handle_write(f"/v1/expenses/rules/{rid}/update", {"rules_version": self.rv(), "is_fixed": False})
        self.assertEqual(st, 200, env2)
        self.assertFalse(self.row("2026-10", "דלק פיקטיבי")["is_fixed"])
        st, u = V.handle_write("/v1/expenses/undo", {"audit_id": env2["audit_id"]})
        self.assertEqual(st, 200, u)
        self.assertEqual(self.row("2026-10", "דלק פיקטיבי")["fixed_origin"], "manual")
        st, d = V.handle_write(f"/v1/expenses/rules/{rid}/delete", {"rules_version": self.rv()})
        self.assertEqual(st, 200, d)
        self.assertFalse(self.row("2026-10", "דלק פיקטיבי")["is_fixed"])
        self.assertEqual([r for r in V.rules_list()["items"] if r["merchant_id"] == mid], [])

    def test_rule_with_category_and_flag_gives_two_audit_ids(self):
        t = self.row("2026-10", "דלק פיקטיבי")["rule_template"]
        body = {k: v for k, v in t.items() if k != "existing_rule_id" and v is not None}
        body.update(category="transport.other", is_fixed=True, fixed_kind="loan")
        st, env = V.handle_write("/v1/expenses/rules", body)
        self.assertEqual(st, 201, env)
        self.assertIn("rule_audit_id", env)
        self.assertNotEqual(env["rule_audit_id"], env["audit_id"])
        self.assertEqual(env["rule"]["is_fixed"], True)
        st, u = V.handle_write("/v1/expenses/undo", {"audit_id": env["audit_id"]})      # undo the flag only
        self.assertEqual(st, 200, u)
        r = self.row("2026-10", "דלק פיקטיבי")
        self.assertEqual(r["category_ref"]["id"], "transport.other")
        self.assertFalse(r["is_fixed"])

    def test_bad_values_and_stale_version(self):
        mid = self.mid()
        for body in ({"merchant_id": mid, "is_fixed": "yes"}, {"merchant_id": mid, "is_fixed": True, "fixed_kind": "nope"},
                     {"merchant_id": mid, "is_fixed": False, "fixed_kind": "loan"},
                     {"merchant_id": mid, "is_fixed": True, "scope": "merchant_amount", "amount_min_ils": 1}):
            with self.assertRaises(HTTPResult) as cm:
                V.handle_write("/v1/expenses/rules", body)
            self.assertEqual(cm.exception.status, 400, body)
        st, env = V.handle_write("/v1/expenses/rules", {"merchant_id": mid, "is_fixed": True})
        rid = env["rule"]["rule_id"]
        st, env = V.handle_write(f"/v1/expenses/rules/{rid}/update", {"rules_version": self.rv() - 1, "is_fixed": False})
        self.assertEqual(st, 409)
        self.assertEqual(env["code"], "stale_rules_version")

    def test_undo_superseded_and_expired(self):
        mid = self.mid()
        _, a = V.handle_write("/v1/expenses/rules", {"merchant_id": mid, "is_fixed": True})
        rid = a["rule"]["rule_id"]
        _, b = V.handle_write(f"/v1/expenses/rules/{rid}/update", {"rules_version": self.rv(), "is_fixed": False})
        st, env = V.handle_write("/v1/expenses/undo", {"audit_id": a["audit_id"]})
        self.assertEqual((st, env["code"]), (409, "superseded"))
        st, env = V.handle_write("/v1/expenses/undo", {"audit_id": b["audit_id"]})
        self.assertEqual(st, 200)
        st, env = V.handle_write("/v1/expenses/undo", {"audit_id": b["audit_id"]})
        self.assertEqual((st, env["code"]), (410, "already_undone"))
        _, c = V.handle_write(f"/v1/expenses/rules/{rid}/update", {"rules_version": self.rv(), "is_fixed": False})
        with mock.patch.object(RS, "_now_ms", lambda: 10 ** 15):
            st, env = V.handle_write("/v1/expenses/undo", {"audit_id": c["audit_id"]})
        self.assertEqual((st, env["code"]), (410, "expired"))

    def test_flag_write_bumps_rules_version_and_data_version(self):
        dv, rv = expenses.month(query=q(month="2026-10"))["data_version"], self.rv()
        _, env = V.handle_write("/v1/expenses/rules", {"merchant_id": self.mid(), "is_fixed": True})
        self.assertEqual(env["rules_version"], rv + 1)
        self.assertNotEqual(expenses.month(query=q(month="2026-10"))["data_version"], dv)

    def test_migration_is_additive_and_r33_store_reads_it(self):
        _, env = V.handle_write("/v1/expenses/rules", {"merchant_id": self.mid(), "is_fixed": True})
        db = self.root / "rules" / "expenses-rules.sqlite3"
        c = sqlite3.connect(db)
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        c.close()
        self.assertIn("merchant_flags", names)
        s2 = RS.Store(str(db))                  # the r3.3 store code, untouched: reads a DB that has the extra table
        self.assertIsInstance(s2.rules(), list)
        self.assertGreaterEqual(s2.rules_version(), 1)
        # after a rollback, the r3.3 undo of a flag audit row (target flag:<mid>) is a harmless no-op, never a 5xx
        _aid, _rv, und = s2.undo(env["audit_id"])
        self.assertEqual(und["action"], "rule_fixed")
        self.assertEqual(s2.rules(), [])


# ------------------------------------------------------------------------------------------------ unclassified / lapsed
class Unclassified(R34Base):
    def test_by_merchant_totals_match_the_month(self):
        m = expenses.month(query=q(month="2026-10"))
        u = self.tx("2026-10", uncategorized=1)
        self.assertAlmostEqual(u["totals"]["amount_ils"], m["unclassified"]["amount_ils"], 2)
        self.assertEqual(u["totals"]["tx_count"], m["unclassified"]["tx_count"])
        self.assertEqual([x["amount_ils"] for x in u["by_merchant"]], sorted((x["amount_ils"] for x in u["by_merchant"]), reverse=True))
        for i in u["items"]:
            self.assertIn(i["category_ref"]["id"], R34.UNCLASSIFIED_SUBS)

    def test_zero_amount_rows_are_not_counted(self):
        ds = expenses._build()
        V.annotate(ds)
        r = next(r for r in ds["rows"] if r["month"] == "2026-10" and r["source"] == "credit")
        z = dict(r, amount=0.0, tx_id="tx_" + "0" * 16, cat="other.uncategorized")
        items, tot = V.unclassified_by_merchant(ds, [z])
        self.assertEqual((items, tot["tx_count"]), ([], 0))

    def test_label_is_lo_mesuvag_and_no_system_shonot(self):
        self.assertEqual(T.GROUP_LABEL["other"], "לא מסווג")
        names = [c["name"] for c in expenses.month(query=q(month="2026-10"))["categories"]["items"]]
        self.assertNotIn("שונות", names)

    def test_lapsed_only_on_request(self):
        self.classify_checking()
        self.assertNotIn("lapsed", [i["type"] for i in I.insights(query=q(month="2026-11"))["items"]])
        self.assertIn("lapsed", [i["type"] for i in I.insights(query=q(month="2026-11", include="lapsed"))["items"]])
        st = None
        try:
            I.insights(query=q(month="2026-11", include="everything"))
        except Exception as e:        # noqa: BLE001  the validation error type of the module
            st = e
        self.assertIsNotNone(st)


class Schema(Base):
    def test_schema_version_and_capabilities_everywhere(self):
        for d in (expenses.month(query=q(month="2026-10")), V.categories(), self.tx("2026-10"),
                  V.breakdown(query=q(months=3, end="2026-10")), V.rules_list()):
            self.assertEqual(d["schema_version"], "3.4")
        self.assertEqual(V.categories()["capabilities"], R34.CAPABILITIES)
        self.assertEqual(set(V.categories()["fixed_origins"]), set(R34.FIXED_ORIGINS))
        self.assertIn("installment", V.categories()["fixed_kinds"])

    def test_write_keys_match_the_kit_allowlist(self):
        rule_keys = {"merchant_id", "category", "scope", "amount_min_ils", "amount_max_ils", "accounts", "note", "is_fixed", "fixed_kind"}
        got = {name: keys for _rx, name, keys in V.WRITE_RX}
        self.assertEqual(got["rule_create"], rule_keys)
        self.assertEqual(got["rule_update"], rule_keys | {"rules_version"})


class Keywords(Base):
    def test_car_insurance_is_not_in_the_not_car_group(self):
        for d in ("הפניקס רכב חובה", "ביטוח רכב בדוי", "מקיף רכב בדוי"):
            self.assertEqual(T.keyword_hit(d, "credit")[0], "transport.car_insurance", d)
        self.assertEqual(T.keyword_hit("כלל ביטוח חיים", "credit")[0], "insurance.life")


# ------------------------------------------------------------------------------------------------ r3.4b-r2: legacy rekey (איפכא nit 3)
_HDR = "date,description,amount,account_balance_now,reference,account,processed_date,memo,currency,status,type,dedupe_key\n"


def _line(day, desc, amt, ref, key, acct="00004321"):
    b = io.StringIO()
    csv.writer(b, lineterminator="\n").writerow([day, desc, amt, "", ref, acct, day, "", "ILS", "completed", "", key])
    return b.getvalue()


def _v2(day, desc, amt, ref, occ):
    return HA.dedupe_key("00004321", identifier=ref, date_s=day, amount=amt, description=desc, occurrence=occ)


class LegacyRekey(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.p = Path(self.tmp.name) / "hapoalim-4321-2026-10.csv"

    def rows(self, *lines):
        self.p.write_text(_HDR + "".join(lines), encoding="utf-8")
        return HA.read_month_rows(self.p)

    def test_a_legacy_copy_of_a_stored_v2_row_is_counted_once(self):
        got = self.rows(_line("2026-10-05", "קפה בדוי", -12.0, "77", _v2("2026-10-05", "קפה בדוי", -12.0, "77", 0)),
                        _line("2026-10-05", "קפה בדוי", -12.0, "77", "id:4321:77"))
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["dedupe_key"], _v2("2026-10-05", "קפה בדוי", -12.0, "77", 0))
        self.assertFalse(got[0].get("_rekeyed"))

    def test_max_semantics_v2_and_legacy(self):
        v = [_line("2026-10-05", "קפה בדוי", -12.0, "77", _v2("2026-10-05", "קפה בדוי", -12.0, "77", i)) for i in range(2)]
        lg = [_line("2026-10-05", "קפה בדוי", -12.0, "77", "h:%d" % i) for i in range(3)]
        self.assertEqual(len(self.rows(*v, lg[0])), 2)                 # 2 v2 + 1 legacy copy -> 2
        self.assertEqual(len(self.rows(v[0], *lg)), 3)                 # 1 v2 + 3 legacy -> 3 (two real twins beyond the v2 one)
        keys = [r["dedupe_key"] for r in self.rows(v[0], *lg)]
        self.assertEqual(sorted(keys), sorted(_v2("2026-10-05", "קפה בדוי", -12.0, "77", i) for i in range(3)))

    def test_pure_legacy_twins_and_other_groups_stay(self):
        got = self.rows(_line("2026-10-05", "קפה בדוי", -12.0, "", "h:a"), _line("2026-10-05", "קפה בדוי", -12.0, "", "h:b"),
                        _line("2026-10-06", "מאפייה בדויה", -30.0, "88", _v2("2026-10-06", "מאפייה בדויה", -30.0, "88", 0)),
                        _line("2026-10-07", "מאפייה בדויה", -30.0, "", "h:c"))
        self.assertEqual(len(got), 4)
        self.assertEqual(sum(1 for r in got if r.get("_rekeyed")), 3)


class LegacyRekeyMonth(R34Base):
    def test_a_legacy_copy_in_the_archive_does_not_change_the_month(self):
        before = expenses.month(query=q(month="2026-10"))["total_ils"]
        p = next(self.paths["hap_archive"].glob("hapoalim-*-2026-10.csv"))
        row = next(r for r in HA.read_month_rows(p) if float(r["amount"]) < 0 and r.get("status") != "superseded")
        with p.open("a", encoding="utf-8") as f:                       # the same transaction, once more under a legacy key
            f.write(_line(row["date"], row["description"], row["amount"], row.get("reference") or "", "id:4321:legacy",
                          acct=row["account"]))
        expenses._cache.update(sig=None, data=None)
        self.assertAlmostEqual(expenses.month(query=q(month="2026-10"))["total_ils"], before, 2)
