"""0021 expenses read-only endpoints on synthetic archives: totals, double-count exclusion, dedupe (archive keys are
truth), pending, missing and upcoming months, switches, status, privacy (nothing identifying reaches the browser),
read-only behaviour and the exact callback-token allowlist over the real CC HTTP handler."""
import http.client
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import shopping_helpers  # noqa: F401,E402  (fake database for importing api)
from command_center import api, cal, expenses, hapoalim  # noqa: E402
from command_center.router import HTTPResult  # noqa: E402
import expenses_fixtures as fx  # noqa: E402

CB = "cb-" + "y" * 30


def q(**kw):
    return {k: [str(v)] for k, v in kw.items()}


class Base(unittest.TestCase):
    build_kw = {}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paths = fx.build(self.root, **self.build_kw)
        self.cfg = self.root / "expenses.json"
        env = {k: v for k, v in os.environ.items() if not k.startswith("EXPENSES_")}
        self.rules_tmp = tempfile.TemporaryDirectory()   # 0028: the rules store, OUTSIDE the archive tree (read-only / privacy scans)
        self.addCleanup(self.rules_tmp.cleanup)
        env["EXPENSES_RULES_DB"] = str(Path(self.rules_tmp.name) / "expenses-rules.sqlite3")
        self.patches = [
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(hapoalim, "ARCHIVE_DIR", self.paths["hap_archive"]),
            mock.patch.object(hapoalim, "SPOOL_DIR", self.paths["hap_spool"]),
            mock.patch.object(cal, "ARCHIVE_DIR", self.paths["cal_archive"]),
            mock.patch.object(cal, "SPOOL_DIR", self.paths["cal_spool"]),
            mock.patch.object(expenses, "CONFIG_PATH", self.cfg),
            mock.patch.object(expenses, "_now", lambda: fx.NOW),
            mock.patch.object(hapoalim, "time", mock.Mock(time=lambda: fx.NOW)),
            mock.patch.object(cal, "time", mock.Mock(time=lambda: fx.NOW)),
        ]
        for p in self.patches:
            p.start()
        expenses._cache.update(sig=None, data=None)
        expenses._cfg_cache.update(sig=None, cfg={})

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def month_entry(self, data, ym):
        return next(e for e in data["months"] if e["month"] == ym)

    def set_cfg(self, **kw):
        self.cfg.write_text(json.dumps(kw), encoding="utf-8")
        st = self.cfg.stat()
        os.utime(self.cfg, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))


class Totals(Base):
    def test_august_totals_and_double_count(self):
        d = expenses.summary(query=q(months=12))
        aug = self.month_entry(d, "2026-08")
        self.assertEqual(aug["by_source"], {"checking": 4501.55, "credit": 1510.6})
        self.assertEqual(aug["card_not_itemized"], 512.3)
        self.assertEqual(aug["total_ils"], 6524.45)
        self.assertEqual(aug["income"], 15000.0)
        self.assertEqual(aug["transfers_excluded"], 1000.0)
        self.assertEqual(aug["settlements_excluded"], 1510.6)     # the two Cal statement debits are not counted twice
        self.assertFalse(aug["upcoming"])

    def test_match_levels(self):
        m = expenses.dataset()["match"]
        # cal-main has two cards debited as ONE checking line (account level); cal-2 is card level.
        self.assertEqual(m["settlements_matched"], 6)
        self.assertEqual(m["unmatched_groups"], 0)
        self.assertEqual(m["settlements_unmatched_near_cal"], 0)
        self.assertEqual(m["card_not_itemized"], len(fx.CHECK_MONTHS))
        self.assertEqual(m["future_groups"], 3)                  # Nov statements are not debited yet

    def test_series_shape(self):
        d = expenses.summary(query=q(months=12))
        self.assertEqual([e["month"] for e in d["months"]][-1], "2026-10")
        self.assertEqual(len(d["months"]), 12)
        for e in d["months"]:
            self.assertEqual(set(e["by_source"]), {"checking", "credit"})
            self.assertAlmostEqual(e["total_ils"], round(e["by_source"]["checking"] + e["by_source"]["credit"]
                                                         + e["card_not_itemized"], 2), places=2)
        self.assertEqual(d["current_month"], "2026-10")
        self.assertEqual(d["cal_month"], "charge")

    def test_months_param(self):
        self.assertEqual(len(expenses.summary(query=q(months=3))["months"]), 3)
        for bad in ("0", "25", "x", "-1"):
            with self.assertRaises(HTTPResult) as cm:
                expenses.summary(query=q(months=bad))
            self.assertEqual(cm.exception.status, 400)


