#!/usr/bin/env python3
"""Root host runner for ONE Bank Hapoalim sync (hapoalim-run.service, started by hapoalim-run.path when the
Command Center drops spool/request.json because Ben asked Hermes). Installed root-owned to /usr/local/lib/hapoalim/
by setup-host.sh, so an edit in the repo checkout does not change what root runs.

Order (nothing reaches the bank before step 6):
 1. delete CSVs older than HAPOALIM_RETENTION_DAYS (default 7) in HAPOALIM_OUT_DIR — every run, even refused ones;
 2. one run at a time: flock on $STATE/run.lock (non-blocking) -> LOCKED;
 3. take the request (request.json -> running.json): run_id + requested_at (the moment Ben asked);
 4. refuse if $STATE/stop-<YYYY-MM-DD> exists (Asia/Jerusalem day; written after any auth/OTP failure) -> STOPPED_TODAY,
    or if HAPOALIM_MAX_RUNS_PER_DAY runs already started today -> DAILY_LIMIT;
 5. credentials from $CREDENTIALS_DIRECTORY (systemd LoadCredentialEncrypted=, sealed by hapoalim-setup) -> NOT_CONFIGURED;
 6. count the run, start the hardened one-shot container (no mounts, no env secrets), write the credentials to its
    stdin; when it says otp_needed, wait <= HAPOALIM_OTP_TIMEOUT (240 s) for ONE hapoalim code that arrived after
    requested_at in the shared OTP inbox (otp_take.py, as the inbox owner; read once, then deleted) and pass it on stdin;
    meanwhile spool/otp-wait.json says "awaiting" + the deadline (never a code) so the CC/Hermes can tell Ben;
    the bank's device-trust cookies from the last successful login ride along on stdin (decrypted from
    $STATE/device-state.cred with systemd-creds) and come back re-captured after a successful login;
 7. CSV (0600) into HAPOALIM_OUT_DIR; merge into HAPOALIM_ARCHIVE_DIR month files + _coverage.json;
    allowlisted status into the spool; stop-for-today after STOP. Before login: COVERED short-circuit
    when the archive already covers the range. Container stdout parsed, never logged; stderr discarded.
"""
import fcntl
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Jerusalem")
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from archive import (  # noqa: E402
    ensure_archive_dir, plan_gaps, merge_sync, rows_from_payload, coverage_start, account_suffix,
    DEFAULT_REPULL_DAYS, normalize_row, day_from_any, STATUS_PENDING,
)
RUN_ID_RE = re.compile(r"^[0-9a-f]{16}$")
CSV_RE = re.compile(r"^hapoalim-\d{8}-\d{6}(?:-[a-z0-9_]+)*(?:-[0-9a-f]{4})?\.csv$")
STOP_STATUSES = {"INVALID_PASSWORD", "CHANGE_PASSWORD", "ACCOUNT_BLOCKED", "LOGIN_UNKNOWN", "OTP_TIMEOUT",
                 "OTP_REJECTED", "OTP_NO_RESULT", "OTP_FORM_CHANGED", "OTP_REQUIRED", "OTP_AMBIGUOUS",
                 "CAPTCHA_OR_BLOCK", "ACCOUNTS_FAILED", "TRANSACTIONS_FAILED", "INTERNAL_AFTER_LOGIN",
                 "RUN_TIMEOUT", "PROTOCOL_ERROR", "INTERNAL"}
# Only these report fields leave the runner (status files read by the Command Center / Hermes). No amounts,
# balances, descriptions or full account numbers ever.
REPORT_FIELDS = ("status", "stage", "stopForToday", "otpRequested", "otpDelivered", "blockedHosts", "failedHosts",
                 "seconds", "accountCount", "transactionCount", "firstDate", "lastDate", "monthsCovered",
                 "from", "to", "profileWiped", "fakeBank", "warnings",
                 "runsToday", "maxRuns",
                 "archiveNew", "archiveUpdated", "archiveSuperseded", "archiveMonths", "archiveSkipped",
                 "coverage", "retrieval", "archiveCoverageFrom", "archiveWarnings",
                 "deviceState", "deviceCookiesRestored", "deviceCookiesSaved")   # counts / state words only
# hapoalim-fix-r2 (bug C): an archive problem after a DONE bank run is a failure of the sync, never a quiet success.
ARCHIVE_FAIL_STATUSES = ("ARCHIVE_WRITE_FAILED", "ARCHIVE_INCOMPLETE")


def dropped_row_kinds(raw_rows):
    """hapoalim-fix-r3 (r2 review N2): why normalisation dropped rows -> (pending_undated, invalid).
    pending_undated: the bank lists a PENDING transaction that has no value date yet. It cannot be archived (the archive
    files rows by day) and it comes back with a date once it is booked, so it is benign and must not fail every daily
    sync. invalid: anything else (no account, a completed row without a date, an amount that is not a number)."""
    pending = invalid = 0
    for r in raw_rows:
        if not isinstance(r, dict):
            invalid += 1
            continue
        if normalize_row(dict(r)) is not None:
            continue
        acct = str(r.get("account") or r.get("account_id") or "").strip()
        if (acct and str(r.get("status") or "").strip().lower() == STATUS_PENDING
                and day_from_any(r.get("date")) is None):
            pending += 1
        else:
            invalid += 1
    return pending, invalid
DEVICE_BAD_KEEP = 3                 # at most this many quarantined device-state blobs (only our own names)
DEVICE_BAD_RE = re.compile(r"^device-state\.cred\.bad(?:-[0-9]{10})?$")
DEVICE_DECRYPT_RETRY_S = 2.0        # one retry: a busy TPM / slow systemd-creds must not cost an SMS
DEVICE_DECRYPT_FAILS_TO_QUARANTINE = 2   # consecutive runs whose decrypt failed before the blob is moved aside
DEVICE_SAVED_FUTURE_S = 300         # same bound as the container (savedAt <= now + 5 min)
REQUEST_MAX_AGE = 15 * 60
DEVICE_CRED_NAME = "hapoalim.device_state"     # systemd-creds --name binding (the key itself is the host's)
DEVICE_STATE_MAX_BYTES = 300_000
DEVICE_STORE_WORDS = ("none", "ok", "corrupt", "expired", "unsafe", "decrypt_failed")


