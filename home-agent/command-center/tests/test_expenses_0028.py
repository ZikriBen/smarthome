"""0028 expenses-classify on the 0021 synthetic archives: ledger wiring, categories, breakdown/month/summary identities,
month flags (r6 §1.7/§3/§5, הידור R6-1/R6-2), recurring, rules/overrides/dismiss/undo, the SQLite store (0600, WAL, 503 on an
unreadable store) and the write-token matrix over the real CC HTTP handler (API-r4 §9, r5 §9.2)."""
import http.client
import json
import os
import re
import stat
import sys
import threading
import time
import unittest
from datetime import date
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_expenses as TE  # noqa: E402
from expenses_id_strip import ID_RE, strip_random_ids  # noqa: E402
from command_center import api, expenses, expenses_ledger as LG, expenses_rules as RS, expenses_v2 as V  # noqa: E402
from command_center.router import HTTPResult  # noqa: E402

q = TE.q
WT = "w" * 40                     # dummy write token (40 bytes; never a real secret)
CB, FULL = TE.CB, "full-test-token"


def tx(month, **kw):
    return expenses.transactions(query=q(month=month, limit=200, **kw))["items"]


class Ledger0028(TE.Base):
    def test_settlements_are_system_rows_and_not_editable(self):
        items = tx("2026-09")
        cal = [i for i in items if (i["category_ref"] or {}).get("id") == "x_card_settlement"]
        self.assertEqual(len(cal), 2)
        self.assertTrue(all(i["excluded_from_total"] and not i["editable"] and i["category_source"] == "system" for i in cal))
        iso = next(i for i in items if (i["category_ref"] or {}).get("id") == "cards_unitemized.other_issuer")
        self.assertFalse(iso["editable"])
        self.assertFalse(iso["excluded_from_total"])

    def test_reconciliation_rows(self):
        rec = expenses.month(query=q(month="2026-09"))["card_reconciliation"]
        self.assertEqual([(r["account_id"], r["match"], r["status"]) for r in rec],
                         [("cal-main", "exact", "matched"), ("cal-2", "exact", "matched")])
        self.assertNotIn("8642", json.dumps(rec))

    def test_money_conservation_per_month(self):
        """counted == checking non-Cal + itemized Cal + extras (+ refunds): the ledger's own counted_cal for the archive."""
        ds = expenses.dataset()
        V.annotate(ds)
        for ym in ("2026-08", "2026-09"):
            tot = expenses.summary(query=q(months=12))
            e = TE.Base.month_entry(self, tot, ym)
            self.assertAlmostEqual(e["total_ils"], sum(V.contrib(r) for r in ds["rows"] if r["month"] == ym and V.contrib(r) is not None), 2)

    def test_r6_2_provisional_and_partial_together(self):
        """הידור R6-2: the current month (2026-10; checking synced to 10-24 < cal-2 charge 10-15 + 15) is BOTH partial and
        provisional; a past settled month is neither; the upcoming billing month 2026-11 is both (pending windows)."""
        s = expenses.summary(query=q(months=12))
        oct_ = TE.Base.month_entry(self, s, "2026-10")
        self.assertTrue(oct_["partial"])
        self.assertTrue(oct_["provisional"])
        sep = TE.Base.month_entry(self, s, "2026-09")
        self.assertFalse(sep["partial"] or sep["provisional"])
        nov = next(e for e in s["upcoming"] if e["month"] == "2026-11")
        self.assertTrue(nov["partial"] and nov["provisional"])
        info = {i["month"]: i for i in V.breakdown(query=q(months=3, end="2026-10"))["month_info"]}
        self.assertTrue(info["2026-10"]["partial"] and info["2026-10"]["provisional"])
        m = expenses.month(query=q(month="2026-10"))
        self.assertTrue(m["partial"] and m["provisional"])

    def test_r6_1_review_reasons_in_summary_months(self):
        """הידור R6-1: summary.months[] carries review_reasons too (same as month_info[] and GET month)."""
        ds = expenses.dataset()
        ds["ledger"]["months"]["2026-09"] = {"provisional": False, "needs_review": True, "review_reasons": ["orphan_match"]}
        s = expenses.summary(query=q(months=12))
        sep = TE.Base.month_entry(self, s, "2026-09")
        self.assertEqual((sep["needs_review"], sep["review_reasons"]), (True, ["orphan_match"]))
        for e in s["months"]:
            self.assertIn("review_reasons", e)
            self.assertIn("provisional", e)
        info = {i["month"]: i for i in V.breakdown(query=q(months=2, end="2026-10"))["month_info"]}
        self.assertEqual(info["2026-09"]["review_reasons"], ["orphan_match"])
        m = expenses.month(query=q(month="2026-09"))
        self.assertEqual(m["review_reasons"], ["orphan_match"])
        self.assertEqual(m["review_labels"], {"orphan_match": "חיוב כאל עם עמלה גבוהה או באיחור"})


