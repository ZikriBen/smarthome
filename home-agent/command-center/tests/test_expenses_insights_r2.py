"""expenses-insights r2 — איפכא's r1 review (N1, N2, N4, N5, N6) + the FE r3 contract delta. Synthetic data only (the r1 fixtures).
N1 — Ben 2026-12-06 13:50 «הסיווג הידני גובר על הכלל»: a manual single-charge category ALWAYS beats a merchant rule, whatever the times.
N2: partial/missing card detail -> basis checking_only (or none), credit-fed groups blocked, a credit coverage card.
N4: same-ms ties, undo of a pre-r1 audit row, the 15 % gate on the card itself.
N5: multi-rule order = most specific, newest created, rule_id.  N6: pct over |average|."""
import json
import sqlite3
import sys
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import expenses_insights_fixtures as fx  # noqa: E402
from test_expenses_insights import Base, q  # noqa: E402
from command_center import cal_archive, expenses  # noqa: E402
from command_center import expenses_insights as I  # noqa: E402
from command_center import expenses_rules as RS  # noqa: E402
from command_center import expenses_taxonomy as T  # noqa: E402
from command_center import expenses_v2 as V  # noqa: E402

ALI = "ALIEXPRESS T"


def _ov_ts(st):
    """{tx_id: (sub_key, updated_ms)} straight from tx_overrides (r3: the store's overrides_ts() was dead code and is gone)."""
    return {r["tx_id"]: (r["sub_key"], r["updated_ms"]) for r in st.read("SELECT tx_id, sub_key, updated_ms FROM tx_overrides")}


class R2Base(Base):
    def edit(self, tx_id, cat):
        st, env = V.handle_write(f"/v1/expenses/transactions/{tx_id}/category", {"category": cat})
        self.assertEqual(st, 200, env)
        return env

    def update_via_409(self, month, merchant, cat):
        """The FE r2 flow on an existing rule: POST rule_template -> 409 duplicate_rule {rule, rules_version} -> POST …/update."""
        body = {k: v for k, v in self.row(month, merchant)["rule_template"].items() if k != "existing_rule_id" and v is not None}
        st, dup = V.handle_write("/v1/expenses/rules", {**body, "category": cat})
        self.assertEqual((st, dup["code"]), (409, "duplicate_rule"))
        st, up = V.handle_write(f"/v1/expenses/rules/{dup['rule']['rule_id']}/update", {"rules_version": dup["rules_version"], "category": cat})
        self.assertEqual(st, 200, up)
        return up

    def cat(self, month, merchant=ALI):
        r = self.row(month, merchant)
        return r["category_ref"]["id"], r["category_source"]

    def partial_credit(self, bm, drop=None):
        """Card detail for billing month bm becomes partial (coverage complete/final = false), optionally without one merchant's row."""
        d = self.paths["cal_archive"] / "cards" / "cal-main"
        rows = [r for r in fx.cal_rows(bm) if drop is None or r["description"] != drop]
        (d / f"cal-card-{fx.CARD}-{bm}.csv").write_text(cal_archive.rows_to_csv(cal_archive.key_rows(rows)), encoding="utf-8")
        cov = json.loads((d / "_coverage.json").read_text(encoding="utf-8"))
        cov["cards"][fx.CARD]["months"][bm] = {"complete": False, "final": False, "rows": len(rows)}
        (d / "_coverage.json").write_text(json.dumps(cov), encoding="utf-8")
        expenses._cache.update(sig=None, data=None)


