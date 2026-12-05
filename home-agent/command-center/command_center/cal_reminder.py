"""Monthly Cal (credit card) coverage reminder, Command Center side (hrr3-cal; Ben's GO relayed 01.11).

Hermes calls ``POST /v1/cal/monthly-check`` (the narrow callback token) from the 11th of the month, Israel time. This
NEVER talks to Cal. It reads the local card archive coverage only (``_coverage.json`` through ``cal_archive.plan_gaps``
on the read-only archive mount) and, only when data is missing, raises the EXISTING ``card_sync`` approval card through
``cal.propose_sync``: the same card, payload, text, guards and run path as Ben's on-demand request (approve ->
request.json -> cal-run.path -> runner -> one login; an SMS only if Cal asks, relayed outside the LLM, single use).
Nothing here approves, logs in, reads an SMS code or changes the archive.

Accounts, strictly one at a time: cal-main first, then the other Cal accounts in registry order (cal-2, ...). The next
account's card is proposed only after the previous account is finished for the month: its card was denied / expired /
failed, or it was approved AND its run is no longer queued or running. Never two cards, never two Cal logins at once
(a pending card_sync / hapoalim_sync card or an active card / bank run defers everything).

Gap planning by purchase month (as card_read_range(by="purchase") reads): the last PURCHASE_MONTHS full purchase months
(cur-3 .. cur-1). A purchase of month P is billed in statement (billing) month P .. P+2 (installments), capped at the
next statement (cur+1). Cal's archive 'month' is the BILLING month and a billing month is covered only if it is
complete AND final for every card (final = fetched more than REPULL_DAYS after the month ended). So:
  * the trigger = the billing months of that span that CAN be final today (closed statements) and are not covered;
  * the card's fetch range = first missing closed month .. cur+1, so the open statements holding the newest purchases
    (cur, cur+1; never final by definition) are refreshed in the same single login.
With REPULL_DAYS = 10 (cal-run.service CAL_REPULL_DAYS) the statement of cur-1 can be final from the 11th: DUE_DAY.

Day blocks, never a card and never a retry the same Israel day: PROVIDER_STOPPED_TODAY (blocks ALL Cal accounts until
midnight), the account's stopped_today, and the account's DAILY_LIMIT (CAL_MAX_RUNS_PER_DAY, 2 per account). They are
recorded in the month's state with the day, so a second call that day returns at once without proposing anything.

Idempotent per Israel month and account: the outcome is recorded BEFORE a card is proposed (a crash can only lose an
account's card for the month, never double it). Responses carry status words, months, account ids and approval ids only:
never a card number (last-4), an amount, a merchant or a row.
"""

import json
import os
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

PATH = "/v1/cal/monthly-check"
ACTION = "card_sync"
OTHER_BANK_ACTION = "hapoalim_sync"
PROVIDER = "cal"
PURCHASE_MONTHS = 3          # full purchase months before the current one (= CAL_MONTHS)
INSTALLMENT_SPAN = 2         # a purchase of month P is billed in P .. P+2 (cal_archive.read_range by=purchase)
REPULL_DAYS = 10             # = cal-run.service CAL_REPULL_DAYS (a billing month is final only after end + this)
DUE_DAY = 11                 # first day the statement of cur-1 can be final with REPULL_DAYS = 10
KEEP_MONTHS = 24
STATE_PATH = Path(os.environ.get("CAL_REMINDER_STATE", "/data/cal-reminder.json"))
YM_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
APPROVAL_ID_RE = re.compile(r"^[0-9a-f]{18}$")
DAY_BLOCKS = ("PROVIDER_STOPPED_TODAY", "stopped_today", "DAILY_LIMIT")
# per-account results that close the account for the month (the next account may go)
FINAL = {"covered", "no_archive", "skipped", "ran", "denied", "expired", "failed", "superseded", "lost"}
_lock = threading.Lock()
_clock = time.time           # the calendar clock (month, due day, finality); runner / approval files keep their own
                             # real-time rules (cal._provider_stop, _active_request, _stopped_today, _daily_limit)


def _deps():
    from . import approvals, cal, hapoalim        # lazy: importing this module never opens the database
    return approvals, cal, hapoalim


def _month_add(ym, delta):
    y, m = int(ym[:4]), int(ym[5:7]) - 1 + delta
    return f"{y + m // 12:04d}-{m % 12 + 1:02d}"


def _months(a, b):
    out = []
    while a <= b and len(out) < 48:
        out.append(a)
        a = _month_add(a, 1)
    return out


