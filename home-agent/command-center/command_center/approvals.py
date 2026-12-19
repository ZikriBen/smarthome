"""Audited, single-use approval workflow and action registry.

One decision per approval, whatever the channel (Telegram button or chat reply): the first
``decide()`` claims the row atomically (``pending`` → ``executing``/``denied``) and records who
decided, how and when in ``approval_decisions``. Every later attempt gets the recorded outcome back
(``already_decided``) instead of an error, so the caller can show it and remove stale controls.
Pending approvals expire after ``TTL_SECONDS``.

Background actions (``register_action(..., background=True)``): the handler only validates and starts the
work; the approval goes ``executing`` → ``running`` and the worker later calls ``finish_background`` →
``executed``/``failed`` with a human ``result_text``. The Telegram prompt shows "מאושר, מבצע ברקע…" and
Hermes polls the existing payload-free view (``GET /v1/approvals/<id>``, callback token) to push the result.
"""

import json
import os
import time

from .database import approval_lock, connection

TTL_SECONDS = 900
# Rows of these actions share the table as an audit log; they are never human-approvable.
_AUDIT_ONLY = {"searchgram_download"}
# Never approvable from a chat reply (Telegram text or web composer); button / web button only.
_BUTTON_ONLY = {"season_queue", "season_cancel"}

_actions = {}
# 0015: per-action controls for the payload-free view (``fn(payload, ident, status) -> dict``): a CC-rendered
# keyboard, ``button_only`` (a text reply can never approve), per-state texts. Channel-neutral (Telegram + web).
_controls = {}

connection.execute(
    "CREATE TABLE IF NOT EXISTS approval_decisions (id TEXT PRIMARY KEY, decision TEXT NOT NULL, "
    "via TEXT NOT NULL, actor TEXT NOT NULL, decided_at INTEGER NOT NULL, error TEXT)"
)
try:
    connection.execute("ALTER TABLE approval_decisions ADD COLUMN result TEXT")
except Exception:  # already there
    pass
RESTART_TEXT = "Command Center הופעל מחדש באמצע הביצוע — התוצאה לא ידועה, בדוק באתר"
# hapoalim-fix-r3 (r2 review N5): a background worker whose real work runs OUTSIDE this process (the Hapoalim host run on
# the NUC) records that outside reference with bind_ref(). Such a row survives a restart for RESUME_MAX_S so its module
# can re-attach (hapoalim.resume_watchers); every other "running" row fails at once, exactly as before.
RESUME_MAX_S = 40 * 60
connection.execute("CREATE TABLE IF NOT EXISTS approval_refs (id TEXT PRIMARY KEY, ref TEXT NOT NULL, "
                   "bound_at INTEGER NOT NULL)")
_RESUMABLE = "id IN (SELECT id FROM approval_refs WHERE bound_at >= ?)"
_resume_cut = int(time.time()) - RESUME_MAX_S
# A background run cannot survive a restart (its thread is gone): never leave it "running" forever.
connection.execute("UPDATE approval_decisions SET error=? WHERE id IN (SELECT id FROM approvals WHERE "
                   "status='running' AND NOT " + _RESUMABLE + ")", (RESTART_TEXT, _resume_cut))
connection.execute("UPDATE approvals SET status='failed' WHERE status='running' AND NOT " + _RESUMABLE,
                   (_resume_cut,))
connection.commit()

_background = set()


def register_action(name, handler, background=False):
    """Register one allowlisted execution handler during application startup.

    background=True: ``handler(payload, approval_id)`` starts the work and returns at once; the worker must
    call ``finish_background(approval_id, ok, text)`` when done."""
    if name in _actions and _actions[name] is not handler:
        raise RuntimeError(f"approval action already registered: {name}")
    _actions[name] = handler
    if background:
        _background.add(name)
    else:
        _background.discard(name)


def register_controls(action, fn):
    _controls[action] = fn