# ------------------------------------------------------------------------------------------------ N1: manual always wins
class N1ManualWins(R2Base):
    def test_rule_update_never_touches_a_manual_row(self):
        """איפכא's probe: rule -> «רק העסקה הזו» on one row -> category change via another row (409 + update) -> the manual row stays."""
        self.classify(ALI, "home.other", month="2026-11")
        time.sleep(0.003)
        r = self.row("2026-10", ALI)
        self.edit(r["id"], "leisure.fun")
        time.sleep(0.003)
        up = self.update_via_409("2026-08", ALI, "food.eating_out")
        self.assertEqual(self.cat("2026-10"), ("leisure.fun", "user_tx"))
        self.assertEqual(self.cat("2026-08"), ("food.eating_out", "user_rule"))
        self.assertEqual(self.cat("2026-11"), ("food.eating_out", "user_rule"))
        self.assertEqual((up["overrides_superseded"], up["skipped_manual_count"]), (0, 1))
        self.assertEqual(up["skipped_manual"], [{"tx_id": r["id"], "date": r["date"], "amount_ils": 140.0, "category_ref": V._ref("leisure.fun")}])
        self.assertNotIn("2026-10", up["affected"]["months"])

    def test_times_never_matter(self):
        T0 = [1_765_000_000_000]
        with mock.patch.object(RS, "_now_ms", lambda: T0[0]):
            x = self.row("2026-10", ALI)["id"]
            self.edit(x, "leisure.fun")
            T0[0] += 3_600_000
            env = self.classify(ALI, "home.other", month="2026-11")             # created an hour later
            self.assertEqual(self.cat("2026-10"), ("leisure.fun", "user_tx"))
            T0[0] += 3_600_000
            st, up = V.handle_write(f"/v1/expenses/rules/{env['rule']['rule_id']}/update",
                                    {"rules_version": RS.store().rules_version(), "scope": "merchant_amount", "amount_min_ils": 0, "amount_max_ils": 10000})
            self.assertEqual(st, 200, up)                                        # a match change does not win either
            self.assertEqual(self.cat("2026-10"), ("leisure.fun", "user_tx"))
            self.assertEqual(up["skipped_manual_count"], 1)

    def test_clear_one_manual_row_then_it_follows_the_rule_and_undo(self):
        """הידור (b): clearing one row's manual category = POST transactions/<tx_id>/category {"category": null} -> audit_id; undo restores."""
        self.classify(ALI, "home.other", month="2026-11")
        x = self.row("2026-10", ALI)["id"]
        self.edit(x, "leisure.fun")
        clr = self.edit(x, None)
        self.assertTrue(clr["audit_id"].startswith("a_"))
        self.assertEqual(clr["affected"]["rows"], 1)
        self.assertEqual(clr["category_ref"], V._ref("home.other"))
        self.assertEqual(self.cat("2026-10"), ("home.other", "user_rule"))
        st, u = V.handle_write("/v1/expenses/undo", {"audit_id": clr["audit_id"]})
        self.assertEqual(st, 200, u)
        self.assertEqual(self.cat("2026-10"), ("leisure.fun", "user_tx"))

    def test_preview_reports_skipped_manual_rows(self):
        r = self.row("2026-10", ALI)
        self.edit(r["id"], "leisure.fun")
        p = V.preview(query=q(merchant_id=r["merchant_id"], category="home.other", scope="merchant", accounts="all"))
        self.assertEqual((p["affected"]["rows"], p["skipped_manual_count"]), (2, 1))
        self.assertNotIn("2026-10", p["affected"]["months"])
        self.assertIsNone(p["replaces_rule"])
        env = self.classify(ALI, "home.other", month="2026-11")
        p2 = V.preview(query=q(merchant_id=r["merchant_id"], category="food.eating_out", scope="merchant", accounts="all"))
        self.assertEqual((p2["replaces_rule"], p2["affected"]["rows"], p2["skipped_manual_count"]), (env["rule"]["rule_id"], 2, 1))

    def test_skipped_list_capped_newest_first(self):
        rows = [self.row(m, ALI) for m in ("2026-08", "2026-10", "2026-11")]
        for r in rows[:2]:
            self.edit(r["id"], "leisure.fun")
        with mock.patch.object(V, "SKIPPED_MAX", 1):
            env = self.classify(ALI, "home.other", month="2026-11")
        self.assertEqual(env["skipped_manual_count"], 2)
        self.assertEqual([s["tx_id"] for s in env["skipped_manual"]], [rows[1]["id"]])     # newest first (Oct before Aug)
        self.assertEqual(self.cat("2026-11"), ("home.other", "user_rule"))

    def test_r1_shaped_audit_row_still_undoes(self):
        x = self.row("2026-10", ALI)["id"]
        st = RS.store()
        c = st.conn()
        now = int(time.time() * 1000)
        c.execute("INSERT INTO tx_overrides VALUES (?,?,?)", (x, "health.care", now))
        c.execute("INSERT INTO audit VALUES (?,?,?,?,?,?,?,NULL,NULL)",
                  ("a_000000000b01", now, "tx_category", "tx:" + x, json.dumps({"sub_key": "leisure.fun", "updated_ms": now - 9}),
                   json.dumps("health.care"), "{}"))
        c.execute("UPDATE meta SET v = CAST(CAST(v AS INTEGER) + 1 AS TEXT) WHERE k='rules_version'")
        code, u = V.handle_write("/v1/expenses/undo", {"audit_id": "a_000000000b01"})
        self.assertEqual(code, 200, u)
        self.assertEqual(st.overrides()[x], "leisure.fun")

    def test_set_override_writes_the_0028_audit_shape(self):
        x = self.row("2026-10", ALI)["id"]
        self.edit(x, "leisure.fun")
        b = self.edit(x, "health.care")
        a = RS.store().audit_row(b["audit_id"])
        self.assertEqual((json.loads(a["before_json"]), json.loads(a["after_json"])), ("leisure.fun", "health.care"))