def windows(ym):
    """-> (purchase_from, purchase_to, billing_from, billing_to) for the reminder of month ym."""
    p_from, p_to = _month_add(ym, -PURCHASE_MONTHS), _month_add(ym, -1)
    b_to = min(_month_add(p_to, INSTALLMENT_SPAN), _month_add(ym, 1))
    return p_from, p_to, p_from, b_to


def closed_months(ym, arch, now):
    """Billing months of the window that can already be final today (closed statements), oldest first."""
    _pf, _pt, b_from, b_to = windows(ym)
    return [b for b in _months(b_from, b_to) if arch.is_final(b, now, REPULL_DAYS)]


def _load_state(path):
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


def _pending_bank_ids(approvals):
    """Ids of card_sync / hapoalim_sync cards still pending inside their TTL (read-only, any origin)."""
    from .database import approval_lock, connection
    now = time.time()                 # the approvals table's own clock
    with approval_lock:
        rows = connection.execute(
            "SELECT id FROM approvals WHERE action IN (?,?) AND status='pending' AND created>=? ORDER BY created",
            (ACTION, OTHER_BANK_ACTION, int(now) - int(approvals.TTL_SECONDS))).fetchall()
    return [r[0] for r in rows]


def _approval_status(approvals, ident):
    try:
        return str((approvals.get(ident) or {}).get("status") or "unknown")
    except Exception:  # noqa: BLE001 - a view failure must never create a card
        return "unknown"


def accounts_in_order(cal):
    """Cal accounts of the registry mirror: cal-main first, then the others in registry order (no duplicates)."""
    reg = cal._registry()
    entries = [a for a in reg.get("accounts") or [] if a.get("provider") == PROVIDER]
    main = [a for a in entries if a["id"] == cal.accounts.DEFAULT_ACCOUNT]
    seen, out = set(), []
    for a in main + [a for a in entries if a["id"] != cal.accounts.DEFAULT_ACCOUNT]:
        if a["id"] not in seen:
            seen.add(a["id"])
            out.append(a)
    return out


def _next_midnight(now, cal):
    return cal._next_midnight_iso(now)


def _day_block(month_rec, today):
    b = month_rec.get("blocked") if isinstance(month_rec, dict) else None
    if isinstance(b, dict) and b.get("day") == today and b.get("reason") in DAY_BLOCKS:
        return b
    return None


def _deferred(ym, reason, **extra):
    out = {"status": "deferred", "reason": reason, "month": ym}
    out.update(extra)
    return out