def supersede(ident):
    """0015: a pending card replaced by a newer card for the same selection flow. pending -> superseded (a later
    tap gets the recorded outcome). Returns True if this call superseded it."""
    with approval_lock:
        done = connection.execute("UPDATE approvals SET status='superseded' WHERE id=? AND status='pending'",
                                  (ident,)).rowcount
        if done:
            connection.execute(
                "INSERT OR REPLACE INTO approval_decisions (id,decision,via,actor,decided_at,result) "
                "VALUES (?,?,?,?,?,?)", (ident, "deny", "system", "", int(time.time()), "superseded"))
        connection.commit()
    return bool(done)


def close(ident, decision, via="button", actor="", text=""):
    """0015: resolve a pending card WITHOUT running its handler (the card's own buttons did the work, e.g. the
    season cancel card): approve -> executed, deny -> denied. Returns True if this call closed it."""
    via = via if via in ("button", "chat", "web") else "button"
    with approval_lock:
        _expire_stale_locked(int(time.time()))
        done = connection.execute("UPDATE approvals SET status=? WHERE id=? AND status='pending'",
                                  ("executed" if decision == "approve" else "denied", ident)).rowcount
        if done:
            connection.execute(
                "INSERT OR REPLACE INTO approval_decisions (id,decision,via,actor,decided_at,result) "
                "VALUES (?,?,?,?,?,?)", (ident, decision, via, str(actor or "")[:64], int(time.time()),
                                         str(text or "")[:3500] or None))
        connection.commit()
    return bool(done)


def bind_ref(ident, ref):
    """r3 (N5): record the outside reference (e.g. a host run id) a running background approval follows."""
    with approval_lock:
        connection.execute("INSERT OR REPLACE INTO approval_refs (id,ref,bound_at) VALUES (?,?,?)",
                           (ident, str(ref)[:64], int(time.time())))
        connection.commit()


def running_refs(action):
    """r3 (N5): [(id, ref, bound_at)] of this action's approvals that are still running and have a recorded ref."""
    with approval_lock:
        return [tuple(r) for r in connection.execute(
            "SELECT a.id, r.ref, r.bound_at FROM approvals a JOIN approval_refs r ON r.id = a.id "
            "WHERE a.action=? AND a.status='running' ORDER BY r.bound_at", (action,)).fetchall()]


def settle_executing(action, is_live, fail_text, now=None):
    """hapoalim-fix-r4 (r3 review N8): call ONLY at app start (api.run -> register_actions), when no executor of this
    process can be mid-flight. This action's approvals the previous process left in 'executing' (it died inside the
    handler, e.g. between queueing the host run and returning) would otherwise stay 'executing' forever (the import
    sweep only touches 'running'). With a fresh ref whose outside run is_live(ref) -> 'running' (the module's resume
    re-attaches it); otherwise -> failed with fail_text. -> (adopted ids, failed ids)."""
    cut = int(time.time() if now is None else now) - RESUME_MAX_S
    with approval_lock:
        rows = connection.execute(
            "SELECT a.id, r.ref, r.bound_at FROM approvals a LEFT JOIN approval_refs r ON r.id = a.id "
            "WHERE a.action=? AND a.status='executing'", (action,)).fetchall()
    adopted, failed = [], []
    for ident, ref, bound_at in rows:
        live = False
        if ref is not None and bound_at is not None and int(bound_at) >= cut:
            try:
                live = bool(is_live(ref))
            except Exception:  # noqa: BLE001 - an unreadable spool must not keep a card stuck
                live = False
        if live:
            with approval_lock:
                n = connection.execute("UPDATE approvals SET status='running' WHERE id=? AND status='executing'",
                                       (ident,)).rowcount
                connection.commit()
            if n:
                adopted.append(ident)
        elif finish_background(ident, False, fail_text):
            failed.append(ident)
    return adopted, failed


def payload_of(ident):
    row = connection.execute("SELECT payload,status FROM approvals WHERE id=?", (ident,)).fetchone()
    if not row:
        return None, None
    try:
        return json.loads(row[0]), row[1]
    except ValueError:
        return {}, row[1]