# ------------------------------------------------------------------------------------------------ N4 test gaps
class N4Edges(R2Base):
    def clock(self, t):
        T0 = [t]
        p = mock.patch.object(RS, "_now_ms", lambda: T0[0])
        p.start()
        self.addCleanup(p.stop)
        return T0

    def test_same_ms_edit_and_rule_the_edit_wins(self):   # (any order, any times: the edit wins)
        self.clock(1_765_000_000_000)
        env = self.classify(ALI, "home.other", month="2026-11")
        x = self.row("2026-10", ALI)["id"]
        self.edit(x, "leisure.fun")
        self.assertEqual(RS.store().rule(env["rule"]["rule_id"])["created_ms"], _ov_ts(RS.store())[x][1])
        self.assertEqual(self.cat("2026-10"), ("leisure.fun", "user_tx"))
        self.assertEqual(self.cat("2026-08"), ("home.other", "user_rule"))

    def test_same_ms_edits_undo_in_order(self):
        t = self.clock(1_765_000_000_000)[0]
        x = self.row("2026-10", ALI)["id"]
        a = self.edit(x, "leisure.fun")
        b = self.edit(x, "health.care")
        self.assertEqual(RS.store().overrides()[x], "health.care")
        st, c = V.handle_write("/v1/expenses/undo", {"audit_id": a["audit_id"]})
        self.assertEqual((st, c["code"], c["by_audit_id"]), (409, "superseded", b["audit_id"]))   # same at_ms: rowid decides
        st, _ = V.handle_write("/v1/expenses/undo", {"audit_id": b["audit_id"]})
        self.assertEqual(st, 200)
        self.assertEqual(_ov_ts(RS.store())[x], ("leisure.fun", t))          # back (0028 shape: with "now" = t here)

    def test_undo_of_a_pre_r1_audit_row(self):
        t = self.clock(1_765_000_000_000)
        x = self.row("2026-10", ALI)["id"]
        st = RS.store()
        c = st.conn()
        c.execute("INSERT INTO tx_overrides VALUES (?,?,?)", (x, "health.care", t[0] - 5000))
        c.execute("INSERT INTO audit VALUES (?,?,?,?,?,?,?,NULL,NULL)",
                  ("a_000000000a01", t[0] - 5000, "tx_category", "tx:" + x, json.dumps("leisure.fun"), json.dumps("health.care"), "{}"))
        c.execute("UPDATE meta SET v = CAST(CAST(v AS INTEGER) + 1 AS TEXT) WHERE k='rules_version'")
        t[0] += 1000
        code, u = V.handle_write("/v1/expenses/undo", {"audit_id": "a_000000000a01"})
        self.assertEqual(code, 200, u)
        self.assertEqual(_ov_ts(st)[x], ("leisure.fun", t[0]))               # a bare pre-r1 value comes back with "now"
        self.assertEqual(self.cat("2026-10"), ("leisure.fun", "user_tx"))
        # a pre-r1 row with no previous override (before_json null): undo removes the override
        c.execute("INSERT INTO audit VALUES (?,?,?,?,?,?,?,NULL,NULL)",
                  ("a_000000000a02", t[0], "tx_category", "tx:" + x, json.dumps(None), json.dumps("leisure.fun"), "{}"))
        t[0] += 1000
        code, u = V.handle_write("/v1/expenses/undo", {"audit_id": "a_000000000a02"})
        self.assertEqual(code, 200, u)
        self.assertNotIn(x, _ov_ts(st))

    def test_15pct_gate_on_the_card(self):
        cov = {"basis": "all"}
        rec = {"new": [], "price_change": [], "lapsed": [], "comms_annual": {"series": 0, "monthly_ils": 0.0, "annual_ils": 0.0}}

        def g(gid, delta, avg):
            return {"group": {"id": gid, "label": gid}, "total_ils": avg + delta, "avg_ils": avg, "delta_ils": delta,
                    "delta_pct": I.pct_change(delta, avg), "avg_months": 3, "suppressed": False, "suppressed_reason": None}
        gc = [g("food", 200.0, 2000.0),        # +10 %: under the gate
              g("home", 300.0, 2000.0),        # +15 %: exactly the gate
              g("leisure", 299.0, 2000.0),     # +14.95 %: under
              g("kids", 200.0, 0.0),           # no history (avg 0): the ₪ gate alone
              g("health", 149.0, 100.0)]       # +149 %: under the ₪ gate
        got = sorted(c["group"] for c in I.cards("2026-10", cov, None, gc, [], [], rec, False))
        self.assertEqual(got, ["home", "kids"])