def env_int(env, name, default, lo, hi):
    value = str(env.get(name, "")).strip()
    return int(value) if value.isdigit() and lo <= int(value) <= hi else default


class Config:
    def __init__(self, env=None):
        env = os.environ if env is None else env
        self.image = env.get("HAPOALIM_SYNC_IMAGE", "").strip()
        self.out_dir = Path(env.get("HAPOALIM_OUT_DIR", "/home/ben/smarthome/data/hapoalim/out"))
        self.out_uid = env_int(env, "HAPOALIM_OUT_UID", 1000, 0, 2**31)
        self.out_gid = env_int(env, "HAPOALIM_OUT_GID", 1000, 0, 2**31)
        self.retention_days = env_int(env, "HAPOALIM_RETENTION_DAYS", 7, 1, 365)
        self.inbox_db = Path(env.get("HAPOALIM_INBOX_DB", "/home/ben/smarthome/home-agent/hermes/otp/codes.sqlite"))
        self.state_dir = Path(env.get("HAPOALIM_STATE_DIR", "/var/lib/hapoalim"))
        self.spool_dir = Path(env.get("HAPOALIM_SPOOL_DIR", "/var/lib/hapoalim-spool"))
        self.otp_timeout = env_int(env, "HAPOALIM_OTP_TIMEOUT", 240, 1, 290)
        self.days = env_int(env, "HAPOALIM_DAYS", 45, 1, 365)
        self.max_runs = env_int(env, "HAPOALIM_MAX_RUNS_PER_DAY", 3, 1, 10)
        self.deadline = env_int(env, "HAPOALIM_RUN_DEADLINE", 600, 60, 1800)
        # hapoalim-fix-r1: a sync always fetches through the server's today (a model-supplied end date never
        # limits a login), and the device-trust store (0 = off; files are kept, just not used).
        self.fetch_through_today = env.get("HAPOALIM_FETCH_THROUGH_TODAY", "1").strip() != "0"
        self.device_state = env.get("HAPOALIM_DEVICE_STATE", "1").strip() != "0"
        self.device_state_max_days = env_int(env, "HAPOALIM_DEVICE_STATE_MAX_DAYS", 90, 1, 400)
        self.creds_binary = "/usr/bin/systemd-creds"
        # Tests only (refused for root, like test_exec): a reversible non-crypto stand-in for systemd-creds.
        self.test_cipher = bool(env.get("HAPOALIM_RUNNER_TEST_CIPHER")) and os.geteuid() != 0
        self.container_uid = env_int(env, "HAPOALIM_CONTAINER_UID", 65534, 1, 2**31)
        self.container_gid = env_int(env, "HAPOALIM_CONTAINER_GID", 65534, 1, 2**31)
        self.mask_accounts = "0" if env.get("HAPOALIM_MASK_ACCOUNTS", "1").strip() == "0" else "1"
        self.extra_hosts = re.sub(r"[^a-z0-9., -]", "", env.get("HAPOALIM_EXTRA_HOSTS", "").lower())[:200]
        self.creds_dir = env.get("CREDENTIALS_DIRECTORY", "")
        self.archive_dir = Path(env.get(
            "HAPOALIM_ARCHIVE_DIR", "/home/ben/smarthome/data/hapoalim/archive"))
        self.repull_days = env_int(env, "HAPOALIM_REPULL_DAYS", DEFAULT_REPULL_DAYS, 0, 30)
        # Tests only: run a local command instead of docker. Refused for root, so a deployed unit can never use it.
        self.test_exec = None
        if env.get("HAPOALIM_RUNNER_TEST_EXEC") and os.geteuid() != 0:
            self.test_exec = json.loads(env["HAPOALIM_RUNNER_TEST_EXEC"])


def today(now=None):
    return datetime.fromtimestamp(time.time() if now is None else now, TZ).strftime("%Y-%m-%d")