def finish_background(ident, ok, text=""):
    """running (or still executing, for a very fast worker) → executed (ok) / failed, with the result text Hermes pushes to Telegram. Returns True if
    this call finished it (False: unknown id or not running)."""
    text = str(text or "")[:3500]
    with approval_lock:
        done = connection.execute(
            "UPDATE approvals SET status=? WHERE id=? AND status IN ('running','executing')",
            ("executed" if ok else "failed", ident)).rowcount
        if done:
            connection.execute("UPDATE approval_decisions SET result=?, error=? WHERE id=?",
                               (text, None if ok else text.split("\n")[0][:500], ident))
        connection.commit()
    return bool(done)


def create(action, payload, status="pending"):
    if action not in _actions and action not in _AUDIT_ONLY:
        raise ValueError("action is not allowlisted")
    ident = os.urandom(9).hex()
    with approval_lock:
        connection.execute(
            "INSERT INTO approvals (id,action,payload,status,created) VALUES (?,?,?,?,?)",
            (ident, action, json.dumps(payload), status, int(time.time())),
        )
        connection.commit()
    return ident


# --------------------------------------------------------------------------- human summary

def _clip(text, limit=80):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _when(value):
    value = str(value or "")
    # "2026-10-23T08:00:00+03:00" → "23.10 08:00"; all-day "2026-10-23" → "23.10"
    if len(value) >= 10 and value[4] == "-" and value[7] == "-":
        out = f"{value[8:10]}.{value[5:7]}"
        if len(value) >= 16 and value[10] == "T":
            out += f" {value[11:16]}"
        return out
    return value


def summarize(action, payload):
    """One short, human line describing what an approval will do (shown on the Telegram prompt)."""
    p = payload if isinstance(payload, dict) else {}
    try:
        if action == "calendar_create":
            line = f"יצירת אירוע ״{_clip(p.get('summary'), 50)}״ {_when(p.get('start'))}"
            rule = (p.get("recurrence") or {}).get("human") if isinstance(p.get("recurrence"), dict) else None
            return line + (f" ({_clip(rule, 60)})" if rule else "")
        if action == "calendar_update":
            before, after = p.get("before") or {}, p.get("after") or {}
            line = f"עדכון אירוע ״{_clip(before.get('summary'), 40)}״ {_when(before.get('start'))}"
            return line + f" → ״{_clip(after.get('summary'), 40)}״ {_when(after.get('start'))}"
        if action == "calendar_delete":
            expected = p.get("event") or p.get("expected") or {}
            what = "סדרה" if p.get("scope") == "series" else "אירוע"
            return f"מחיקת {what} ״{_clip(expected.get('summary'), 50)}״ {_when(expected.get('start'))}"
        if action == "gmail_send":
            return f"שליחת מייל ל-{_clip(p.get('to'), 50)}: ״{_clip(p.get('subject'), 50)}״"
        if action == "docker_restart":
            return f"אתחול הקונטיינר {_clip(p.get('container'), 40)}"
        if action in ("super_hist_cart_write", "super_hist_cart_batch"):
            # Built by super_hist._propose: store, item, unit price, qty before→after, expected new total.
            return _clip(p.get("summary"), 220)
        if action == "hapoalim_sync":
            window = f"{_clip(p.get('from') or '≈45י', 10)}..{_clip(p.get('to') or 'היום', 10)}"
            return f"סנכרון עו״ש בנק הפועלים {window} (התחברות אחת; SMS רק אם הבנק יבקש)"
        if action == "card_sync":
            window = f"{_clip(p.get('fetch_from') or p.get('from_month') or '3 חודשים', 10)}..{_clip(p.get('fetch_to') or p.get('to_month') or 'הבא', 10)}"
            acct = str(p.get("account") or "cal-main")
            who = "" if acct == "cal-main" else f" — {_clip(p.get('label') or acct, 24)} ({_clip(acct, 24)})"
            return f"סנכרון כרטיסי אשראי כאל{who}, חודשי חיוב {window} (התחברות אחת; SMS רק אם כאל תבקש)"
        if action in ("season_queue", "season_cancel"):
            try:                            # 0015: the multi-line season card (UX spec §1.2 / §4.4)
                from . import season_texts
            except ImportError:             # loaded outside the package (tests)
                from command_center import season_texts
            if action == "season_cancel":
                return str(p.get("card_text") or "ביטול הורדות עונה")
            return season_texts.card_lines(p.get("card") or {})
        if action == "pricewatch_add":         # pw-hermes-tools: built by pricewatch_watches._summary (store + page id + target)
            return _clip(p.get("summary"), 160)
        if action == "price_watch_create":
            return f"מעקב מחיר {_clip(p.get('url'), 60)} (יעד {p.get('target')})"
    except Exception:
        pass
    return action.replace("_", " ")