# ------------------------------------------------------------------------------------------------ N5 multi-rule order
class N5RuleOrder(R2Base):
    def test_sort_key(self):
        base = {"scope": "merchant", "amount_min_ag": None, "amount_max_ag": None, "account_id": None}
        rs = [{**base, "rule_id": "r_a", "created_ms": 5},
              {**base, "rule_id": "r_b", "created_ms": 9},
              {**base, "rule_id": "r_0", "created_ms": 9},
              {**base, "rule_id": "r_c", "created_ms": 1, "account_id": "acc"},
              {**base, "rule_id": "r_d", "created_ms": 1, "scope": "merchant_amount", "amount_min_ag": 0, "amount_max_ag": 900},
              {**base, "rule_id": "r_e", "created_ms": 0, "scope": "merchant_amount", "amount_min_ag": 0, "amount_max_ag": 500}]
        self.assertEqual([r["rule_id"] for r in sorted(rs, key=V._rule_sort_key)], ["r_e", "r_d", "r_c", "r_0", "r_b", "r_a"])

    def test_two_bands_same_width_newest_created_wins_then_rule_id(self):
        mid = self.row("2026-10", ALI)["merchant_id"]          # Oct charge: 140 ₪

        def band(lo, hi, cat):
            st, env = V.handle_write("/v1/expenses/rules", {"merchant_id": mid, "scope": "merchant_amount", "amount_min_ils": lo,
                                                            "amount_max_ils": hi, "category": cat})
            self.assertEqual(st, 201, env)
            return env["rule"]["rule_id"]
        self.classify(ALI, "home.other", month="2026-11")      # the plain merchant rule: least specific
        time.sleep(0.003)
        band(100, 200, "leisure.fun")
        time.sleep(0.003)
        newer = band(120, 220, "health.care")
        self.assertEqual(self.cat("2026-10"), ("health.care", "user_rule"))
        self.assertEqual(self.row("2026-10", ALI)["rule_id"], newer)
        self.assertEqual(self.cat("2026-11")[0], "home.other")  # 620 ₪: only the merchant rule

    def test_same_created_ms_lowest_rule_id_wins(self):
        mid = self.row("2026-10", ALI)["merchant_id"]
        ids = iter(["r_00000000000f", "r_000000000001"])
        aids = iter(f"a_{n:012x}" for n in range(1, 100))
        with mock.patch.object(RS, "_now_ms", lambda: 1_765_000_000_000), \
                mock.patch.object(RS, "_rid", lambda p: next(ids) if p == "r_" else next(aids)):
            for lo, hi, cat in ((100, 200, "leisure.fun"), (120, 220, "health.care")):
                st, env = V.handle_write("/v1/expenses/rules", {"merchant_id": mid, "scope": "merchant_amount", "amount_min_ils": lo,
                                                                "amount_max_ils": hi, "category": cat})
                self.assertEqual(st, 201, env)
        self.assertEqual(self.row("2026-10", ALI)["rule_id"], "r_000000000001")
        self.assertEqual(self.cat("2026-10")[0], "health.care")