def atomic_write(path, data, mode=0o640, uid=None, gid=None):
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
        os.chmod(tmp, mode)
        if uid is not None and os.geteuid() == 0:
            os.chown(tmp, uid, gid)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class SystemdCredsCipher:
    """Encryption at rest with the HOST's systemd credential key (TPM2 when present, else the root-only
    /var/lib/systemd/credential.secret): the same mechanism as the bank credentials (hapoalim-setup). We never
    read or hold a key; the blob is bound to the credential NAME below. stderr is never logged."""

    def __init__(self, binary="/usr/bin/systemd-creds"):
        self.binary = binary

    def _run(self, verb, data):
        out = subprocess.run([self.binary, verb, f"--name={DEVICE_CRED_NAME}", "-", "-"], input=data,
                             capture_output=True, timeout=30, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
        if out.returncode != 0 or not out.stdout:
            raise ValueError(f"systemd-creds {verb} failed")
        return out.stdout

    def encrypt(self, data):
        return self._run("encrypt", data)

    def decrypt(self, data):
        return self._run("decrypt", data)


class _TestCipher:
    """Tests only (Config refuses it for root). NOT encryption."""
    MAGIC = b"TESTCIPHER1:"

    def encrypt(self, data):
        import base64
        return self.MAGIC + base64.b64encode(data[::-1])

    def decrypt(self, data):
        import base64
        if not data.startswith(self.MAGIC):
            raise ValueError("bad blob")
        return base64.b64decode(data[len(self.MAGIC):], validate=True)[::-1]


class DeviceStateStore:
    """$STATE/device-state.cred: root 0600, encrypted. load() never raises: a corrupt/undecryptable/unsafe file
    is moved aside to device-state.cred.bad (0600) and the run continues as a fresh device (= an SMS, as before)."""

    def __init__(self, path, cipher, max_days=90, clock=time.time):
        self.path, self.cipher, self.max_days, self.clock = Path(path), cipher, max_days, clock

    def _quarantine(self):
        """r2 (N3): never follow a link. A symlink (or anything not a regular file) is unlinked, never renamed and
        chmodded (os.chmod follows links: it would chmod the TARGET). A regular file is renamed to
        device-state.cred.bad-<unix time>, then fchmod'ed through an O_NOFOLLOW fd. Old .bad files are pruned."""
        import stat as _stat
        try:
            st = os.lstat(self.path)
        except OSError:
            return
        if not _stat.S_ISREG(st.st_mode):
            try:
                if _stat.S_ISDIR(st.st_mode):
                    os.rename(self.path, self.path.with_name(f"{self.path.name}.bad-{int(self.clock()):010d}"))
                else:
                    os.unlink(self.path)            # unlink removes the link itself, never its target
            except OSError:
                pass
            self.prune_bad()
            return
        bad = self.path.with_name(f"{self.path.name}.bad-{int(self.clock()):010d}")
        try:
            os.replace(self.path, bad)
            fd = os.open(bad, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                os.fchmod(fd, 0o600)
            finally:
                os.close(fd)
        except OSError:
            try:
                self.path.unlink()
            except OSError:
                pass
        self.prune_bad()

    def prune_bad(self):
        """Keep at most DEVICE_BAD_KEEP quarantined blobs and none older than max_days. Only names this code
        creates (device-state.cred.bad / .bad-<10 digits>) and only regular files or links are removed."""
        import stat as _stat
        try:
            names = [p for p in self.path.parent.iterdir() if DEVICE_BAD_RE.fullmatch(p.name)
                     and p.name.startswith(self.path.name)]
        except OSError:
            return 0
        entries = []
        for p in names:
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if _stat.S_ISREG(st.st_mode) or _stat.S_ISLNK(st.st_mode):
                entries.append((st.st_mtime, p))
        entries.sort(reverse=True)
        removed = 0
        for i, (mtime, p) in enumerate(entries):
            if i >= DEVICE_BAD_KEEP or self.clock() - mtime > self.max_days * 86400:
                try:
                    os.unlink(p)
                    removed += 1
                except OSError:
                    pass
        return removed

    def _fails_path(self):
        return self.path.with_name(self.path.name + ".decrypt-fails")

    def _decrypt_failed(self):
        """r2 (N3): a decrypt failure can be transient (TPM busy, 30 s timeout). The blob stays in place; only the
        DEVICE_DECRYPT_FAILS_TO_QUARANTINE-th consecutive failing run moves it aside. A good login overwrites it."""
        p = self._fails_path()
        try:
            n = int(p.read_text().strip() or 0) if p.is_file() and not p.is_symlink() else 0
        except (OSError, ValueError):
            n = 0
        n += 1
        if n >= DEVICE_DECRYPT_FAILS_TO_QUARANTINE:
            self._quarantine()
            try:
                p.unlink()
            except OSError:
                pass
            return
        try:
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as handle:
                handle.write(f"{n}\n")
        except OSError:
            pass

    def _decrypt_ok(self):
        try:
            self._fails_path().unlink()
        except OSError:
            pass

    def load(self):
        """-> (state dict | None, word in DEVICE_STORE_WORDS)"""
        try:
            st = os.lstat(self.path)
        except FileNotFoundError:
            return None, "none"
        except OSError:
            return None, "unsafe"
        import stat as _stat
        if (not _stat.S_ISREG(st.st_mode) or st.st_mode & 0o077 or st.st_uid != os.geteuid()
                or st.st_size > 2 * DEVICE_STATE_MAX_BYTES):
            self._quarantine()
            return None, "unsafe"
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as handle:
                blob = handle.read(2 * DEVICE_STATE_MAX_BYTES + 1)
        except OSError:
            return None, "unsafe"
        plain = None
        try:
            for attempt in (0, 1):
                try:
                    plain = self.cipher.decrypt(blob)
                    break
                except Exception:
                    if attempt == 0 and DEVICE_DECRYPT_RETRY_S > 0:
                        time.sleep(DEVICE_DECRYPT_RETRY_S)
        finally:
            blob = None
        if plain is None:
            self._decrypt_failed()
            return None, "decrypt_failed"
        self._decrypt_ok()
        try:
            state = json.loads(plain.decode("utf-8"))
            saved = float(state["savedAt"]) / 1000.0
            if not (isinstance(state, dict) and state.get("v") == 1 and isinstance(state.get("cookies"), list)):
                raise ValueError("shape")
            # r2 (N4): savedAt must be a real past time (NaN/inf/future never expires otherwise).
            import math as _math
            if not _math.isfinite(saved) or saved <= 0 or saved > self.clock() + DEVICE_SAVED_FUTURE_S:
                raise ValueError("savedAt")
        except Exception:
            self._quarantine()
            return None, "corrupt"
        finally:
            plain = None
        if self.clock() - saved > self.max_days * 86400:
            try:
                self.path.unlink()
            except OSError:
                pass
            return None, "expired"
        return state, "ok"

    def save(self, state):
        """Encrypt + atomic 0600 write. -> bool. Only called after a successful login."""
        try:
            if not (isinstance(state, dict) and state.get("v") == 1 and isinstance(state.get("cookies"), list)
                    and state["cookies"]):
                return False
            plain = json.dumps(state, separators=(",", ":")).encode("utf-8")
            if len(plain) > DEVICE_STATE_MAX_BYTES:
                return False
            blob = self.cipher.encrypt(plain)
            plain = None
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(blob)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.chmod(tmp, 0o600)
                os.replace(tmp, self.path)
                self._decrypt_ok()
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            return True
        except Exception:
            return False


def cleanup_old_csv(out_dir, retention_days, now=None, pattern=None):
    """Delete hapoalim-*.csv (or `pattern`) older than retention_days. Returns the number deleted. Never follows symlinks."""
    now = time.time() if now is None else now
    pattern = pattern or CSV_RE
    removed = 0
    try:
        entries = list(os.scandir(out_dir))
    except OSError:
        return 0
    for entry in entries:
        if not pattern.match(entry.name) or not entry.is_file(follow_symlinks=False):
            continue
        try:
            if now - entry.stat(follow_symlinks=False).st_mtime > retention_days * 86400:
                os.unlink(entry.path)
                removed += 1
        except OSError:
            pass
    return removed


class Runner:
    # Subclass hooks (host/cal-runner.py). The defaults ARE the Hapoalim behaviour.
    NAME = "hapoalim"                      # container name prefix + out/ CSV prefix
    CSV_PATTERN = CSV_RE                   # retention cleanup
    STOP = STOP_STATUSES
    FIELDS = REPORT_FIELDS
    OTP_SITE = None                        # None: otp_take.py default site (hapoalim)

    def __init__(self, cfg, clock=time.time):
        self.cfg = cfg
        self.clock = clock
        self.t0 = clock()

    # ------------------------------------------------------------------ hapoalim-fix-r1 (Hapoalim only)
    def _hapoalim(self):
        return self.NAME == "hapoalim"      # cal-runner.py subclasses Runner: none of this applies to Cal

    def device_store(self):
        if not (self._hapoalim() and getattr(self.cfg, "device_state", False)):
            return None
        cipher = _TestCipher() if getattr(self.cfg, "test_cipher", False) else SystemdCredsCipher(self.cfg.creds_binary)
        return DeviceStateStore(self.cfg.state_dir / "device-state.cred", cipher,
                                self.cfg.device_state_max_days, self.clock)

    def write_otp_wait(self, run_id, state, started_at, deadline_at):
        """spool/otp-wait.json: state word + times, NEVER a code. Read by the CC (hapoalim_status.otp_wait)."""
        if not self._hapoalim():
            return
        body = json.dumps({"state": state, "run_id": run_id, "started_at": started_at, "deadline_at": deadline_at,
                           "updated_at": self.clock()}) + "\n"
        try:
            atomic_write(self.cfg.spool_dir / "otp-wait.json", body, 0o640)
        except OSError:
            pass

    # ------------------------------------------------------------------ state
    def stop_file(self, now=None):
        return self.cfg.state_dir / f"stop-{today(now)}"

    def runs_file(self, now=None):
        return self.cfg.state_dir / f"runs-{today(now)}"

    def runs_today(self):
        try:
            return int(self.runs_file().read_text().strip() or "0")
        except (OSError, ValueError):
            return 0

    def publish_runs(self):
        """Mirror today's counter + the EFFECTIVE max (unit env / drop-ins such as limits.conf) into the
        spool as runs-today.json, the only host state the Command Center can read. The runs file in the
        root-only state dir stays the authority (plain integer, unchanged format)."""
        body = json.dumps({"date": today(), "runs": self.runs_today(), "max_runs": self.cfg.max_runs,
                           "updated_at": self.clock()}) + "\n"
        atomic_write(self.cfg.spool_dir / "runs-today.json", body, 0o640)

    def write_stop(self, status):
        atomic_write(self.stop_file(), json.dumps({"status": status, "at": self.clock()}) + "\n", 0o600)

    def prune_state(self):
        keep = {self.stop_file().name, self.runs_file().name}
        for path in list(self.cfg.state_dir.glob("stop-*")) + list(self.cfg.state_dir.glob("runs-*")):
            if path.name not in keep:
                try:
                    path.unlink()
                except OSError:
                    pass
        for path in self.cfg.spool_dir.glob("status-*.json"):
            try:
                if self.clock() - path.stat().st_mtime > 2 * 86400:
                    path.unlink()
            except OSError:
                pass

    # ------------------------------------------------------------------ request
    def take_request(self, claim=True):
        """claim=True: request.json -> running.json (ours). claim=False (another run holds the lock): read and drop
        request.json without touching that run's running.json."""
        req, running = self.cfg.spool_dir / "request.json", self.cfg.spool_dir / "running.json"
        if not claim:
            running = self.cfg.spool_dir / f".refused-{os.getpid()}.json"
        try:
            os.replace(req, running)
        except FileNotFoundError:
            return None
        try:
            data = json.loads(running.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        run_id = str(data.get("run_id", "")) if isinstance(data, dict) else ""
        try:
            requested_at = float(data.get("requested_at"))
        except (TypeError, ValueError, AttributeError):
            requested_at = 0.0
        actions = data.get("actions") if isinstance(data, dict) and isinstance(data.get("actions"), list) else None
        if not claim:
            try:
                running.unlink()
            except OSError:
                pass
        return {"run_id": run_id if RUN_ID_RE.fullmatch(run_id) else None, "requested_at": requested_at,
                "actions": actions}

    def publish(self, run_id, status, last=True):
        body = json.dumps(status, ensure_ascii=False) + "\n"
        if run_id:
            atomic_write(self.cfg.spool_dir / f"status-{run_id}.json", body, 0o640)
        if last:
            atomic_write(self.cfg.spool_dir / "last-status.json", body, 0o640)

    # ------------------------------------------------------------------ container
    def container_argv(self, run_id):
        if self.cfg.test_exec:
            return list(self.cfg.test_exec)
        uid, gid = self.cfg.container_uid, self.cfg.container_gid
        argv = ["docker", "run", "--rm", "-i", "--name", f"{self.NAME}-sync-{run_id}",
                "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--pids-limit", "512", "--memory", "2g", "--shm-size", "256m",
                "--tmpfs", "/tmp:rw,nosuid,nodev,size=512m",
                "--tmpfs", f"/profile:rw,nosuid,nodev,size=256m,mode=0700,uid={uid},gid={gid}",
                "--user", f"{uid}:{gid}", "--log-driver", "none",
                "-e", f"HAPOALIM_DAYS={self.cfg.days}",
                "-e", f"HAPOALIM_MASK_ACCOUNTS={self.cfg.mask_accounts}",
                "-e", f"HAPOALIM_OTP_WAIT_MS={(self.cfg.otp_timeout + 30) * 1000}"]
        if self.cfg.extra_hosts:
            argv += ["-e", f"HAPOALIM_EXTRA_HOSTS={self.cfg.extra_hosts}"]
        return argv + [self.cfg.image]

    def credential_payload(self, creds):
        return {"userCode": creds[0], "password": creds[1]}

    def read_credentials(self):
        if not self.cfg.creds_dir:
            return None
        try:
            user = (Path(self.cfg.creds_dir) / "hapoalim.user_code").read_text(encoding="utf-8").strip()
            password = (Path(self.cfg.creds_dir) / "hapoalim.password").read_text(encoding="utf-8").rstrip("\r\n")
        except OSError:
            return None
        return (user, password) if user and password else None

    def wait_for_code(self, since):
        """One hapoalim code from the shared inbox, as the inbox owner. {"code"} | {"error"}."""
        argv = [sys.executable, str(HERE / "otp_take.py"), str(self.cfg.inbox_db), repr(since), str(self.cfg.otp_timeout)]
        if self.OTP_SITE:
            argv.append(self.OTP_SITE)
        kwargs = {}
        if os.geteuid() == 0:
            try:
                st = self.cfg.inbox_db.parent.stat()
            except OSError:
                return {"error": "OTP_TIMEOUT"}
            if st.st_uid == 0:
                return {"error": "OTP_TIMEOUT"}  # never read a root-owned inbox as root: misconfigured
            kwargs = {"user": st.st_uid, "group": st.st_gid, "extra_groups": []}
        try:
            out = subprocess.run(argv, capture_output=True, text=True, timeout=self.cfg.otp_timeout + 20,
                                 env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, **kwargs).stdout
            reply = json.loads(out.strip().splitlines()[-1])
        except Exception:
            return {"error": "OTP_TIMEOUT"}
        if isinstance(reply.get("code"), str) and re.fullmatch(r"[0-9]{4,8}", reply["code"]):
            return {"code": reply["code"]}
        return {"error": "OTP_AMBIGUOUS" if reply.get("error") == "OTP_AMBIGUOUS" else "OTP_TIMEOUT"}

    def run_container(self, run_id, creds, since, actions=None):
        """-> (report dict, files list, otp_wait str or None)."""
        proc = subprocess.Popen(self.container_argv(run_id), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1)
        lines = queue.Queue()

        def pump():
            try:
                for line in proc.stdout:
                    lines.put(line)
            finally:
                lines.put(None)

        threading.Thread(target=pump, daemon=True).start()
        otp_wait = None
        payload = self.credential_payload(creds)
        if actions:
            payload["actions"] = actions
        if getattr(self, "_device_in", None) is not None:
            payload["deviceState"] = self._device_in
        self._device_in = None
        self._device_out = None
        self._otp_wait_seconds = None
        try:
            proc.stdin.write(json.dumps(payload) + "\n")
            proc.stdin.flush()
        except OSError:
            pass
        creds = payload = None
        deadline = self.t0 + self.cfg.deadline
        report, files = None, []
        try:
            while True:
                left = deadline - self.clock()
                if left <= 0:
                    report = {"status": "RUN_TIMEOUT", "stage": "unknown"}
                    break
                try:
                    line = lines.get(timeout=min(left, 5))
                except queue.Empty:
                    continue
                if line is None:
                    break
                try:
                    event = json.loads(line)
                except ValueError:
                    continue  # never echo a non-protocol line
                if not isinstance(event, dict):
                    continue
                if event.get("event") == "otp_needed" and otp_wait is None:
                    w0 = self.clock()
                    self.write_otp_wait(run_id, "awaiting", w0, w0 + self.cfg.otp_timeout)
                    got = self.wait_for_code(since)
                    otp_wait = "delivered" if "code" in got else got["error"]
                    self._otp_wait_seconds = round(self.clock() - w0)
                    self.write_otp_wait(run_id, {"delivered": "delivered", "OTP_AMBIGUOUS": "ambiguous"}.get(
                        otp_wait, "timeout"), w0, w0 + self.cfg.otp_timeout)
                    reply = {"otp": got["code"]} if "code" in got else {"otp": None, "error": got["error"]}
                    del got
                    try:
                        proc.stdin.write(json.dumps(reply) + "\n")
                        proc.stdin.flush()
                    except OSError:
                        pass
                    del reply
                elif event.get("event") == "result":
                    report = event.get("report") if isinstance(event.get("report"), dict) else None
                    raw = event.get("files")
                    if isinstance(raw, list):
                        files = [f for f in raw if isinstance(f, dict) and isinstance(f.get("body"), str)]
                    elif isinstance(event.get("csv"), str):  # legacy single-csv
                        files = [{"kind": "csv", "nameHint": "checking_transactions", "body": event["csv"]}]
                    dev = event.get("deviceState")
                    if self._hapoalim() and isinstance(dev, dict):
                        self._device_out = dev      # held in memory only until DeviceStateStore.save
                    break
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                if proc.stdout:
                    proc.stdout.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                if not self.cfg.test_exec:
                    subprocess.run(["docker", "kill", f"{self.NAME}-sync-{run_id}"], capture_output=True, timeout=30)
                proc.kill()
                proc.wait(timeout=10)
        if report is None:
            report = {"status": "PROTOCOL_ERROR", "stage": "unknown"}
        return report, files, otp_wait

    def write_files(self, files):
        """Write action output files (CSVs) to out_dir. Returns [{name, path, rows, kind, nameHint}]."""
        out = self.cfg.out_dir
        if not out.is_dir():
            os.makedirs(out, mode=0o700, exist_ok=True)
            if os.geteuid() == 0:
                os.chown(out, self.cfg.out_uid, self.cfg.out_gid)
        stamp = datetime.fromtimestamp(self.clock(), TZ).strftime("%Y%m%d-%H%M%S")
        written = []
        files = [f for f in files if (f.get("kind") or "csv") != "archive_rows"]
        for i, f in enumerate(files):
            kind = f.get("kind") or "csv"
            hint = re.sub(r"[^a-z0-9_]+", "", str(f.get("nameHint") or kind).lower())[:40] or kind
            pfx = self.NAME
            name = f"{pfx}-{stamp}-{hint}.csv" if len(files) == 1 else f"{pfx}-{stamp}-{hint}-{i+1}.csv"
            if not self.CSV_PATTERN.match(name.replace(hint, "x") if False else name) and not name.endswith(".csv"):
                name = f"{pfx}-{stamp}-{i+1}.csv"
            # Accept our own naming even when hint has underscores (CSV_RE is for retention cleanup).
            if (out / name).exists():
                name = f"{pfx}-{stamp}-{hint}-{os.urandom(2).hex()}.csv"
            atomic_write(out / name, f["body"], 0o600, self.cfg.out_uid, self.cfg.out_gid)
            written.append({"name": name, "path": str(out / name), "kind": kind, "nameHint": hint,
                            "rows": max(f["body"].count("\n") - 1, 0)})
        return written


    def _action_range(self, request):
        actions = request.get("actions") or []
        from_s = to_s = None
        for a in actions:
            if isinstance(a, dict) and a.get("name") == "checking_transactions":
                from_s = a.get("from") or from_s
                to_s = a.get("to") or to_s
        today_s = today()
        if not to_s:
            to_s = today_s
        if not from_s:
            from datetime import timedelta
            d = datetime.fromtimestamp(self.clock(), TZ).date() - timedelta(days=self.cfg.days)
            from_s = d.isoformat()
        return str(from_s), str(to_s)

    def maybe_covered(self, request):
        """If the archive already covers the requested range (+repull), skip login."""
        try:
            from_s, to_s = self._action_range(request)
            ensure_archive_dir(self.cfg.archive_dir, uid=self.cfg.out_uid, gid=self.cfg.out_gid)
            plan = plan_gaps(
                self.cfg.archive_dir, from_s, to_s,
                repull_days=self.cfg.repull_days, now=self.clock(),
            )
        except Exception:
            return None
        if not plan.get("covered") and self._hapoalim() and getattr(self.cfg, "fetch_through_today", False):
            # hapoalim-fix-r1: an explicit, already-archived past range is still answered from the archive
            # (above); anything that needs a login is fetched THROUGH TODAY, so a model-supplied past end date
            # (2026-12-06: Hermes believed it was 11.11) can never leave the newest days unsynced.
            today_s = today(self.clock())
            if to_s < today_s:
                try:
                    plan = plan_gaps(self.cfg.archive_dir, from_s, today_s,
                                     repull_days=self.cfg.repull_days, now=self.clock())
                except Exception:
                    return None
                to_s = today_s
            if not plan.get("covered"):
                # The CC already starts a few archived days back (overlap, deduped by merge_sync): keep that start.
                plan = dict(plan, fetch_from=min(str(plan.get("fetch_from") or from_s), from_s), fetch_to=to_s)
        if plan.get("covered"):
            return {
                "status": "COVERED", "stage": "archive",
                "from": from_s, "to": to_s,
                "coverage": {k: plan[k] for k in ("gaps", "accounts", "repull_days") if k in plan},
                "accountCount": len(plan.get("accounts") or []),
            }
        request["_fetch_from"] = plan.get("fetch_from") or from_s
        request["_fetch_to"] = plan.get("fetch_to") or to_s
        request["_gap_plan"] = {k: plan[k] for k in ("gaps", "fetch_from", "fetch_to", "repull_days") if k in plan}
        return None

    def ingest_archive(self, request, files, report):
        """Merge every archive_rows payload (one per checking_transactions action) into the archive.
        Each payload carries the window the action really fetched (after the library clamp), so each
        is merged with its own coverage window."""
        payloads = []
        self._ingest_trace = trace = {"step": "parse", "badPayloads": 0}
        for f in files or []:
            if f.get("kind") != "archive_rows":
                continue
            try:
                payload = json.loads(f["body"])
            except (ValueError, TypeError):
                trace["badPayloads"] += 1
                continue
            if isinstance(payload, dict) and payload.get("from") and payload.get("to"):
                payloads.append(payload)
            else:
                trace["badPayloads"] += 1
        if not payloads:
            # Older image without archive_rows: do NOT merge the masked CSV (wrong suffix). Coverage stays
            # unchanged; rebuild the image with setup-host.sh.
            return {"archiveSkipped": "no archive_rows payload (old image?)"}
        out = {"archiveNew": 0, "archiveUpdated": 0, "archiveSuperseded": 0, "archiveMonths": [],
               "archiveCoverageFrom": {}, "archiveWarnings": [],
               # r2 (bug C): row accounting, so "the bank returned N rows, the archive kept M" is always visible.
               "archiveRowsIn": 0, "archiveRowsKept": 0, "archiveRowsDropped": 0,
               # r3 (r2 review N2): the dropped rows split by reason; only invalid ones fail the sync.
               "archiveRowsPendingUndated": 0, "archiveRowsInvalid": 0,
               "archiveCoverageSkipped": 0, "archiveBadPayloads": trace["badPayloads"]}
        for payload in payloads:
            raw_rows = payload.get("rows") if isinstance(payload.get("rows"), list) else []
            rows = rows_from_payload(payload)
            out["archiveRowsIn"] += len(raw_rows)
            out["archiveRowsKept"] += len(rows)
            out["archiveRowsDropped"] += len(raw_rows) - len(rows)
            if len(raw_rows) != len(rows):
                pend, bad = dropped_row_kinds(raw_rows)
                out["archiveRowsPendingUndated"] += pend
                # never less than the plain difference: a row lost anywhere else (key_rows) still counts as invalid
                out["archiveRowsInvalid"] += max(bad, len(raw_rows) - len(rows) - pend)
            rng_from, rng_to = str(payload["from"]), str(payload["to"])
            accts = [str(a) for a in (payload.get("accounts") or []) if a]
            # Coverage only for what the bank really returned (fix3): per account, from the scraper's
            # retrieval metadata, or the >=cap / late-first-row heuristic when it is missing.
            retrieval = payload.get("retrieval") if isinstance(payload.get("retrieval"), dict) else {}
            by_acct4 = {}
            for r in rows:
                by_acct4.setdefault(r["acct4"], []).append(r)
            ret_by_acct4 = {account_suffix(k): v for k, v in retrieval.items() if isinstance(v, dict)}
            cov_from = {}
            for acct4 in sorted(set(by_acct4) | {account_suffix(a) for a in accts}):
                start, warns = coverage_start(by_acct4.get(acct4, []), rng_from, rng_to,
                                              retrieval=ret_by_acct4.get(acct4))
                cov_from[acct4] = start
                out["archiveWarnings"].extend(f"…{acct4}: {w}" for w in warns)
            out["archiveCoverageSkipped"] += sum(1 for v in cov_from.values() if v is None)
            trace["step"] = "merge"
            result = merge_sync(
                self.cfg.archive_dir, rows,
                range_from=rng_from, range_to=rng_to,
                run_id=str(request.get("run_id") or ""), source="sync",
                uid=self.cfg.out_uid, gid=self.cfg.out_gid, now=self.clock(),
                accounts=accts, coverage_from=cov_from,
                coverage_warning="; ".join(out["archiveWarnings"]) or None,
                trace=trace,
            )
            out["archiveCoverageFrom"].update(result.get("coverage_from") or {})
            out["archiveNew"] += result.get("new", 0)
            out["archiveUpdated"] += result.get("updated", 0)
            out["archiveSuperseded"] += result.get("superseded", 0)
            out["archiveMonths"] = sorted(set(out["archiveMonths"]) | set(result.get("months") or []))
        if out["archiveRowsPendingUndated"]:
            out["archiveWarnings"].append(f"{out['archiveRowsPendingUndated']} pending row(s) without a date not archived "
                                          "(they are archived once the bank books them)")
        trace["step"] = "done"
        return out

    @staticmethod
    def archive_verdict(extra):
        """r2 (bug C): None when the archive took everything the bank returned, else the reason word."""
        if extra.get("archiveSkipped"):
            return "no_archive_rows"
        if extra.get("archiveBadPayloads"):
            return "bad_payload"
        dropped = extra.get("archiveRowsDropped") or 0
        if dropped:
            # r3 (r2 review N2): pending rows without a date alone are benign (warning + count) as long as something was
            # kept; an invalid row, or a run that kept nothing, still fails loudly.
            benign = extra.get("archiveRowsPendingUndated") or 0
            if extra.get("archiveRowsInvalid", dropped) or benign < dropped or not extra.get("archiveRowsKept"):
                return "rows_dropped"
        if extra.get("archiveCoverageSkipped"):
            return "coverage_not_updated"
        return None

    # ------------------------------------------------------------------ main
    def run(self):
        cfg = self.cfg
        os.umask(0o077)
        cfg.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            self.publish_runs()
        except OSError:
            pass
        removed = cleanup_old_csv(cfg.out_dir, cfg.retention_days, self.clock(), self.CSV_PATTERN)
        lock = open(cfg.state_dir / "run.lock", "a+")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            request = self.take_request(claim=False)
            lock.close()
            if request is None:
                return None, 3
            return self.finish(request, {"status": "LOCKED", "stage": "preflight"}, publish_last=False), 3
        try:
            self.prune_state()
            request = self.take_request()
            if request is None:
                return None, 0  # the path unit fired without a request (or a duplicate trigger)
            status, code = self._run_locked(request, removed)
            return status, code
        finally:
            try:
                (cfg.spool_dir / "running.json").unlink()
            except OSError:
                pass
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()

    def _run_locked(self, request, removed):
        cfg = self.cfg
        now = self.clock()
        if not request["run_id"] or not (now - REQUEST_MAX_AGE <= request["requested_at"] <= now + 5):
            return self.finish(request, {"status": "BAD_REQUEST", "stage": "preflight"}), 2
        if self.stop_file().exists():
            return self.finish(request, {"status": "STOPPED_TODAY", "stage": "preflight"}), 2
        # COVERED needs no login, so it is answered even at the daily limit (and never counted).
        covered = self.maybe_covered(request)
        if covered is not None:
            return self.finish(request, covered, {"csvRemovedByRetention": removed}), 0
        if self.runs_today() >= cfg.max_runs:
            return self.finish(request, {"status": "DAILY_LIMIT", "stage": "preflight",
                                         "runsToday": self.runs_today(), "maxRuns": cfg.max_runs}), 2
        if not cfg.image and not cfg.test_exec:
            return self.finish(request, {"status": "NOT_CONFIGURED", "stage": "preflight"}), 2
        creds = self.read_credentials()
        if creds is None:
            return self.finish(request, {"status": "NOT_CONFIGURED", "stage": "preflight"}), 2
        actions = self.plan_actions(request)
        atomic_write(self.runs_file(), f"{self.runs_today() + 1}\n", 0o600)   # counted BEFORE the bank
        try:
            self.publish_runs()
        except OSError:
            pass
        since = max(request["requested_at"], now - REQUEST_MAX_AGE)
        store = self.device_store()
        store_word = None
        if store is not None:
            self._device_in, store_word = store.load()
        report, files, otp_wait = self.run_container(request["run_id"], creds, since, actions)
        creds = None
        self._device_in = None
        extra = {"otpWait": otp_wait, "csvRemovedByRetention": removed}
        if self._otp_wait_seconds is not None:
            extra["otpWaitSeconds"] = self._otp_wait_seconds
        if self._hapoalim() and cfg.fetch_through_today:
            extra["fetchThroughToday"] = True
        if store is not None:
            dev_out, self._device_out = self._device_out, None
            # Saved only when the container says the login succeeded (actions ran), never after an auth failure.
            ok_login = report.get("stage") in ("done", "actions")
            extra["deviceStateSaved"] = bool(ok_login and dev_out is not None and store.save(dev_out))
            dev_out = None
            if store_word in ("corrupt", "expired", "unsafe", "decrypt_failed"):
                report = dict(report, deviceState=store_word)   # what the store saw beats the container's "none"
        else:
            self._device_out = None
        if request.get("_gap_plan"):
            extra["coverage"] = request["_gap_plan"]
        r2 = self._hapoalim()
        if r2 and report.get("status") == "DONE" and not files:
            # r2 (bug C): a DONE without any file is not a sync (nothing could reach the archive).
            report = dict(report, status="ARCHIVE_INCOMPLETE")
            extra["archive"] = {"ok": False, "reason": "no_files"}
        if report.get("status") == "DONE" and files:
            csv_failed = False
            try:
                written = self.write_files(files)
                extra["files"] = [{"name": w["name"], "path": w["path"], "rows": w["rows"],
                                   "kind": w["kind"], "nameHint": w["nameHint"]} for w in written]
                if written:
                    extra.update(csv=written[0]["name"], csvPath=written[0]["path"], csvRows=written[0]["rows"])
            except OSError as exc:
                csv_failed = True
                report = dict(report, status="CSV_WRITE_FAILED")
                if r2:
                    extra["csvError"] = {"type": type(exc).__name__, "errno": _errno_word(exc)}
            # r2 (bug C): the archive is the source of truth; an out/ CSV problem must not also lose the archive.
            if report.get("status") == "DONE" or (r2 and csv_failed):
                try:
                    extra.update(self.ingest_archive(request, files, report))
                except Exception as exc:
                    report = dict(report, status="ARCHIVE_WRITE_FAILED")
                    if r2:
                        trace = getattr(self, "_ingest_trace", None) or {}
                        extra["archiveError"] = {"type": type(exc).__name__, "errno": _errno_word(exc),
                                                 "step": str(trace.get("step") or "unknown")}
                        extra["archive"] = {"ok": False, "reason": "write_failed"}
                else:
                    if r2:
                        why = self.archive_verdict(extra)
                        extra["archive"] = {"ok": why is None, "reason": why,
                                            "rowsIn": extra.get("archiveRowsIn", 0),
                                            "rowsKept": extra.get("archiveRowsKept", 0),
                                            "pendingUndated": extra.get("archiveRowsPendingUndated", 0),
                                            "new": extra.get("archiveNew", 0),
                                            "updated": extra.get("archiveUpdated", 0),
                                            "months": len(extra.get("archiveMonths") or [])}
                        if why is not None and report.get("status") == "DONE":
                            report = dict(report, status="ARCHIVE_INCOMPLETE")
        files = None
        # Drop action file bodies / free-text details from what we publish.
        if isinstance(report.get("actions"), list):
            report = dict(report, actions=[{k: a[k] for k in ("name", "ok", "status", "warnings", "summary")
                                            if k in a} for a in report["actions"] if isinstance(a, dict)])
            extra["actions"] = report["actions"]
        status = self.finish(request, report, extra)
        return status, 0 if status["status"] == "DONE" else 1

    def plan_actions(self, request):
        """Actions sent to the container: the request's (or the default), narrowed to the gap plan."""
        actions = list(request.get("actions") or [{"name": "checking_transactions"}])
        fetch_from = request.get("_fetch_from")
        fetch_to = request.get("_fetch_to")
        if fetch_from and fetch_to:
            new_actions = []
            for a in actions:
                a = dict(a) if isinstance(a, dict) else {"name": "checking_transactions"}
                if a.get("name") == "checking_transactions":
                    a["from"] = fetch_from
                    a["to"] = fetch_to
                new_actions.append(a)
            actions = new_actions
        return actions

    def finish(self, request, report, extra=None, publish_last=True):
        status = {k: report[k] for k in self.FIELDS if k in report}
        status["status"] = str(status.get("status") or "INTERNAL")
        if status["status"] in self.STOP or report.get("stopForToday") is True:
            status["stopForToday"] = True
            try:
                self.write_stop(status["status"])
            except OSError:
                pass
        status.update(extra or {})
        status.update(runId=(request or {}).get("run_id"), finishedAt=self.clock(),
                      requestedAt=(request or {}).get("requested_at"))
        try:
            self.publish((request or {}).get("run_id"), status, publish_last)
        except OSError:
            pass
        return status


def _errno_word(exc):
    """errno NAME only (EACCES, EROFS, ...): never a path or a message."""
    import errno as _errno
    n = getattr(exc, "errno", None)
    return _errno.errorcode.get(n) if isinstance(n, int) else None


def journal_line(status):
    """journald gets one line: status words and counts only (no amounts, no codes, no free text from the bank).
    r2 (bug C): plus the archive outcome, so a run that fetched rows but archived none is visible in the journal."""
    line = f"hapoalim-sync: {status['status']} run={status.get('runId')} rows={status.get('csvRows', 0)}"
    arch = status.get("archive")
    if isinstance(arch, dict):
        if arch.get("ok"):
            line += f" archive=ok in={arch.get('rowsIn', 0)} new={arch.get('new', 0)} upd={arch.get('updated', 0)}"
            if arch.get("pendingUndated"):                 # r3 (N2): benign, but visible
                line += f" pending_undated={int(arch.get('pendingUndated') or 0)}"
        else:
            err = status.get("archiveError") or {}
            line += f" archive=FAILED reason={arch.get('reason')}"
            if err:
                line += f" error={err.get('type')}/{err.get('errno') or '-'}@{err.get('step')}"
            if "rowsIn" in arch:
                line += f" in={arch.get('rowsIn', 0)} kept={arch.get('rowsKept', 0)}"
    return line


def main():
    status, code = Runner(Config()).run()
    if status is not None:
        print(journal_line(status))
    return code


if __name__ == "__main__":
    sys.exit(main())
