#!/usr/bin/env python3
"""hapoalim-fix-r3 sync tests (no docker, bank, Telegram or systemd-creds; synthetic rows only).
r2 review N2: pending rows the bank lists WITHOUT a date are benign (counted + warned, the run stays DONE) as long as
the run kept rows; an invalid row (bad amount, no account, completed row without a date) or a run that kept nothing
still fails as ARCHIVE_INCOMPLETE / rows_dropped.
r2 review N3: hapoalim-archive-import takes the account's last 4 digits from a hidden prompt or stdin, never argv."""
import importlib.util
import io
import json
import os
import subprocess
import sys
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("runner_fix_r2_test", HERE / "test" / "runner_fix_r2_test.py")
r2t = importlib.util.module_from_spec(spec)
sys.modules["runner_fix_r2_test"] = r2t
spec.loader.exec_module(r2t)
hr, archive = r2t.hr, r2t.archive

PENDING = '{"account": "12345678", "date": None, "processed_date": None, "amount": -55, "description": "pending", "status": "pending", "identifier": ""}'
BAD = '{"account": "12345678", "date": a["to"], "amount": None, "description": "bad", "identifier": "X"}'
FAKE3 = r2t.FAKE.replace('if mode == "drop-rows":', f'''if mode in ("pending-undated", "pending-and-bad"):
    rows.append({PENDING}); rows.append({PENDING})
if mode == "pending-and-bad":
    rows.append({BAD})
if mode == "pending-only":
    rows = [{PENDING}]
if mode == "completed-undated":
    rows.append({{"account": "12345678", "date": None, "amount": -3, "description": "x", "status": "completed", "identifier": "C"}})
if mode == "drop-rows":''', 1)
assert FAKE3 != r2t.FAKE


class N2PendingRows(r2t.R2Base):
    def setUp(self):
        super().setUp()
        self.fake.write_text(FAKE3)

    def test_pending_undated_rows_keep_the_run_done_with_a_count_and_warning(self):
        self.mode("pending-undated")
        self.queue("2026-11-02", None)
        status, code = self.run_once()
        self.assertEqual(status["status"], "DONE", status)
        self.assertEqual(code, 0)
        self.assertTrue(status["archive"]["ok"])
        self.assertIsNone(status["archive"]["reason"])
        self.assertEqual(status["archive"]["pendingUndated"], 2)
        self.assertEqual((status["archiveRowsDropped"], status["archiveRowsPendingUndated"], status["archiveRowsInvalid"]),
                         (2, 2, 0))
        self.assertTrue(any("pending row(s) without a date" in w for w in status["archiveWarnings"]))
        self.assertGreater(status["archiveNew"], 0)
        self.assertRegex(hr.journal_line(status),
                         r"^hapoalim-sync: DONE run=[0-9a-f]{16} rows=\d+ archive=ok in=\d+ new=\d+ upd=\d+ pending_undated=2$")

    def test_an_invalid_row_next_to_pending_ones_still_fails(self):
        self.mode("pending-and-bad")
        self.queue("2026-11-02", None)
        status, code = self.run_once()
        self.assertEqual(status["status"], "ARCHIVE_INCOMPLETE")
        self.assertEqual(status["archive"]["reason"], "rows_dropped")
        self.assertEqual((status["archiveRowsPendingUndated"], status["archiveRowsInvalid"]), (2, 1))
        self.assertNotEqual(code, 0)

    def test_completed_row_without_a_date_is_invalid(self):
        self.mode("completed-undated")
        self.queue("2026-11-02", None)
        status, _ = self.run_once()
        self.assertEqual(status["status"], "ARCHIVE_INCOMPLETE")
        self.assertEqual(status["archiveRowsInvalid"], 1)

    def test_a_run_that_kept_nothing_still_fails(self):
        self.mode("pending-only")
        self.queue("2026-11-02", None)
        status, _ = self.run_once()
        self.assertEqual(status["status"], "ARCHIVE_INCOMPLETE")
        self.assertEqual(status["archive"]["reason"], "rows_dropped")

    def test_r2_bad_amount_case_unchanged(self):
        self.mode("drop-rows")
        self.queue("2026-11-02", None)
        status, _ = self.run_once()
        self.assertEqual(status["status"], "ARCHIVE_INCOMPLETE")
        self.assertEqual(status["archiveRowsInvalid"], 1)

    def test_verdict_unit(self):
        v = hr.Runner.archive_verdict
        self.assertIsNone(v({"archiveRowsDropped": 2, "archiveRowsPendingUndated": 2, "archiveRowsInvalid": 0,
                             "archiveRowsKept": 5}))
        self.assertEqual(v({"archiveRowsDropped": 2, "archiveRowsPendingUndated": 1, "archiveRowsInvalid": 0,
                            "archiveRowsKept": 5}), "rows_dropped")          # unexplained drop
        self.assertEqual(v({"archiveRowsDropped": 1, "archiveRowsKept": 5}), "rows_dropped")   # r2-shaped extra
        self.assertEqual(v({"archiveRowsDropped": 1, "archiveRowsPendingUndated": 1, "archiveRowsInvalid": 0,
                            "archiveRowsKept": 0}), "rows_dropped")
        self.assertEqual(hr.dropped_row_kinds([{"account": "1", "status": "Pending", "date": ""},
                                               {"account": "", "status": "pending"}, "x",
                                               {"account": "1", "date": "2026-12-01", "amount": "abc"}]), (1, 3))


