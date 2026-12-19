#!/usr/bin/env python3
"""hapoalim-fix-r1 runner tests (no docker, no bank, no Telegram, no systemd-creds): fetch through today,
OTP wait + otp-wait.json, device-trust store (test cipher), no retry after an OTP timeout, redaction."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
HOST = HERE / "host"
sys.path.insert(0, str(HOST))
spec = importlib.util.spec_from_file_location("hapoalim_runner_r1", HOST / "hapoalim-runner.py")
hr = importlib.util.module_from_spec(spec)
sys.modules["hapoalim_runner_r1"] = hr
spec.loader.exec_module(hr)
import otp_inbox  # noqa: E402

COOKIE_VALUE = "DEVTRUST-SECRET-0123456789abcdef"
OTP = "975310"
USER, PASSWORD = "user-r1x", "pass-r1x-secret"
FAKE = r'''
import hashlib, json, os, sys, time
mode, rec = sys.argv[1], sys.argv[2]
first = json.loads(sys.stdin.readline())
dev = first.get("deviceState")
seen = {"actions": first.get("actions"), "has_device": dev is not None,
        "device_cookie_ok": bool(dev) and any(hashlib.sha256(c.get("value","").encode()).hexdigest() == os.environ["R1_COOKIE_SHA"] for c in dev.get("cookies", []))}
with open(rec, "a") as f: f.write(json.dumps(seen) + "\n")
sys.stdout.write(json.dumps({"event": "otp_needed"}) + "\n"); sys.stdout.flush()
reply = json.loads(sys.stdin.readline())
state = {"v": 1, "savedAt": int(time.time() * 1000), "localStorage": {},
         "cookies": [{"name": "devtrust", "value": os.environ["R1_COOKIE"], "domain": ".bankhapoalim.co.il",
                      "path": "/", "expires": time.time() + 86400 * 30}]}
if not reply.get("otp"):
    r = {"status": reply.get("error") or "OTP_TIMEOUT", "stage": "otp-requested", "stopForToday": True,
         "otpRequested": True, "otpDelivered": False, "deviceState": "none"}
    ev = {"event": "result", "report": r, "files": []}
    if mode == "leaky-timeout": ev["deviceState"] = state     # must never be saved after a failed login
    sys.stdout.write(json.dumps(ev) + "\n"); sys.exit(1)
a = (first.get("actions") or [{}])[0]
arch = json.dumps({"from": a.get("from"), "to": a.get("to"), "accounts": ["12345678"], "rows": [
    {"account": "12345678", "date": a.get("to"), "processed_date": a.get("to"), "amount": -1, "description": "x",
     "status": "completed", "identifier": "R1", "currency": "ILS"}]})
csv = "date,description,amount\n" + str(a.get("to")) + ",x,-1\n"
r = {"status": "DONE", "stage": "done", "otpRequested": True, "otpDelivered": True, "from": a.get("from"),
     "to": a.get("to"), "deviceState": "restored" if dev else "none", "deviceCookiesRestored": 1 if dev else 0,
     "deviceCookiesSaved": 1}
ev = {"event": "result", "report": r, "files": [{"kind": "csv", "nameHint": "checking_transactions", "body": csv},
      {"kind": "archive_rows", "nameHint": "archive", "body": arch}]}
if mode != "no-device": ev["deviceState"] = state
sys.stdout.write(json.dumps(ev) + "\n")
'''


class R1(unittest.TestCase):
    def setUp(self):
        hr.DEVICE_DECRYPT_RETRY_S = 0          # r2: the in-run decrypt retry would only slow these tests down
        self.tmp = tempfile.TemporaryDirectory(prefix="hfx-r1-")
        self.root = Path(self.tmp.name)
        for n in ("out", "state", "spool", "otp", "creds", "archive"):
            (self.root / n).mkdir(mode=0o700)
        (self.root / "creds" / "hapoalim.user_code").write_text(USER)
        (self.root / "creds" / "hapoalim.password").write_text(PASSWORD)
        self.fake = self.root / "fake.py"
        self.fake.write_text(FAKE)
        self.rec = self.root / "seen.jsonl"
        self.inbox = self.root / "otp" / "codes.sqlite"
        import hashlib
        os.environ["R1_COOKIE"] = COOKIE_VALUE
        os.environ["R1_COOKIE_SHA"] = hashlib.sha256(COOKIE_VALUE.encode()).hexdigest()
        self.env = {
            "HAPOALIM_SYNC_IMAGE": "unused", "HAPOALIM_OUT_DIR": str(self.root / "out"),
            "HAPOALIM_ARCHIVE_DIR": str(self.root / "archive"), "HAPOALIM_STATE_DIR": str(self.root / "state"),
            "HAPOALIM_SPOOL_DIR": str(self.root / "spool"), "HAPOALIM_INBOX_DB": str(self.inbox),
            "HAPOALIM_OTP_TIMEOUT": "3", "HAPOALIM_RUN_DEADLINE": "60",
            "CREDENTIALS_DIRECTORY": str(self.root / "creds"), "HAPOALIM_RUNNER_TEST_CIPHER": "1",
            "HAPOALIM_OUT_UID": str(os.getuid()), "HAPOALIM_OUT_GID": str(os.getgid()),
        }
        self.mode("ok")

    def tearDown(self):
        self.tmp.cleanup()

    def mode(self, m):
        self.env["HAPOALIM_RUNNER_TEST_EXEC"] = json.dumps([sys.executable, "-u", str(self.fake), m, str(self.rec)])

    def cfg(self, **over):
        return hr.Config(dict(self.env, **over))

    def queue(self, frm="2026-11-02", to="2026-11-11"):
        req = {"run_id": os.urandom(8).hex(), "requested_at": time.time(),
               "actions": [{"name": "checking_transactions", "from": frm, "to": to}]}
        (self.root / "spool" / "request.json").write_text(json.dumps(req))
        return req

    def code_soon(self, delay=0.6):
        threading.Thread(target=lambda: (time.sleep(delay), otp_inbox.put(self.inbox, "hapoalim", OTP,
                                                                          now=time.time())), daemon=True).start()

    def seen(self):
        return [json.loads(x) for x in self.rec.read_text().splitlines()] if self.rec.exists() else []

    def spool_text(self):
        return "".join(p.read_text() for p in (self.root / "spool").glob("*.json"))

    # ---------------------------------------------------------------- bug A
    def test_past_end_date_is_fetched_through_today(self):
        self.queue("2026-11-02", "2026-11-11")         # what Hermes sent on 2026-12-06 believing it was 11.11
        self.code_soon()
        status, code = hr.Runner(self.cfg()).run()
        self.assertEqual(status["status"], "DONE")
        sent = self.seen()[0]["actions"][0]
        self.assertEqual(sent["to"], hr.today())
        self.assertLessEqual(sent["from"], "2026-11-02")
        self.assertTrue(status["fetchThroughToday"])

    def test_explicit_archived_past_range_is_still_covered_without_login(self):
        self.queue("2026-11-02", "2026-11-11")
        self.code_soon()
        hr.Runner(self.cfg()).run()                    # first sync archives 2026-11-02 .. today
        self.queue("2026-11-02", "2026-11-11")
        s, _ = hr.Runner(self.cfg()).run()
        self.assertEqual(s["status"], "COVERED")
        self.assertEqual(len(self.seen()), 1)          # no second login

    def test_switch_off_restores_old_behaviour(self):
        self.queue("2026-11-02", "2026-11-11")
        self.code_soon()
        hr.Runner(self.cfg(HAPOALIM_FETCH_THROUGH_TODAY="0")).run()
        self.assertEqual(self.seen()[0]["actions"][0]["to"], "2026-11-11")

    # ---------------------------------------------------------------- OTP wait
    def test_defaults(self):
        c = hr.Config({})
        self.assertEqual((c.otp_timeout, c.deadline), (240, 600))
        self.assertTrue(c.device_state and c.fetch_through_today)
        self.assertFalse(c.test_cipher)

    def test_otp_wait_progress_file(self):
        req = self.queue()
        snaps = []

        def watch():
            p = self.root / "spool" / "otp-wait.json"
            for _ in range(60):
                if p.exists():
                    snaps.append(json.loads(p.read_text()))
                    if snaps[-1]["state"] == "awaiting":
                        break
                time.sleep(0.05)
            time.sleep(0.4)
            otp_inbox.put(self.inbox, "hapoalim", OTP, now=time.time())
        threading.Thread(target=watch, daemon=True).start()
        status, _ = hr.Runner(self.cfg()).run()
        self.assertEqual(status["status"], "DONE")
        self.assertEqual(snaps[-1]["state"], "awaiting")
        self.assertEqual(snaps[-1]["run_id"], req["run_id"])
        self.assertAlmostEqual(snaps[-1]["deadline_at"] - snaps[-1]["started_at"], 3, delta=0.01)
        final = json.loads((self.root / "spool" / "otp-wait.json").read_text())
        self.assertEqual(final["state"], "delivered")
        self.assertEqual(oct((self.root / "spool" / "otp-wait.json").stat().st_mode & 0o777), "0o640")
        self.assertIn("otpWaitSeconds", status)

    def test_otp_timeout_stops_for_today_and_never_retries(self):
        self.queue()
        status, code = hr.Runner(self.cfg(HAPOALIM_OTP_TIMEOUT="1")).run()
        self.assertEqual(status["status"], "OTP_TIMEOUT")
        self.assertTrue(status["stopForToday"])
        self.assertEqual(json.loads((self.root / "spool" / "otp-wait.json").read_text())["state"], "timeout")
        self.assertEqual(len(self.seen()), 1)                  # exactly one login attempt
        self.queue()
        status2, _ = hr.Runner(self.cfg()).run()
        self.assertEqual(status2["status"], "STOPPED_TODAY")
        self.assertEqual(len(self.seen()), 1)                  # no container, no bank

    # ---------------------------------------------------------------- device trust
    def test_device_state_round_trip_encrypted_0600(self):
        self.queue()
        self.code_soon()
        s1, _ = hr.Runner(self.cfg()).run()
        self.assertTrue(s1["deviceStateSaved"])
        cred = self.root / "state" / "device-state.cred"
        self.assertEqual(oct(cred.stat().st_mode & 0o777), "0o600")
        self.assertNotIn(COOKIE_VALUE.encode(), cred.read_bytes())
        self.assertFalse(self.seen()[0]["has_device"])
        self.queue()
        self.code_soon()
        (self.root / "archive2").mkdir()     # same range is now archived (COVERED); force a second login
        s2, _ = hr.Runner(self.cfg(HAPOALIM_MAX_RUNS_PER_DAY="5", HAPOALIM_ARCHIVE_DIR=str(self.root / "archive2"))).run()
        self.assertEqual(s2["status"], "DONE")
        self.assertTrue(self.seen()[1]["device_cookie_ok"])
        self.assertEqual(s2["deviceState"], "restored")

    def test_corrupt_store_is_quarantined_and_run_continues(self):
        cred = self.root / "state" / "device-state.cred"
        cred.write_bytes(b"garbage")
        cred.chmod(0o600)
        self.queue()
        self.code_soon()
        s, _ = hr.Runner(self.cfg(HAPOALIM_DEVICE_STATE="1")).run()
        self.assertEqual(s["status"], "DONE")
        self.assertEqual(s["deviceState"], "decrypt_failed")
        # r2 (review N3): one failing run keeps the blob in place (a decrypt failure may be transient); the good
        # login below then overwrites it. See runner_fix_r2_test for the quarantine after repeated failures.
        self.assertFalse(list((self.root / "state").glob("device-state.cred.bad*")))
        self.assertFalse(self.seen()[0]["has_device"])
        self.assertTrue(s["deviceStateSaved"])                # fresh state saved after the good login

    def test_bad_json_unsafe_mode_and_expired(self):
        store = hr.DeviceStateStore(self.root / "state" / "x.cred", hr._TestCipher(), 90)
        p = store.path
        p.write_bytes(hr._TestCipher().encrypt(b"{not json"))
        p.chmod(0o600)
        self.assertEqual(store.load(), (None, "corrupt"))
        p.write_bytes(hr._TestCipher().encrypt(b"{}"))
        p.chmod(0o644)
        self.assertEqual(store.load(), (None, "unsafe"))
        old = {"v": 1, "savedAt": (time.time() - 91 * 86400) * 1000, "cookies": [{"name": "a"}]}
        p.write_bytes(hr._TestCipher().encrypt(json.dumps(old).encode()))
        p.chmod(0o600)
        self.assertEqual(store.load(), (None, "expired"))
        self.assertFalse(p.exists())
        self.assertEqual(store.load(), (None, "none"))
        os.symlink("/etc/hostname", p)
        self.assertEqual(store.load()[1], "unsafe")
        self.assertFalse(store.save({"v": 1, "cookies": []}))
        self.assertFalse(store.save({"v": 1, "cookies": [{"value": "x" * 400_000}]}))

    def test_never_saved_after_a_failed_login(self):
        self.mode("leaky-timeout")
        self.queue()
        s, _ = hr.Runner(self.cfg(HAPOALIM_OTP_TIMEOUT="1")).run()
        self.assertEqual(s["status"], "OTP_TIMEOUT")
        self.assertFalse(s["deviceStateSaved"])
        self.assertFalse((self.root / "state" / "device-state.cred").exists())

    def test_disabled_store_untouched(self):
        self.queue()
        self.code_soon()
        s, _ = hr.Runner(self.cfg(HAPOALIM_DEVICE_STATE="0")).run()
        self.assertNotIn("deviceStateSaved", s)
        self.assertFalse((self.root / "state" / "device-state.cred").exists())

    def test_systemd_creds_argv_names_the_key_never_a_path(self):
        calls = []

        def fake_run(argv, **kw):
            calls.append((argv, kw))
            return subprocess.CompletedProcess(argv, 0, stdout=b"BLOB", stderr=b"")
        with mock.patch.object(hr.subprocess, "run", fake_run):
            c = hr.SystemdCredsCipher()
            c.encrypt(b"{}")
            c.decrypt(b"BLOB")
        self.assertEqual(calls[0][0], ["/usr/bin/systemd-creds", "encrypt", "--name=hapoalim.device_state", "-", "-"])
        self.assertEqual(calls[1][0][1], "decrypt")
        self.assertEqual(calls[0][1]["env"], {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})

    def test_test_cipher_refused_for_root(self):
        with mock.patch.object(hr.os, "geteuid", return_value=0):
            self.assertFalse(hr.Config({"HAPOALIM_RUNNER_TEST_CIPHER": "1"}).test_cipher)

    def test_cal_subclass_unaffected(self):
        class Cal(hr.Runner):
            NAME = "cal"
        r = Cal(self.cfg())
        self.assertIsNone(r.device_store())
        r.write_otp_wait("x", "awaiting", 1, 2)
        self.assertFalse((self.root / "spool" / "otp-wait.json").exists())

    # ---------------------------------------------------------------- redaction
    def test_no_secret_in_status_files_or_journald_line(self):
        self.queue()
        self.code_soon()
        env = dict(os.environ, **self.env)
        out = subprocess.run([sys.executable, str(HOST / "hapoalim-runner.py")], env=env, capture_output=True,
                             text=True, timeout=60)
        self.assertRegex(out.stdout, r"^hapoalim-sync: DONE run=[0-9a-f]{16} rows=\d+ archive=ok in=\d+ new=\d+ upd=\d+\n$")
        blob = out.stdout + out.stderr + self.spool_text()
        for s in (COOKIE_VALUE, OTP, PASSWORD, USER, "devtrust"):
            self.assertNotIn(s, blob)
        self.assertTrue(json.loads((self.root / "spool" / "last-status.json").read_text())["deviceStateSaved"])


if __name__ == "__main__":
    unittest.main()
