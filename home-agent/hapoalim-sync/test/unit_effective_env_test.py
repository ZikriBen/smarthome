#!/usr/bin/env python3
"""hapoalim-fix-r2: the EFFECTIVE Environment= of hapoalim-run.service (unit file + *.service.d/*.conf, the way
systemd merges them) after install-unit.sh, on a copy of what the NUC had on 2026-12-06: a unit file with
HAPOALIM_OTP_TIMEOUT=120 and a hand-added HAPOALIM_MAX_RUNS_PER_DAY, plus limits.conf and paths.conf drop-ins.
Fails on r1/base (no install-unit.sh / no zz drop-in: the 120 stayed effective)."""
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
HOST = HERE / "host"
UNIT = "hapoalim-run.service"


def _env_assignments(value):
    # systemd: Environment= takes space-separated, optionally quoted VAR=VALUE words; an empty value resets.
    return [w for w in shlex.split(value)] if value.strip() else None


def effective_environment(systemd_dir: Path, unit: str = UNIT) -> dict:
    """systemd semantics: the unit file, then its drop-ins in lexicographic file-name order; for the same
    variable the LAST assignment wins; `Environment=` with an empty value clears everything before it."""
    files = [systemd_dir / unit]
    ddir = systemd_dir / f"{unit}.d"
    if ddir.is_dir():
        files += sorted((p for p in ddir.iterdir() if p.suffix == ".conf"), key=lambda p: p.name)
    env: dict = {}
    for f in files:
        if not f.is_file():
            continue
        section = None
        for raw in f.read_text().splitlines():
            line = raw.strip()
            if not line or line[0] in "#;":
                continue
            if line.startswith("["):
                section = line
                continue
            if section != "[Service]" or not line.startswith("Environment="):
                continue
            words = _env_assignments(line[len("Environment="):])
            if words is None:
                env = {}
                continue
            for w in words:
                k, _, v = w.partition("=")
                env[k] = v
    return env


NUC_LIKE_UNIT_LINES = """Environment=HAPOALIM_OTP_TIMEOUT=120
Environment=HAPOALIM_DAYS=45
Environment=HAPOALIM_RETENTION_DAYS=7
Environment=HAPOALIM_REPULL_DAYS=3
Environment=HAPOALIM_MAX_RUNS_PER_DAY=2
Environment=HAPOALIM_LOCAL_PATH=/srv/x-y/z.d
"""


