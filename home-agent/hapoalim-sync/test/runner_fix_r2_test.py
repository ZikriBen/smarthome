#!/usr/bin/env python3
"""hapoalim-fix-r2 runner tests (no docker, bank, Telegram or systemd-creds).
Bug C: a DONE bank run whose rows did not all reach the archive is reported as a failure, with row counts and the
failing step (never a path or bank text); an out/ CSV problem no longer also loses the archive.
Review notes: N3 (quarantine never follows a link, transient decrypt failure keeps the blob, .bad pruning),
N4 (savedAt range), N5 (one OTP wait per run even if the container asks twice)."""
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
HOST = HERE / "host"
sys.path.insert(0, str(HOST))
spec = importlib.util.spec_from_file_location("hapoalim_runner_r2", HOST / "hapoalim-runner.py")
hr = importlib.util.module_from_spec(spec)
sys.modules["hapoalim_runner_r2"] = hr
spec.loader.exec_module(hr)
import archive  # noqa: E402
import otp_inbox  # noqa: E402

OTP = "864201"
FAKE = r'''
import datetime, json, sys
mode, rec = sys.argv[1], sys.argv[2]
first = json.loads(sys.stdin.readline())
with open(rec, "a") as f: f.write(json.dumps({"actions": first.get("actions")}) + "\n")
sys.stdout.write(json.dumps({"event": "otp_needed"}) + "\n"); sys.stdout.flush()
reply = json.loads(sys.stdin.readline())
if mode == "otp-twice":   # a confused container asks again; the runner must not wait (or take a code) a second time
    sys.stdout.write(json.dumps({"event": "otp_needed"}) + "\n"); sys.stdout.flush()
if not reply.get("otp"):
    sys.stdout.write(json.dumps({"event": "result", "report": {"status": "OTP_TIMEOUT", "stage": "otp-requested"},
                                 "files": []}) + "\n"); sys.exit(1)
a = (first.get("actions") or [{}])[0]
d0 = datetime.date.fromisoformat(a["from"]); d1 = datetime.date.fromisoformat(a["to"])
rows, d, i = [], d0, 0
while d <= d1:
    rows.append({"account": "12345678", "date": d.isoformat(), "processed_date": d.isoformat(), "amount": -10 - i,
                 "description": "shop", "status": "completed", "identifier": f"R{i}", "currency": "ILS"})
    d += datetime.timedelta(days=3); i += 1
if mode == "drop-rows":
    rows.append({"account": "12345678", "date": a["to"], "amount": None, "description": "bad", "identifier": "X"})
retrieval = {"12345678": {"known": True, "complete": True, "completeFrom": a["from"]}}
if mode == "coverage-none":
    retrieval = {"12345678": {"known": True, "complete": False, "completeFrom": None, "stopReason": "max_windows"}}
arch = json.dumps({"from": a["from"], "to": a["to"], "accounts": ["12345678"], "retrieval": retrieval, "rows": rows})
csv = "date,description,amount\n" + "".join(f"{r['date']},x,1\n" for r in rows)
files = [{"kind": "csv", "nameHint": "checking_transactions", "body": csv}]
if mode != "no-archive-rows":
    files.append({"kind": "archive_rows", "nameHint": "archive", "body": arch})
if mode == "no-files":
    files = []
r = {"status": "DONE", "stage": "done", "from": a["from"], "to": a["to"], "transactionCount": len(rows)}
sys.stdout.write(json.dumps({"event": "result", "report": r, "files": files}) + "\n")
'''


