"""expenses-insights r3 — איפכא's r2 review notes (expenses-insights-r2-review.md). Synthetic data only (the r1 fixtures).
1 (prod bug): the annotate cache was keyed by id(ds); a rebuilt dataset that reused a freed id got the OLD annotation (rows with no
  'cat' -> KeyError -> 500, or wrong categories). Now: the cache holds the dataset it annotated and hits only for that SAME object, plus a
  monotonic annotation generation that the series cache keys on. Also the root cause of the old test_hide_merchants flake.
n1: Ben 13:50 docstring; overrides_ts() removed (dead since r2).
n2 (the same rule the FE uses): "open" card detail counts as covered ONLY for the current month; a past month or any history (baseline /
  credit-share) month that is "open" is not covered, so it can never lower the average and fake a «rise».
n3: update_rule no longer bumps updated_ms (precedence is by created_ms; the rollback base orders by updated_ms -> same order)."""
import gc
import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_expenses_insights import q  # noqa: E402
from test_expenses_insights_r2 import ALI, R2Base  # noqa: E402
from command_center import expenses  # noqa: E402
from command_center import expenses_insights as I  # noqa: E402
from command_center import expenses_rules as RS  # noqa: E402
from command_center import expenses_v2 as V  # noqa: E402

_real_id = id


def _ds_id_always_reused(o):
    """Every dataset dict gets the SAME id (what CPython does when a freed dict's memory is reused); rows keep their real ids."""
    if isinstance(o, dict) and "rows" in o and "pending" in o:
        return 4242
    return _real_id(o)


def _all_annotated(ds):
    return all("cat" in r and "cat_source" in r for r in ds["rows"] + ds["pending"])


# ------------------------------------------------------------------------------------------------ 1: the id(ds) cache key
class AnnotateCacheKey(R2Base):
    def test_reused_dataset_id_never_returns_a_stale_annotation(self):
        """Fails on r2: ds2 'reuses' ds1's id -> annotate returns ds1's result and ds2's rows never get a category."""
        with mock.patch.object(V, "id", _ds_id_always_reused, create=True):
            ds1 = expenses._build()
            out1 = V.annotate(ds1)
            self.assertTrue(_all_annotated(ds1))
            ds2 = expenses._build()
            out2 = V.annotate(ds2)
            self.assertTrue(_all_annotated(ds2), "rows of a rebuilt dataset were left without a category")
            self.assertIsNot(out1, out2)
            self.assertEqual(set(out2), {_real_id(r) for r in ds2["rows"] + ds2["pending"]})

    def test_reused_id_with_the_same_version_key_gives_the_new_categories(self):
        """The «wrong categories» variant: ds2 reuses ds1's id and the version part of the key is equal too (e.g. a fresh store in
        another test, where rules_version starts again and no in-process write bumped GEN): r2 served ds1's old categories."""
        with mock.patch.object(V, "id", _ds_id_always_reused, create=True):
            ds1 = expenses._build()
            V.annotate(ds1)
            self.assertNotEqual({r["cat"] for r in ds1["rows"] if r.get("desc") == ALI}, {"home.other"})
            gen = list(V.GEN)
            self.classify(ALI, "home.other", month="2026-11")
            with mock.patch.object(RS.Store, "rules_version", lambda self: 0), mock.patch.object(V, "GEN", gen):
                V.annotate(ds1)
                ds2 = expenses._build()
                V.annotate(ds2)
            self.assertTrue(_all_annotated(ds2))
            self.assertEqual({r["cat"] for r in ds2["rows"] if r.get("desc") == ALI}, {"home.other"})

    def test_series_cache_follows_the_annotation_generation(self):
        ds = expenses._build()
        s1 = V._series_cache(ds)
        self.assertIs(V._series_cache(ds), s1)                 # same dataset, nothing changed: cached
        ds_b = expenses._build()
        V.annotate(ds_b)                                       # another dataset annotated in between
        s2 = V._series_cache(ds)
        self.assertEqual(sorted(s2), sorted(s1))
        self.assertTrue(_all_annotated(ds))

    def test_series_cache_follows_the_day(self):
        """The series key is (annotation generation, today): a new day recomputes «lapsed» / next_expected on the same dataset."""
        ds = expenses._build()
        s1 = V._series_cache(ds)
        self.assertTrue(s1)
        with mock.patch.object(expenses, "_today", lambda: "2027-06-30"):
            s2 = V._series_cache(ds)
        self.assertIsNot(s2, s1)
        self.assertTrue(all(info["lapsed"] for info in s2.values()))
        self.assertFalse(all(info["lapsed"] for info in s1.values()))

    def test_shallow_copy_with_extra_rows_is_annotated(self):
        """{**ds, rows+[x]} (as test_status_credit_synced_to_never_in_the_future does) is another dataset: annotated on its own."""
        ds = expenses.dataset()
        V.annotate(ds)
        extra = {k: v for k, v in next(r for r in ds["rows"] if r["source"] == "credit").items()
                 if k not in ("cat", "cat_source", "rule_id", "sugg", "merchant_id", "tx_id")}
        extra["date"] = "2026-11-30"
        ds2 = {**ds, "rows": ds["rows"] + [extra]}
        V.annotate(ds2)
        self.assertIn("cat", extra)

    def test_natural_rebuilds_always_annotated(self):
        """30 real rebuilds through dataset(), dropping the old one each time (ids get reused by CPython); every route answers."""
        for _ in range(30):
            expenses._cache.update(sig=None, data=None)
            gc.collect()
            ds = expenses.dataset()
            V.annotate(ds)
            self.assertTrue(_all_annotated(ds))
            expenses.transactions(query=q(month="2026-09", limit=200))
            expenses.month(query=q(month="2026-09"))
            del ds

    def test_hide_merchants_soak(self):
        """The old flake (tests.test_expenses.Switches.test_hide_merchants) in miniature: fresh dataset + env switch, 20x."""
        for _ in range(20):
            expenses._cache.update(sig=None, data=None)
            os.environ["EXPENSES_SHOW_MERCHANTS"] = "0"
            try:
                t = expenses.transactions(query=q(month="2026-09", limit=200))
                m = expenses.month(query=q(month="2026-09"))
            finally:
                del os.environ["EXPENSES_SHOW_MERCHANTS"]
            self.assertTrue(m["merchants_hidden"])
            self.assertNotIn("סופר הדמיה", repr(t) + repr(m))
            ds = expenses.dataset()
            V.annotate(ds)
            self.assertTrue(_all_annotated(ds))