class EffectiveUnitEnv(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="hfx-r2-unit-")
        self.root = Path(self.tmp.name)
        self.sd = self.root / "systemd"
        self.bk = self.root / "backup"
        self.sd.mkdir()
        # The NUC on 2026-12-06 (from the read-only checks): 8809beb's unit file + a hand-added MAX_RUNS line, and
        # limits.conf + paths.conf drop-ins. limits.conf here also sets the OTP to 120 (worst case: an old drop-in).
        base = (HOST / UNIT).read_text()
        base = re.sub(r"^Environment=HAPOALIM_(OTP_TIMEOUT|RUN_DEADLINE|DEVICE_STATE|DEVICE_STATE_MAX_DAYS|"
                      r"FETCH_THROUGH_TODAY|DAYS|RETENTION_DAYS|REPULL_DAYS)=.*\n", "", base, flags=re.M)
        base = base.replace("EnvironmentFile=", NUC_LIKE_UNIT_LINES + "EnvironmentFile=")
        (self.sd / UNIT).write_text(base)
        d = self.sd / f"{UNIT}.d"
        d.mkdir()
        (d / "limits.conf").write_text("[Service]\nTimeoutStartSec=15min\nEnvironment=HAPOALIM_OTP_TIMEOUT=120\n")
        (d / "paths.conf").write_text("[Service]\nReadWritePaths=/home/ben/smarthome/data/hapoalim\n")
        self.before = effective_environment(self.sd)

    def tearDown(self):
        self.tmp.cleanup()

    def install(self):
        env = dict(os.environ, SYSTEMD_DIR=str(self.sd), UNIT_BACKUP_DIR=str(self.bk), NO_DAEMON_RELOAD="1",
                   DATA_DIR="/home/ben/smarthome/data/hapoalim", INBOX_DIR="/home/ben/smarthome/home-agent/hermes/otp")
        out = subprocess.run(["bash", str(HOST / "install-unit.sh")], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out

    def test_precondition_nuc_like_otp_is_120(self):
        self.assertEqual(self.before["HAPOALIM_OTP_TIMEOUT"], "120")

    def test_after_install_otp_240_and_deadline_600_take_effect(self):
        out = self.install()
        env = effective_environment(self.sd)
        self.assertEqual(env["HAPOALIM_OTP_TIMEOUT"], "240")
        self.assertEqual(env["HAPOALIM_RUN_DEADLINE"], "600")
        self.assertEqual(env["HAPOALIM_DEVICE_STATE"], "1")
        self.assertEqual(env["HAPOALIM_FETCH_THROUGH_TODAY"], "1")
        self.assertNotIn("=", out.stdout.replace("drop-ins:", ""))     # key names only, never values

    def test_zz_dropin_is_last_in_name_order(self):
        self.install()
        names = sorted(p.name for p in (self.sd / f"{UNIT}.d").glob("*.conf"))
        self.assertEqual(names[-1], "zz-hapoalim-fix-r2.conf")
        self.assertIn("limits.conf", names)                           # never deleted

    def test_hand_added_key_is_preserved(self):
        self.install()
        env = effective_environment(self.sd)
        self.assertEqual(env.get("HAPOALIM_MAX_RUNS_PER_DAY"), "2")
        self.assertEqual(env.get("HAPOALIM_LOCAL_PATH"), "/srv/x-y/z.d")      # values with / . - survive
        self.assertTrue((self.sd / f"{UNIT}.d" / "50-preserved-local.conf").read_text().startswith(
            "# hapoalim-fix-r2 preserved-local"))

    def test_rerun_is_idempotent_and_keeps_first_backup(self):
        self.install()
        first = (self.bk / f"{UNIT}.pre-r2").read_bytes()
        self.install()
        self.assertEqual((self.bk / f"{UNIT}.pre-r2").read_bytes(), first)
        self.assertIn("HAPOALIM_OTP_TIMEOUT=120", first.decode())    # the NUC original, not our unit
        env = effective_environment(self.sd)
        self.assertEqual((env["HAPOALIM_OTP_TIMEOUT"], env.get("HAPOALIM_MAX_RUNS_PER_DAY")), ("240", "2"))

    def test_rollback_restores_the_120_world(self):
        self.install()
        rb = HOST / "uninstall-unit-r2.sh"
        env = dict(os.environ, SYSTEMD_DIR=str(self.sd), UNIT_BACKUP_DIR=str(self.bk), NO_DAEMON_RELOAD="1")
        out = subprocess.run(["bash", str(rb)], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(effective_environment(self.sd), self.before)
        self.assertFalse((self.sd / f"{UNIT}.d" / "zz-hapoalim-fix-r2.conf").exists())
        self.assertFalse((self.sd / f"{UNIT}.d" / "50-preserved-local.conf").exists())

    def test_resolver_matches_systemd_semantics(self):
        d = self.root / "sem"
        (d / "x.service.d").mkdir(parents=True)
        (d / "x.service").write_text("[Service]\nEnvironment=A=1 B=2\nEnvironment=\"C=3 4\"\n")
        (d / "x.service.d" / "b.conf").write_text("[Service]\nEnvironment=A=9\n")
        (d / "x.service.d" / "a.conf").write_text("[Service]\nEnvironment=A=5\n")
        self.assertEqual(effective_environment(d, "x.service"), {"A": "9", "B": "2", "C": "3 4"})
        (d / "x.service.d" / "c.conf").write_text("[Service]\nEnvironment=\n")
        self.assertEqual(effective_environment(d, "x.service"), {})

    def test_systemd_analyze_accepts_unit_with_dropins(self):
        if not shutil.which("systemd-analyze"):
            self.skipTest("systemd-analyze not on PATH")
        self.install()
        u = self.sd / UNIT
        body = u.read_text()
        for pat in (r"^LoadCredentialEncrypted=.*\n", r"^EnvironmentFile=.*\n", r"^Requires=docker\.service\n",
                    r"^After=docker\.service\n"):
            body = re.sub(pat, "", body, flags=re.M)
        u.write_text(re.sub(r"^ExecStart=.*\n", "ExecStart=/bin/true\n", body, flags=re.M))
        p = subprocess.run(["systemd-analyze", "verify", str(u)], capture_output=True, text=True, timeout=60)
        if p.returncode != 0 and ("/run/systemd" in p.stderr or "Permission denied" in p.stderr):
            self.skipTest("systemd-analyze verify needs /run/systemd here")
        self.assertEqual(p.returncode, 0, p.stderr[-400:])


if __name__ == "__main__":
    unittest.main()
