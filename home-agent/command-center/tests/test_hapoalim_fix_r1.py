"""hapoalim-fix-r1 bug A: the server, not the model, decides "today" for a Hapoalim sync. Offline, no bank.

Scenario from 2026-12-06 06:15 IL: Hermes believed today was 11.11 and asked for 2.11–11.11; the archive had
only up to 1.11. The fix: any login fetches THROUGH TODAY and starts at the last archived day minus 3 days.
"""
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from tests.test_hapoalim import load_hapoalim

TZ = ZoneInfo("Asia/Jerusalem")


def ts(s):
    return datetime.fromisoformat(s).replace(tzinfo=TZ).timestamp()


class BugAServerToday(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.spool = root / "spool"
        self.out = root / "out"
        self.spool.mkdir()
        self.out.mkdir()
        self.hp = load_hapoalim(self.spool, self.out)
        self.hp.REPULL_DAYS = 3
        self.arch = sys.modules["hapoalim_archive"]
        self.clock = mock.patch("time.time", return_value=ts("2026-12-06T06:15:00"))
        self.clock.start()

    def tearDown(self):
        self.clock.stop()
        sys.modules.pop("approvals", None)
        self.tmp.cleanup()

    def seed(self, frm, to, day):
        self.arch.merge_sync(self.hp.ARCHIVE_DIR, [{
            "account": "99990001", "date": day, "amount": -10, "description": "seed", "identifier": "s1",
            "status": "completed", "processed_date": day}], range_from=frm, range_to=to, run_id="seed",
            now=ts("2026-11-01T10:05:00"))

    def test_0615_model_thinks_today_is_11_11(self):
        self.seed("2026-10-01", "2026-11-01", "2026-11-01")      # archive: up to 1.11 (as read_month showed)
        out = self.hp.propose_sync({"from": "2026-11-02", "to": "2026-11-11"})
        self.assertEqual(out["status"], "pending_approval")
        self.assertEqual(out["fetch_to"], "2026-12-06")          # through the REAL today
        self.assertEqual(out["fetch_from"], "2026-10-30")        # re-read the last 3 archived days (30.10-1.11)
        self.assertTrue(out["to_ignored"])
        self.assertEqual(out["server_today"], "2026-12-06")
        self.assertEqual(out["archive_through"], "2026-11-01")
        self.assertIn("עד היום 2026-12-06", out["text"])
        payload = self.hp._test_calls[0][1]
        self.assertEqual(payload["actions"][0], {"name": "checking_transactions", "from": "2026-10-30",
                                                 "to": "2026-12-06"})
        self.assertEqual(payload["server_today"], "2026-12-06")

    def test_dec1_reminder_style_sync_fills_november(self):
        with mock.patch("time.time", return_value=ts("2026-12-01T10:05:00")):
            self.seed("2026-09-01", "2026-10-31", "2026-10-20")
            out = self.hp.propose_sync({"to": "2026-11-01"})       # model believed today = 1.11
            self.assertEqual(out["status"], "pending_approval")
            self.assertEqual((out["fetch_from"], out["fetch_to"]), ("2026-10-29", "2026-12-01"))

    def test_empty_dates_cover_from_archive_end_to_today(self):
        self.seed("2026-08-01", "2026-09-30", "2026-09-30")
        out = self.hp.propose_sync({})
        self.assertEqual((out["fetch_from"], out["fetch_to"]), ("2026-09-28", "2026-12-06"))
        self.assertFalse(out["to_ignored"])

    def test_to_today_is_not_flagged(self):
        self.seed("2026-10-01", "2026-12-01", "2026-12-01")
        out = self.hp.propose_sync({"to": "2026-12-06"})
        self.assertEqual(out["fetch_to"], "2026-12-06")
        self.assertFalse(out["to_ignored"])

    def test_future_to_clamped_future_from_ignored(self):
        out = self.hp.propose_sync({"from": "2026-12-20", "to": "2026-12-31"})
        self.assertEqual(out["status"], "pending_approval")
        self.assertEqual(out["fetch_to"], "2026-12-06")
        self.assertTrue(any("ignored" in w for w in out["warnings"]))
        self.assertTrue(any("clamped" in w for w in out["warnings"]))

    def test_bad_format_still_rejected(self):
        self.assertEqual(self.hp.propose_sync({"to": "11.11"})["status"], "bad_request")
        self.assertEqual(self.hp.propose_sync({"from": "2026-11-20", "to": "2026-11-02"})["status"], "bad_request")

    def test_no_archive_default_45_days(self):
        out = self.hp.propose_sync({})
        self.assertEqual((out["fetch_from"], out["fetch_to"]), ("2026-10-22", "2026-12-06"))
        self.assertIsNone(out["archive_through"])

    def test_explicit_past_range_already_archived_is_covered_with_clock(self):
        self.seed("2026-09-01", "2026-11-01", "2026-10-10")
        out = self.hp.propose_sync({"from": "2026-10-01", "to": "2026-10-31"})
        self.assertEqual(out["status"], "COVERED")
        self.assertEqual(self.hp._test_calls, [])
        self.assertEqual(out["server_today"], "2026-12-06")
        self.assertEqual(out["archive_through"], "2026-11-01")
        self.assertIn("2026-12-06", out["text"])

    def test_overlap_zero(self):
        self.hp.SYNC_OVERLAP_DAYS = 0
        self.seed("2026-10-01", "2026-11-01", "2026-11-01")
        out = self.hp.propose_sync({})
        self.assertEqual(out["fetch_from"], "2026-11-02")

    def test_very_old_archive_clamped_to_library_cap(self):
        self.seed("2025-01-01", "2025-02-01", "2025-02-01")
        out = self.hp.propose_sync({})
        self.assertEqual(out["fetch_from"], "2025-12-07")       # today - 1y + 1d
        self.assertTrue(any("clamped" in w for w in out["warnings"]))

    def test_backfill_from_older_than_archive_kept(self):
        self.seed("2026-10-01", "2026-11-01", "2026-11-01")
        out = self.hp.propose_sync({"from": "2026-06-01"})
        self.assertEqual((out["fetch_from"], out["fetch_to"]), ("2026-06-01", "2026-12-06"))

    def test_reads_and_status_carry_server_clock(self):
        self.seed("2026-10-01", "2026-11-01", "2026-11-01")
        for res in (self.hp.status(), self.hp.read_month({"month": "2026-11"}),
                    self.hp.read_range({"from": "2026-11-01", "to": "2026-11-30"}), self.hp.coverage(),
                    self.hp.list_archive()):
            self.assertEqual(res["server_today"], "2026-12-06")
            self.assertEqual(res["server_tz"], "Asia/Jerusalem")
            self.assertTrue(res["server_now"].startswith("2026-12-06T06:15"))
        st = self.hp.status()
        self.assertEqual(st["archive_through"], "2026-11-01")
        self.assertIsNone(st["otp_wait"])

    def test_otp_wait_progress_never_carries_a_code(self):
        now = ts("2026-12-06T06:15:00")
        (self.spool / "otp-wait.json").write_text(json.dumps({
            "state": "awaiting", "run_id": "0123456789abcdef", "started_at": now - 20, "deadline_at": now + 220,
            "code": "975310", "otp": "975310"}))
        st = self.hp.status()
        self.assertEqual(st["otp_wait"]["state"], "awaiting")
        self.assertEqual(st["otp_wait"]["seconds_left"], 220)
        self.assertIn("ממתין לקוד", st["otp_wait"]["text"])
        self.assertNotIn("975310", json.dumps(st, ensure_ascii=False))

    def test_otp_wait_stale_or_bad_is_ignored(self):
        now = ts("2026-12-06T06:15:00")
        (self.spool / "otp-wait.json").write_text(json.dumps({"state": "awaiting", "started_at": now - 7200,
                                                              "deadline_at": now - 7000}))
        self.assertIsNone(self.hp.status()["otp_wait"])
        (self.spool / "otp-wait.json").write_text("{not json")
        self.assertIsNone(self.hp.status()["otp_wait"])
        (self.spool / "otp-wait.json").write_text(json.dumps({"state": "123456", "started_at": now}))
        self.assertIsNone(self.hp.status()["otp_wait"])

    def test_status_fields_allowlist_has_no_secret_names(self):
        for f in self.hp.STATUS_FIELDS:
            self.assertNotRegex(f.lower(), r"cookie_?value|password|token|^otp$|code$")


if __name__ == "__main__":
    unittest.main()