def check(payload, *, cal, approvals, hapoalim, pending_ids, state_path=None, now=None):
    """The whole decision for one call. ``pending_ids()`` -> [ids]."""
    state_path = Path(state_path or STATE_PATH)
    now = _clock() if now is None else now
    payload = payload if isinstance(payload, dict) else {}
    ym = str(payload.get("month") or "").strip()
    if not YM_RE.fullmatch(ym):
        return {"status": "bad_request", "text": "month must be YYYY-MM"}
    today = cal._today(now)
    if ym != today[:7]:
        return {"status": "month_mismatch", "month": today[:7]}
    if int(today[8:10]) < DUE_DAY:
        return {"status": "not_due", "month": ym, "due_day": DUE_DAY}
    arch = cal.archive
    with _lock:
        state = _load_state(state_path)
        if state is None:
            return _deferred(ym, "state_unreadable")
        rec = state.get(ym) if isinstance(state.get(ym), dict) else {}
        accts = rec.get("accounts") if isinstance(rec.get("accounts"), dict) else {}
        if rec.get("result") == "done":
            return {"status": "already_done", "month": ym, "result": "done",
                    "accounts": {a: str((r or {}).get("result")) for a, r in accts.items()}}
        blocked = _day_block(rec, today)
        if blocked:
            return _deferred(ym, blocked["reason"], account=blocked.get("account"), retry_today=False,
                             resets_at=_next_midnight(now, cal))
        order = accounts_in_order(cal)
        closed = closed_months(ym, arch, now)
        _pf, _pt, _bf, b_to = windows(ym)

        def save():
            rec["accounts"] = accts
            state[ym] = rec
            _save_state(state_path, state)

        def block(reason, account):
            rec["blocked"] = {"day": today, "reason": reason, "account": account}
            save()
            return _deferred(ym, reason, account=account, retry_today=False, resets_at=_next_midnight(now, cal))

        for i, entry in enumerate(order):
            a = entry["id"]
            nxt = [e["id"] for e in order[i + 1:]]
            ar = accts.get(a) if isinstance(accts.get(a), dict) else {}
            res = str(ar.get("result") or "")
            if res in FINAL:
                continue
            if res == "proposing":            # a crash between the record and the card: this account's card is lost
                accts[a] = {"result": "lost", "at": int(now)}
                save()
                continue
            if res == "card":
                ident = str(ar.get("approval_id") or "")
                st = _approval_status(approvals, ident) if APPROVAL_ID_RE.fullmatch(ident) else "unknown"
                if st == "pending":
                    return {"status": "card", "month": ym, "account": a, "approval_id": ident,
                            "missing": list(ar.get("missing") or [])[:6], "fetch_from": ar.get("fetch_from"),
                            "fetch_to": ar.get("fetch_to"), "next_accounts": nxt}
                if st in ("executing", "running"):
                    return _deferred(ym, "run_in_progress", account=a)
                if st == "executed":
                    if cal._active_request() or hapoalim._active_request():
                        return _deferred(ym, "run_in_progress", account=a)
                    accts[a] = dict(ar, result="ran", finished_seen=int(now))
                    save()
                    continue
                accts[a] = dict(ar, result=st if st in FINAL else "lost", closed_at=int(now))
                save()
                continue
            # ---- no outcome yet for this account: decide (local files only)
            if not (entry.get("enabled") and entry.get("supported")):
                accts[a] = {"result": "skipped", "why": "disabled" if not entry.get("enabled") else "unsupported",
                            "at": int(now)}
                save()
                continue
            if cal._provider_stop(PROVIDER):
                return block("PROVIDER_STOPPED_TODAY", a)
            d = cal._archive_dir(a)
            if not d.is_dir():
                accts[a] = {"result": "no_archive", "at": int(now)}
                save()
                continue
            if not closed:
                accts[a] = {"result": "covered", "at": int(now), "closed": []}
                save()
                continue
            try:
                plan = arch.plan_gaps(d, closed[0], closed[-1])
            except Exception:  # noqa: BLE001 - unreadable coverage: no card now, Hermes retries later
                return _deferred(ym, "coverage_unreadable", account=a)
            if plan.get("covered"):
                accts[a] = {"result": "covered", "at": int(now), "closed": [closed[0], closed[-1]]}
                save()
                continue
            missing = [str(m) for m in plan.get("needed") or []]
            if pending_ids():
                return _deferred(ym, "pending_card", account=a)
            if cal._active_request() or hapoalim._active_request():
                return _deferred(ym, "run_in_progress", account=a)
            if cal._stopped_today(a):
                return block("stopped_today", a)
            if cal._daily_limit(account=a, default_max=cal._default_max(entry))["limit_reached"]:
                return block("DAILY_LIMIT", a)
            # Recorded BEFORE the card exists: a crash between the two can only lose this account's card.
            accts[a] = {"result": "proposing", "at": int(now), "missing": missing[:12]}
            save()
            res = cal.propose_sync({"account": a, "from_month": missing[0], "to_month": b_to}) or {}
            st = str(res.get("status") or "")
            ident = str(res.get("approval_id") or "")
            if st == "pending_approval" and APPROVAL_ID_RE.fullmatch(ident):
                accts[a] = {"result": "card", "at": int(now), "approval_id": ident, "missing": missing[:12],
                            "fetch_from": res.get("fetch_from"), "fetch_to": res.get("fetch_to")}
                save()
                return {"status": "card", "month": ym, "account": a, "approval_id": ident, "missing": missing[:6],
                        "fetch_from": res.get("fetch_from"), "fetch_to": res.get("fetch_to"), "next_accounts": nxt}
            if st == "COVERED":
                accts[a] = {"result": "covered", "at": int(now)}
                save()
                continue
            accts.pop(a, None)
            if st in DAY_BLOCKS:
                return block(st, a)
            if st in ("UNKNOWN_ACCOUNT", "NOT_SUPPORTED", "ACCOUNT_DISABLED", "BAD_ACCOUNT"):
                accts[a] = {"result": "skipped", "why": st, "at": int(now)}
                save()
                continue
            save()                            # no card (already_pending, bad_request, ...): retry later
            return _deferred(ym, re.sub(r"[^a-zA-Z_]", "", st or "propose_failed")[:40], account=a)
        rec["result"] = "done"
        rec["done_at"] = int(now)
        save()
        return {"status": "done", "month": ym, "accounts": {a: str((r or {}).get("result")) for a, r in accts.items()}}


def monthly_check(payload, _query=None):
    approvals, cal, hapoalim = _deps()
    return check(payload, cal=cal, approvals=approvals, hapoalim=hapoalim,
                 pending_ids=lambda: _pending_bank_ids(approvals))
