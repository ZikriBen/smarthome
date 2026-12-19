"""hapoalim-fix-r3 (r2 review): N5 a CC restart mid-run re-attaches the watcher instead of failing a card whose host run
continues; N4 relay_health copies only Hermes's lowercase state words; N2 pending undated rows shown as benign.
Offline, no bank, no Telegram; synthetic ids."""
import json
import threading
import time
import types
import unittest
from pathlib import Path

from tests.test_approvals import load_approvals
from tests.test_hapoalim_fix_r2 import Base, RUN, iso_utc


def restart(conn):
    """A new CC process on the same DB: approvals.py executed again (its import-time restart sweep runs)."""
    db = types.ModuleType("approvals_test_db_r3")
    db.connection, db.approval_lock = conn, threading.Lock()
    source = (Path(__file__).resolve().parents[1] / "command_center" / "approvals.py").read_text()
    source = source.replace("from .database import approval_lock, connection",
                            "approval_lock, connection = _db.approval_lock, _db.connection")
    mod = types.ModuleType("approvals_restarted_r3")
    mod._db = db
    exec(compile(source, "approvals.py", "exec"), mod.__dict__)
    return mod


class RestartKeepsHostRunCards(Base):
    def setUp(self):
        super().setUp()
        self.clock.stop()                       # real time: approvals stamps bound_at / decided_at with time.time()
        self.ap, self.db = load_approvals()
        self.hp.approvals = self.ap
        self.ap.register_action("hapoalim_sync", self.hp.execute_sync, background=True)
        self.ap.register_action("other_bg", lambda p, i: {"status": "started"}, background=True)
        self.watch = []

    def tearDown(self):
        self.clock.start()
        super().tearDown()

    def approve_sync(self):
        ident = self.ap.create("hapoalim_sync", {"actions": [{"name": "checking_transactions"}]})
        orig = self.hp.threading.Thread
        self.hp.threading.Thread = lambda *a, **k: types.SimpleNamespace(start=lambda: None)   # no live watcher
        try:
            out = self.ap.decide(ident, "approve", via="button", actor="ben")
        finally:
            self.hp.threading.Thread = orig
        self.assertEqual(out["status"], "running")
        run_id = json.loads((self.spool / "request.json").read_text())["run_id"]
        return ident, run_id

    def test_bind_ref_records_the_run(self):
        ident, run_id = self.approve_sync()
        self.assertEqual([r[:2] for r in self.ap.running_refs("hapoalim_sync")], [(ident, run_id)])

    def test_restart_keeps_the_card_running_and_reattaches_then_real_outcome(self):
        ident, run_id = self.approve_sync()
        other = self.ap.create("other_bg", {})
        self.ap.decide(other, "approve")
        ap2 = restart(self.db)                                   # CC restarts while the NUC run goes on
        self.assertEqual(ap2.get(ident)["status"], "running")   # r2: "failed" with RESTART_TEXT
        err = self.db.execute("SELECT error FROM approval_decisions WHERE id=?", (ident,)).fetchone()
        self.assertNotEqual(err and err[0], ap2.RESTART_TEXT)   # the sweep leaves this card's error text alone
        err = self.db.execute("SELECT error FROM approval_decisions WHERE id=?", (other,)).fetchone()
        self.assertEqual(err and err[0], ap2.RESTART_TEXT)      # ... and still marks the other one
        self.assertEqual(ap2.get(other)["status"], "failed")    # no outside ref: unchanged behaviour
        self.hp.approvals = ap2
        ap2.register_action("hapoalim_sync", self.hp.execute_sync, background=True)
        started = []
        n = self.hp.resume_watchers(start=lambda i, r, left: started.append((i, r, left)))
        self.assertEqual(n, 1)
        self.assertEqual(started[0][:2], (ident, run_id))
        self.assertGreater(started[0][2], self.hp.WATCH_MAX_S - 120)
        # the host run finishes DONE after the restart: the re-attached watcher settles the card with the real outcome
        self.seed("2026-10-01", "2026-12-06")
        (self.spool / f"status-{run_id}.json").write_text(json.dumps({
            "runId": run_id, "status": "DONE", "transactionCount": 4, "csvRows": 4,
            "archive": {"ok": True, "reason": None, "rowsIn": 4, "rowsKept": 4, "new": 4, "updated": 0, "months": 2}}))
        self.hp._watch_run(ident, run_id, poll=0, max_s=started[0][2], sleep=lambda s: None)
        view = ap2.get(ident)
        self.assertEqual(view["status"], "executed")
        self.assertIn("✅ הסנכרון הסתיים", view["result_text"])

    def test_restart_after_the_window_still_fails(self):
        ident, _ = self.approve_sync()
        self.db.execute("UPDATE approval_refs SET bound_at=bound_at-?", (41 * 60,))
        self.db.commit()
        ap2 = restart(self.db)
        view = ap2.get(ident)
        self.assertEqual(view["status"], "failed")
        self.assertEqual(view["result_text"], ap2.RESTART_TEXT)

    def test_reattached_watcher_without_status_fails_at_its_original_deadline(self):
        ident, run_id = self.approve_sync()
        ap2 = restart(self.db)
        self.hp.approvals = ap2
        self.hp._watch_run(ident, run_id, poll=0, max_s=0, sleep=lambda s: None)
        self.assertEqual(ap2.get(ident)["status"], "failed")