class R2Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="hfx-r2-")
        self.root = Path(self.tmp.name)
        for n in ("out", "state", "spool", "otp", "creds", "archive"):
            (self.root / n).mkdir(mode=0o700)
        (self.root / "creds" / "hapoalim.user_code").write_text("u-r2")
        (self.root / "creds" / "hapoalim.password").write_text("p-r2-secret")
        self.fake = self.root / "fake.py"
        self.fake.write_text(FAKE)
        self.rec = self.root / "seen.jsonl"
        self.inbox = self.root / "otp" / "codes.sqlite"
        self.env = {
            "HAPOALIM_SYNC_IMAGE": "unused", "HAPOALIM_OUT_DIR": str(self.root / "out"),
            "HAPOALIM_ARCHIVE_DIR": str(self.root / "archive"), "HAPOALIM_STATE_DIR": str(self.root / "state"),
            "HAPOALIM_SPOOL_DIR": str(self.root / "spool"), "HAPOALIM_INBOX_DB": str(self.inbox),
            "HAPOALIM_OTP_TIMEOUT": "4", "HAPOALIM_RUN_DEADLINE": "60", "HAPOALIM_DEVICE_STATE": "0",
            "CREDENTIALS_DIRECTORY": str(self.root / "creds"), "HAPOALIM_RUNNER_TEST_CIPHER": "1",
            "HAPOALIM_OUT_UID": str(os.getuid()), "HAPOALIM_OUT_GID": str(os.getgid()),
            "HAPOALIM_MAX_RUNS_PER_DAY": "10",
        }
        self.mode("ok")

    def tearDown(self):
        for p in self.root.rglob("*"):
            try:
                if p.is_dir() and not p.is_symlink():
                    p.chmod(0o700)
            except OSError:
                pass
        self.tmp.cleanup()

    def mode(self, m):
        self.env["HAPOALIM_RUNNER_TEST_EXEC"] = json.dumps([sys.executable, "-u", str(self.fake), m, str(self.rec)])

    def cfg(self, **over):
        return hr.Config(dict(self.env, **over))

    def queue(self, frm="2026-11-02", to=None):
        act = {"name": "checking_transactions", "from": frm}
        if to is not None:
            act["to"] = to
        req = {"run_id": os.urandom(8).hex(), "requested_at": time.time(), "actions": [act]}
        (self.root / "spool" / "request.json").write_text(json.dumps(req))
        return req

    def code_soon(self, delay=0.5):
        threading.Thread(target=lambda: (time.sleep(delay), otp_inbox.put(self.inbox, "hapoalim", OTP,
                                                                          now=time.time())), daemon=True).start()

    def run_once(self, runner_cls=None, **over):
        self.code_soon()
        return (runner_cls or hr.Runner)(self.cfg(**over)).run()

    def seed_archive_through(self, day):
        """Archive state of the NUC before 2026-12-01: October complete, November covered only for its first day."""
        archive.merge_sync(self.root / "archive", [
            {"account": "12345678", "date": "2026-10-05", "amount": -1, "description": "a", "identifier": "S1"},
            {"account": "12345678", "date": day, "amount": -2, "description": "b", "identifier": "S2"}],
            range_from="2026-10-01", range_to=day, accounts=["12345678"],
            uid=os.getuid(), gid=os.getgid())