class ApplyLedgerUnit(TE.Base):
    """apply_ledger on hand-built rows: orphan fee, other issuer, loan words without an exact pair, unpaired Cal credit."""
    def row(self, d, amt, desc, source="checking", **kw):
        r = {"source": source, "account_id": "hapoalim-1" if source == "checking" else "cal-main", "date": d, "month": d[:7],
             "amount": amt, "desc": desc, "key": f"k{d}{amt}{desc}", "category": None, "ils": True, "currency": "ILS",
             "status": "completed", "card": "card-1" if source == "credit" else None, "installment": None,
             "charge_date": kw.get("cd"), "kind": "spend" if amt < 0 else ("income" if source == "checking" else "refund")}
        return r

    def test_orphan_fee_flags_review_and_counts_extra(self):
        cards = [self.row("2026-08-20", -100.0, "חנות", "credit", cd="2026-09-02")]
        chk = [self.row("2026-09-03", -125.0, "כאל חיוב")]          # 25% above: an orphan edge (fee > 10%)
        out = V.apply_ledger(chk, cards, "2026-10-31")
        self.assertEqual(chk[0]["kind"], "card_settlement_matched")
        self.assertEqual(out["months"]["2026-09"]["review_reasons"], ["orphan_match"])
        self.assertEqual([(s["kind"], s["amount"], s["reason"]) for s in out["synthetic"]], [("cal_delta", -25.0, "fees_or_unknown")])

    def test_other_issuer_never_in_ledger(self):
        chk = [self.row("2026-09-03", -500.0, "ישראכרט חיוב")]
        out = V.apply_ledger(chk, [], "2026-10-31")
        self.assertEqual(chk[0]["kind"], "card_not_itemized")
        self.assertEqual(out["synthetic"], [])

    def test_no_detail_month(self):
        chk = [self.row("2026-05-11", -900.0, "כאל חיוב")]
        out = V.apply_ledger(chk, [], "2026-10-31")
        self.assertEqual([(s["kind"], s["amount"], s["reason"]) for s in out["synthetic"]], [("cal_no_detail", -900.0, "no_detail")])

    def test_loan_word_without_exact_pair_is_ordinary_spend(self):
        cards = [self.row("2026-08-20", -100.0, "חנות", "credit", cd="2026-09-02")]
        chk = [self.row("2026-09-04", -100.0, "כאל"), self.row("2026-09-05", -700.0, "כאל הלוואה פרעון")]
        out = V.apply_ledger(chk, cards, "2026-10-31")
        self.assertEqual(chk[1]["kind"], "spend")
        self.assertEqual(out["stats"]["loan_fee_rows"], 1)
        self.assertEqual(out["synthetic"], [])

    def test_loan_word_with_exact_pair_stays_statement(self):
        cards = [self.row("2026-08-20", -700.0, "חנות", "credit", cd="2026-09-02")]
        chk = [self.row("2026-09-03", -700.0, "כאל עמלה")]
        V.apply_ledger(chk, cards, "2026-10-31")
        self.assertEqual(chk[0]["kind"], "card_settlement_matched")

    def test_n3_loan_word_with_fee_pair_up_to_10pct_stays_statement(self):
        """r2 N3: a Cal line with a loan/fee word and a 5% fee pairs like any statement debit: counted ONCE (itemized + fee)."""
        cards = [self.row("2026-08-20", -1000.0, "חנות", "credit", cd="2026-09-02")]
        chk = [self.row("2026-09-03", -1050.0, "כאל עמלה")]
        out = V.apply_ledger(chk, cards, "2026-10-31")
        self.assertEqual(chk[0]["kind"], "card_settlement_matched")
        self.assertEqual(out["stats"]["loan_fee_rows"], 0)
        self.assertEqual(out["counted_cal_agorot"], 105000)        # 1000 itemized + 50 fee, not 1000 + 1050
        self.assertEqual([(s["kind"], s["amount"]) for s in out["synthetic"]], [("cal_delta", -50.0)])
        self.assertNotIn("2026-09", out["months"])

    def test_n3_loan_word_over_10pct_is_spend_and_flags_the_month(self):
        """r2 N3: beyond 10% the keyword row stays spend; the statement is then unexplained -> needs_review, never silent."""
        cards = [self.row("2026-08-20", -1000.0, "חנות", "credit", cd="2026-09-02")]
        chk = [self.row("2026-09-03", -1250.0, "כאל הלוואה פרעון")]
        out = V.apply_ledger(chk, cards, "2026-10-31")
        self.assertEqual(chk[0]["kind"], "spend")
        self.assertEqual(out["stats"]["loan_fee_rows"], 1)
        self.assertTrue(out["months"]["2026-09"]["needs_review"])
        self.assertIn("unexplained_statement", out["months"]["2026-09"]["review_reasons"])

    def test_n3_boundaries(self):
        g = [("A", "2026-09-02", 100000)]
        self.assertTrue(V._has_statement_pair(g, "2026-09-03", -110000))      # exactly +10%
        self.assertFalse(V._has_statement_pair(g, "2026-09-03", -110001))     # just over
        self.assertTrue(V._has_statement_pair(g, "2026-09-03", -99000))       # -1% (exact tier)
        self.assertFalse(V._has_statement_pair(g, "2026-09-03", -98999))      # short by > 1%
        self.assertFalse(V._has_statement_pair(g, "2026-09-15", -100000))     # cd+13: outside the pair window

    def test_unpaired_cal_credit_is_a_signed_refund(self):
        chk = [self.row("2026-09-03", 80.0, "כאל זיכוי")]
        out = V.apply_ledger(chk, [], "2026-10-31")
        self.assertEqual(chk[0]["kind"], "cal_refund")
        self.assertEqual(out["counted_cal_agorot"], -8000)

    def test_provisional_and_partial_both_possible_in_the_ledger(self):
        """R6-2 at ledger level: a window whose cd+15 is after synced_through is provisional; partial (= month not over)
        is a calendar property, so both are true for the current month whenever checking lags the newest window."""
        r = LG.reconcile([("cal-main", "2026-10-15", 10000)], [("2026-10-16", -10000)], "2026-10-24")
        self.assertTrue(r["months"]["2026-10"]["provisional"])
        self.assertTrue(V.is_partial("2026-10"))


