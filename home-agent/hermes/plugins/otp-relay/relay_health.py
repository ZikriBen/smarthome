"""relay-health (hapoalim-fix-r2): a liveness file for the Telegram side of the SMS relay, next to the OTP inbox.

Why: on 2026-12-06 the relay got nothing while Hermes looked alive (agent.log growing): Hermes keeps the gateway
process running when the Telegram adapter goes fatal ("gateway staying alive, watcher will retry in background",
gateway/run_adapters.py) and its reconnect watcher can give up. Nothing outside Hermes could see that.

What: a daemon thread in the GATEWAY process (the one whose pid is in $HERMES_HOME/gateway_state.json) rewrites
$OTP_INBOX_DIR/telegram-health.json every OTP_HEALTH_INTERVAL s (default 60) with:
  heartbeat_at (the gateway process is alive and this thread runs), the gateway's own platform state for telegram
  (state / error_code / needs_attention / retrying_since / updated_at, copied from gateway_state.json; never
  error_message), last_inbound_at (any Telegram event that reached the gateway hook) and last_relay_at (any
  forward-bot message the relay saw, stored or dropped). Times only: no ids, names, chat ids, text or codes.
The Command Center reads it (hapoalim_status.relay_health). Off with OTP_HEALTH_OFF=1.
"""
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
import types
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)
FILE_NAME = "telegram-health.json"
THREAD_NAME = "otp-relay-health"
# r3 (r2 review N4): state / error_code / gateway_state are Hermes's own lowercase words (connected, fatal,
# telegram_polling_conflict, ...). 32 chars of [a-z_] cannot carry a bot token (digits and ':' are refused).
_WORD = re.compile(r"^[a-z][a-z_]{0,31}$")
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?$")
# The plugin is loaded twice in the gateway process (as a Hermes plugin and as the adapter's otp_relay copy): one
# process-wide state object, so a stamp from either copy reaches the one writer thread.
_STATE = sys.modules.setdefault("_otp_relay_health_state", types.ModuleType("_otp_relay_health_state"))
if not hasattr(_STATE, "stamps"):
    _STATE.stamps = {"last_inbound_at": None, "last_relay_at": None}
    _STATE.lock = threading.Lock()


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def health_path():
    return Path(os.environ.get("OTP_INBOX_DB", "/opt/data/otp/codes.sqlite")).parent / FILE_NAME


def gateway_state_path():
    return Path(os.environ.get("HERMES_HOME", "/opt/data")) / "gateway_state.json"


def stamp(kind, now=None):
    """kind: 'inbound' | 'relay'. Never raises."""
    try:
        key = {"inbound": "last_inbound_at", "relay": "last_relay_at"}[kind]
        with _STATE.lock:
            _STATE.stamps[key] = _iso(time.time() if now is None else now)
    except Exception:  # noqa: BLE001
        pass


def _word(v):
    return v if isinstance(v, str) and _WORD.fullmatch(v) else None


def _when(v):
    return v if isinstance(v, str) and _ISO.fullmatch(v) else None


def snapshot(gateway_state, pid, now):
    """The health record (pure; allowlisted fields only)."""
    gs = gateway_state if isinstance(gateway_state, dict) else {}
    tg = (gs.get("platforms") or {}).get("telegram") if isinstance(gs.get("platforms"), dict) else None
    tg = tg if isinstance(tg, dict) else {}
    with _STATE.lock:
        stamps = dict(_STATE.stamps)
    return {
        "v": 1,
        "writer": "otp-relay",
        "heartbeat_at": _iso(now),
        "interval_s": interval(),
        "gateway": {"pid_match": gs.get("pid") == pid, "gateway_state": _word(gs.get("gateway_state")),
                    "updated_at": _when(gs.get("updated_at"))},
        "telegram": {"state": _word(tg.get("state")), "error_code": _word(tg.get("error_code")),
                     "needs_attention": bool(tg.get("needs_attention")) if "needs_attention" in tg else None,
                     "retrying_since": _when(tg.get("retrying_since")) if isinstance(tg.get("retrying_since"), str) else None,
                     "updated_at": _when(tg.get("updated_at"))},
        "last_inbound_at": stamps.get("last_inbound_at"),
        "last_relay_at": stamps.get("last_relay_at"),
    }


def interval():
    try:
        return max(10, min(600, int(os.environ.get("OTP_HEALTH_INTERVAL", "60"))))
    except ValueError:
        return 60


def write_once(now=None, pid=None):
    """One beat. Writes only in the gateway process. -> True when written."""
    pid = os.getpid() if pid is None else pid
    try:
        gs = json.loads(gateway_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(gs, dict) or gs.get("pid") != pid:
        return False                     # not the gateway process (CLI, dashboard, cron worker...)
    rec = snapshot(gs, pid, time.time() if now is None else now)
    path = health_path()
    try:
        fd, tmp = tempfile.mkstemp(prefix=f".{FILE_NAME}.", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(rec, fh, sort_keys=True)
        os.chmod(tmp, 0o644)             # times and state words only; the CC reads it read-only
        os.replace(tmp, path)
        return True
    except OSError as exc:
        logger.warning("otp-relay: health file write failed (%s)", type(exc).__name__)
        try:
            os.unlink(tmp)
        except (OSError, UnboundLocalError):
            pass
        return False


def _loop():
    warned = False
    while True:
        try:
            write_once()
        except Exception as exc:  # noqa: BLE001 - the heartbeat must never die quietly AND never crash anything
            if not warned:
                logger.warning("otp-relay: health beat failed (%s)", type(exc).__name__)
                warned = True
        time.sleep(interval())


def start():
    """Start the writer once per process. -> True if started now."""
    if os.environ.get("OTP_HEALTH_OFF", "").strip() == "1":
        return False
    with _STATE.lock:
        if any(t.name == THREAD_NAME and t.is_alive() for t in threading.enumerate()):
            return False
        threading.Thread(target=_loop, name=THREAD_NAME, daemon=True).start()
    return True