IMPORT = HERE / "host" / "hapoalim-archive-import"
CSV = "date,description,amount,account,reference\n2026-12-01,a,-10,******78,R1\n2026-12-02,b,-20,******78,R2\n"


def load_import():
    src = IMPORT.read_text()
    mod = types.ModuleType("archive_import_under_test")
    mod.__file__ = str(IMPORT)
    exec(compile(src.replace('if __name__ == "__main__":', 'if False:'), str(IMPORT), "exec"), mod.__dict__)
    return mod


class N3ImportSuffixNeverInArgv(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory(prefix="hfx-r3-imp-")
        self.root = Path(self.tmp.name)
        self.csv = self.root / "hapoalim-20261201-100300-checking_transactions.csv"
        self.csv.write_text(CSV)
        self.arch = self.root / "archive"
        self.base = ["--archive", str(self.arch), "--uid", str(os.getuid()), "--gid", str(os.getgid())]

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, stdin=""):
        return subprocess.run([sys.executable, str(IMPORT), *self.base, *args, str(self.csv)], input=stdin,
                              capture_output=True, text=True, timeout=60)

    def test_stdin_suffix_imports_and_is_never_printed(self):
        r = self.run_cli("--account-suffix-stdin", stdin="5678\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("OK hapoalim-20261201", r.stdout)
        self.assertNotIn("5678", r.stdout + r.stderr)
        self.assertTrue(list(self.arch.glob("hapoalim-5678-2026-12.csv")))

    def test_hidden_prompt_uses_getpass(self):
        m = load_import()
        asked = []
        args = types.SimpleNamespace(ask_account_suffix=True, account_suffix_stdin=False, account_suffix=None)
        self.assertEqual(m.read_suffix(args, None, ask=lambda prompt: asked.append(prompt) or " 5678 "), "5678")
        self.assertIn("hidden", asked[0])
        self.assertNotIn("5678", asked[0])

    def test_wrong_visible_digits_refused(self):
        r = self.run_cli("--account-suffix-stdin", stdin="5699\n")
        self.assertEqual(r.returncode, 2)
        self.assertIn("REFUSED", r.stderr)
        self.assertNotIn("5699", r.stdout + r.stderr)

    def test_bad_suffix_is_an_error_without_echo(self):
        r = self.run_cli("--account-suffix-stdin", stdin="56x8\n")
        self.assertEqual(r.returncode, 2)
        self.assertIn("exactly 4 digits (value not shown)", r.stderr)
        self.assertNotIn("56x8", r.stderr)

    def test_argv_form_still_works_but_warns(self):
        r = self.run_cli("--account-suffix", "5678")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("WARN --account-suffix is visible in ps", r.stderr)

    def test_two_ways_at_once_refused(self):
        r = self.run_cli("--account-suffix-stdin", "--ask-account-suffix", stdin="5678\n")
        self.assertEqual(r.returncode, 2)
        self.assertFalse(self.arch.exists() and list(self.arch.glob("*.csv")))


if __name__ == "__main__":
    unittest.main(verbosity=1)