class Identities(TE.Base):
    def test_groups_sum_to_total_and_fixed_plus_variable(self):
        for ym in ("2026-08", "2026-09", "2026-10"):
            m = expenses.month(query=q(month=ym))
            self.assertAlmostEqual(sum(g["total_ils"] for g in m["groups"]), m["total_ils"], 2)
            self.assertAlmostEqual(m["fixed_ils"] + m["variable_ils"], m["total_ils"], 2)
            for g in m["groups"]:
                self.assertAlmostEqual(sum(s["total_ils"] for s in g["subcategories"]), g["total_ils"], 2)
                self.assertAlmostEqual(g["fixed_ils"] + g["variable_ils"], g["total_ils"], 2)

    def test_breakdown_series_equal_summary(self):
        s = expenses.summary(query=q(months=6))
        b = V.breakdown(query=q(months=6))
        self.assertEqual(b["months"], [e["month"] for e in s["months"]])
        for i, e in enumerate(s["months"]):
            self.assertAlmostEqual(sum(x["values"][i] for x in b["series"]), e["total_ils"], 2)
            self.assertEqual(b["whole_month_totals"][i], e["total_ils"])
        self.assertIsNone(b["group_totals"])
        g = V.breakdown(query=q(months=6, group="food"))
        self.assertEqual(g["month_totals"], g["whole_month_totals"])
        for i in range(6):
            self.assertAlmostEqual(sum(x["values"][i] for x in g["series"]), g["group_totals"][i], 2)

    def test_bad_queries(self):
        for kw in ({"months": "0"}, {"months": "25"}, {"end": "2026-13"}, {"group": "dining"}):
            with self.assertRaises(HTTPResult) as cm:
                V.breakdown(query=q(**kw))
            self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(HTTPResult):
            V.recurring(query=q(status="x"))