class Dedupe(Base):
    def test_25_identical_rows_are_25_transactions(self):
        t = expenses.transactions(query=q(month="2026-05", source="checking", limit=200))
        fees = [i for i in t["items"] if i["amount"] == 2.5]
        self.assertEqual(len(fees), 25)
        self.assertEqual(len({i["id"] for i in fees}), 25)       # distinct archive keys -> distinct ids
        may = self.month_entry(expenses.summary(query=q(months=12)), "2026-05")
        self.assertEqual(may["by_source"]["checking"], round(4501.55 + 25 * 2.5, 2))

    def test_superseded_never_counted(self):
        t = expenses.transactions(query=q(month="2026-10", source="checking", limit=200))
        self.assertFalse([i for i in t["items"] if i["amount"] == 77.77])


class Pending(Base):
    def test_pending_out_of_totals_but_listed(self):
        d = expenses.summary(query=q(months=12))
        octo = self.month_entry(d, "2026-10")
        self.assertEqual(octo["pending"], {"count": 2, "ils": round(99.99 + 66.6, 2)})
        t = expenses.transactions(query=q(month="2026-10", limit=200))
        pend = [i for i in t["items"] if i["status"] == "pending"]
        self.assertEqual(len(pend), 2)
        self.assertTrue(all(i["excluded_from_total"] for i in pend))
        self.assertEqual(octo["by_source"]["checking"], 4501.55)


class Months(Base):
    def test_missing_month_has_coverage_none(self):
        d = expenses.summary(query=q(months=12))
        mar = self.month_entry(d, "2026-03")
        self.assertEqual(mar["coverage"]["checking"], "none")
        self.assertEqual(mar["total_ils"], 0.0)
        self.assertEqual(self.month_entry(d, "2026-02")["coverage"]["checking"], "complete")
        self.assertEqual(self.month_entry(d, "2026-10")["coverage"]["checking"], "partial")   # synced to the 24th
        st = expenses.status()
        chk = [a for a in st["accounts"] if a["source"] == "checking"][0]
        self.assertEqual(chk["missing_months"], ["2026-03"])

    def test_upcoming_billing_month(self):
        d = expenses.summary(query=q(months=12))
        self.assertNotIn("2026-11", [e["month"] for e in d["months"]])
        self.assertEqual([e["month"] for e in d["upcoming"]], ["2026-11"])
        nov = d["upcoming"][0]
        self.assertTrue(nov["upcoming"])
        self.assertEqual(nov["coverage"]["credit"], "upcoming")
        self.assertEqual(nov["by_source"]["checking"], 0.0)
        self.assertEqual(nov["by_source"]["credit"], round(530.4 + 250 + 530.4, 2))
        self.assertEqual(expenses.status()["upcoming_billing_months"], ["2026-11"])
        self.assertTrue(expenses.month(query=q(month="2026-11"))["upcoming"])

    def test_card_coverage_badges(self):
        d = expenses.summary(query=q(months=12))
        self.assertEqual(self.month_entry(d, "2026-08")["coverage"]["credit"], "complete")
        self.assertEqual(self.month_entry(d, "2026-10")["coverage"]["credit"], "open")
        self.assertEqual(self.month_entry(d, "2026-06")["coverage"]["credit"], "none")

    def test_avg_excludes_upcoming_and_current(self):
        d = expenses.summary(query=q(months=12))
        self.assertEqual(d["avg_months"], 6)


class Unmatched(Base):
    build_kw = {"unmatched_oct": True}

    def test_unmatched_cal_settlement_not_double_counted(self):
        m = expenses.dataset()["match"]
        self.assertEqual(m["settlements_unmatched_near_cal"], 1)
        self.assertEqual(m["unmatched_groups"], 2)                # both cal-main card groups of October
        octo = self.month_entry(expenses.summary(query=q(months=12)), "2026-10")
        # 0028 (B1-r6 ledger replaces the 20% fallback): the odd Cal debit is still not counted as a row, but what it paid
        # ABOVE the itemized rows is counted once as a cards_unitemized.cal_delta system row (money never disappears).
        self.assertEqual(octo["card_not_itemized"], 590.33)      # Isracard 512.30 + Cal gap 78.03
        notes = expenses.month(query=q(month="2026-10"))["notes"]
        self.assertEqual([(n["code"], n["total_ils"]) for n in notes], [("cal_delta", 78.03)])
        self.assertEqual(octo["by_source"]["credit"], 1510.6)


