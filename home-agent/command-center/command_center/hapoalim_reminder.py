"""Monthly Bank Hapoalim coverage reminder, Command Center side (HRR1; Ben 29.10 «כן, תבנו את התזכורת החודשית»).

Hermes calls ``POST /v1/hapoalim/monthly-check`` once a month (the 1st, Israel time) with the narrow callback token.
This NEVER talks to the bank. It reads the local archive coverage only (``_coverage.json`` through
``hapoalim_archive.plan_gaps`` on the read-only archive mount) and, only when data is missing (a missing month, a half
month), raises the EXISTING ``hapoalim_sync`` approval card through ``hapoalim.propose_sync``: the same card, payload,
text and run path as Ben's on-demand request (approve -> request.json -> hapoalim-run.path -> runner -> one SMS code,
single use, 180 s). Nothing here approves, logs in, reads an SMS code or changes the archive / its dedupe.

Idempotent per Israel month: the month's outcome is recorded in a small state file (status words, dates and an approval
id only) BEFORE a card is proposed, so a second call in the same month, a retry after a crash, or a concurrent call never
creates a second card. A pending ``hapoalim_sync`` card from anywhere (e.g. Ben's own request) also defers a new one.
Responses carry status words, dates, counts and an approval id only: never an account (acct4), an amount or a row.
"""

import json
import os
import re
import threading
import time
from pathlib import Path

PATH = "/v1/hapoalim/monthly-check"
ACTION = "hapoalim_sync"
LOOKBACK_MONTHS = 3          # full months before the current one that must be covered (clamped to the library cap)
KEEP_MONTHS = 24             # state entries kept
STATE_PATH = Path(os.environ.get("HAPOALIM_REMINDER_STATE", "/data/hapoalim-reminder.json"))
YM_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
APPROVAL_ID_RE = re.compile(r"^[0-9a-f]{18}$")
_lock = threading.Lock()


def _deps():
    from . import approvals, hapoalim       # lazy: importing this module never opens the database
    return approvals, hapoalim


def _month_add(ym, delta):
    y, m = int(ym[:4]), int(ym[5:7]) - 1 + delta
    return f"{y + m // 12:04d}-{m % 12 + 1:02d}"


def window(ym, hp):
    """[first day of ym-LOOKBACK .. last day of ym-1], clamped by hapoalim's own library-cap rule."""
    arch = hp.archive
    frm = arch.month_start(_month_add(ym, -LOOKBACK_MONTHS))
    to = arch.month_end(_month_add(ym, -1))
    frm, to, _warnings = hp._default_range(frm, to)
    return frm, to


def _load_state(path):
    """dict, or None when the file exists but is unreadable (fail closed: no card)."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _save_state(path, state):
    keep = sorted(k for k in state if YM_RE.fullmatch(str(k)))[-KEEP_MONTHS:]
    data = {k: state[k] for k in keep}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, sort_keys=True)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _pending_sync_ids(approvals):
    """Ids of hapoalim_sync cards still pending inside their TTL (read-only query, any origin)."""
    from .database import approval_lock, connection
    now = int(time.time())
    with approval_lock:
        rows = connection.execute(
            "SELECT id FROM approvals WHERE action=? AND status='pending' AND created>=? ORDER BY created",
            (ACTION, now - int(approvals.TTL_SECONDS))).fetchall()
    return [r[0] for r in rows]


def _approval_status(approvals, ident):
    try:
        return str((approvals.get(ident) or {}).get("status") or "unknown")
    except Exception:  # noqa: BLE001 - a view failure must never create a card
        return "unknown"


def check(payload, *, hp, approvals, pending_ids, state_path=None):
    """The whole decision. ``pending_ids()`` -> [ids]; ``state_path`` defaults to STATE_PATH."""
    state_path = Path(state_path or STATE_PATH)
    payload = payload if isinstance(payload, dict) else {}
    ym = str(payload.get("month") or "").strip()
    if not YM_RE.fullmatch(ym):
        return {"status": "bad_request", "text": "month must be YYYY-MM"}
    today = hp._today()
    if ym != today[:7]:
        return {"status": "month_mismatch", "month": today[:7]}
    with _lock:
        state = _load_state(state_path)
        if state is None:
            return {"status": "deferred", "reason": "state_unreadable", "month": ym}
        rec = state.get(ym)
        if isinstance(rec, dict) and rec.get("result"):
            out = {"status": "already_done", "month": ym, "result": str(rec["result"])}
            ident = str(rec.get("approval_id") or "")
            if APPROVAL_ID_RE.fullmatch(ident):
                out.update(approval_id=ident, approval_status=_approval_status(approvals, ident))
            return out
        if not hp.ARCHIVE_DIR.is_dir():
            state[ym] = {"result": "no_archive", "at": int(time.time())}
            _save_state(state_path, state)
            return {"status": "no_archive", "month": ym}
        frm, to = window(ym, hp)
        try:
            plan = hp.archive.plan_gaps(hp.ARCHIVE_DIR, frm, to, repull_days=0)
        except Exception:  # noqa: BLE001 - unreadable coverage: no card now, Hermes retries later
            return {"status": "deferred", "reason": "coverage_unreadable", "month": ym}
        win = {"from": frm, "to": to}
        if plan.get("covered"):
            state[ym] = {"result": "covered", "at": int(time.time()), "from": frm, "to": to}
            _save_state(state_path, state)
            return {"status": "covered", "month": ym, "window": win}
        gaps = [{"from": str(g.get("from")), "to": str(g.get("to"))} for g in plan.get("gaps") or []]
        if pending_ids():
            return {"status": "deferred", "reason": "pending_card", "month": ym, "window": win, "gaps": len(gaps)}
        # Recorded BEFORE the card exists: a crash between the two can only lose this month's card, never double it.
        state[ym] = {"result": "proposing", "at": int(time.time()), "from": frm, "to": to}
        _save_state(state_path, state)
        res = hp.propose_sync({"from": gaps[0]["from"] if gaps else frm})
        st = str((res or {}).get("status") or "")
        ident = str((res or {}).get("approval_id") or "")
        if st == "pending_approval" and APPROVAL_ID_RE.fullmatch(ident):
            state[ym] = {"result": "card", "at": int(time.time()), "approval_id": ident, "from": frm, "to": to}
            _save_state(state_path, state)
            return {"status": "card", "month": ym, "approval_id": ident, "window": win, "gaps": len(gaps),
                    "missing": gaps[:6], "fetch_from": res.get("fetch_from"), "fetch_to": res.get("fetch_to")}
        if st == "COVERED":
            state[ym] = {"result": "covered", "at": int(time.time()), "from": frm, "to": to}
            _save_state(state_path, state)
            return {"status": "covered", "month": ym, "window": win}
        state.pop(ym, None)              # no card was created (stopped today / daily limit / a run queued): retry later
        _save_state(state_path, state)
        return {"status": "deferred", "reason": st or "propose_failed", "month": ym, "window": win, "gaps": len(gaps)}


def monthly_check(payload, _query=None):
    approvals, hp = _deps()
    return check(payload, hp=hp, approvals=approvals, pending_ids=lambda: _pending_sync_ids(approvals))