class Recurring(TE.Base):
    def test_detection_and_queue(self):
        r = V.recurring(query=q(status="all"))
        names = {i["merchant"] for i in r["items"]}
        self.assertIn("שכר דירה", names)
        self.assertNotIn("ישראכרט חיוב חודשי", names)       # system row (other issuer): never in the queue
        rent = next(i for i in r["items"] if i["merchant"] == "שכר דירה")
        self.assertEqual((rent["cadence"], rent["amount_kind"], rent["amount_median_ils"]), ("monthly", "fixed", 4200.0))
        self.assertEqual(rent["suggestions"][0], {"id": "housing.rent", "why": "keyword"})
        self.assertTrue(rent["to_classify"])
        self.assertTrue(re.fullmatch(r"s_[0-9a-f]{12}", rent["series_id"]))
        self.assertTrue(re.fullmatch(r"m_[0-9a-f]{12}", rent["merchant_id"]))
        fuel = next(i for i in r["items"] if i["merchant"] == "דלק פיקטיבי")
        self.assertFalse(fuel["to_classify"])                   # keyword on a card row = classified
        self.assertEqual(r["totals"]["to_classify"], sum(1 for i in r["items"] if i["to_classify"]))


class Writes(TE.Base):
    def rent(self):
        return next(i for i in V.recurring(query=q(status="all"))["items"] if i["merchant"] == "שכר דירה")

    def test_rule_create_retroactive_and_series_leaves_queue(self):
        it = self.rent()
        before = expenses.month(query=q(month="2026-09"))["total_ils"]
        st, env = V.handle_write("/v1/expenses/rules", {"merchant_id": it["merchant_id"], "category": "housing.rent", "scope": "merchant"})
        self.assertEqual(st, 201, env)
        self.assertTrue(re.fullmatch(r"a_[0-9a-f]{12}", env["audit_id"]))
        self.assertEqual(env["affected"]["rows"], 11)
        self.assertEqual(env["series"]["still_to_classify"], False)
        m = expenses.month(query=q(month="2026-09"))
        self.assertEqual(m["total_ils"], before)                  # a category move never changes the total
        self.assertIn("housing", [g["id"] for g in m["groups"]])
        items = tx("2026-09", category="housing.rent")
        self.assertEqual([(i["category_source"], i["rule_id"]) for i in items], [("user_rule", env["rule"]["rule_id"])])
        st, dup = V.handle_write("/v1/expenses/rules", {"merchant_id": it["merchant_id"], "category": "housing.rent", "scope": "merchant"})
        self.assertEqual((st, dup["code"], dup["rule"]["rule_id"]), (409, "duplicate_rule", env["rule"]["rule_id"]))
        # update with a stale version -> 409 with the current one
        st, b = V.handle_write(f"/v1/expenses/rules/{env['rule']['rule_id']}/update", {"rules_version": 0, "category": "housing.mortgage"})
        self.assertEqual((st, b["code"], b["rules_version"]), (409, "stale_rules_version", env["rules_version"]))
        st, b = V.handle_write(f"/v1/expenses/rules/{env['rule']['rule_id']}/update", {"rules_version": env["rules_version"], "category": "housing.mortgage"})
        self.assertEqual(st, 200, b)
        st, b2 = V.handle_write(f"/v1/expenses/rules/{env['rule']['rule_id']}/delete", {"rules_version": b["rules_version"]})
        self.assertEqual(st, 200, b2)
        self.assertEqual(V.rules_list()["items"], [])

    def test_soft_exclusion_leaves_total(self):
        it = self.rent()
        before = expenses.month(query=q(month="2026-09"))["total_ils"]
        st, env = V.handle_write("/v1/expenses/rules", {"merchant_id": it["merchant_id"], "category": "x_own_transfer", "scope": "merchant"})
        self.assertEqual(st, 201)
        m = expenses.month(query=q(month="2026-09"))
        self.assertAlmostEqual(m["total_ils"], before - 4200.0, 2)
        self.assertIn("x_own_transfer", [x["id"] for x in m["excluded"]])
        self.assertAlmostEqual(sum(g["total_ils"] for g in m["groups"]), m["total_ils"], 2)

    def test_override_only_this_charge_keeps_series_in_queue_and_undo(self):
        it = self.rent()
        last = it["recent"][-1]["tx_id"]
        st, env = V.handle_write(f"/v1/expenses/transactions/{last}/category", {"category": "housing.rent"})
        self.assertEqual(st, 200, env)
        self.assertEqual(env["affected"]["rows"], 1)
        self.assertEqual(env["category_ref"]["id"], "housing.rent")
        self.assertTrue(env["series"]["still_to_classify"])       # r5 §6 / G4
        self.assertEqual(self.rent()["user_overrides"], 1)
        st, u = V.handle_write("/v1/expenses/undo", {"audit_id": env["audit_id"]})
        self.assertEqual(st, 200, u)
        self.assertEqual(u["affected"]["rows"], 1)
        st, u2 = V.handle_write("/v1/expenses/undo", {"audit_id": env["audit_id"]})
        self.assertEqual((st, u2["code"]), (410, "already_undone"))

    def test_undo_superseded_and_expired(self):
        last = self.rent()["recent"][-1]["tx_id"]
        _, a = V.handle_write(f"/v1/expenses/transactions/{last}/category", {"category": "housing.rent"})
        _, b = V.handle_write(f"/v1/expenses/transactions/{last}/category", {"category": "housing.mortgage"})
        st, c = V.handle_write("/v1/expenses/undo", {"audit_id": a["audit_id"]})
        self.assertEqual((st, c["code"], c["by_audit_id"]), (409, "superseded", b["audit_id"]))
        with self.assertRaises(RS.Gone):
            RS.store().undo(b["audit_id"], now_ms=int(time.time() * 1000) + RS.UNDO_WINDOW_MS + 1000)
        self.assertEqual(V.handle_write("/v1/expenses/undo", {"audit_id": "a_000000000000"})[0], 404)

    def test_system_and_pending_rows_refused(self):
        items = tx("2026-10")
        sysrow = next(i for i in items if (i["category_ref"] or {}).get("id") == "x_card_settlement")
        pend = next(i for i in items if i["status"] == "pending")
        self.assertEqual(V.handle_write(f"/v1/expenses/transactions/{sysrow['id']}/category", {"category": "food.groceries"})[1]["code"], "system_row")
        st, b = V.handle_write(f"/v1/expenses/transactions/{pend['id']}/category", {"category": "food.groceries"})
        self.assertEqual((st, b.get("code")), (409, "pending_row"))

    def test_validation(self):
        it = self.rent()
        bad = [({"merchant_id": it["merchant_id"], "category": "x_card_settlement"}, 400),
               ({"merchant_id": it["merchant_id"], "category": "housing.rent", "evil": 1}, 400),
               ({"merchant_id": "m_000000000000", "category": "housing.rent"}, 404),
               ({"merchant_id": it["merchant_id"], "category": "housing.rent", "scope": "merchant_amount", "amount_min_ils": 9, "amount_max_ils": 1}, 400)]
        for body, code in bad:
            with self.subTest(body=body):
                try:
                    st = V.handle_write("/v1/expenses/rules", body)[0]
                except HTTPResult as e:
                    st = e.status
                self.assertEqual(st, code)

    def test_dismiss_and_preview_writes_nothing(self):
        it = self.rent()
        pv = V.preview(query=q(merchant_id=it["merchant_id"], category="housing.rent", scope="merchant"))
        self.assertEqual(pv["affected"]["rows"], 11)
        self.assertEqual(V.rules_list()["rules_version"], 0)
        st, env = V.handle_write(f"/v1/expenses/recurring/{it['series_id']}/dismiss", {"dismissed": True})
        self.assertEqual((st, env["series"]["still_to_classify"]), (200, False))
        self.assertTrue(self.rent()["dismissed"])