class Switches(Base):
    def test_cal_month_purchase_moves_rows(self):
        charge = self.month_entry(expenses.summary(query=q(months=12)), "2026-07")["by_source"]["credit"]
        self.assertEqual(charge, 0.0)
        self.set_cfg(cal_month="purchase")
        d = expenses.summary(query=q(months=12))
        self.assertEqual(d["cal_month"], "purchase")
        self.assertGreater(self.month_entry(d, "2026-07")["by_source"]["credit"], 0)
        with mock.patch.dict(os.environ, {"EXPENSES_CAL_MONTH": "charge"}):
            self.assertEqual(expenses.summary(query=q(months=12))["cal_month"], "charge")   # env wins

    def test_hide_merchants(self):
        os.environ["EXPENSES_SHOW_MERCHANTS"] = "0"
        try:
            out = json.dumps([expenses.transactions(query=q(month="2026-09", limit=200)),
                              expenses.month(query=q(month="2026-09")), expenses.summary(query=q(months=12)),
                              expenses.status()], ensure_ascii=False)
        finally:
            del os.environ["EXPENSES_SHOW_MERCHANTS"]
        for name in ("סופר הדמיה", "מסעדת דמה", "חברת החשמל", "שכר דירה", "סטרימינג", "ישראכרט", "רהיטים"):
            self.assertNotIn(name, out)
        self.assertIn("מסעדות", out)       # categories stay
        t = expenses.transactions(query=q(month="2026-09", limit=5))
        self.assertTrue(all(i["merchant"] for i in t["items"]))
        self.assertTrue(json.loads(out)[1]["merchants_hidden"])

    def test_disabled(self):
        self.set_cfg(enabled=False)
        for fn, qq in ((expenses.summary, q()), (expenses.status, None), (expenses.month, q(month="2026-09"))):
            with self.assertRaises(HTTPResult) as cm:
                fn(query=qq) if qq is not None else fn()
            self.assertEqual(cm.exception.data, {"error": "expenses_disabled"})

    def test_defaults_ben_2026_10_26(self):
        s = expenses.settings()
        self.assertEqual((s["enabled"], s["show_merchants"], s["cal_month"]), (True, True, "charge"))
        self.assertEqual(expenses.DEFAULT_LABELS, {"hapoalim-1": "עו״ש", "cal-2": "כאל 2"})
        aug = self.month_entry(expenses.summary(query=q(months=12)), "2026-08")
        self.assertGreater(aug["card_not_itemized"], 0)                       # counted in total_ils
        self.assertEqual(aug["total_ils"], round(aug["by_source"]["checking"] + aug["by_source"]["credit"]
                                                 + aug["card_not_itemized"], 2))

    def test_default_labels_win_over_registry(self):
        reg = self.paths["cal_spool"] / "accounts.json"
        data = json.loads(reg.read_text(encoding="utf-8"))
        for a in data["accounts"]:
            a["label"] = {"cal-main": "Cal", "cal-2": "Cal second"}[a["id"]]
        reg.write_text(json.dumps(data), encoding="utf-8")
        labels = {a["account_id"]: a["account_label"] for a in expenses.summary(query=q(months=1))["accounts"]}
        self.assertEqual(labels, {"hapoalim-1": "עו״ש", "cal-main": "כאל", "cal-2": "כאל 2"})
        st = {a["account_id"]: a["account_label"] for a in expenses.status()["accounts"]}
        self.assertEqual(st, labels)
        t = expenses.transactions(query=q(month="2026-09", limit=200))["items"]
        self.assertEqual({i["account_label"] for i in t}, {"עו״ש", "כאל", "כאל 2"})

    def test_label_sanitizer_drops_trailing_number_groups(self):
        # r3.4 (CONTRACT-ANSWERS א.1, Ben 09:40): the 0021.1 «keep a trailing last-4» exception is gone. Fake digits only.
        want = {"כאל 0000": "כאל", "כאל 1111": "כאל", "עו״ש 0000": "עו״ש", "Cal card 1111": "Cal card",
                "כאל 11110": "כאל", "כאל 0000 1111": "כאל", "1111": "—", "0000 כאל": "… כאל",
                "כאל 111": "כאל", "כאל 2 1111": "כאל 2", "כאל1111": "כאל", "כאל 1111 ": "כאל", "עו״ש 123456": "עו״ש"}
        for v, w in want.items():
            self.assertEqual(expenses._mask_label(v), w, v)
            self.assertFalse(re.search(r"\d{3,}", expenses._mask_label(v)), v)
        self.assertEqual(expenses._mask("כאל 0000"), "כאל …")                       # merchants unchanged

    def test_label_truncation_never_leaks_part_of_a_long_number(self):
        # fake digits only. Clean first, then cut to 40: a cut can never expose a digit run.
        run16 = "0000111100001111"
        p36 = ("כאל " + "x" * 40)[:35] + " "
        long_lab = p36 + run16
        out = expenses._mask_label(long_lab)[:expenses.LABEL_MAX]
        self.assertEqual(out, p36.strip())
        self.assertFalse(re.search(r"\d", out))
        for v, want in {"כאל " + run16: "כאל", run16: "—", "כאל " + run16 + " 0000": "כאל",
                        p36[:-1] + " 0000": p36[:-1].strip(), p36 + " 0000": p36.strip()}.items():
            got = expenses._mask_label(v)[:expenses.LABEL_MAX]
            self.assertEqual(got, want, v)
            self.assertLessEqual(len(got), expenses.LABEL_MAX)
        self.set_cfg(labels={"cal-main": long_lab, "cal-2": "כאל " + run16, "hapoalim-1": "x" * 39 + run16})
        st = {a["account_id"]: a["account_label"] for a in expenses.status()["accounts"]}
        self.assertEqual(st["cal-main"], p36.strip())
        self.assertEqual(st["cal-2"], "כאל")
        for v in st.values():
            self.assertFalse(re.search(r"\d{3,}", v), v)
            self.assertFalse(re.search(r"\d$", v), v)
            self.assertLessEqual(len(v), 40)

    def test_file_labels_lose_last4_and_swap_live(self):
        self.set_cfg(labels={"cal-main": "כאל ראשי 0000", "cal-2": "כאל 1111", "hapoalim-1": "עו״ש 123456"})
        lab = {a["account_id"]: a["account_label"] for a in expenses.summary(query=q(months=1))["accounts"]}
        self.assertEqual(lab, {"hapoalim-1": "עו״ש", "cal-main": "כאל ראשי", "cal-2": "כאל"})
        st = {a["account_id"]: a["account_label"] for a in expenses.status()["accounts"]}
        self.assertEqual(st, lab)
        self.set_cfg(labels={"cal-main": "כאל 1111", "cal-2": "כאל B 0000"})          # swap: next request, no restart
        lab = {a["account_id"]: a["account_label"] for a in expenses.status()["accounts"]}
        self.assertEqual(lab, {"hapoalim-1": "עו״ש", "cal-main": "כאל", "cal-2": "כאל B"})
        t = expenses.transactions(query=q(month="2026-09", limit=200))["items"]
        self.assertEqual({i["account_label"] for i in t}, {"עו״ש", "כאל", "כאל B"})
        for i in t:
            self.assertFalse(re.search(r"\d$", i["account_label"]))

    def test_registry_label_digits_dropped(self):
        reg = self.paths["cal_spool"] / "accounts.json"
        data = json.loads(reg.read_text(encoding="utf-8"))
        for a in data["accounts"]:
            if a["id"] == "cal-main":
                a["label"] = "Cal 0000"
        reg.write_text(json.dumps(data), encoding="utf-8")
        lab = {a["account_id"]: a["account_label"] for a in expenses.status()["accounts"]}
        self.assertEqual(lab["cal-main"], "Cal")

    def test_labels_override_masked(self):
        self.set_cfg(labels={"hapoalim-1": "עו״ש 12345", "cal-2": "כאל של דנה"})
        accts = expenses.summary(query=q(months=1))["accounts"]
        self.assertEqual(accts[0]["account_label"], "עו״ש")
        self.assertEqual(accts[-1]["account_label"], "כאל של דנה")


