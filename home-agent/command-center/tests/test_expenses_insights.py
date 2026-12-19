"""expenses-insights r1 (REPORT 2026-12-06 §1-§4; scope approved by Ben 2026-12-06 11:51 via בלבוסטע), synthetic data only:
(3) shopping.online «קניות אונליין» + keywords (AliExpress, Temu, Shein, Amazon, eBay, iHerb ...),
(4) the retroactive per-merchant rule from a transaction (rule_template, newest-wins over older single-charge edits, undo),
    סקירה on the taxonomy groups, data_version on every GET and write,
(2) «התחייבויות קבועות» by category (mortgage under דיור and counted; loans their own group),
(1) GET insights (also embedded in GET month): coverage-aware, on a PARTIAL-COVERAGE November (checking synced to 11-01)."""
import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import shopping_helpers  # noqa: F401,E402  (fake database for importing api)
import expenses_insights_fixtures as fx  # noqa: E402
from expenses_id_strip import strip_random_ids  # noqa: E402
from command_center import cal, expenses, hapoalim  # noqa: E402
from command_center import expenses_insights as I  # noqa: E402
from command_center import expenses_rules as RS  # noqa: E402
from command_center import expenses_taxonomy as T  # noqa: E402
from command_center import expenses_v2 as V  # noqa: E402
from command_center.router import HTTPResult  # noqa: E402