# --------------------------------------------------------------------------- state

def _expire_stale_locked(now):
    connection.execute(
        "UPDATE approvals SET status='expired' WHERE status='pending' AND created<?",
        (now - TTL_SECONDS,),
    )


def expire_stale():
    """Mark every pending approval past its window as expired (lazy sweep)."""
    with approval_lock:
        _expire_stale_locked(int(time.time()))
        connection.commit()


def _decision_locked(ident):
    row = connection.execute(
        "SELECT decision,via,actor,decided_at,error,result FROM approval_decisions WHERE id=?", (ident,)
    ).fetchone()
    if not row:
        return None
    return {"decision": row[0], "via": row[1], "actor": row[2], "decided_at": row[3], "error": row[4],
            "result_text": row[5]}


def _view_locked(ident):
    row = connection.execute(
        "SELECT action,payload,status,created FROM approvals WHERE id=?", (ident,)
    ).fetchone()
    if not row or row[0] in _AUDIT_ONLY:
        return None
    try:
        payload = json.loads(row[1])
    except ValueError:
        payload = {}
    view = {
        "approval_id": ident, "action": row[0], "status": row[2], "created": row[3],
        "expires_at": row[3] + TTL_SECONDS, "summary": summarize(row[0], payload),
        "decided": _decision_locked(ident),
    }
    controls = _controls.get(row[0])
    if controls is not None:
        try:
            view.update(controls(payload, ident, row[2]) or {})
        except Exception:  # noqa: BLE001 - controls are presentation only; never break the approval view
            pass
    if row[2] in ("running", "executed", "failed") and view["decided"] and view["decided"].get("result_text"):
        view["result_text"] = view["decided"]["result_text"]
    if row[2] == "failed" and view["decided"] and not view.get("result_text") and \
            view["decided"].get("error") == RESTART_TEXT:
        view["result_text"] = RESTART_TEXT
    return view


def get(ident):
    """Public, payload-free view of one approval (status, summary, who decided)."""
    with approval_lock:
        _expire_stale_locked(int(time.time()))
        connection.commit()
        view = _view_locked(ident)
    if view is None:
        return {"approval_id": ident, "status": "unknown"}
    return view