class MonthDetail(Base):
    def test_detail(self):
        d = expenses.month(query=q(month="2026-09"))
        self.assertEqual(d["total_ils"], 6524.45)
        self.assertTrue(d["categories"]["available"])
        names = [c["name"] for c in d["categories"]["items"]]
        self.assertIn("לא מסווג", names)              # r3.4 (Ben 08:23): «לא מסווג», no system «שונות»; taxonomy groups
        self.assertIn("מזון ואוכל בחוץ", names)
        self.assertEqual(d["top_merchants"][0]["merchant"], "שכר דירה")
        self.assertEqual({a["account_id"] for a in d["by_account"]}, {"hapoalim-1", "cal-main", "cal-2"})
        rec = {r["merchant"] for r in d["recurring"]}
        self.assertIn("חברת החשמל לישראל", rec)
        self.assertNotIn("סטרימינג בדוי", rec)                   # only Aug..Oct, < 3 of the last 4 months
        inst = d["installments"]
        self.assertEqual([(i["n"], i["of"], i["remaining_months"]) for i in inst], [(2, 3, 1)])
        self.assertEqual(d["delta_prev_pct"], 0.0)

    def test_anomalies_ignore_late_card_archive(self):
        # Cal starts in Aug while checking goes back a year: card categories must not look like a 400% spike
        for ym in ("2026-09", "2026-10"):
            self.assertEqual(expenses.month(query=q(month=ym))["anomalies"], [], ym)

    def test_anomalies_detect_real_spike(self):
        def row(ym, amt, cat="מסעדות", src="credit"):   # r1: grouped by the taxonomy category (r["cat"]), not the raw sector
            return {"month": ym, "source": src, "category": cat, "ils": True, "status": "completed",
                    "kind": "spend", "amount": -amt, "cat": "food.eating_out" if cat else "other.uncategorized"}
        rows = [row("2026-07", 200), row("2026-08", 220), row("2026-09", 180), row("2026-10", 600),
                row("2026-04", 50, None, "checking"), row("2026-10", 55, None, "checking")]
        a = expenses._anomalies({"rows": rows}, "2026-10")
        self.assertEqual([(x["name"], x["avg"], x["avg_months"]) for x in a], [("מזון ואוכל בחוץ", 200.0, 3)])

    def test_merchant_digits_stripped(self):
        t = expenses.transactions(query=q(month="2026-09", source="credit", limit=200))
        self.assertIn("סופר הדמיה", {i["merchant"] for i in t["items"]})
        self.assertIn("מסעדת דמה", {i["merchant"] for i in t["items"]})

    def test_bad_month(self):
        for fn in (expenses.month, expenses.transactions):
            with self.assertRaises(HTTPResult) as cm:
                fn(query=q(month="2026-13"))
            self.assertEqual(cm.exception.status, 400)