class ResumeUnit(Base):
    def test_bad_ref_fails_and_good_ref_gets_the_rest_of_its_window(self):
        self.hp.approvals.running_refs = lambda action: [("a1", RUN, self.now - 600), ("a2", "../x", self.now)]
        seen = []
        n = self.hp.resume_watchers(now=self.now, start=lambda i, r, left: seen.append((i, r, left)))
        self.assertEqual(n, 1)
        self.assertEqual(seen, [("a1", RUN, self.hp.WATCH_MAX_S - 600)])
        self.assertEqual(self.finished, [("a2", False, self.hp.RESUME_FAIL_TEXT)])

    def test_register_actions_resumes(self):
        calls = []
        self.hp.approvals.register_action = lambda *a, **k: None
        self.hp.approvals.running_refs = lambda action: calls.append(action) or []
        self.hp.register_actions()
        self.assertEqual(calls, ["hapoalim_sync"])

    def test_stub_without_refs_is_fine(self):
        self.assertEqual(self.hp.resume_watchers(), 0)


class RelayWordsN4(Base):
    def write(self, tg):
        (self.otp / "telegram-health.json").write_text(json.dumps({
            "v": 1, "heartbeat_at": iso_utc(self.now - 10), "interval_s": 60, "telegram": tg}))

    def test_token_shaped_values_never_copied(self):
        tok = "1234567890:" + "B" * 35                               # synthetic token SHAPE
        self.write({"state": tok, "error_code": tok, "updated_at": tok})
        r = self.hp.relay_health(now=self.now)
        self.assertEqual(r["verdict"], "telegram_down")
        self.assertEqual((r["telegram_state"], r["telegram_error_code"], r["telegram_since"]), (None, None, None))
        self.assertNotIn(tok, json.dumps(r))

    def test_real_words_pass(self):
        self.write({"state": "fatal", "error_code": "telegram_polling_conflict", "updated_at": "2026-12-06T05:00:00Z"})
        r = self.hp.relay_health(now=self.now)
        self.assertEqual((r["telegram_state"], r["telegram_error_code"]), ("fatal", "telegram_polling_conflict"))
        self.write({"state": "connected"})
        self.assertEqual(self.hp.relay_health(now=self.now)["verdict"], "ok")


class PendingUndatedN2(Base):
    def test_done_text_mentions_pending_rows_and_fields_pass(self):
        st = {"status": "DONE", "transactionCount": 5, "archiveRowsPendingUndated": 2, "archiveRowsInvalid": 0,
              "archive": {"ok": True, "reason": None, "rowsIn": 7, "rowsKept": 5, "new": 5, "updated": 0,
                          "pendingUndated": 2}}
        self.status_file(st)
        got = self.hp.run_status(RUN)
        self.assertEqual((got["archiveRowsPendingUndated"], got["archiveRowsInvalid"]), (2, 0))
        text = self.hp.outcome_text(got)
        self.assertTrue(text.startswith("✅"))
        self.assertIn("2 תנועות ממתינות בלי תאריך", text)
        st0 = dict(st, archive=dict(st["archive"], pendingUndated=0))
        self.assertNotIn("ממתינות", self.hp.outcome_text(st0))

    def test_failure_text_says_pending_part_is_not_the_fault(self):
        st = {"status": "ARCHIVE_INCOMPLETE", "archiveRowsPendingUndated": 2, "archiveRowsInvalid": 1,
              "archive": {"ok": False, "reason": "rows_dropped", "rowsIn": 8, "rowsKept": 5, "pendingUndated": 2}}
        text = self.hp.outcome_text(st)
        self.assertTrue(text.startswith("❌"))
        self.assertIn("(מתוכן 2 ממתינות בלי תאריך, לא תקלה)", text)
        self.assertNotIn("מתוכן", self.hp.outcome_text(dict(st, archive=dict(st["archive"], pendingUndated=0))))


if __name__ == "__main__":
    unittest.main()