# ------------------------------------------------------------------------------------------------ N6 percent sign
class N6Pct(R2Base):
    def test_pct_change_sign_follows_direction(self):
        self.assertEqual(I.pct_change(-100.0, -200.0), -50.0)    # more refunds than usual = down
        self.assertEqual(I.pct_change(100.0, -200.0), 50.0)
        self.assertEqual(I.pct_change(100.0, 200.0), 50.0)
        self.assertIsNone(I.pct_change(50.0, 0.0))
        self.assertIsNone(I.pct_change(None, 10.0))

    def test_group_changes_with_a_negative_average(self):
        vals = {"2026-10": -300.0}
        fake = lambda ds, months, basis, key: {m: {"food": vals.get(m, -200.0)} for m in months}   # noqa: E731
        ds = {"rows": [], "card_accounts": {}}
        with mock.patch.object(I, "_sums", fake):
            g = I.group_changes(ds, "2026-10", {"basis": "all"}, ["2026-09", "2026-08", "2026-07"], False)
        food = next(x for x in g if x["group"]["id"] == "food")
        self.assertEqual((food["delta_ils"], food["delta_pct"], food["direction"]), (-100.0, -50.0, "down"))

    def test_merchant_mover_pct_uses_abs_average(self):
        d = I.insights(query=q(month="2026-11"))
        for m in d["top_movers"]:
            if m["avg_ils"]:
                self.assertEqual(m["delta_pct"] > 0, m["delta_ils"] > 0)