class Pagination(Base):
    def test_cursor(self):
        a = expenses.transactions(query=q(month="2026-05", limit=10))
        self.assertEqual(a["total"], 30)
        self.assertEqual(a["next_cursor"], "o10")
        ids = [i["id"] for i in a["items"]]
        while a["next_cursor"]:
            a = expenses.transactions(query=q(month="2026-05", limit=10, cursor=a["next_cursor"]))
            ids += [i["id"] for i in a["items"]]
        self.assertEqual(len(ids), 30)
        self.assertEqual(len(set(ids)), 30)
        for bad in ({"limit": "0"}, {"limit": "201"}, {"cursor": "abc"}, {"source": "cash"}):
            with self.assertRaises(HTTPResult):
                expenses.transactions(query=q(month="2026-05", **bad))

    def test_sources(self):
        c = expenses.transactions(query=q(month="2026-09", source="credit", limit=200))
        self.assertTrue(c["items"] and all(i["source"] == "credit" and i["card_label"] for i in c["items"]))
        kinds = {i["kind"] for i in expenses.transactions(query=q(month="2026-09", source="checking", limit=200))["items"]}
        self.assertEqual(kinds, {"income", "spend", "transfer", "card_not_itemized", "card_settlement_matched"})


class Status(Base):
    def test_status(self):
        st = expenses.status()
        by = {a["account_id"]: a for a in st["accounts"]}
        self.assertEqual(set(by), {"hapoalim-1", "cal-main", "cal-2"})
        self.assertEqual(by["hapoalim-1"]["last_fetch_status"], "ok")
        self.assertEqual(by["hapoalim-1"]["documents_count"], 11 * 5 + 3 * 2 + 25)   # superseded + pending excluded
        self.assertEqual(by["cal-main"]["last_fetch_status"], "error")
        self.assertIsNone(by["cal-2"]["last_fetch_status"])
        self.assertEqual(by["cal-main"]["account_label"], "כאל ראשי")
        self.assertEqual([c["card_label"] for c in by["cal-main"]["cards"]], ["כרטיס 1", "כרטיס 2"])
        self.assertTrue(by["hapoalim-1"]["last_fetch_at"].startswith("2026-10-24T"))

    def test_running(self):
        (self.paths["cal_spool"] / "running.json").write_text(json.dumps(
            {"run_id": "a" * 16, "requested_at": fx.NOW - 60, "account": "cal-2"}))
        by = {a["account_id"]: a for a in expenses.status()["accounts"]}
        self.assertEqual(by["cal-2"]["last_fetch_status"], "running")
        self.assertEqual(by["cal-main"]["last_fetch_status"], "error")