class BugC(R2Base):
    def test_dec1_replay_open_end_reaches_archive(self):
        """The 2026-12-01 request (from 11-02, no end): when the bank run is DONE, every row reaches the archive and
        coverage runs through today. (Passes on base too: the merge itself is not where the rows were lost.)"""
        self.seed_archive_through("2026-11-01")
        self.queue("2026-11-02", None)
        status, code = self.run_once()
        self.assertEqual(status["status"], "DONE", status)
        self.assertEqual(code, 0)
        if "archive" in status:                                        # r2 field (absent on base)
            self.assertTrue(status["archive"]["ok"])
            self.assertEqual(status["archive"]["rowsIn"], status["archive"]["rowsKept"])
        self.assertGreater(status["archiveNew"], 0)
        cov = archive.load_coverage(self.root / "archive")["accounts"]["5678"]["months"]
        self.assertTrue(cov["2026-11"]["complete"] or hr.today() < "2026-12-01")
        self.assertIn(hr.today()[:7], cov)
        self.assertEqual(cov[hr.today()[:7]]["synced_to"], hr.today())

    def test_csv_write_failure_no_longer_loses_the_archive(self):
        (self.root / "out").chmod(0o500)
        self.queue("2026-11-02", None)
        status, code = self.run_once()
        self.assertEqual(status["status"], "CSV_WRITE_FAILED")
        self.assertEqual(status["csvError"]["type"], "PermissionError")
        self.assertEqual(status["csvError"]["errno"], "EACCES")
        self.assertTrue(status["archive"]["ok"])                       # base: archive never written
        self.assertGreater(status["archiveNew"], 0)
        self.assertNotEqual(code, 0)

    def test_archive_write_failure_is_loud_with_step_and_errno(self):
        self.seed_archive_through("2026-11-01")
        (self.root / "archive").chmod(0o500)                           # e.g. wrong owner/mode on the NUC
        self.queue("2026-11-02", None)
        status, code = self.run_once()
        self.assertEqual(status["status"], "ARCHIVE_WRITE_FAILED")
        self.assertEqual(status["archive"], {"ok": False, "reason": "write_failed"})
        err = status["archiveError"]
        self.assertEqual((err["type"], err["errno"]), ("PermissionError", "EACCES"))
        self.assertIn(err["step"], ("lock", "month"))
        self.assertNotIn(str(self.root), json.dumps(status["archiveError"]))     # no path
        line = hr.journal_line(status)
        self.assertIn("archive=FAILED reason=write_failed error=PermissionError/EACCES@", line)
        last = json.loads((self.root / "spool" / "last-status.json").read_text())
        self.assertEqual(last["status"], "ARCHIVE_WRITE_FAILED")

    def test_dropped_rows_are_counted_and_fail_the_sync(self):
        self.mode("drop-rows")
        self.queue("2026-11-02", None)
        status, code = self.run_once()
        self.assertEqual(status["status"], "ARCHIVE_INCOMPLETE")
        self.assertEqual(status["archive"]["reason"], "rows_dropped")
        self.assertEqual(status["archiveRowsDropped"], 1)
        self.assertEqual(status["archive"]["rowsIn"] - status["archive"]["rowsKept"], 1)
        self.assertNotEqual(code, 0)

    def test_missing_archive_rows_payload_is_a_failure(self):
        self.mode("no-archive-rows")
        self.queue("2026-11-02", None)
        status, _ = self.run_once()
        self.assertEqual(status["status"], "ARCHIVE_INCOMPLETE")       # base: DONE + a quiet archiveSkipped
        self.assertEqual(status["archive"]["reason"], "no_archive_rows")

    def test_done_without_files_is_a_failure(self):
        self.mode("no-files")
        self.queue("2026-11-02", None)
        status, _ = self.run_once()
        self.assertEqual(status["status"], "ARCHIVE_INCOMPLETE")
        self.assertEqual(status["archive"]["reason"], "no_files")

    def test_coverage_not_updated_is_a_failure(self):
        self.mode("coverage-none")
        self.queue("2026-11-02", None)
        status, _ = self.run_once()
        self.assertEqual(status["status"], "ARCHIVE_INCOMPLETE")
        self.assertEqual(status["archive"]["reason"], "coverage_not_updated")
        self.assertEqual(status["archiveCoverageSkipped"], 1)

    def test_journal_line_ok_has_counts_only(self):
        self.queue("2026-11-02", None)
        status, _ = self.run_once()
        self.assertRegex(hr.journal_line(status),
                         r"^hapoalim-sync: DONE run=[0-9a-f]{16} rows=\d+ archive=ok in=\d+ new=\d+ upd=\d+$")

    def test_cal_is_not_changed(self):
        class Cal(hr.Runner):
            NAME = "cal"

            def ingest_archive(self, request, files, report):
                return {}
        self.mode("no-archive-rows")
        self.queue("2026-11-02", None)
        status, _ = self.run_once(Cal)
        self.assertEqual(status["status"], "DONE")
        self.assertNotIn("archive", status)


class OtpOnce(R2Base):
    def test_second_otp_needed_never_waits_or_takes_a_second_code(self):     # N5 (mutant m5)
        calls = []

        class Counting(hr.Runner):
            def wait_for_code(self, since):
                calls.append(since)
                return super().wait_for_code(since)
        self.mode("otp-twice")
        self.queue("2026-11-02", None)
        status, _ = self.run_once(Counting)
        self.assertEqual(len(calls), 1)
        self.assertEqual(status["status"], "DONE")
        self.assertEqual(status["otpWait"], "delivered")