# ------------------------------------------------------------------------------------------------ n1: dead overrides_ts
class DeadCode(R2Base):
    def test_overrides_ts_is_gone(self):
        self.assertFalse(hasattr(RS.Store, "overrides_ts"))

    def test_docstring_says_manual_always_wins(self):
        doc = RS.__doc__
        self.assertIn("הסיווג הידני גובר על הכלל", doc)
        self.assertNotIn("the NEWER one wins", doc)


# ------------------------------------------------------------------------------------------------ n2: "open" in baseline months
class OpenBaselineMonth(R2Base):
    def _cov(self, open_month):
        real = expenses._card_coverage

        def fake(ym, ds, now=None):
            return "open" if ym == open_month else real(ym, ds, now)
        return mock.patch.object(expenses, "_card_coverage", fake)

    def test_open_past_month_is_not_a_baseline_month(self):
        ds = expenses.dataset()
        V.annotate(ds)
        self.assertIn("2026-09", I.baseline_months(ds, "2026-10", "all"))
        with self._cov("2026-09"):
            for basis in ("all", "credit_only"):
                self.assertNotIn("2026-09", I.baseline_months(ds, "2026-10", basis))
            self.assertIn("2026-09", I.baseline_months(ds, "2026-10", "checking_only"))   # checking-only ignores the card state

    def test_open_counts_only_for_the_current_month(self):
        """The FE's rule too: "open" = covered ONLY for the current month (NOW = 2026-12-06); never as history, never a past month."""
        ok = V.credit_state_ok
        self.assertTrue(ok("open", "2026-12"))
        self.assertFalse(ok("open", "2026-12", baseline=True))
        self.assertFalse(ok("open", "2026-11"))
        self.assertTrue(ok("complete", "2026-11"))
        self.assertTrue(ok("complete", "2026-11", baseline=True))
        for st in ("partial", "none", "upcoming"):
            self.assertFalse(ok(st, "2026-12"))

    def test_viewed_current_month_open_is_covered(self):
        ds = expenses.dataset()
        V.annotate(ds)
        self.assertEqual(expenses._card_coverage("2026-12", ds), "open")          # the fixture's running statement
        cov = I.coverage(ds, "2026-12")
        self.assertTrue(cov["credit_ok"])
        self.assertEqual(cov["credit"], "open")                                   # the response still names the raw state

    def test_viewed_past_month_open_is_not_covered(self):
        ds = expenses.dataset()
        V.annotate(ds)
        with self._cov("2026-10"):
            cov = I.coverage(ds, "2026-10")
            self.assertFalse(cov["credit_ok"])
            self.assertEqual((cov["credit"], cov["basis"]), ("open", "checking_only"))
            self.assertFalse(V.credit_ok(ds, "2026-10"))

    def test_no_fake_rise_from_an_open_baseline_month(self):
        """2026-09's card detail 'still open' and mostly missing: on r2 it lowered the food average -> a fake group_up for 10."""
        ds = expenses.dataset()
        V.annotate(ds)
        ds2 = {**ds, "rows": [r for r in ds["rows"] if not (r["month"] == "2026-09" and r["source"] == "credit")]}
        with self._cov("2026-09"), mock.patch.object(expenses, "dataset", lambda: ds2):
            ins = I.insights(query=q(month="2026-10"))
        self.assertNotIn("2026-09", ins["baseline_months"])
        food = [c for c in ins["items"] if c["kind"] == "group_up" and c["group"] == "food"]
        self.assertEqual(food, [], food)                      # r2: «מזון: +460 ₪» from an average that lacked September's card rows
        g = next(g for g in ins["group_changes"] if g["group"]["id"] == "food")
        self.assertEqual(g["avg_months"], 2)

    def test_credit_share_months_exclude_open_past_months(self):
        ds = expenses.dataset()
        V.annotate(ds)
        with self._cov("2026-09"):
            self.assertFalse(V.credit_ok(ds, "2026-09", baseline=True))
            self.assertFalse(V.credit_ok(ds, "2026-09"))                         # a past month: open is never covered
        with self._cov("2026-12"):
            self.assertTrue(V.credit_ok(ds, "2026-12"))
            self.assertFalse(V.credit_ok(ds, "2026-12", baseline=True))

    def test_upcoming_month_never_uses_the_open_current_month_as_baseline(self):
        """GET /v1/expenses/insights accepts an upcoming month (2027-01): then the CURRENT month (2026-12, "open") is a history month and
        must not be a baseline month (only reachable this way: every other baseline month is already a past month)."""
        ds = expenses.dataset()
        V.annotate(ds)
        self.assertEqual(expenses._card_coverage("2026-12", ds), "open")
        self.assertNotIn("2026-12", I.baseline_months(ds, "2027-01", "credit_only"))
        self.assertNotIn("2026-12", I.baseline_months(ds, "2027-01", "all"))
        with mock.patch.object(expenses, "_card_coverage", lambda ym, ds, now=None: "complete"):
            self.assertIn("2026-12", I.baseline_months(ds, "2027-01", "credit_only"))     # control: complete -> it is a baseline month

    def test_upcoming_month_credit_share_excludes_the_open_current_month(self):
        ds = expenses.dataset()
        V.annotate(ds)
        seen = []
        real = I._checking_share

        def spy(ds_, months, *a, **k):
            if a[:1] == ("credit",) or k.get("source") == "credit":
                seen.append(set(months))
            return real(ds_, months, *a, **k)
        with mock.patch.object(I, "_checking_share", spy):
            I.insights(query=q(month="2027-01"))
        self.assertTrue(seen)
        self.assertTrue(all("2026-12" not in m for m in seen), seen)