# ------------------------------------------------------------------------------------------------ N2 credit coverage
class N2CreditCoverage(R2Base):
    def test_partial_card_month_no_fake_transport_drop(self):
        """איפכא's probe: October with partial Cal detail (the fuel row missing) used to show «תחבורה −415 ₪» with no banner."""
        self.classify_checking()
        self.partial_credit("2026-10", drop="דלק פיקטיבי")
        d = I.insights(query=q(month="2026-10"))
        cov = d["coverage"]
        self.assertEqual((cov["checking_ok"], cov["credit_ok"], cov["credit"], cov["basis"]), (True, False, "partial", "checking_only"))
        self.assertEqual([b["code"] for b in d["banners"]], ["credit_not_synced"])
        self.assertEqual(d["banner"]["code"], "credit_not_synced")
        first = d["items"][0]
        self.assertEqual((first["kind"], first["type"], first["source"], first["code"], first["severity"]),
                         ("coverage", "coverage", "credit", "credit_not_synced", "warn"))
        self.assertIn("אשראי", first["title_he"])
        gc = {g["group"]["id"]: g for g in d["group_changes"]}
        self.assertTrue(gc["transport"]["suppressed"])
        self.assertEqual(gc["transport"]["suppressed_reason"], "credit_not_synced")
        self.assertGreaterEqual(gc["transport"]["credit_share"], 0.5)
        self.assertIn("transport", d["blocked_groups"])
        self.assertIn({"group": "transport", "reason": "credit_not_synced"}, d["blocked"])
        self.assertEqual(sorted(d["blocked_groups"]), sorted(b["group"] for b in d["blocked"]))
        txt = json.dumps(d["items"], ensure_ascii=False)
        self.assertNotIn("415", txt)
        self.assertFalse([c for c in d["items"] if c["kind"] in ("group_down", "group_up") and c["group"] in d["blocked_groups"]])
        # checking-fed groups are still compared, on checking rows only
        self.assertEqual((gc["housing"]["basis"], gc["housing"]["suppressed"], gc["housing"]["delta_ils"]), ("checking_only", False, 0.0))
        self.assertEqual(d["omitted"]["checking_merchants"], 0)
        self.assertGreater(d["omitted"]["credit_merchants"], 0)
        self.assertFalse([m for m in d["top_movers"] if m["source"] == "credit"])
        self.assertFalse([u for u in d["unusual"] if u["source"] == "credit"])

    def test_checking_only_baseline_skips_checking_gaps(self):
        """basis checking_only compares on checking rows, so a look-back month whose checking was NOT synced is no baseline month."""
        self.partial_credit("2026-10")
        full = I.insights(query=q(month="2026-10"))["baseline_months"]
        self.assertIn("2026-09", full)
        orig = V.checking_ok
        with mock.patch.object(V, "checking_ok", lambda ds, m: m != "2026-09" and orig(ds, m)):
            expenses._cache.update(sig=None, data=None)
            d = I.insights(query=q(month="2026-10"))
        self.assertEqual(d["coverage"]["basis"], "checking_only")
        self.assertNotIn("2026-09", d["baseline_months"])
        self.assertTrue(d["baseline_months"])

    def test_partial_card_month_suppresses_credit_lapses(self):
        self.partial_credit("2026-10")
        d = I.insights(query=q(month="2026-10"))
        lapsed = [s for s in d["recurring"]["lapsed"] if s["source"] == "credit"]
        self.assertTrue(lapsed)
        self.assertTrue(all(s["suppressed"] for s in lapsed))
        self.assertFalse([c for c in d["items"] if c["kind"] == "series_lapsed"])

    def test_partial_card_month_commitments_incomplete(self):
        self.classify_checking()
        self.partial_credit("2026-10")
        c = expenses.month(query=q(month="2026-10"))["commitments"]
        self.assertEqual((c["incomplete"], c["partial"], c["incomplete_reason"], c["incomplete_sources"]), (True, True, "credit_not_synced", ["credit"]))
        self.assertIn("אשראי", c["note_he"])
        full = expenses.month(query=q(month="2026-09"))["commitments"]
        self.assertEqual((full["incomplete"], full["incomplete_sources"]), (False, []))

    def test_both_sources_missing_no_comparison(self):
        self.partial_credit("2026-11")
        d = I.insights(query=q(month="2026-11"))
        self.assertEqual(d["coverage"]["basis"], "none")
        self.assertEqual(d["baseline_months"], [])
        self.assertEqual([(c["kind"], c["source"]) for c in d["items"] if c["kind"] == "coverage"], [("coverage", "checking"), ("coverage", "credit")])
        self.assertFalse([c for c in d["items"] if c["kind"] in ("group_up", "group_down", "merchant_up", "unusual", "merchant_new")])
        self.assertTrue(all(g["suppressed_reason"] == "no_coverage" for g in d["group_changes"]))
        self.assertEqual(sorted(d["blocked_groups"]), sorted(g["group"]["id"] for g in d["group_changes"]))

    def test_checking_gap_alone_keeps_r1_behaviour(self):
        d = I.insights(query=q(month="2026-11"))
        self.assertEqual(d["coverage"]["basis"], "credit_only")
        self.assertEqual([b["code"] for b in d["banners"]], ["checking_not_synced"])
        self.assertEqual(d["items"][0]["source"], "checking")
        self.assertEqual(d["omitted"]["credit_merchants"], 0)


# ------------------------------------------------------------------------------------------------ contract delta (FE r3)
class ContractDeltaR2(R2Base):
    def test_categories_carry_the_commitments_list(self):
        c = V.categories()
        self.assertEqual(c["commitment_subs"], sorted(T.COMMITMENT_SUBS))
        self.assertTrue(all(s in T.SUBS for s in c["commitment_subs"]))
        self.assertEqual(expenses.month(query=q(month="2026-10"))["commitments"]["categories"], c["commitment_subs"])

    def test_rule_delete_envelope_shape(self):
        env = self.classify(ALI, "home.other", month="2026-11")
        st, d = V.handle_write(f"/v1/expenses/rules/{env['rule']['rule_id']}/delete", {"rules_version": env["rules_version"]})
        self.assertEqual(st, 200, d)
        for k in ("overrides_superseded", "skipped_manual_count", "skipped_manual"):
            self.assertIn(k, d)
        self.assertEqual((d["overrides_superseded"], d["skipped_manual_count"], d["skipped_manual"]), (0, 0, []))

    def test_rule_template_is_the_body_to_echo(self):
        r = self.row("2026-11", ALI)
        body = {k: v for k, v in r["rule_template"].items() if k != "existing_rule_id" and v is not None}
        st, env = V.handle_write("/v1/expenses/rules", {**body, "category": "home.other"})
        self.assertEqual(st, 201, env)
        self.assertEqual(self.row("2026-11", ALI)["rule_template"]["existing_rule_id"], env["rule"]["rule_id"])

    def test_no_schema_change(self):
        cols = {r[1] for r in sqlite3.connect(":memory:").executescript(RS.SCHEMA).execute("PRAGMA table_info(rules)")}
        self.assertEqual(cols, set(RS.RULE_COLS))


