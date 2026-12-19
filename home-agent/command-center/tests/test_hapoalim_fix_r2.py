"""hapoalim-fix-r2: the approval follows the HOST RUN (bug C: 2026-12-01 said "executed" while nothing reached the
archive), the run outcome with row counts in status, the Telegram relay liveness (relay_health), and review N1.
Offline, no bank, no Telegram."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from tests.test_hapoalim import load_hapoalim

TZ = ZoneInfo("Asia/Jerusalem")
RUN = "0123456789abcdef"


def ts(s):
    return datetime.fromisoformat(s).replace(tzinfo=TZ).timestamp()


def iso_utc(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.spool, self.out, self.otp = root / "spool", root / "out", root / "otp"
        for d in (self.spool, self.out, self.otp):
            d.mkdir()
        self.hp = load_hapoalim(self.spool, self.out)
        self.hp.RELAY_HEALTH_PATH = self.otp / "telegram-health.json"
        self.finished = []
        self.hp.approvals.finish_background = lambda ident, ok, text="": self.finished.append((ident, ok, text)) or True
        self.arch = sys.modules["hapoalim_archive"]
        self.now = ts("2026-12-06T07:40:00")
        self.clock = mock.patch("time.time", return_value=self.now)
        self.clock.start()

    def tearDown(self):
        self.clock.stop()
        sys.modules.pop("approvals", None)
        self.tmp.cleanup()

    def seed(self, frm, to):
        self.arch.merge_sync(self.hp.ARCHIVE_DIR, [{
            "account": "99990001", "date": to, "amount": -10, "description": "seed", "identifier": "s1",
            "status": "completed", "processed_date": to}], range_from=frm, range_to=to, run_id="seed",
            now=ts("2026-11-01T10:05:00"))

    def status_file(self, body):
        (self.spool / f"status-{RUN}.json").write_text(json.dumps(dict(body, runId=RUN)))


class ApprovalFollowsRun(Base):
    def test_register_is_background(self):
        seen = {}
        self.hp.approvals.register_action = lambda action, fn, background=False: seen.update(a=action, bg=background)
        self.hp.register_actions()
        self.assertEqual(seen, {"a": "hapoalim_sync", "bg": True})

    def test_execute_with_ident_starts_a_watcher(self):
        started = []
        with mock.patch.object(self.hp.threading, "Thread") as T:
            T.return_value.start = lambda: started.append(1)
            out = self.hp.execute_sync({"actions": [{"name": "checking_transactions"}]}, "appr01")
        self.assertTrue(out["queued"])
        self.assertEqual(T.call_args.kwargs["args"], ("appr01", out["run_id"]))
        self.assertEqual(started, [1])

    def test_execute_without_ident_is_unchanged(self):
        with mock.patch.object(self.hp.threading, "Thread") as T:
            self.hp.execute_sync({"actions": [{"name": "checking_transactions"}]})
        T.assert_not_called()

    def test_done_run_finishes_executed_with_counts(self):
        self.seed("2026-10-01", "2026-12-06")
        self.status_file({"status": "DONE", "transactionCount": 41,
                          "archive": {"ok": True, "new": 40, "updated": 1, "rowsIn": 41, "rowsKept": 41}})
        self.hp._watch_run("appr01", RUN, poll=0, sleep=lambda s: None)
        ident, ok, text = self.finished[0]
        self.assertTrue(ok)
        self.assertIn("41 תנועות", text)
        self.assertIn("40 חדשות", text)
        self.assertIn("2026-12-06", text)

    def test_dec1_shape_otp_timeout_is_failed_not_executed(self):
        """2026-12-01 10:03: approval 'executed', the run never logged in (no SMS through the relay)."""
        self.status_file({"status": "OTP_TIMEOUT", "stage": "otp-requested", "stopForToday": True})
        self.hp._watch_run("appr01", RUN, poll=0, sleep=lambda s: None)
        ident, ok, text = self.finished[0]
        self.assertFalse(ok)
        self.assertIn("OTP_TIMEOUT", text)
        self.assertIn("relay", text)

    def test_archive_failure_is_failed_with_reason_counts_and_step(self):
        self.status_file({"status": "ARCHIVE_WRITE_FAILED", "archive": {"ok": False, "reason": "write_failed"},
                          "archiveError": {"type": "PermissionError", "errno": "EACCES", "step": "month"}})
        self.hp._watch_run("appr01", RUN, poll=0, sleep=lambda s: None)
        _, ok, text = self.finished[0]
        self.assertFalse(ok)
        self.assertIn("PermissionError/EACCES", text)
        self.assertIn("month", text)

    def test_incomplete_archive_shows_rows_in_and_kept(self):
        self.status_file({"status": "ARCHIVE_INCOMPLETE", "archive": {"ok": False, "reason": "rows_dropped",
                                                                     "rowsIn": 10, "rowsKept": 9}})
        self.hp._watch_run("appr01", RUN, poll=0, sleep=lambda s: None)
        _, ok, text = self.finished[0]
        self.assertFalse(ok)
        self.assertIn("שורות מהבנק: 10, נשמרו: 9", text)

    def test_no_status_in_time_is_failed(self):
        t = [0.0]
        self.hp._watch_run("appr01", RUN, poll=1, max_s=3, sleep=lambda s: t.__setitem__(0, t[0] + s),
                           clock=lambda: t[0])
        _, ok, text = self.finished[0]
        self.assertFalse(ok)
        self.assertIn("journalctl", text)

    def test_status_shows_real_outcome(self):
        (self.spool / "last-status.json").write_text(json.dumps({
            "status": "ARCHIVE_INCOMPLETE", "runId": RUN,
            "archive": {"ok": False, "reason": "coverage_not_updated", "rowsIn": 5, "rowsKept": 5}}))
        st = self.hp.status()
        self.assertFalse(st["last_run_ok"])
        self.assertIn("הכיסוי לא עודכן", st["last_run_text"])
        self.assertEqual(st["last_run"]["archive"]["reason"], "coverage_not_updated")
        self.assertIn("error_text", st)

    def test_status_fields_never_carry_paths_or_text(self):
        for k in ("archive", "archiveError", "csvError", "archiveRowsIn"):
            self.assertIn(k, self.hp.STATUS_FIELDS)
        for bad in ("archiveErrorMessage", "error_message", "path"):
            self.assertNotIn(bad, self.hp.STATUS_FIELDS)


class RelayHealth(Base):
    def health(self, **over):
        rec = {"v": 1, "writer": "otp-relay", "heartbeat_at": iso_utc(self.now - 30), "interval_s": 60,
               "telegram": {"state": "connected", "error_code": None, "updated_at": "2026-12-06T01:00:00Z"},
               "last_inbound_at": iso_utc(self.now - 600), "last_relay_at": None}
        rec.update(over)
        self.hp.RELAY_HEALTH_PATH.write_text(json.dumps(rec))

    def test_missing_file_is_unknown(self):
        self.assertEqual(self.hp.relay_health()["verdict"], "unknown")

    def test_ok(self):
        self.health()
        h = self.hp.relay_health()
        self.assertEqual((h["verdict"], h["heartbeat_age_s"], h["last_inbound_age_s"]), ("ok", 30, 600))

    def test_stale_heartbeat_means_gateway_dead_or_hung(self):
        self.health(heartbeat_at=iso_utc(self.now - 400))
        self.assertEqual(self.hp.relay_health()["verdict"], "stale")

    def test_fatal_adapter_while_process_alive(self):
        """2026-12-06 shape: agent.log alive, Telegram adapter fatal after network WARNINGs."""
        self.health(telegram={"state": "fatal", "error_code": "telegram_network_error"})
        h = self.hp.relay_health()
        self.assertEqual(h["verdict"], "telegram_down")
        self.assertEqual(h["telegram_error_code"], "telegram_network_error")

    def test_proposal_warns_when_relay_is_down(self):
        self.seed("2026-10-01", "2026-11-01")
        self.health(telegram={"state": "retrying"})
        out = self.hp.propose_sync({})
        self.assertEqual(out["status"], "pending_approval")
        self.assertEqual(out["relay_health"], "telegram_down")
        self.assertIn("⚠️", out["text"])

    def test_proposal_quiet_when_ok(self):
        self.seed("2026-10-01", "2026-11-01")
        self.health()
        out = self.hp.propose_sync({})
        self.assertNotIn("⚠️", out["text"])
        self.assertEqual(out["relay_health"], "ok")

    def test_status_has_relay_health(self):
        self.health()
        self.assertEqual(self.hp.status()["relay_health"]["verdict"], "ok")


class ReviewN1(Base):
    def test_past_to_alone_is_never_covered(self):
        self.seed("2026-10-01", "2026-11-11")
        out = self.hp.propose_sync({"to": "2026-11-11"})             # the bug-A shape: stale "today"
        self.assertEqual(out["status"], "pending_approval")
        self.assertEqual(out["fetch_to"], "2026-12-06")
        self.assertTrue(out["to_ignored"])

    def test_explicit_archived_range_is_covered_and_says_newer_may_exist(self):
        self.seed("2026-10-01", "2026-11-11")
        out = self.hp.propose_sync({"from": "2026-11-02", "to": "2026-11-11"})
        self.assertEqual(out["status"], "COVERED")
        self.assertTrue(out["newer_data_possible"])
        self.assertEqual(out["server_today"], "2026-12-06")
        self.assertIn("hapoalim_sync בלי תאריכים", out["text"])


if __name__ == "__main__":
    unittest.main()
