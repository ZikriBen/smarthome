#!/usr/bin/env python3
"""hapoalim-fix-r4 sync tests (r3 review N7): the masked-account messages of the repair path point at the hidden prompt
(--ask-account-suffix / --account-suffix-stdin), and hapoalim-archive-repair reads the digits the same way as
hapoalim-archive-import: hidden prompt or stdin, never argv (the old argv flag still works but warns). Synthetic rows."""
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "host"))
import archive  # noqa: E402

REPAIR = HERE / "host" / "hapoalim-archive-repair"
CSV = ("date,description,amount,account,reference\n2026-12-01,a,-10,******78,R1\n"
       "2026-12-02,b,-20,******78,R2\n")


def load_repair():
    mod = types.ModuleType("archive_repair_under_test")
    mod.__file__ = str(REPAIR)
    exec(compile(REPAIR.read_text().replace('if __name__ == "__main__":', 'if False:'), str(REPAIR), "exec"),
         mod.__dict__)
    return mod


class N7RepairMessagesAndPrompt(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="hfx-r4-rep-")
        self.root = Path(self.tmp.name)
        self.arch, self.out = self.root / "archive", self.root / "out"
        self.arch.mkdir()
        self.out.mkdir()
        self.csv = self.out / "hapoalim-20261201-100300-checking_transactions.csv"
        self.csv.write_text(CSV)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, stdin=""):
        return subprocess.run([sys.executable, str(REPAIR), "--dry-run", "--archive", str(self.arch),
                               "--out", str(self.out), "--uid", str(os.getuid()), "--gid", str(os.getgid()), *args],
                              input=stdin, capture_output=True, text=True, timeout=60)

    def test_messages_name_the_hidden_prompt_never_argv(self):
        with self.assertRaises(ValueError) as ctx:
            archive._csv_rows_for_repair(self.csv, None, ["1111", "2278", "3378"])   # ambiguous: two end in 78
        self.assertIn("--ask-account-suffix", str(ctx.exception))
        self.assertNotIn("--account-suffix NNNN", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            archive._csv_rows_for_repair(self.csv, "5699", [])
        self.assertNotIn("5699", str(ctx.exception))
        self.assertIn("the given account suffix does not match the visible digits", str(ctx.exception))
        src = (HERE / "host" / "archive.py").read_text()
        self.assertNotIn("pass --account-suffix NNNN", src)
        self.assertNotIn("(--account-suffix NNNN)", src)

    def test_stdin_suffix_works_and_is_never_echoed_in_errors(self):
        r = self.run_cli("--account-suffix-stdin", stdin="5678\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("DRY RUN", r.stdout)
        self.assertNotIn("5678", r.stderr)
        bad = self.run_cli("--account-suffix-stdin", stdin="5699\n")
        self.assertEqual(bad.returncode, 2)
        self.assertIn("REFUSED", bad.stderr)
        self.assertNotIn("5699", bad.stdout + bad.stderr)

    def test_bad_value_is_an_error_without_echo(self):
        r = self.run_cli("--account-suffix-stdin", stdin="56x8\n")
        self.assertEqual(r.returncode, 2)
        self.assertIn("exactly 4 digits (value not shown)", r.stderr)
        self.assertNotIn("56x8", r.stderr)

    def test_hidden_prompt_uses_getpass(self):
        m = load_repair()
        asked = []
        args = types.SimpleNamespace(ask_account_suffix=True, account_suffix_stdin=False, account_suffix=None)
        self.assertEqual(m.read_suffix(args, None, ask=lambda prompt: asked.append(prompt) or " 5678 "), "5678")
        self.assertIn("hidden", asked[0])

    def test_read_suffix_itself_refuses_a_bad_value_without_echo(self):
        m = load_repair()

        class Refused(Exception):
            pass

        class Parser:
            def error(self, msg):
                raise Refused(msg)
        for how, bad in (("ask", "56x8"), ("stdin", "123"), ("argv", "12345")):
            args = types.SimpleNamespace(ask_account_suffix=how == "ask", account_suffix_stdin=how == "stdin",
                                         account_suffix=bad if how == "argv" else None)
            with self.subTest(how=how), self.assertRaises(Refused) as ctx:
                import io, contextlib
                with contextlib.redirect_stderr(io.StringIO()):
                    m.read_suffix(args, Parser(), ask=lambda prompt: bad, stdin=io.StringIO(bad + "\n"))
            self.assertIn("(value not shown)", str(ctx.exception))
            self.assertNotIn(bad, str(ctx.exception))

    def test_argv_form_still_works_but_warns_and_two_ways_refused(self):
        r = self.run_cli("--account-suffix", "5678")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("WARN --account-suffix is visible in ps", r.stderr)
        r = self.run_cli("--account-suffix-stdin", "--ask-account-suffix", stdin="5678\n")
        self.assertEqual(r.returncode, 2)
        self.assertIn("not allowed with", r.stderr)

    def test_usage_text_names_the_prompt(self):
        r = subprocess.run([sys.executable, str(REPAIR), "--help"], capture_output=True, text=True, timeout=60)
        self.assertIn("--ask-account-suffix", r.stdout)
        self.assertIn("DISCOURAGED", r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=1)