# ------------------------------------------------------------------------------------------------ FE r3 feedback (הידור, 0-10)
class FeR3(R2Base):
    def test_0_credit_gap_blocks_and_banners(self):
        self.partial_credit("2026-10", drop="דלק פיקטיבי")
        d = expenses.month(query=q(month="2026-10"))["insights"]
        self.assertIn("transport", d["blocked_groups"])
        self.assertEqual(d["banner"]["code"], "credit_not_synced")
        self.assertEqual(I.CREDIT_SHARE_SUPPRESS, I.CHECKING_SHARE_SUPPRESS)      # documented: the same 50 % rule on both sides

    def test_1_already_undone_is_always_410(self):
        env = self.classify(ALI, "home.other", month="2026-11")
        x = self.row("2026-10", ALI)["id"]
        e = self.edit(x, "leisure.fun")
        for a in (env["audit_id"], e["audit_id"]):
            self.assertEqual(V.handle_write("/v1/expenses/undo", {"audit_id": a})[0], 200)
            for _ in range(2):
                st, b = V.handle_write("/v1/expenses/undo", {"audit_id": a})
                self.assertEqual((st, b["code"]), (410, "already_undone"))

    def test_2_superseded_always_names_the_write(self):
        env = self.classify(ALI, "home.other", month="2026-11")
        rid = env["rule"]["rule_id"]
        st, d = V.handle_write(f"/v1/expenses/rules/{rid}/delete", {"rules_version": RS.store().rules_version()})
        self.assertEqual(st, 200, d)
        again = self.classify(ALI, "leisure.fun", month="2026-11")          # the same match, a new rule id
        self.edit(self.row("2026-10", ALI)["id"], "health.care")            # a later unrelated write: by_audit_id must still name the rule's
        st, c = V.handle_write("/v1/expenses/undo", {"audit_id": d["audit_id"]})
        self.assertEqual((st, c["code"], c["by_audit_id"]), (409, "superseded", again["audit_id"]))
        x = self.row("2026-10", ALI)["id"]
        a1, a2 = self.edit(x, "health.care"), self.edit(x, "home.other")
        st, c = V.handle_write("/v1/expenses/undo", {"audit_id": a1["audit_id"]})
        self.assertEqual((st, c["code"], c["by_audit_id"]), (409, "superseded", a2["audit_id"]))

    def test_3_no_merchant_up_without_history(self):
        d = I.insights(query=q(month="2026-11"))
        ups = [c for c in d["items"] if c["kind"] == "merchant_up"]
        self.assertTrue(ups)
        self.assertTrue(all(c["avg_ils"] and c["avg_ils"] > 0 and c["pct"] is not None for c in ups))
        self.assertNotIn("TEMU.COM", [c["merchant"] for c in ups])
        new = [c for c in d["items"] if c["kind"] == "merchant_new"]
        self.assertFalse({c["merchant_id"] for c in new} & {c["merchant_id"] for c in ups})

    def test_4_merchant_up_card_has_count(self):
        d = I.insights(query=q(month="2026-11"))
        mv = {m["merchant_id"]: m for m in d["top_movers"]}
        ups = [c for c in d["items"] if c["kind"] == "merchant_up"]
        self.assertTrue(ups)
        for c in ups:
            self.assertEqual(c["count"], mv[c["merchant_id"]]["count"])
            self.assertGreaterEqual(c["count"], 1)

    def test_5_unusual_card_has_reference_ils(self):
        d = I.insights(query=q(month="2026-11"))
        un = {u["tx_id"]: u for u in d["unusual"]}
        cards = [c for c in d["items"] if c["type"] == "unusual_charge"]
        self.assertTrue(cards)
        for c in cards:
            self.assertIn("reference_ils", c)
            self.assertEqual(c["reference_ils"], un[c["tx_id"]]["reference_ils"])
        med = [c for c in cards if "merchant_3x_median" in c["reasons"]]
        self.assertTrue(med and all(c["reference_ils"] > 0 for c in med))

    def test_6_coverage_values(self):
        self.assertEqual(I.coverage(expenses.dataset(), "2026-11")["checking"], "partial")
        self.assertIn("to_date", V.CHECKING_OK)            # the running month synced so far counts as covered
        self.assertEqual(V.CREDIT_OK, ("complete", "open"))

    def test_9_extras_carry_category_ref(self):
        c = expenses.month(query=q(month="2026-10"))["commitments"]
        self.assertTrue(c["extras"])
        for e in c["extras"]:
            self.assertEqual(e["category_ref"], V._ref(e["category"]))
            self.assertEqual(e["category_ref"]["id"], e["category"])

    def test_cards_keep_hebrew_texts(self):
        for c in I.insights(query=q(month="2026-11"))["items"]:
            self.assertTrue(c["title_he"] and c["body_he"])

    def test_fe_flow_template_as_is_then_existing_rule_id_then_409_rules_version(self):
        """FE: POST rule_template as-is (merchant_id, scope, bounds, accounts) -> 201; the clicked row keeps its manual category
        (Ben 13:50) and is listed in skipped_manual; to move it too the FE clears it (category null). Then the row's template names
        existing_rule_id; POSTing the template again -> 409 duplicate_rule {rule, rules_version} -> rules/<id>/update works."""
        r = self.row("2026-10", ALI)
        self.edit(r["id"], "leisure.fun")                                   # a manual edit on the clicked row
        t = r["rule_template"]
        self.assertEqual(set(t), {"merchant_id", "scope", "amount_min_ils", "amount_max_ils", "accounts", "existing_rule_id"})
        body = {k: v for k, v in t.items() if k != "existing_rule_id" and v is not None}
        st, env = V.handle_write("/v1/expenses/rules", {**body, "category": "home.other"})
        self.assertEqual(st, 201, env)
        self.assertEqual(self.cat("2026-10"), ("leisure.fun", "user_tx"))
        self.assertEqual([s["tx_id"] for s in env["skipped_manual"]], [r["id"]])
        self.edit(r["id"], None)                                            # the explicit clear
        self.assertEqual(self.cat("2026-10"), ("home.other", "user_rule"))
        t2 = self.row("2026-10", ALI)["rule_template"]
        self.assertEqual(t2["existing_rule_id"], env["rule"]["rule_id"])
        st, dup = V.handle_write("/v1/expenses/rules", {**body, "category": "food.eating_out"})
        self.assertEqual((st, dup["code"], dup["rules_version"], dup["rule"]["rule_id"]), (409, "duplicate_rule", RS.store().rules_version(), t2["existing_rule_id"]))
        st, up = V.handle_write(f"/v1/expenses/rules/{t2['existing_rule_id']}/update", {"rules_version": dup["rules_version"], "category": "food.eating_out"})
        self.assertEqual(st, 200, up)
        self.assertEqual(self.cat("2026-10"), ("food.eating_out", "user_rule"))
        self.assertEqual(up["skipped_manual_count"], 0)

    def test_generic_template_as_is_never_400(self):
        real = T.is_generic
        with mock.patch.object(T, "is_generic", lambda d: d.startswith("משכנתא") or real(d)):
            expenses._cache.update(sig=None, data=None)
            i = self.row("2026-10", "משכנתא בנק בדוי")
            body = {k: v for k, v in i["rule_template"].items() if k != "existing_rule_id" and v is not None}
            self.assertEqual(body["scope"], "merchant_amount")
            st, env = V.handle_write("/v1/expenses/rules", {**body, "category": "housing.mortgage"})
            self.assertEqual(st, 201, env)