def q(**kw):
    return {k: [str(v)] for k, v in kw.items()}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.paths = fx.build(self.root / "arch")
        self.cfg = self.root / "expenses.json"
        env = {k: v for k, v in os.environ.items() if not k.startswith("EXPENSES_")}
        env["EXPENSES_RULES_DB"] = str(self.root / "rules" / "expenses-rules.sqlite3")
        ps = [mock.patch.dict(os.environ, env, clear=True),
              mock.patch.object(hapoalim, "ARCHIVE_DIR", self.paths["hap_archive"]),
              mock.patch.object(hapoalim, "SPOOL_DIR", self.paths["hap_spool"]),
              mock.patch.object(cal, "ARCHIVE_DIR", self.paths["cal_archive"]),
              mock.patch.object(cal, "SPOOL_DIR", self.paths["cal_spool"]),
              mock.patch.object(expenses, "CONFIG_PATH", self.cfg),
              mock.patch.object(expenses, "_now", lambda: fx.NOW),
              mock.patch.object(hapoalim, "time", mock.Mock(time=lambda: fx.NOW)),
              mock.patch.object(cal, "time", mock.Mock(time=lambda: fx.NOW))]
        for p in ps:
            p.start()
            self.addCleanup(p.stop)
        expenses._cache.update(sig=None, data=None)
        expenses._cfg_cache.update(sig=None, cfg={})

    def set_cfg(self, **kw):
        self.cfg.write_text(json.dumps(kw), encoding="utf-8")
        st = self.cfg.stat()
        os.utime(self.cfg, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

    # helpers
    def tx(self, month, **kw):
        return expenses.transactions(query=q(month=month, limit=200, **kw))

    def row(self, month, merchant):
        return next(i for i in self.tx(month)["items"] if i["merchant"] == merchant)

    def classify(self, merchant, cat, month="2026-10"):
        """The UI flow (API-CONTRACT §4.1): POST /rules with the row's rule_template + the picked category."""
        t = self.row(month, merchant)["rule_template"]
        body = {k: v for k, v in t.items() if k != "existing_rule_id" and v is not None}
        body["category"] = cat
        st, env = V.handle_write("/v1/expenses/rules", body)
        self.assertEqual(st, 201, env)
        return env

    def classify_checking(self):
        for m, c in (("משכנתא בנק בדוי", "housing.mortgage"), ("הלוואה בנק בדוי", "loans.loan"), ("גן ילדים בדוי", "kids.school"),
                     ("מעשרות קהילה בדויה", "donations.regular"), ("ביטוח בריאות בדוי", "insurance.health")):
            self.classify(m, c)


# ------------------------------------------------------------------------------------------------ (3) online shopping
class OnlineShopping(Base):
    def test_taxonomy_has_online_sub_and_new_version(self):
        self.assertIn("shopping.online", T.SUBS)
        self.assertEqual(T.SUBS["shopping.online"], ("shopping", "קניות", "קניות אונליין"))
        self.assertIn("shopping.online", T.ASSIGNABLE)
        self.assertNotEqual(T.VERSION, "r6-1")
        c = V.categories()
        subs = [s["id"] for g in c["groups"] if g["id"] == "shopping" for s in g["subcategories"]]
        self.assertIn("shopping.online", subs)

    def test_keywords_positive(self):
        for d in ("ALIEXPRESS T", "AliExpress.com", "aliexpress*store 99", "PAYPAL *ALIEXPRESS", "TEMU.COM", "Temu", "SHEIN.COM",
                  "AMAZON MKTPLACE", "AMZN Mktp US", "amazon.de", "EBAY O*12-34", "iHerb", "IHERB.COM", "ASOS.COM", "NEXT.CO.IL",
                  "אליאקספרס", "עלי אקספרס", "WISH.COM", "Banggood"):
            self.assertEqual(T.keyword(d), "shopping.online", d)

    def test_keywords_negative_and_order(self):
        for d, want in (("AMAZON WEB SERVICES", "comms.digital"), ("AWS EMEA", "comms.digital"), ("AMAZON PRIME VIDEO", "comms.digital"),
                        ("NETFLIX.COM", "comms.digital"), ("next", None), ("temuna studio", None), ("wish you", None),
                        ("נקסט סטופ", None), ("ebayit", None)):
            self.assertEqual(T.keyword(d), want, d)

    def test_aliexpress_lands_in_online_every_month_whatever_cal_sector(self):
        for ym in ("2026-08", "2026-10", "2026-11"):
            r = self.row(ym, "ALIEXPRESS T")
            self.assertEqual((r["category_ref"]["id"], r["category_source"]), ("shopping.online", "keyword"), ym)
            self.assertIn(r["issuer_category"], ("שונות", "תקשורת ומחשבים"))
        temu = self.row("2026-11", "TEMU.COM")
        self.assertEqual(temu["category_ref"]["id"], "shopping.online")
        m = expenses.month(query=q(month="2026-11"))
        shop = next(g for g in m["groups"] if g["id"] == "shopping")
        self.assertEqual([(s["id"], s["total_ils"]) for s in shop["subcategories"]], [("shopping.online", 830.0)])
        self.assertEqual(shop["label"], "קניות")

    def test_user_rule_still_beats_the_keyword(self):
        self.classify("ALIEXPRESS T", "home.other", month="2026-11")
        self.assertEqual(self.row("2026-08", "ALIEXPRESS T")["category_ref"]["id"], "home.other")


# ------------------------------------------------------------------------------------------------ (4) retroactive rule + undo
class RetroactiveRule(Base):
    def test_rule_template_on_every_editable_row(self):
        t = self.tx("2026-11")
        self.assertIsInstance(t["rules_version"], int)
        self.assertTrue(re.fullmatch(r"dv_[0-9a-f]{16}", t["data_version"]))
        for i in t["items"]:
            if i["editable"]:
                rt = i["rule_template"]
                self.assertEqual(rt["merchant_id"], i["merchant_id"])
                self.assertEqual(rt["accounts"], "all")
                self.assertIn(rt["scope"], ("merchant", "merchant_amount"))
                self.assertIsNone(rt["existing_rule_id"])
            else:
                self.assertIsNone(i["rule_template"])

    def test_reclassify_is_retroactive_for_the_merchant_and_undo_restores(self):
        dv0 = expenses.month(query=q(month="2026-11"))["data_version"]
        env = self.classify("ALIEXPRESS T", "home.other", month="2026-11")
        self.assertEqual(env["affected"]["rows"], 3)
        self.assertEqual(env["affected"]["months"], ["2026-08", "2026-10", "2026-11"])
        self.assertTrue(re.fullmatch(r"a_[0-9a-f]{12}", env["audit_id"]))
        self.assertNotEqual(env["data_version"], dv0)
        for ym in ("2026-08", "2026-10", "2026-11"):
            r = self.row(ym, "ALIEXPRESS T")
            self.assertEqual((r["category_ref"]["id"], r["category_source"]), ("home.other", "user_rule"))
        m = expenses.month(query=q(month="2026-11"))
        self.assertEqual(m["data_version"], env["data_version"])
        home = next(g for g in m["groups"] if g["id"] == "home")
        self.assertIn("home.other", [s["id"] for s in home["subcategories"]])
        st, u = V.handle_write("/v1/expenses/undo", {"audit_id": env["audit_id"]})
        self.assertEqual(st, 200, u)
        self.assertEqual(u["affected"]["rows"], 3)
        self.assertNotIn(u["data_version"], (dv0, env["data_version"]))
        self.assertEqual(self.row("2026-10", "ALIEXPRESS T")["category_ref"]["id"], "shopping.online")

    def test_manual_edit_beats_a_newer_rule(self):
        """r2 — Ben 2026-12-06 13:50 «הסיווג הידני גובר על הכלל» (replaces r1's newest-wins): a rule made AFTER a single-charge
        edit leaves that charge as it is, and the write says so (skipped_manual)."""
        r = self.row("2026-10", "ALIEXPRESS T")
        st, ov = V.handle_write(f"/v1/expenses/transactions/{r['id']}/category", {"category": "leisure.fun"})
        self.assertEqual(st, 200, ov)
        self.assertEqual(self.row("2026-10", "ALIEXPRESS T")["category_source"], "user_tx")
        time.sleep(0.003)
        env = self.classify("ALIEXPRESS T", "home.other", month="2026-11")
        self.assertEqual(env["affected"]["months"], ["2026-08", "2026-11"])
        r2 = self.row("2026-10", "ALIEXPRESS T")
        self.assertEqual((r2["category_ref"]["id"], r2["category_source"]), ("leisure.fun", "user_tx"))
        self.assertEqual((env["overrides_superseded"], env["skipped_manual_count"]), (0, 1))
        self.assertEqual(env["skipped_manual"], [{"tx_id": r["id"], "date": r["date"], "amount_ils": 140.0,
                                                  "category_ref": V._ref("leisure.fun")}])
        V.handle_write("/v1/expenses/undo", {"audit_id": env["audit_id"]})
        self.assertEqual(self.row("2026-10", "ALIEXPRESS T")["category_ref"]["id"], "leisure.fun")

    def test_single_charge_edit_after_the_rule_wins_only_for_that_charge(self):
        env = self.classify("ALIEXPRESS T", "home.other", month="2026-11")
        time.sleep(0.003)
        r = self.row("2026-10", "ALIEXPRESS T")
        st, ov = V.handle_write(f"/v1/expenses/transactions/{r['id']}/category", {"category": "leisure.fun"})
        self.assertEqual((st, ov["affected"]["rows"]), (200, 1))
        self.assertEqual(self.row("2026-10", "ALIEXPRESS T")["category_ref"]["id"], "leisure.fun")
        self.assertEqual(self.row("2026-08", "ALIEXPRESS T")["category_ref"]["id"], "home.other")
        self.assertTrue(re.fullmatch(r"dv_[0-9a-f]{16}", ov["data_version"]))
        self.assertNotEqual(ov["data_version"], env["data_version"])       # a single-charge edit (no rules_version bump) still moves it
        self.assertEqual(env["rule"]["match_rows"], 3)

    def test_undo_of_an_edit_restores_the_previous_edit(self):
        """override A -> rule R -> override B -> undo B -> A is back (r2: a manual edit always beats R, whatever the times)."""
        r = self.row("2026-10", "ALIEXPRESS T")
        V.handle_write(f"/v1/expenses/transactions/{r['id']}/category", {"category": "leisure.fun"})
        time.sleep(0.003)
        self.classify("ALIEXPRESS T", "home.other", month="2026-11")
        time.sleep(0.003)
        _, b = V.handle_write(f"/v1/expenses/transactions/{r['id']}/category", {"category": "health.care"})
        self.assertEqual(self.row("2026-10", "ALIEXPRESS T")["category_ref"]["id"], "health.care")
        st, u = V.handle_write("/v1/expenses/undo", {"audit_id": b["audit_id"]})
        self.assertEqual(st, 200, u)
        self.assertEqual(self.row("2026-10", "ALIEXPRESS T")["category_ref"]["id"], "leisure.fun")

    def test_existing_rule_id_and_duplicate_carries_rules_version(self):
        env = self.classify("ALIEXPRESS T", "home.other", month="2026-11")
        rt = self.row("2026-11", "ALIEXPRESS T")["rule_template"]
        self.assertEqual(rt["existing_rule_id"], env["rule"]["rule_id"])
        body = {k: v for k, v in rt.items() if k != "existing_rule_id" and v is not None}
        st, dup = V.handle_write("/v1/expenses/rules", {**body, "category": "leisure.fun"})
        self.assertEqual((st, dup["code"], dup["rules_version"]), (409, "duplicate_rule", env["rules_version"]))
        st, up = V.handle_write(f"/v1/expenses/rules/{rt['existing_rule_id']}/update",
                                {"rules_version": dup["rules_version"], "category": "leisure.fun"})
        self.assertEqual(st, 200, up)
        self.assertEqual(self.row("2026-08", "ALIEXPRESS T")["category_ref"]["id"], "leisure.fun")

    def test_generic_checking_row_gets_an_amount_band_template(self):
        ds = expenses.dataset()
        V.annotate(ds)
        row = next(r for r in ds["rows"] if r["source"] == "checking" and r["desc"].startswith("משכנתא"))
        row["generic"], row["band"] = True, V.band_of(-520000)     # as if the bank text were «הוראת קבע»
        t = V.rule_template(ds, row)
        lo, hi = V.band_bounds(row["band"])
        self.assertEqual((t["scope"], t["amount_min_ils"], t["amount_max_ils"]), ("merchant_amount", lo, hi))
        self.assertTrue(lo <= 5200.0 <= hi)

    def test_no_rule_template_for_system_or_pending_rows(self):
        items = self.tx("2026-10")["items"]
        sysrow = next(i for i in items if (i["category_ref"] or {}).get("id") == "x_card_settlement")
        self.assertIsNone(sysrow["rule_template"])


# ------------------------------------------------------------------------------------------------ סקירה on taxonomy groups
class OverviewTaxonomy(Base):
    def test_month_categories_are_taxonomy_groups(self):
        m = expenses.month(query=q(month="2026-11"))
        names = {i["name"] for i in m["categories"]["items"]}
        ids = {i["id"] for i in m["categories"]["items"]}
        self.assertTrue(m["categories"]["available"])
        self.assertEqual(m["categories"]["basis"], "taxonomy")
        self.assertIn("קניות", names)
        self.assertIn("מזון ואוכל בחוץ", names)
        self.assertTrue(ids <= set(T.GROUP_LABEL))
        for raw in ("מזון ומשקאות", "תעשיה ומכירות", "ריהוט ובית", "תקשורת ומחשבים", "פנאי בילוי"):
            self.assertNotIn(raw, names)
        self.assertAlmostEqual(sum(i["total_ils"] for i in m["categories"]["items"]), m["total_ils"], 2)
        top = {t["merchant"]: t for t in m["top_merchants"]}
        self.assertEqual(top["ALIEXPRESS T"]["category"], "קניות")
        self.assertEqual(top["ALIEXPRESS T"]["category_id"], "shopping")

    def test_transactions_category_is_the_taxonomy_label(self):
        r = self.row("2026-11", "ALIEXPRESS T")
        self.assertEqual(r["category"], "קניות אונליין")
        self.assertEqual(r["issuer_category"], "שונות")

    def test_overview_follows_an_edit_after_refetch(self):
        before = {i["id"]: i["total_ils"] for i in expenses.month(query=q(month="2026-11"))["categories"]["items"]}
        self.classify("ALIEXPRESS T", "home.other", month="2026-11")
        after = {i["id"]: i["total_ils"] for i in expenses.month(query=q(month="2026-11"))["categories"]["items"]}
        self.assertAlmostEqual(after["shopping"], before["shopping"] - 620.0, 2)
        self.assertAlmostEqual(after["home"], before["home"] + 620.0, 2)
        top = {t["merchant"]: t for t in expenses.month(query=q(month="2026-11"))["top_merchants"]}
        self.assertEqual(top["ALIEXPRESS T"]["category"], "בית ומשק בית")

    def test_data_version_everywhere_and_stable_on_reads(self):
        a = expenses.month(query=q(month="2026-11"))["data_version"]
        self.assertEqual(expenses.month(query=q(month="2026-11"))["data_version"], a)
        self.assertEqual(V.breakdown(query=q(months=3, end="2026-11"))["data_version"], a)
        self.assertEqual(V.recurring(query=q(status="all"))["data_version"], a)
        self.assertEqual(self.tx("2026-11")["data_version"], a)
        self.assertEqual(I.insights(query=q(month="2026-11"))["data_version"], a)

    def test_old_anomalies_use_taxonomy_names(self):
        m = expenses.month(query=q(month="2026-11"))
        for a in m["anomalies"]:
            self.assertIn(a["name"], set(T.GROUP_LABEL.values()))


# ------------------------------------------------------------------------------------------------ (2) commitments
class Commitments(Base):
    def test_by_category_mortgage_under_housing_loans_separate(self):
        self.classify_checking()
        m = expenses.month(query=q(month="2026-10"))
        c = m["commitments"]
        self.assertEqual(c["label"], "התחייבויות קבועות")
        g = {x["id"]: x for x in c["by_group"]}
        self.assertEqual(g["housing"]["label"], "דיור וחשבונות")
        self.assertEqual([(s["id"], s["total_ils"]) for s in g["housing"]["subcategories"]], [("housing.mortgage", 5200.0)])
        self.assertEqual(g["loans"]["total_ils"], 1500.0)
        self.assertNotIn("loans.loan", [s["id"] for s in g["housing"]["subcategories"]])
        self.assertEqual(g["kids"]["total_ils"], 1200.0)
        self.assertEqual(g["donations"]["total_ils"], 800.0)
        self.assertEqual(g["insurance"]["total_ils"], 230.0)
        self.assertAlmostEqual(g["comms"]["total_ils"], 49.9 + 129.0, 2)
        self.assertEqual(g["leisure"]["total_ils"], 199.0)                     # the gym: a FIXED detected series
        self.assertEqual(g["leisure"]["subcategories"][0]["basis"], "series")
        self.assertEqual(g["housing"]["subcategories"][0]["basis"], "category")
        self.assertNotIn("transport", g)                                         # fuel = a VARIABLE series: never a commitment
        self.assertNotIn("food", g)
        self.assertAlmostEqual(c["total_ils"], sum(x["total_ils"] for x in c["by_group"]), 2)
        self.assertAlmostEqual(c["total_ils"] + c["other_ils"], m["total_ils"], 2)
        self.assertFalse(c["incomplete"])

    def test_mortgage_counts_in_the_monthly_spend(self):
        self.classify_checking()
        m = expenses.month(query=q(month="2026-10"))
        housing = next(g for g in m["groups"] if g["id"] == "housing")
        self.assertEqual(housing["total_ils"], 5200.0)
        self.assertAlmostEqual(sum(g["total_ils"] for g in m["groups"]), m["total_ils"], 2)
        self.assertGreaterEqual(m["total_ils"], 5200.0 + 1500.0)

    def test_fixed_fields_now_mean_commitments(self):
        self.classify_checking()
        self.classify("ALIEXPRESS T", "comms.digital", month="2026-11")   # a commitment sub on a NON-series merchant
        for ym in ("2026-09", "2026-10", "2026-11"):
            m = expenses.month(query=q(month=ym))
            self.assertAlmostEqual(m["fixed_ils"], m["commitments"]["total_ils"], 2)
            self.assertAlmostEqual(m["fixed_ils"] + m["variable_ils"], m["total_ils"], 2)
            for g in m["groups"]:
                self.assertAlmostEqual(g["fixed_ils"] + g["variable_ils"], g["total_ils"], 2)
        m = expenses.month(query=q(month="2026-10"))
        comms = next(g for g in m["groups"] if g["id"] == "comms")
        self.assertAlmostEqual(comms["fixed_ils"], 49.9 + 129.0 + 140.0, 2)
        food = next(g for g in m["groups"] if g["id"] == "food")
        self.assertEqual(food["fixed_ils"], 0.0)
        tr = next(g for g in m["groups"] if g["id"] == "transport")
        self.assertEqual(tr["fixed_ils"], 0.0)

    def test_unclassified_fixed_checking_series_still_count(self):
        m = expenses.month(query=q(month="2026-10"))
        g = {x["id"]: x for x in m["commitments"]["by_group"]}
        self.assertIn("other", g)        # before any rule: «לא מסווג» but a fixed monthly series still counts
        # r3.4: the mortgage is classified by the bank text itself now (CHECKING_DIRECT), no rule needed
        self.assertEqual(g["housing"]["total_ils"], 5200.0)
        self.assertGreaterEqual(g["other"]["total_ils"] + g["housing"]["total_ils"], 5200.0)

    def test_november_is_flagged_incomplete(self):
        self.classify_checking()
        c = expenses.month(query=q(month="2026-11"))["commitments"]
        self.assertTrue(c["incomplete"])
        self.assertEqual(c["incomplete_reason"], "checking_not_synced")
        self.assertIn("עו״ש", c["note_he"])
        self.assertNotIn("housing", [x["id"] for x in c["by_group"]])

    def test_recurring_total_exposed_separately(self):
        m = expenses.month(query=q(month="2026-10"))
        self.assertGreater(m["commitments"]["recurring_ils"], m["commitments"]["total_ils"] - 1)   # fuel is recurring, not a commitment

    def test_commitment_subs_list(self):
        for s in ("housing.rent", "housing.mortgage", "housing.arnona", "housing.vaad", "loans.loan", "insurance.health",
                  "transport.car_insurance", "comms.phone_net", "comms.digital", "kids.school", "kids.activities", "donations.regular"):
            self.assertIn(s, T.COMMITMENT_SUBS, s)
        for s in ("food.groceries", "transport.fuel", "donations.one_off", "housing.electricity", "shopping.online"):
            self.assertNotIn(s, T.COMMITMENT_SUBS, s)


# ------------------------------------------------------------------------------------------------ (1) insights
class Insights(Base):
    def ins(self, ym="2026-11"):
        return I.insights(query=q(month=ym))

    def test_schema_and_coverage_banner_first(self):
        d = self.ins()
        self.assertEqual(d["schema"], "expenses.insights/1")
        self.assertEqual(d["month"], "2026-11")
        cov = d["coverage"]
        self.assertEqual((cov["checking"], cov["credit"], cov["basis"]), ("partial", "complete", "credit_only"))
        self.assertEqual(cov["checking_synced_through"], "2026-11-01")
        self.assertFalse(cov["complete"])
        self.assertEqual(d["banner"]["code"], "checking_not_synced")
        self.assertIn("עו״ש", d["banner"]["title_he"])
        self.assertIn("1.11", d["banner"]["title_he"])
        self.assertEqual(d["items"][0]["type"], "coverage")
        self.assertEqual(d["baseline_months"], ["2026-10", "2026-09", "2026-08"])
        ids = [i["id"] for i in d["items"]]
        self.assertEqual(len(ids), len(set(ids)))
        for i in d["items"]:
            for k in ("id", "type", "severity", "title_he", "body_he", "suppressed", "link"):
                self.assertIn(k, i)
            self.assertIn(i["severity"], ("info", "notice", "warn"))
            self.assertFalse(i["suppressed"])
        json.dumps(d, ensure_ascii=False)
        self.assertEqual(self.ins()["items"], d["items"])          # stable

    def test_group_changes_credit_only_and_checking_groups_suppressed(self):
        self.classify_checking()
        d = self.ins()
        gc = {g["group"]["id"]: g for g in d["group_changes"]}
        food = gc["food"]
        self.assertEqual((food["basis"], food["total_ils"], food["avg_ils"], food["delta_ils"]), ("credit_only", 5380.0, 1380.0, 4000.0))
        self.assertEqual(food["avg_months"], 3)
        self.assertFalse(food["suppressed"])
        for gid in ("housing", "loans", "kids", "donations", "insurance"):
            self.assertTrue(gc[gid]["suppressed"], gid)
            self.assertEqual(gc[gid]["suppressed_reason"], "checking_not_synced")
            self.assertGreaterEqual(gc[gid]["checking_share"], 0.5)
        self.assertEqual((gc["donations"]["usual_ils"], gc["housing"]["usual_ils"], gc["food"]["usual_ils"]), (800.0, 5200.0, 1380.0))
        cards = [i for i in d["items"] if i["type"] == "group_change"]
        self.assertIn("group_change:2026-11:food", [i["id"] for i in cards])
        self.assertFalse({i["group"] for i in cards} & {"housing", "loans", "kids", "donations", "insurance"})
        f = next(i for i in cards if i["group"] == "food")
        self.assertIn("מזון ואוכל בחוץ", f["title_he"])
        self.assertIn("4,000", f["title_he"])
        self.assertIn("אשראי", f["body_he"])
        home = next(i for i in cards if i["group"] == "home")
        self.assertIn("בלי חיובים ב־3 החודשים הקודמים", home["body_he"])
        self.assertNotIn("ממוצע 3 חודשים 0", home["body_he"])

    def test_full_coverage_month_has_no_banner_and_basis_all(self):
        d = self.ins("2026-10")
        self.assertEqual(d["coverage"]["basis"], "all")
        self.assertTrue(d["coverage"]["complete"])
        self.assertIsNone(d["banner"])
        self.assertNotIn("coverage", [i["type"] for i in d["items"]])

    def test_top_movers_by_merchant(self):
        d = self.ins()
        mv = {m["merchant"]: m for m in d["top_movers"]}
        a = mv["ALIEXPRESS T"]
        self.assertEqual((a["total_ils"], a["avg_ils"], a["delta_ils"]), (620.0, 75.0, 545.0))
        self.assertEqual(a["group"]["id"], "shopping")
        self.assertTrue(re.fullmatch(r"m_[0-9a-f]{12}", a["merchant_id"]))
        self.assertNotIn("משכנתא בנק בדוי", mv)                      # checking merchant: not compared in a credit-only month
        self.assertGreaterEqual(d["omitted"]["checking_merchants"], 1)
        deltas = [abs(m["delta_ils"]) for m in d["top_movers"]]
        self.assertEqual(deltas, sorted(deltas, reverse=True))
        cards = [i for i in d["items"] if i["type"] == "merchant_mover"]
        # r2 (FE r3 #3): TEMU (no history, avg 0) is no longer a merchant_up card; a first-time merchant is merchant_new's job
        self.assertEqual([(i["merchant"], i["title_he"]) for i in cards], [("ALIEXPRESS T", "ALIEXPRESS T: +545 ₪")])
        # one card per merchant: סופר הדמיה (+4,000) and the electronics shop are told by their unusual-charge card
        unusual_ids = {i["merchant_id"] for i in d["items"] if i["type"] == "unusual_charge"}
        self.assertFalse(unusual_ids & {i["merchant_id"] for i in cards})
        self.assertEqual(len(unusual_ids), 2)

    def test_unusual_charges(self):
        d = self.ins()
        un = {u["merchant"]: u for u in d["unusual"]}
        self.assertEqual(un["מוצרי חשמל בדויים"]["reasons"], ["first_time_large"])
        self.assertEqual(un["מוצרי חשמל בדויים"]["amount_ils"], 1890.0)
        s = un["סופר הדמיה"]
        self.assertEqual((s["amount_ils"], s["reasons"]), (4000.0, ["merchant_3x_median"]))
        self.assertEqual(s["reference_ils"], 1200.0)
        self.assertNotIn("TEMU.COM", un)          # 210 < 300: a first-time merchant needs >= 300
        self.assertNotIn("ALIEXPRESS T", un)      # only 2 earlier charges: no median rule
        cards = [i for i in d["items"] if i["type"] == "unusual_charge"]
        self.assertTrue(all(re.fullmatch(r"tx_(cal_)?[0-9a-f]{16}", i["tx_id"]) for i in cards))
        self.assertTrue(any("פי 3.3" in i["body_he"] for i in cards))

    def test_unusual_group_p95(self):
        with mock.patch.object(I, "P95_MIN_ROWS", 3):
            un = {u["merchant"]: u for u in self.ins()["unusual"]}
        self.assertEqual(un["סופר הדמיה"]["reasons"], ["merchant_3x_median", "group_p95"])
        self.assertEqual(I._p95([float(i) for i in range(1, 101)]), 95.0)

    def test_no_first_time_flags_at_the_start_of_the_archive(self):
        self.assertEqual(self.ins("2026-07")["unusual"], [])

    def test_recurring_new_price_change_and_lapsed(self):
        self.classify_checking()
        d = self.ins()
        r = d["recurring"]
        self.assertEqual([x["merchant"] for x in r["new"]], ["חדר כושר בדוי"])
        self.assertEqual(r["new"][0]["annual_ils"], 2388.0)
        pc = r["price_change"]
        self.assertEqual([(x["merchant"], x["from_ils"], x["to_ils"]) for x in pc], [("ספק אינטרנט בדוי", 99.0, 129.0)])
        lap = {x["merchant"]: x for x in r["lapsed"]}
        self.assertFalse(lap["אפליקציה בדויה"]["suppressed"])
        for m in ("משכנתא בנק בדוי", "גן ילדים בדוי", "מעשרות קהילה בדויה"):
            self.assertTrue(lap[m]["suppressed"], m)
            self.assertEqual(lap[m]["suppressed_reason"], "checking_not_synced")
        types = [i["type"] for i in d["items"]]
        for t in ("new_recurring", "price_change"):
            self.assertIn(t, types)
        self.assertNotIn("lapsed", types)            # r3.4 (Ben): «אולי בוטל» is out of the main view…
        d = I.insights(query=q(month="2026-11", include="lapsed"))       # …and only on ?include=lapsed
        lapsed_cards = [i for i in d["items"] if i["type"] == "lapsed"]
        self.assertEqual([i["merchant"] for i in lapsed_cards], ["אפליקציה בדויה"])
        self.assertIn("אולי בוטל", lapsed_cards[0]["title_he"])
        p = next(i for i in d["items"] if i["type"] == "price_change")
        self.assertIn("99", p["title_he"])
        self.assertIn("129", p["title_he"])

    def test_recurring_windows_and_archive_start(self):
        self.assertEqual([x["merchant"] for x in self.ins("2026-09")["recurring"]["new"]], ["חדר כושר בדוי"])
        aug = self.ins("2026-08")["recurring"]
        self.assertEqual(aug["new"], [])             # the gym only starts charging in 09; the rest started with the archive
        self.assertEqual(aug["price_change"], [])    # the internet price changes from 09: not yet in 08
        self.assertEqual(self.ins("2026-07")["recurring"]["new"], [])
        dec = self.ins("2026-12")["recurring"]["new"]   # the gym started in 09: 3 months back is not "new" any more
        self.assertNotIn("חדר כושר בדוי", [x["merchant"] for x in dec])

    def test_baseline_skips_months_with_a_checking_gap(self):
        cov_p = self.paths["hap_archive"] / "_coverage.json"
        cov = json.loads(cov_p.read_text(encoding="utf-8"))
        cov["accounts"]["0777"]["months"]["2026-08"].update(ranges=[["2026-08-01", "2026-08-15"]], synced_to="2026-08-15", complete=False)
        cov_p.write_text(json.dumps(cov), encoding="utf-8")
        d = self.ins("2026-10")
        self.assertEqual(d["coverage"]["basis"], "all")
        self.assertEqual(d["baseline_months"], ["2026-09", "2026-07"])

    def test_dismissed_series_never_in_insights(self):
        sid = next(i["series_id"] for i in V.recurring(query=q(status="all"))["items"] if i["merchant"] == "חדר כושר בדוי")
        V.handle_write(f"/v1/expenses/recurring/{sid}/dismiss", {"dismissed": True})
        self.assertEqual(self.ins()["recurring"]["new"], [])

    def test_month_embeds_the_same_insights(self):
        m = expenses.month(query=q(month="2026-11"))
        self.assertEqual(m["insights"], self.ins())

    def test_bad_month(self):
        for bad in ("2026-13", "", "x"):
            with self.assertRaises(HTTPResult) as cm:
                I.insights(query=q(month=bad))
            self.assertEqual(cm.exception.status, 400)

    def test_route_registered_for_the_callback_token(self):
        self.assertIn(("GET", "/v1/expenses/insights"), expenses.CALLBACK_ROUTES)

    def test_merchants_hidden(self):
        self.set_cfg(show_merchants=False)
        d = self.ins()
        txt = json.dumps(d, ensure_ascii=False)
        for name in ("ALIEXPRESS", "סופר הדמיה", "חדר כושר", "מוצרי חשמל בדויים", "אפליקציה בדויה"):
            self.assertNotIn(name, txt)
        self.assertTrue(all(m["merchant"] is None for m in d["top_movers"]))
        movers = [i for i in d["items"] if i["type"] == "merchant_mover"]
        self.assertTrue(any(i["title_he"].startswith("קניות אונליין: +545") for i in movers), [i["title_he"] for i in movers])

    def _assert_no_identifiers(self, txt):
        # r3.2 (איפכא r3.1 review n1): drop ONLY the random ids in their exact shapes (expenses_id_strip), never other digit runs
        txt = strip_random_ids(txt)
        for s in fx.SECRET_DIGITS:
            self.assertNotIn(s, txt)

    def _ident_out(self):
        self.classify_checking()
        return json.dumps([self.ins(), expenses.month(query=q(month="2026-11")), self.tx("2026-11")], ensure_ascii=False)

    def test_no_identifiers(self):
        self._assert_no_identifiers(self._ident_out())

    def test_identifier_check_catches_injected_leaks(self):
        """Negative control (synthetic fixture digits only): every leak shape makes the check FAIL, also next to a random id."""
        txt = self._ident_out()
        self._assert_no_identifiers(txt)                                      # the real output passes
        leaks = {"account, no dashes (12+ digits)": fx.ACCOUNT.replace("-", ""),
                 "16-digit card": "0" * 12 + fx.CARD,
                 "account with dashes": fx.ACCOUNT,
                 "last-4 card style": "•••• " + fx.CARD}
        for name, leak in leaks.items():
            for form in ('"%s"', "%s", '{"desc": "x %s y"}', "s_0123456789ab%s"):
                bad = txt[:-1] + ", " + (form % leak) + "]"
                with self.subTest(leak=name, form=form), self.assertRaises(AssertionError):
                    self._assert_no_identifiers(bad)

    def test_current_month_never_shows_drops(self):
        with mock.patch.object(expenses, "_now", lambda: fx.NOW + 0):
            d = self.ins("2026-12")
        self.assertTrue(d["partial_month"])
        food = next(g for g in d["group_changes"] if g["group"]["id"] == "food")
        self.assertEqual((food["direction"], food["suppressed"], food["suppressed_reason"]), ("down", True, "month_in_progress"))
        for i in d["items"]:
            if i["type"] in ("group_change", "merchant_mover"):
                self.assertGreater(i["delta_ils"], 0)


if __name__ == "__main__":
    unittest.main()


# ------------------------------------------------------------------------------------------------ הידור CONTRACT-NEEDS (12:32)
class ContractNeeds(Base):
    """N-1..N-7 of /workspace/hidur-expenses-insights-fe-r2/CONTRACT-NEEDS.md (FE r2), aligned in API-CONTRACT §9."""

    def test_n1_insights_top_level_aliases(self):
        self.classify_checking()
        d = I.insights(query=q(month="2026-11"))
        self.assertEqual(d["lookback"], 3)
        self.assertIs(d["partial"], d["partial_month"])
        blocked = [g["group"]["id"] for g in d["group_changes"] if g["suppressed_reason"] == "checking_not_synced"]
        self.assertEqual(d["blocked_groups"], blocked)
        self.assertTrue(blocked)                                   # November: checking only synced to 11-01
        ok = I.insights(query=q(month="2026-10"))
        self.assertEqual(ok["blocked_groups"], [])

    def test_n1_card_fields_and_kinds(self):
        self.classify_checking()
        for ym in ("2026-09", "2026-10", "2026-11", "2026-12"):
            items = I.insights(query=q(month=ym))["items"]
            for n, c in enumerate(items, 1):
                self.assertEqual(c["priority"], n)
                self.assertIn(c["kind"], ("coverage", "group_up", "group_down", "merchant_up", "merchant_new", "unusual", "price_change",
                                          "series_new", "series_lapsed", "subs_annual"), c)
                for k in ("group", "group_label", "category", "merchant_id", "series_id", "tx_id", "label", "current_ils", "avg_ils",
                          "avg_months", "diff_ils", "pct", "prev_amount_ils", "new_amount_ils", "since"):
                    self.assertIn(k, c, (c["type"], k))
                self.assertTrue(c["group"] is None or isinstance(c["group"], str), c)
                self.assertEqual(c["diff_ils"], c["delta_ils"])
                self.assertEqual(c["pct"], c["delta_pct"])
                self.assertEqual(c["current_ils"], c["amount_ils"])
                self.assertTrue(c["label"])
                if c["type"] == "group_change":
                    self.assertEqual(c["kind"], "group_up" if c["delta_ils"] > 0 else "group_down")
                    self.assertEqual(c["group_label"], T.GROUP_LABEL[c["group"]])
                    self.assertIsNotNone(c["avg_ils"])
        nov = I.insights(query=q(month="2026-11"))["items"]
        kinds = {c["kind"] for c in nov}
        self.assertIn("coverage", kinds)
        f = next(c for c in nov if c["kind"] == "group_up" and c["group"] == "food")
        self.assertEqual(f["avg_months"], 3)
        kinds_by_tx = {c["label"]: c["kind"] for c in nov if c["tx_id"] is not None}
        self.assertEqual(kinds_by_tx.get("מוצרי חשמל בדויים"), "merchant_new", kinds_by_tx)                  # the first-time electronics charge
        pc = [c for ym in ("2026-09", "2026-10", "2026-11") for c in I.insights(query=q(month=ym))["items"] if c["kind"] == "price_change"]
        self.assertTrue(pc)
        self.assertEqual((pc[0]["prev_amount_ils"], pc[0]["new_amount_ils"], pc[0]["since"]), (99.0, 129.0, "2026-09"))
        sn = next(c for c in I.insights(query=q(month="2026-09"))["items"] if c["kind"] == "series_new")
        self.assertEqual(sn["since"], "2026-09")

    def test_n1_group_threshold_15pct(self):
        self.assertEqual(I.GROUP_MIN_PCT, 15.0)
        self.assertEqual(I.MOVER_MIN_X, 1.5)

    def test_n1_merchant_up_needs_1_5x_average(self):
        d = I.insights(query=q(month="2026-11"))
        for c in d["items"]:
            if c["kind"] == "merchant_up" and c["avg_ils"]:
                self.assertGreaterEqual(c["current_ils"], 1.5 * c["avg_ils"])
        movers = {m["merchant_id"]: m for m in d["top_movers"]}
        cards = {c["merchant_id"] for c in d["items"] if c["kind"] == "merchant_up"}
        for mid, m in movers.items():
            if m["avg_ils"] and m["delta_ils"] >= 150 and m["total_ils"] < 1.5 * m["avg_ils"]:
                self.assertNotIn(mid, cards)

    def test_n1_subs_annual_when_two_comms_series(self):
        d = I.insights(query=q(month="2026-10"))
        sa = [c for c in d["items"] if c["kind"] == "subs_annual"]
        ca = d["recurring"]["comms_annual"]
        self.assertGreaterEqual(ca["series"], 2)
        self.assertEqual(len(sa), 1)
        self.assertEqual(sa[0]["group"], "comms")
        self.assertAlmostEqual(sa[0]["current_ils"], ca["annual_ils"], 2)
        self.assertAlmostEqual(ca["annual_ils"], round(12 * ca["monthly_ils"], 2), 1)

    def test_n1_no_subs_annual_with_one_comms_series(self):
        sid = next(i["series_id"] for i in V.recurring(query=q(status="all"))["items"]
                   if (i.get("category_ref") or {}).get("group") == "comms")
        V.handle_write(f"/v1/expenses/recurring/{sid}/dismiss", {"dismissed": True})
        d = I.insights(query=q(month="2026-10"))
        self.assertLess(d["recurring"]["comms_annual"]["series"], 2)
        self.assertFalse([c for c in d["items"] if c["kind"] == "subs_annual"])

    def test_n2_group_sources(self):
        self.classify_checking()
        for ym in ("2026-10", "2026-11"):
            m = expenses.month(query=q(month=ym))
            for g in m["groups"]:
                s = g["sources"]
                self.assertAlmostEqual(s["checking_ils"] + s["credit_ils"], g["total_ils"], 2)
                for sub in g["subcategories"]:
                    self.assertAlmostEqual(sub["sources"]["checking_ils"] + sub["sources"]["credit_ils"], sub["total_ils"], 2)
        g = {x["id"]: x for x in expenses.month(query=q(month="2026-10"))["groups"]}
        self.assertEqual(g["housing"]["sources"], {"checking_ils": 5200.0, "credit_ils": 0.0})
        self.assertEqual(g["shopping"]["sources"]["checking_ils"], 0.0)

    def test_n3_commitments_block(self):
        self.classify_checking()
        c = expenses.month(query=q(month="2026-10"))["commitments"]
        self.assertEqual(c["categories"], sorted(T.COMMITMENT_SUBS))
        self.assertIs(c["partial"], c["incomplete"])
        self.assertAlmostEqual(c["share_pct"], round(100 * c["share"], 2), 2)
        g = {x["id"]: x for x in c["groups"]}
        self.assertEqual(g["housing"]["subs"], [{"id": "housing.mortgage", "label": "משכנתא", "total_ils": 5200.0}])
        self.assertNotIn("leisure", g)                                  # the gym is a fixed SERIES outside the list -> extras
        ex = {e["series_id"]: e for e in c["extras"]}
        gym = [e for e in c["extras"] if e["category"] == "leisure.fun"]
        self.assertEqual(len(gym), 1)
        self.assertEqual(gym[0]["amount_ils"], 199.0)
        self.assertTrue(gym[0]["label"])
        self.assertAlmostEqual(sum(x["total_ils"] for x in c["groups"]) + sum(e["amount_ils"] for e in ex.values()), c["total_ils"], 2)
        self.assertTrue(all(s in T.COMMITMENT_SUBS for x in c["groups"] for s in (y["id"] for y in x["subs"])))

    def test_n3_extras_hide_merchant_names(self):
        self.set_cfg(show_merchants=False)
        c = expenses.month(query=q(month="2026-10"))["commitments"]
        txt = json.dumps(c["extras"], ensure_ascii=False)
        self.assertNotIn("חדר כושר", txt)
        self.assertTrue(all(e["merchant"] is None and e["label"] for e in c["extras"]))

    def test_n4_generic_and_amount_band_on_items(self):
        for i in self.tx("2026-10")["items"]:
            self.assertIn("generic", i)
            self.assertIn("amount_band", i)
            self.assertFalse(i["generic"])                               # the fixtures have no bare bank texts
            self.assertIsNone(i["amount_band"])
        ds = expenses.dataset()
        V.annotate(ds)
        row = next(r for r in ds["rows"] if r["source"] == "checking" and r["desc"].startswith("משכנתא"))
        row["generic"], row["band"] = True, V.band_of(-520000)          # as if the bank text were «הוראת קבע»
        e = V.tx_extra(ds, row)
        lo, hi = V.band_bounds(row["band"])
        self.assertTrue(e["generic"])
        self.assertEqual(e["amount_band"], {"min_ils": lo, "max_ils": hi})
        self.assertEqual((e["rule_template"]["amount_min_ils"], e["rule_template"]["amount_max_ils"]), (lo, hi))

    def test_n6_tx_category_is_taxonomy(self):
        i = self.row("2026-11", "ALIEXPRESS T")
        self.assertEqual(i["category"], "קניות אונליין")
        self.assertEqual(i["category_ref"]["id"], "shopping.online")

    def test_n7_status_synced_to(self):
        s = expenses.status()
        st = s["synced_to"]
        self.assertEqual(set(st), {"checking", "credit"})
        self.assertEqual(st["checking"], "2026-11-01")
        self.assertRegex(st["credit"], r"^2026-1[12]-[0-9]{2}$")
        self.assertLessEqual(st["credit"], "2026-12-06")


class BackwardCompat(Base):
    """The FE r2 flows on the 0028 routes keep working (הידור, 12:32): cursor / merchant_id, breakdown without group,
    400 generic_descriptor_needs_amount -> merchant_amount, 409 duplicate_rule -> update, single-charge edit, undo 409/410."""

    def generic_mortgage(self):
        real = T.is_generic
        return mock.patch.object(T, "is_generic", lambda d: d.startswith("משכנתא") or real(d))

    def test_generic_merchant_rule_400_then_merchant_amount(self):
        with self.generic_mortgage():
            expenses._cache.update(sig=None, data=None)
            i = self.row("2026-10", "משכנתא בנק בדוי")
            self.assertTrue(i["generic"])
            with self.assertRaises(HTTPResult) as cm:
                V.handle_write("/v1/expenses/rules", {"merchant_id": i["merchant_id"], "scope": "merchant", "category": "housing.mortgage"})
            self.assertEqual((cm.exception.status, cm.exception.data["code"]), (400, "generic_descriptor_needs_amount"))
            b = i["amount_band"]
            st, env = V.handle_write("/v1/expenses/rules", {"merchant_id": i["merchant_id"], "scope": "merchant_amount", "category": "housing.mortgage",
                                                            "amount_min_ils": b["min_ils"], "amount_max_ils": b["max_ils"]})
            self.assertEqual(st, 201, env)
            self.assertEqual(self.row("2026-10", "משכנתא בנק בדוי")["category_ref"]["id"], "housing.mortgage")

    def test_transactions_cursor_and_merchant_id(self):
        p1 = expenses.transactions(query=q(month="2026-10", limit=2))
        self.assertEqual(len(p1["items"]), 2)
        self.assertTrue(p1["next_cursor"])
        p2 = expenses.transactions(query=q(month="2026-10", limit=2, cursor=p1["next_cursor"]))
        self.assertFalse({i["id"] for i in p1["items"]} & {i["id"] for i in p2["items"]})
        mid = self.row("2026-11", "ALIEXPRESS T")["merchant_id"]
        only = self.tx("2026-11", merchant_id=mid)["items"]
        self.assertTrue(only and all(i["merchant_id"] == mid for i in only))

    def test_breakdown_without_group_has_month_info_coverage(self):
        b = V.breakdown(query=q(months=4, end="2026-11"))
        self.assertEqual([m["month"] for m in b["month_info"]], ["2026-08", "2026-09", "2026-10", "2026-11"])
        self.assertTrue(all("coverage" in m for m in b["month_info"]))

    def test_single_charge_edit_and_undo_codes(self):
        i = self.row("2026-11", "ALIEXPRESS T")
        st, e1 = V.handle_write(f"/v1/expenses/transactions/{i['id']}/category", {"category": "home.other"})
        self.assertEqual(st, 200, e1)
        st, e2 = V.handle_write(f"/v1/expenses/transactions/{i['id']}/category", {"category": "leisure.fun"})
        st, c = V.handle_write("/v1/expenses/undo", {"audit_id": e1["audit_id"]})
        self.assertEqual((st, c["code"]), (409, "superseded"))
        st, _u = V.handle_write("/v1/expenses/undo", {"audit_id": e2["audit_id"]})
        self.assertEqual(st, 200)
        st, c = V.handle_write("/v1/expenses/undo", {"audit_id": e2["audit_id"]})
        self.assertEqual((st, c["code"]), (410, "already_undone"))


class ContractNeedsEdges(Base):
    def test_merchant_card_needs_1_5x_even_when_150_up(self):
        cov = {"basis": "all"}
        rec = {"new": [], "price_change": [], "lapsed": [], "comms_annual": {"series": 0, "monthly_ils": 0.0, "annual_ils": 0.0}}
        mv = lambda mid, total, avg: {"merchant_id": mid, "merchant": mid, "source": "credit", "group": {"id": "food", "label": "x"},  # noqa: E731
                                      "category_ref": {"id": "food.groceries"}, "total_ils": total, "avg_ils": avg, "avg_months": 3,
                                      "delta_ils": total - avg, "delta_pct": 100.0 * (total - avg) / avg, "count": 1}
        items = I.cards("2026-10", cov, None, [], [mv("m_a", 590.0, 400.0), mv("m_b", 650.0, 400.0)], [], rec, False)
        self.assertEqual([c["merchant_id"] for c in items if c["kind"] == "merchant_up"], ["m_b"])   # m_a: +190 ₪ but under 1.5x

    def test_subs_annual_skips_lapsed_series(self):
        month = next(m for m in ("2026-07", "2026-08", "2026-09", "2026-10")
                     if any(i["merchant"] == "אפליקציה בדויה" for i in self.tx(m)["items"]))
        self.classify("אפליקציה בדויה", "comms.digital", month=month)      # a lapsed series, now in comms
        ca = I.insights(query=q(month="2026-10"))["recurring"]["comms_annual"]
        self.assertEqual(ca["series"], 2)
        self.assertAlmostEqual(ca["monthly_ils"], 49.9 + 129.0, 2)

    def test_status_credit_synced_to_never_in_the_future(self):
        ds = expenses.dataset()
        fut = dict(next(r for r in ds["rows"] if r["source"] == "credit"), date="2026-12-20")
        ds2 = {**ds, "rows": ds["rows"] + [fut]}
        with mock.patch.object(expenses, "dataset", lambda: ds2):
            self.assertLessEqual(expenses.status()["synced_to"]["credit"], "2026-12-06")

    def test_group_down_card_kind_and_partial_month(self):
        cov = {"basis": "all"}
        rec = {"new": [], "price_change": [], "lapsed": [], "comms_annual": {"series": 0, "monthly_ils": 0.0, "annual_ils": 0.0}}
        g = {"group": {"id": "food", "label": "מזון ואוכל בחוץ"}, "total_ils": 1000.0, "avg_ils": 1500.0, "delta_ils": -500.0,
             "delta_pct": -33.33, "avg_months": 3, "suppressed": False, "suppressed_reason": None}
        items = I.cards("2026-10", cov, None, [g], [], [], rec, False)
        self.assertEqual([(c["kind"], c["group"], c["diff_ils"]) for c in items], [("group_down", "food", -500.0)])
        self.assertEqual(I.cards("2026-10", cov, None, [g], [], [], rec, True), [])     # never a drop in a running month
