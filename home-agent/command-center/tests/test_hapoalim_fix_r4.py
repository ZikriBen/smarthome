"""hapoalim-fix-r4 (r3 review N8): a CC restart while a hapoalim_sync card is still "executing" (the old process died
inside execute_sync) never leaves the card stuck: the ref is bound BEFORE request.json is written; at start a card with
a queued/known host run becomes "running" and is followed, anything else fails with a clear text.
Offline, no bank, no Telegram; synthetic ids."""
import json
import types
import unittest

from tests.test_approvals import load_approvals
from tests.test_hapoalim_fix_r2 import Base, RUN
from tests.test_hapoalim_fix_r3 import restart

PAYLOAD = {"actions": [{"name": "checking_transactions"}]}


class Crash(BaseException):
    """The CC process dies right here (not an Exception: decide() must not catch it)."""


class ExecutingSurvivesRestart(Base):
    def setUp(self):
        super().setUp()
        self.clock.stop()                       # real time: approvals stamps bound_at with time.time()
        self.ap, self.db = load_approvals()
        self.hp.approvals = self.ap
        self.ap.register_action("hapoalim_sync", self.hp.execute_sync, background=True)
        self.ap.register_action("other_bg", lambda p, i: {"status": "started"}, background=True)

    def tearDown(self):
        self.clock.start()
        super().tearDown()

    def die_in_execute(self, where):
        """Approve; the process dies 'before_write' (after the ref, before request.json) or 'after_write'."""
        ident = self.ap.create("hapoalim_sync", PAYLOAD)
        orig_write, orig_thread = self.hp._atomic_write, self.hp.threading.Thread

        def write(path, data):
            if where == "before_write":
                raise Crash()
            return orig_write(path, data)

        def thread(*a, **k):
            raise Crash()                                    # after request.json, before the watcher / return
        self.hp._atomic_write = write
        self.hp.threading.Thread = thread
        try:
            with self.assertRaises(Crash):
                self.ap.decide(ident, "approve", via="button", actor="ben")
        finally:
            self.hp._atomic_write, self.hp.threading.Thread = orig_write, orig_thread
        self.assertEqual(self.ap.get(ident)["status"], "executing")     # r3: stuck here forever after a restart
        return ident

    def new_process(self):
        ap2 = restart(self.db)
        self.hp.approvals = ap2
        ap2.register_action("hapoalim_sync", self.hp.execute_sync, background=True)
        started = []
        n = self.hp.resume_watchers(start=lambda i, r, left: started.append((i, r, left)))
        return ap2, started, n

    def test_ref_is_bound_before_request_json_is_written(self):
        seen = []
        orig = self.ap.bind_ref
        self.ap.bind_ref = lambda ident, ref: seen.append((self.spool / "request.json").exists()) or orig(ident, ref)
        orig_thread = self.hp.threading.Thread
        self.hp.threading.Thread = lambda *a, **k: types.SimpleNamespace(start=lambda: None)
        try:
            ident = self.ap.create("hapoalim_sync", PAYLOAD)
            self.ap.decide(ident, "approve")
        finally:
            self.hp.threading.Thread = orig_thread
        self.assertEqual(seen, [False])
        self.assertTrue((self.spool / "request.json").exists())

    def test_died_after_the_request_was_queued_card_is_followed(self):
        ident = self.die_in_execute("after_write")
        run_id = json.loads((self.spool / "request.json").read_text())["run_id"]
        ap2, started, n = self.new_process()
        self.assertEqual(ap2.get(ident)["status"], "running")
        self.assertEqual((n, started[0][:2]), (1, (ident, run_id)))
        # the host run finishes later: the re-attached watcher settles the card with the real outcome
        self.seed("2026-10-01", "2026-12-06")
        (self.spool / f"status-{run_id}.json").write_text(json.dumps({
            "runId": run_id, "status": "DONE", "transactionCount": 2, "csvRows": 2,
            "archive": {"ok": True, "reason": None, "rowsIn": 2, "rowsKept": 2, "new": 2, "updated": 0, "months": 1}}))
        self.hp._watch_run(ident, run_id, poll=0, max_s=started[0][2], sleep=lambda s: None)
        self.assertEqual(ap2.get(ident)["status"], "executed")

    def test_died_after_the_runner_took_or_finished_the_run(self):
        for how in ("running", "status"):
            with self.subTest(how=how):
                ident = self.die_in_execute("after_write")
                req = self.spool / "request.json"
                run_id = json.loads(req.read_text())["run_id"]
                if how == "running":
                    req.rename(self.spool / "running.json")
                else:
                    req.unlink()
                    (self.spool / f"status-{run_id}.json").write_text(json.dumps({"runId": run_id, "status": "DONE"}))
                ap2, started, _ = self.new_process()
                self.assertEqual(ap2.get(ident)["status"], "running")
                self.assertIn((ident, run_id), [s[:2] for s in started])
                for f in self.spool.glob("*.json"):
                    f.unlink()
                self.ap = ap2

    def test_died_before_the_request_was_written_card_fails_at_once(self):
        ident = self.die_in_execute("before_write")
        self.assertFalse((self.spool / "request.json").exists())
        ap2, started, n = self.new_process()
        view = ap2.get(ident)
        self.assertEqual(view["status"], "failed")
        self.assertEqual(view["result_text"], self.hp.SETTLE_FAIL_TEXT)
        self.assertEqual((n, started), (0, []))

    def test_executing_without_ref_or_with_an_old_ref_fails_other_actions_untouched(self):
        a = self.ap.create("hapoalim_sync", PAYLOAD)
        b = self.ap.create("hapoalim_sync", PAYLOAD)
        o = self.ap.create("other_bg", {})
        for i in (a, b, o):
            self.db.execute("UPDATE approvals SET status='executing' WHERE id=?", (i,))
            self.db.execute("INSERT INTO approval_decisions (id,decision,via,actor,decided_at) VALUES (?,?,?,?,?)",
                            (i, "approve", "button", "ben", 1))
        self.db.commit()
        self.ap.bind_ref(b, RUN)
        (self.spool / "request.json").write_text(json.dumps({"run_id": RUN, "requested_at": 1, "actions": []}))
        self.db.execute("UPDATE approval_refs SET bound_at=bound_at-?", (41 * 60,))
        self.db.commit()
        ap2, started, _ = self.new_process()
        self.assertEqual([ap2.get(i)["status"] for i in (a, b)], ["failed", "failed"])
        self.assertEqual(ap2.get(o)["status"], "executing")                 # not this module's card: unchanged
        self.assertEqual(started, [])

    def test_the_import_sweep_alone_never_settles_executing(self):
        ident = self.die_in_execute("after_write")
        ap2 = restart(self.db)                                             # e.g. a stray `import` in another process
        self.assertEqual(ap2.get(ident)["status"], "executing")            # only api.run's register_actions settles


class RunKnownUnit(Base):
    def test_known_only_via_request_running_refused_or_status(self):
        self.assertFalse(self.hp._run_known(RUN))
        self.assertFalse(self.hp._run_known("../x"))
        for name in ("request.json", "running.json", ".refused-42.json"):
            p = self.spool / name
            p.write_text(json.dumps({"run_id": RUN}))
            self.assertTrue(self.hp._run_known(RUN), name)
            p.unlink()
        (self.spool / "request.json").write_text(json.dumps({"run_id": "0" * 16}))
        self.assertFalse(self.hp._run_known(RUN))
        self.status_file({"status": "DONE"})
        self.assertTrue(self.hp._run_known(RUN))


if __name__ == "__main__":
    unittest.main()