def decide(ident, decision, via="button", actor=""):
    """Approve or deny once. Never raises for a lost race, expiry or unknown id: returns the outcome.

    Returns ``{"approval_id", "status": executed|running|denied|expired|failed|executing|unknown,
    "already_decided": bool, "decided": {decision, via, actor, decided_at, error}|None,
    "summary", "result"?, "error"?}``.
    """
    if decision not in ("approve", "deny"):
        raise ValueError("decision must be approve or deny")
    # "agent": a deliberate MCP tool call (confirm_approval) from an agent that has already shown the
    # proposal's own summary text and received the user's explicit confirmation in-conversation.
    # Distinct from "chat": a blind keyword match (e.g. a bare "yes") in a channel adapter, never
    # mediated by any agent/LLM. The button_only gate below only ever blocks "chat" (2026-12-19, Ben).
    via = via if via in ("button", "chat", "web", "agent") else "button"
    actor = str(actor or "")[:64]
    now = int(time.time())
    with approval_lock:
        _expire_stale_locked(now)
        view = _view_locked(ident)
        if view is None:
            connection.commit()
            return {"approval_id": ident, "status": "unknown", "already_decided": False, "decided": None}
        if view["status"] != "pending":
            connection.commit()
            return dict(view, already_decided=view["status"] != "expired" or view["decided"] is not None)
        if decision == "approve" and via == "chat" and (view.get("button_only") or view["action"] in _BUTTON_ONLY):
            # 0015 HARD RULE (Ben): a season download is never approved by a blind keyword match in a
            # channel adapter (via="chat"). Defence in depth: the Telegram adapter already refuses, Command
            # Center refuses too. A deliberate agent tool call (via="agent") is a separate, narrower path
            # (confirm_approval) and is NOT blocked here.
            connection.commit()
            return dict(view, status="pending", already_decided=False, refused="button_only")
        new_status = "executing" if decision == "approve" else "denied"
        claimed = connection.execute(
            "UPDATE approvals SET status=? WHERE id=? AND status='pending'", (new_status, ident)
        ).rowcount
        if claimed != 1:  # defensive: the lock already serialises claims
            connection.commit()
            return dict(_view_locked(ident) or view, already_decided=True)
        connection.execute(
            "INSERT OR REPLACE INTO approval_decisions (id,decision,via,actor,decided_at) VALUES (?,?,?,?,?)",
            (ident, decision, via, actor, now),
        )
        connection.commit()
        payload = json.loads(connection.execute(
            "SELECT payload FROM approvals WHERE id=?", (ident,)).fetchone()[0])

    decided = {"decision": decision, "via": via, "actor": actor, "decided_at": now, "error": None}
    base = {"approval_id": ident, "action": view["action"], "summary": view["summary"],
            "already_decided": False, "decided": decided}
    if decision == "deny":
        return dict(base, status="denied")

    handler = _actions.get(view["action"])
    if handler is None:
        _set_status(ident, "failed", expected="executing", error="action is not allowlisted")
        return dict(base, status="failed", error="action is not allowlisted")
    background = view["action"] in _background
    try:
        result = handler(payload, ident) if background else handler(payload)
    except Exception as exc:
        error = str(exc)[:500]
        _set_status(ident, "failed", expected="executing", error=error)
        return dict(base, status="failed", error=error, decided=dict(decided, error=error))
    if background:
        # The worker may already have finished (fast run): only move executing → running.
        _set_status(ident, "running", expected="executing")
        current = (get(ident) or {}).get("status") or "running"
        return dict(base, status=current, result=result)
    _set_status(ident, "executed", expected="executing")
    return dict(base, status="executed", result=result)


def approve(ident, via="button", actor=""):
    """Compatibility wrapper: raises like the original API when nothing was executed."""
    outcome = decide(ident, "approve", via, actor)
    if outcome["status"] in ("executed", "running") and not outcome.get("already_decided"):
        return outcome
    if outcome["status"] == "expired" and not outcome.get("already_decided"):
        raise ValueError("approval expired")
    if outcome["status"] == "failed" and not outcome.get("already_decided"):
        raise ValueError(outcome.get("error") or "approval failed")
    raise ValueError("unknown or already used approval")


def deny(ident, via="button", actor=""):
    outcome = decide(ident, "deny", via, actor)
    if outcome["status"] == "denied" and not outcome.get("already_decided"):
        return {"approval_id": ident, "status": "denied"}
    raise ValueError("unknown or already used approval")


def _set_status(ident, status, expected=None, error=None):
    with approval_lock:
        if expected:
            connection.execute(
                "UPDATE approvals SET status=? WHERE id=? AND status=?", (status, ident, expected)
            )
        else:
            connection.execute("UPDATE approvals SET status=? WHERE id=?", (status, ident))
        if error is not None:
            connection.execute("UPDATE approval_decisions SET error=? WHERE id=?", (error, ident))
        connection.commit()