# ------------------------------------------------------------------------------------------------ n3: update_rule and updated_ms
class UpdateRuleKeepsTimes(R2Base):
    def test_update_keeps_created_and_updated_ms(self):
        T0 = [1_765_000_000_000]
        with mock.patch.object(RS, "_now_ms", lambda: T0[0]):
            env = self.classify(ALI, "home.other", month="2026-11")
            rid = env["rule"]["rule_id"]
            T0[0] += 3_600_000
            st = RS.store()
            st.update_rule(rid, st.rules_version(), {"sub_key": "food.eating_out"})
        r = RS.store().rule(rid)
        self.assertEqual((r["sub_key"], r["created_ms"], r["updated_ms"]), ("food.eating_out", 1_765_000_000_000, 1_765_000_000_000))

    def test_update_via_api_keeps_the_rule_order_of_the_rollback_base(self):
        """Two rules of the same specificity: r3 orders by created_ms; the base (5e09b4a) by updated_ms. An update must not swap them."""
        T0 = [1_765_000_000_000]
        with mock.patch.object(RS, "_now_ms", lambda: T0[0]):
            st = RS.store()
            a = {"merchant_id": "m_00000000000a", "merchant_key": "a", "key_version": 1, "source": "credit", "account_id": None,
                 "scope": "merchant", "amount_min_ag": None, "amount_max_ag": None, "sub_key": "home.other", "note": None}
            _, _, ra = st.create_rule(a)
            T0[0] += 1000
            st.create_rule({**a, "merchant_id": "m_00000000000b", "merchant_key": "b"})
            T0[0] += 1000
            st.update_rule(ra["rule_id"], st.rules_version(), {"sub_key": "leisure.fun"})
        rules = st.rules()
        base_key = lambda r: (-r["updated_ms"], r["rule_id"])  # noqa: E731  (5e09b4a's last two sort fields)
        self.assertEqual([r["rule_id"] for r in sorted(rules, key=V._rule_sort_key)], [r["rule_id"] for r in sorted(rules, key=base_key)])

    def test_api_field_updated_still_present(self):
        env = self.classify(ALI, "home.other", month="2026-11")
        items = V.rules_list()["items"]
        self.assertLessEqual({"created", "updated"}, set(items[0]))
        self.assertEqual(items[0]["updated"], items[0]["created"])
        self.assertTrue(env["rule"]["rule_id"])