class MissingSources(unittest.TestCase):
    def run_with(self, **kw):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        paths = fx.build(Path(tmp.name), **kw)
        ps = [mock.patch.object(hapoalim, "ARCHIVE_DIR", paths["hap_archive"]),
              mock.patch.object(hapoalim, "SPOOL_DIR", paths["hap_spool"]),
              mock.patch.object(cal, "ARCHIVE_DIR", paths["cal_archive"]),
              mock.patch.object(cal, "SPOOL_DIR", paths["cal_spool"]),
              mock.patch.object(expenses, "CONFIG_PATH", Path(tmp.name) / "none.json"),
              mock.patch.object(expenses, "_now", lambda: fx.NOW),
              mock.patch.dict(os.environ, {"EXPENSES_RULES_DB": str(Path(tmp.name) / "rules" / "r.sqlite3")})]   # 0028
        for p in ps:
            p.start()
            self.addCleanup(p.stop)
        expenses._cache.update(sig=None, data=None)

    def test_no_archives(self):
        self.run_with(with_cal=False, with_checking=False)
        with self.assertRaises(HTTPResult) as cm:
            expenses.summary(query=q())
        self.assertEqual(cm.exception.data, {"error": "archive_unavailable"})
        self.assertEqual(expenses.status()["accounts"][0]["documents_count"], 0)

    def test_checking_only(self):
        self.run_with(with_cal=False)
        d = expenses.summary(query=q(months=12))
        aug = next(e for e in d["months"] if e["month"] == "2026-08")
        self.assertEqual(aug["by_source"]["credit"], 0.0)
        # without itemized Cal the Cal debits are card-company debits -> counted once as card_not_itemized
        self.assertEqual(aug["card_not_itemized"], round(512.3 + fx.group_net("cal-main", "2026-08")
                                                         + fx.group_net("cal-2", "2026-08"), 2))
        self.assertEqual(aug["coverage"]["credit"], "none")


OPAQUE_ID = re.compile(r"(?<![0-9A-Za-z_])(?:[msra]_[0-9a-f]{12}|tx_(?:cal_)?[0-9a-f]{16})(?![0-9A-Za-z_])")


def scrub_ids(text):
    """0028 r2 N1: drop the opaque salted ids (m_/s_/r_/a_ + 12 hex, tx_[cal_] + 16 hex) and nothing else."""
    return OPAQUE_ID.sub("<id>", text)