class DeviceStore(unittest.TestCase):                                         # N3 / N4
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="hfx-r2-dev-")
        self.dir = Path(self.tmp.name) / "state"
        self.dir.mkdir(mode=0o700)
        self.path = self.dir / "device-state.cred"
        self.now = time.time()
        hr.DEVICE_DECRYPT_RETRY_S = 0

    def tearDown(self):
        self.tmp.cleanup()

    def store(self, cipher=None):
        return hr.DeviceStateStore(self.path, cipher or hr._TestCipher(), 90, clock=lambda: self.now)

    def put(self, state):
        self.path.write_bytes(hr._TestCipher().encrypt(json.dumps(state).encode()))
        self.path.chmod(0o600)

    def test_symlink_is_removed_and_target_never_chmodded(self):
        target = Path(self.tmp.name) / "target"
        target.write_text("x")
        target.chmod(0o644)
        os.symlink(target, self.path)
        self.assertEqual(self.store().load(), (None, "unsafe"))
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)           # r1: chmodded to 0600
        self.assertFalse(os.path.lexists(self.path))
        self.assertEqual(target.read_text(), "x")

    def test_transient_decrypt_failure_keeps_the_blob(self):
        self.put({"v": 1, "savedAt": self.now * 1000, "cookies": [{"name": "a"}]})
        good = self.path.read_bytes()

        class Flaky(hr._TestCipher):
            n = 0

            def decrypt(self, data):
                Flaky.n += 1
                if Flaky.n == 1:
                    raise ValueError("busy")
                return super().decrypt(data)
        self.assertEqual(self.store(Flaky()).load()[1], "ok")                 # retried inside the run

        class Down(hr._TestCipher):
            def decrypt(self, data):
                raise ValueError("down")
        self.assertEqual(self.store(Down()).load(), (None, "decrypt_failed"))
        self.assertEqual(self.path.read_bytes(), good)                         # r1: moved to .bad at once
        self.assertEqual(self.store().load()[1], "ok")                         # next run: key back, blob usable
        self.store(Down()).load()
        self.store(Down()).load()                                              # 2nd consecutive failing run
        self.assertFalse(self.path.exists())
        self.assertEqual(len(list(self.dir.glob("device-state.cred.bad-*"))), 1)

    def test_bad_files_pruned_only_our_names(self):
        for i in range(5):
            p = self.dir / f"device-state.cred.bad-{int(self.now) - 100 * (i + 1):010d}"
            p.write_text("old")
            os.utime(p, (self.now - 100 * (i + 1),) * 2)
        ancient = self.dir / f"device-state.cred.bad-{int(self.now) - 99 * 86400:010d}"
        ancient.write_text("old")
        os.utime(ancient, (self.now - 99 * 86400,) * 2)
        foreign = [self.dir / "device-state.cred.bad-notours", self.dir / "other.bad", self.dir / "device-state.cred.badx"]
        for f in foreign:
            f.write_text("keep")
        self.path.write_bytes(b"garbage-not-a-blob")
        self.path.chmod(0o644)                                                 # unsafe → quarantined at once
        self.assertEqual(self.store().load(), (None, "unsafe"))
        ours = sorted(self.dir.glob("device-state.cred.bad-[0-9]*"))
        self.assertEqual(len(ours), hr.DEVICE_BAD_KEEP)
        self.assertNotIn(ancient, ours)
        for f in foreign:
            self.assertTrue(f.exists(), f.name)
        newest = max(ours, key=lambda p: p.stat().st_mtime)
        self.assertEqual(stat.S_IMODE(newest.stat().st_mode), 0o600)

    def test_saved_at_must_be_a_real_past_time(self):
        for bad in (self.now * 1000 + 3600_000, float("nan"), -1, "x"):
            self.put({"v": 1, "savedAt": bad, "cookies": [{"name": "a"}]}) if bad != float("nan") else \
                self.path.write_bytes(hr._TestCipher().encrypt(b'{"v":1,"savedAt":NaN,"cookies":[{"name":"a"}]}'))
            self.path.chmod(0o600)
            self.assertEqual(self.store().load(), (None, "corrupt"), bad)
        self.put({"v": 1, "savedAt": (self.now + 60) * 1000, "cookies": [{"name": "a"}]})   # small skew is fine
        self.assertEqual(self.store().load()[1], "ok")


if __name__ == "__main__":
    unittest.main()