class Store(TE.Base):
    def test_permissions_wal_and_audit(self):
        it = next(i for i in V.recurring(query=q(status="all"))["items"] if i["merchant"] == "שכר דירה")
        V.handle_write("/v1/expenses/rules", {"merchant_id": it["merchant_id"], "category": "housing.rent"})
        p = Path(os.environ["EXPENSES_RULES_DB"])
        for suf in ("", "-wal", "-shm"):
            f = Path(str(p) + suf)
            if f.exists():
                self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600, suf)
        self.assertEqual(RS.store().read("PRAGMA journal_mode")[0][0], "wal")
        self.assertEqual(len(RS.store().read("SELECT * FROM audit")), 1)

    def test_unreadable_store_is_503_everywhere(self):
        with mock.patch.object(RS.Store, "salt", side_effect=RS.StoreError("x")):
            V._ann.update(key=None)
            for fn, kw in ((expenses.summary, {"months": 3}), (expenses.month, {"month": "2026-09"}), (V.breakdown, {}), (V.recurring, {})):
                with self.assertRaises(HTTPResult) as cm:
                    fn(query=q(**kw))
                self.assertEqual(cm.exception.data, {"error": "rules_store_unreadable"})


class Http(TE.Base):
    def setUp(self):
        super().setUp()
        self.p2 = [mock.patch.object(api, "CALLBACK_TOKEN", CB), mock.patch.object(api, "TOKEN", FULL),
                   mock.patch.object(api, "EXPENSES_WRITE_TOKEN", WT)]
        for p in self.p2:
            p.start()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), api.API)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        for p in self.p2:
            p.stop()
        super().tearDown()

    def call(self, method, path, headers=None, body=b"{}"):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        c.putrequest(method, path)
        data = body if method == "POST" else None
        for k, v in (headers or {}).items():
            c.putheader(k, v)
        if data is not None:
            c.putheader("Content-Length", str(len(data)))
        c.endheaders()
        if data:
            c.send(data)
        r = c.getresponse()
        out = (r.status, json.loads(r.read() or b"null"), r.getheader("Cache-Control"))
        c.close()
        return out

    def body(self):
        it = next(i for i in V.recurring(query=q(status="all"))["items"] if i["merchant"] == "שכר דירה")
        return json.dumps({"merchant_id": it["merchant_id"], "category": "housing.rent"}).encode()

    def test_write_token_matrix(self):
        b = self.body()
        P = "/v1/expenses/rules"
        self.assertEqual(self.call("POST", P, {}, b)[0], 401)                                         # no credential
        self.assertEqual(self.call("POST", P, {"Authorization": f"Bearer {FULL}"}, b)[:2], (403, {"error": "forbidden"}))
        self.assertEqual(self.call("POST", P, {"X-Command-Center-Callback": CB}, b)[:2], (403, {"error": "forbidden"}))
        self.assertEqual(self.call("POST", P, {"X-Expenses-Write": "x" * 40}, b)[0], 401)              # wrong write token
        self.assertEqual(self.call("POST", P, {"X-Expenses-Write": "\u05d0".encode().decode("latin-1") * 20}, b)[0], 401)   # non-ASCII
        st, j, cc = self.call("POST", P, {"X-Expenses-Write": WT, "Content-Type": "application/json"}, b)
        self.assertEqual((st, cc), (201, "no-store"))
        self.assertNotIn(WT, json.dumps(j))
        # the write token opens nothing else
        for m, p in (("GET", "/v1/expenses/summary"), ("GET", "/v1/expenses/categories"), ("POST", "/v1/shopping/items"),
                     ("GET", "/v1/approvals/0123456789abcdef01")):
            self.assertEqual(self.call(m, p, {"X-Expenses-Write": WT})[0], 401, (m, p))

    def test_writes_disabled_fail_closed(self):
        b = self.body()
        for tok in ("", "short-token", " " * 40, FULL, CB):
            with mock.patch.object(api, "EXPENSES_WRITE_TOKEN", tok):
                self.assertEqual(self.call("POST", "/v1/expenses/rules", {"X-Expenses-Write": tok}, b)[:2],
                                 (503, {"error": "writes_disabled"}), tok[:3])

    def test_body_limit_and_json(self):
        self.assertEqual(self.call("POST", "/v1/expenses/rules", {"X-Expenses-Write": WT}, b"{" + b" " * 5000 + b"}")[0], 413)
        self.assertEqual(self.call("POST", "/v1/expenses/rules", {"X-Expenses-Write": WT}, b"[1]")[0], 400)
        self.assertEqual(self.call("POST", "/v1/expenses/rules", {"X-Expenses-Write": WT}, b"nope")[0], 400)

    def test_new_get_routes_callback_only(self):
        for p in ("/v1/expenses/categories", "/v1/expenses/breakdown?months=6", "/v1/expenses/recurring?status=all", "/v1/expenses/rules"):
            st, j, cc = self.call("GET", p, {"X-Command-Center-Callback": CB})
            self.assertEqual((st, cc), (200, "no-store"), (p, j))
            self.assertEqual(self.call("GET", p, {})[0], 401)

    def _routes_out(self):
        return json.dumps([self.call("GET", p, {"X-Command-Center-Callback": CB})[1] for p in (
            "/v1/expenses/categories", "/v1/expenses/breakdown?months=12", "/v1/expenses/recurring?status=all",
            "/v1/expenses/month?month=2026-09", "/v1/expenses/transactions?month=2026-09&limit=200")], ensure_ascii=False)

    def _assert_no_identifiers(self, out):
        # r3.2 (איפכא r3.1 review n1): drop ONLY the random ids in their exact shapes (expenses_id_strip; a hex id may contain any
        # digit run), never other digit runs, then no protected digit sequence may remain
        out = strip_random_ids(out)
        for d in TE.fx.SECRET_DIGITS:
            self.assertNotIn(d, out)
        self.assertNotIn(TE.fx.MEMO, out)

    def test_no_identifiers_in_new_routes(self):
        self._assert_no_identifiers(self._routes_out())

    def test_identifier_check_catches_injected_leaks(self):
        """Negative control (synthetic fixture digits only): every leak shape makes the check FAIL, also next to a random id."""
        out = self._routes_out()
        self._assert_no_identifiers(out)                                      # the real output passes
        acct, card = TE.fx.ACCOUNT, TE.fx.CARDS["cal-main"][0]
        leaks = {"account, no dashes (12+ digits)": acct.replace("-", ""),
                 "16-digit card": "0" * 12 + card,
                 "account with dashes": acct,
                 "last-4 card style": "•••• " + card}
        for name, leak in leaks.items():
            for form in ('"%s"', "%s", '{"desc": "x %s y"}', "m_0123456789ab%s"):
                bad = out[:-1] + ", " + (form % leak) + "]"
                with self.subTest(leak=name, form=form), self.assertRaises(AssertionError):
                    self._assert_no_identifiers(bad)

    def test_id_strip_matches_the_generated_id_shapes(self):
        """The strip covers exactly the ids the code makes (whole tokens), and nothing wider."""
        ds = expenses.dataset()
        V.annotate(ds)
        ids = {r[k] for r in ds["rows"] for k in ("tx_id", "merchant_id", "series_id") if r.get(k)}
        ids |= {RS._rid("r_"), RS._rid("a_"), V.data_version(ds), LG._pool_id(("k", 1))}
        self.assertTrue({i.split("_")[0] for i in ids} >= {"tx", "m", "s", "r", "a", "dv"})
        for i in ids:
            self.assertRegex(i, "^" + ID_RE.pattern + "$")
            self.assertEqual(strip_random_ids("[" + i + "]"), "[]")
        for keep in ("123456789012", "12345678901234567890", "x_0123456789ab", "m_0123456789a", "tx_0123456789abcdef0",
                     "m_0123456789ab1", "m_0123456789AB"):
            self.assertEqual(strip_random_ids(keep), keep, keep)


class NoOtherHolder(unittest.TestCase):
    def test_mcp_server_never_references_writes_or_token(self):
        src = (Path(api.__file__).resolve().parents[1] / "mcp-server.py").read_text(encoding="utf-8")
        for bad in ("EXPENSES_WRITE", "X-Expenses-Write", "/v1/expenses/rules", "/v1/expenses/undo", "/dismiss", "/category"):
            self.assertNotIn(bad, src)


if __name__ == "__main__":
    unittest.main()