class Privacy(Base):
    def everything(self):
        outs = [expenses.summary(query=q(months=24)), expenses.status()]
        for ym in fx.CHECK_MONTHS + ["2026-03", "2026-11"]:
            outs.append(expenses.month(query=q(month=ym)))
            outs.append(expenses.transactions(query=q(month=ym, limit=200)))
        return json.dumps(outs, ensure_ascii=False)

    def test_n1_scrub_ids_is_exact(self):
        """r2 N1: a fixture digit run inside an opaque id is not a leak; the same run anywhere else still is."""
        run = "77210"
        self.assertNotIn(run, scrub_ids(f'{{"series_id": "s_ab{run}cdef0", "merchant_id": "m_0{run}abcdef", "id": "tx_cal_0123{run}456789a"}}'))
        for leak in (f'"desc": "x {run}"', f'"s_ab{run}cdef01"', f'"s_ab{run}"', f'"note": "{run}"', f'm_ab{run}cdef0x'):
            self.assertIn(run, scrub_ids(leak), leak)

    def test_no_identifiers_reach_the_browser(self):
        raw = self.everything()
        out = scrub_ids(raw)    # r2 N1: every check below (5+ digit runs AND the 4-digit card ends) runs on the id-free text
        fixture = fx.all_fixture_text(self.root)
        ident = fx.identifier_text(self.root)       # account, reference, balance, card, identifier, key, memo cells
        runs = set(re.findall(r"\d{5,}", ident))
        self.assertTrue(runs)
        # 0028 r2 (איפכא N1): opaque ids are salted HMAC hex (random salt per store) and may contain any digit run by chance;
        # they are removed (exact formats only) before the search, so the check is deterministic and still catches a real leak.
        leaked = sorted(r for r in runs if r in out)
        self.assertEqual(leaked, [], "fixture digit runs >= 5 found in output")
        for s in [fx.ACCOUNT, fx.BALANCE, fx.MEMO, "5551999", "4321", "8642", "9753", "6420", "k2:", "c1:",
                  "hapoalim-4321", "cal-card-", "dedupe", "reference", "balance", "memo", "identifier"]:
            self.assertNotIn(s, out, s)
        keys = set(re.findall(r"[kc][12]:\d{4}:([0-9a-f]{32})", fixture))
        self.assertTrue(keys)
        self.assertFalse([k for k in keys if k in raw])

    def test_read_only(self):
        def snap():
            return {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in self.root.rglob("*")}
        before = snap()
        self.everything()
        self.assertEqual(before, snap())

    def test_cache_by_mtime(self):
        expenses.summary(query=q(months=1))
        with mock.patch.object(expenses, "_build", side_effect=AssertionError("rebuilt")):
            expenses.summary(query=q(months=1))           # unchanged files -> cached
        p = self.paths["hap_archive"] / "hapoalim-4321-2026-10.csv"
        st = p.stat()
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        with mock.patch.object(expenses, "_build", wraps=expenses._build) as b:
            expenses.summary(query=q(months=1))
            self.assertEqual(b.call_count, 1)

    def test_source_has_no_writes(self):
        src = Path(expenses.__file__).read_text(encoding="utf-8")
        for bad in ("write_text", "open(", ".unlink", "os.replace", "mkdir", "ArchiveLock", "merge_sync",
                    "propose_sync", "approvals."):
            self.assertNotIn(bad, src, bad)


class Http(Base):
    def setUp(self):
        super().setUp()
        self.p2 = [mock.patch.object(api, "CALLBACK_TOKEN", CB), mock.patch.object(api, "TOKEN", "full-test-token")]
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

    def call(self, method, path, auth="cb"):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        h = {"X-Command-Center-Callback": CB} if auth == "cb" else ({"Authorization": "Bearer full-test-token"}
                                                                     if auth == "full" else {})
        c.request(method, path, body=b"{}" if method == "POST" else None, headers=h)
        r = c.getresponse()
        out = (r.status, json.loads(r.read() or b"null"), r.getheader("Cache-Control"))
        c.close()
        return out

    def test_callback_token_exact_routes(self):
        for p in ("/v1/expenses/summary", "/v1/expenses/summary?months=6", "/v1/expenses/month?month=2026-09",
                  "/v1/expenses/transactions?month=2026-09&limit=5", "/v1/expenses/status"):
            st, j, cc = self.call("GET", p)
            self.assertEqual(st, 200, (p, j))
            self.assertEqual(cc, "no-store")
        for m, p in (("GET", "/v1/expenses/summaryx"), ("GET", "/v1/expenses"), ("GET", "/v1/expenses/"),
                     ("POST", "/v1/expenses/summary"), ("GET", "/v1/hapoalim/read-range"),
                     ("GET", "/v1/cal/status"), ("GET", "/v1/expenses/status/x")):
            self.assertEqual(self.call(m, p)[0], 401, (m, p))
        self.assertEqual(self.call("GET", "/v1/expenses/summary", auth="none")[0], 401)
        self.assertEqual(self.call("GET", "/v1/expenses/summary", auth="full")[0], 200)

    def test_400_passthrough(self):
        st, j, _ = self.call("GET", "/v1/expenses/month?month=bad")
        self.assertEqual(st, 400)
        self.assertEqual(j["error"], "bad_request")


if __name__ == "__main__":
    unittest.main()
