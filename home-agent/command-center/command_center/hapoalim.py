"""Bank Hapoalim on-demand sync: status, approval-gated run (actions in one login), CSV read for Hermes.

The Command Center never sees the bank credentials or the browser profile. It:
  * shows a sanitized status (copied by the host runner into the spool; no secrets);
  * proposes a sync (Ben must approve EVERY time; approvals action ``hapoalim_sync``), which only drops
    ``request.json`` into the spool; the root host runner (systemd path unit) starts the one-shot container;
  * serves the scraper ONE relayed SMS code via the shared OTP inbox (Hermes otp-relay → codes.sqlite),
    read by the host runner as the inbox owner (same mechanism as super_hist; site=hapoalim only);
  * lets Hermes read CSV + monthly archive (list/read_month/read_range); returns COVERED when archive covers the range.

Lockout / stop-for-today / concurrent lock live in the host runner; status mirrors them so a proposal can be
refused early. On-demand only — no schedule, no timer.
"""

import csv
import io
import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import approvals
from . import hapoalim_archive as archive

ACTION = "hapoalim_sync"
TZ = ZoneInfo("Asia/Jerusalem")
SPOOL_DIR = Path(os.environ.get("HAPOALIM_SPOOL_DIR", "/hapoalim-spool"))
OUT_DIR = Path(os.environ.get("HAPOALIM_OUT_DIR", "/hapoalim-out"))
ARCHIVE_DIR = Path(os.environ.get("HAPOALIM_ARCHIVE_DIR", "/hapoalim-archive"))
REPULL_DAYS = int(os.environ.get("HAPOALIM_REPULL_DAYS", "3") or "3")
# hapoalim-fix-r1 (bug A): a bank fetch always runs THROUGH TODAY (server clock, Asia/Jerusalem) and starts at the
# last archived day minus this overlap (re-read; the archive dedupes), so a model that believes "today" is an older
# date can never leave a gap between the archive and today. 0..30 days.
try:
    SYNC_OVERLAP_DAYS = max(0, min(30, int(os.environ.get("HAPOALIM_SYNC_OVERLAP_DAYS", "3") or "3")))
except ValueError:
    SYNC_OVERLAP_DAYS = 3
RUN_WINDOW = 30 * 60
# Library lookback cap ≈ today-1y+1d (israeli-bank-scrapers 6.9.0).
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RUN_ID_RE = re.compile(r"^[0-9a-f]{16}$")
CSV_NAME_RE = re.compile(r"^hapoalim-\d{8}-\d{6}(?:-[a-z0-9_]+)*(?:-[0-9a-f]{4})?\.csv$")
# Status fields that may leave the spool (everything else is dropped). No amounts/descriptions here —
# those live only in the CSV that Hermes reads explicitly.
STATUS_FIELDS = ("status", "stage", "stopForToday", "otpRequested", "otpDelivered", "blockedHosts",
                 "failedHosts", "seconds", "accountCount", "transactionCount", "firstDate", "lastDate",
                 "monthsCovered", "from", "to", "profileWiped", "fakeBank", "warnings", "csv", "csvPath",
                 "csvRows", "files", "actions", "otpWait", "runId", "finishedAt", "requestedAt",
                 "archiveNew", "archiveUpdated", "archiveSuperseded", "archiveMonths", "archiveSkipped",
                 "coverage", "retrieval", "archiveCoverageFrom", "archiveWarnings",
                 # hapoalim-fix-r1 (bug B): counts / state words only, never a cookie or a code
                 "deviceState", "deviceStateSaved", "deviceCookiesRestored", "deviceCookiesSaved",
                 "otpWaitSeconds", "fetchThroughToday",
                 # hapoalim-fix-r2 (bug C): archive outcome, row counts, error class/errno/step (never a path or text)
                 "archive", "archiveError", "csvError", "archiveRowsIn", "archiveRowsKept", "archiveRowsDropped",
                 "archiveCoverageSkipped", "archiveBadPayloads",
                 # hapoalim-fix-r3 (r2 review N2): dropped rows split by reason (counts only)
                 "archiveRowsPendingUndated", "archiveRowsInvalid")
ERROR_TEXT_HE = {
    "INVALID_PASSWORD": "הבנק דחה את הסיסמה. ננעל להיום: לא ננסה שוב עד שבן יבדוק.",
    "CHANGE_PASSWORD": "הבנק מבקש להחליף סיסמה. ננעל להיום.",
    "ACCOUNT_BLOCKED": "הבנק חסם את החשבון לגישה. ננעל להיום.",
    "OTP_REJECTED": "הבנק דחה את קוד ה-SMS (ניסיון אחד בלבד). ננעל להיום.",
    "OTP_NO_RESULT": "לא הייתה תשובה מהבנק אחרי קוד ה-SMS. ננעל להיום.",
    "OTP_FORM_CHANGED": "טופס ה-SMS של הבנק השתנה. ננעל להיום עד עדכון.",
    "OTP_TIMEOUT": "קוד ה-SMS לא הגיע בזמן דרך ה-relay. ננעל להיום (בלי ניסיון נוסף מול הבנק); אפשר לנסות מחר.",
    "OTP_AMBIGUOUS": "הגיעו שני קודים שונים, לא השתמשתי באף אחד. אפשר לנסות מחר.",
    "STOPPED_TODAY": "נעול להיום אחרי כשל הזדהות/OTP. לא ננסה שוב היום.",
    "DAILY_LIMIT": "הגעת למכסת ההתחברויות לבנק להיום. המונה מתאפס בחצות; אפשר לנסות שוב מחר (נתונים מהארכיון זמינים גם עכשיו).",
    "LOCKED": "ריצה אחרת כבר רצה; נסה שוב בעוד דקה.",
    "NOT_CONFIGURED": "חסרות הגדרות ב-NUC (סודות/image). בן צריך להריץ hapoalim-setup.",
    "BAD_ACTIONS": "בקשת הפעולות לא תקינה.",
    "ARCHIVE_WRITE_FAILED": "הבנק החזיר תנועות אבל הכתיבה לארכיון החודשי נכשלה (הכיסוי לא עודכן). בן/גבאי: בדיקות קריאה-בלבד §C ב-READ-ONLY-NUC-CHECKS, ואז ייבוא מ-out/ עם hapoalim-archive-import.",
    # hapoalim-fix-r2 (bug C)
    "ARCHIVE_INCOMPLETE": "הבנק החזיר תנועות אבל לא כולן נכנסו לארכיון (או שהכיסוי לא עודכן). הסנכרון לא הושלם.",
    "CSV_WRITE_FAILED": "כתיבת ה-CSV ל-out/ נכשלה. הארכיון עודכן בנפרד (ראה archive בסטטוס).",
}
ARCHIVE_REASON_HE = {
    "write_failed": "הכתיבה לארכיון נכשלה",
    "no_archive_rows": "הקונטיינר לא החזיר שורות לארכיון (image ישן?)",
    "bad_payload": "חבילת השורות לארכיון לא תקינה",
    "rows_dropped": "חלק מהשורות נזרקו (תאריך/סכום/חשבון לא תקין)",
    "coverage_not_updated": "השורות נשמרו אבל הכיסוי לא עודכן (הבנק לא אישר שהשליפה מלאה)",
    "no_files": "הריצה הסתיימה בלי שום קובץ",
}
OK_STATUSES = ("DONE", "COVERED")
WATCH_POLL_S = 5.0
WATCH_MAX_S = 35 * 60          # RUN_WINDOW + slack: the runner's own deadline is 10 min after the container starts

_lock = threading.Lock()


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
    os.chmod(tmp, 0o640)
    os.replace(tmp, path)


def _today(now=None):
    return datetime.fromtimestamp(time.time() if now is None else now, TZ).strftime("%Y-%m-%d")


def _now_iso(now=None):
    return datetime.fromtimestamp(time.time() if now is None else now, TZ).isoformat(timespec="minutes")


def _clock(now=None):
    """Server clock fields added to every Hapoalim tool answer (bug A: the model must never guess "today")."""
    return {"server_today": _today(now), "server_now": _now_iso(now), "server_tz": "Asia/Jerusalem"}


def _archive_through(coverage=None):
    """Last archived (covered) day of the account that is furthest behind, or None (no archive / no coverage).

    Per account: the end of its newest covered interval. Overall: the MIN over accounts, so a sync that starts
    there fills every account. Days only, no amounts/rows."""
    if not ARCHIVE_DIR.is_dir():
        return None
    try:
        cov = coverage if coverage is not None else archive.load_coverage(ARCHIVE_DIR)
        ends = []
        for acct in archive.list_acct4(cov, ARCHIVE_DIR):
            ivs = archive.covered_intervals_for(cov, acct)
            if ivs:
                ends.append(max(b for _a, b in ivs))
        return min(ends) if ends else None
    except Exception:  # noqa: BLE001 - unreadable coverage = unknown, never a crash
        return None


def outcome_text(st):
    """hapoalim-fix-r2 (bug C): one Hebrew line for a finished run, from status words and counts only."""
    st = st if isinstance(st, dict) else {}
    word = str(st.get("status") or "UNKNOWN")
    arch = st.get("archive") if isinstance(st.get("archive"), dict) else {}
    through = _archive_through()
    if word == "COVERED":
        return f"✅ הטווח כבר בארכיון; לא הייתה התחברות לבנק. הארכיון מכסה עד {through or '—'}."
    if word == "DONE":
        return (f"✅ הסנכרון הסתיים: {st.get('transactionCount', st.get('csvRows', 0))} תנועות מהבנק; בארכיון "
                f"{arch.get('new', st.get('archiveNew', 0))} חדשות ו-{arch.get('updated', st.get('archiveUpdated', 0))} "
                f"עודכנו." + (f" {int(arch.get('pendingUndated') or 0)} תנועות ממתינות בלי תאריך ייכנסו כשהבנק ירשום אותן."
                             if arch.get("pendingUndated") else "") + f" הארכיון מכסה עד {through or '—'}.")
    text = f"❌ הסנכרון לא הושלם ({word}). " + ERROR_TEXT_HE.get(word, "")
    if word in ("ARCHIVE_WRITE_FAILED", "ARCHIVE_INCOMPLETE", "CSV_WRITE_FAILED") or arch:
        reason = ARCHIVE_REASON_HE.get(str(arch.get("reason") or ""), "")
        if reason:
            text += f" סיבה: {reason}."
        if "rowsIn" in arch:
            text += f" שורות מהבנק: {arch.get('rowsIn', 0)}, נשמרו: {arch.get('rowsKept', 0)}."
            if arch.get("pendingUndated"):
                text += f" (מתוכן {int(arch.get('pendingUndated') or 0)} ממתינות בלי תאריך, לא תקלה)."
        err = st.get("archiveError") if isinstance(st.get("archiveError"), dict) else None
        if err:
            text += f" שגיאה: {err.get('type')}/{err.get('errno') or '-'} בשלב {err.get('step')}."
    text += f" הארכיון מכסה עד {through or '—'}."
    return text.strip()


def run_status(run_id):
    """The runner's sanitized status for one run (status-<run_id>.json), or None while it has not finished."""
    if not RUN_ID_RE.fullmatch(str(run_id or "")):
        return None
    st = _read_json(SPOOL_DIR / f"status-{run_id}.json")
    if not isinstance(st, dict):
        return None
    return {key: st[key] for key in STATUS_FIELDS if key in st}


def _watch_run(ident, run_id, poll=None, max_s=None, sleep=time.sleep, clock=time.time):
    """hapoalim-fix-r2 (bug C): the approval stays "running" until the HOST RUN finished, then becomes executed only
    for DONE/COVERED, else failed, with the outcome line Hermes pushes to Telegram. Before r2 the approval said
    "executed" as soon as request.json was written, so a run that never logged in (or archived nothing) looked done."""
    poll = WATCH_POLL_S if poll is None else poll
    deadline = clock() + (WATCH_MAX_S if max_s is None else max_s)
    while True:
        st = run_status(run_id)
        if st is not None:
            ok = st.get("status") in OK_STATUSES
            approvals.finish_background(ident, ok, outcome_text(st))
            return st
        if clock() >= deadline:
            approvals.finish_background(ident, False, "❌ הריצה לא דיווחה תוצאה בזמן (ה-runner ב-NUC לא רץ? "
                                        "גבאי: journalctl -u hapoalim-run). לא ידוע אם נשמר משהו לארכיון.")
            return None
        sleep(poll)


# hapoalim-fix-r2 (gateway liveness): written by Hermes's otp-relay plugin (relay_health.py) next to the OTP inbox.
RELAY_HEALTH_PATH = Path(os.environ.get("OTP_INBOX_DB", "/otp-inbox/codes.sqlite")).parent / "telegram-health.json"
RELAY_TEXT_HE = {
    "ok": "ה-relay של Telegram חי.",
    "unknown": "אין קובץ חיות מ-Hermes (otp-relay 1.5.x לא פרוס?) — מצב ה-relay לא ידוע.",
    "stale": "קובץ החיות של Hermes לא התעדכן: תהליך ה-gateway של Hermes כנראה תקוע או למטה. קוד SMS לא יגיע.",
    "telegram_down": "Hermes חי אבל ה-adapter של Telegram לא מחובר: הודעות (כולל קוד ה-SMS) לא מגיעות.",
}


# hapoalim-fix-r3 (r2 review N4): the same narrow word filter as the writer (relay_health.py): Hermes's own lowercase
# state / error-code words only, so nothing token-shaped is ever copied into hapoalim_status, even from a forged file.
_RELAY_WORD = re.compile(r"^[a-z][a-z_]{0,31}$")
_RELAY_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?$")


def _relay_word(v):
    return v if isinstance(v, str) and _RELAY_WORD.fullmatch(v) else None


def _parse_iso(v):
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def relay_health(now=None):
    now = time.time() if now is None else now
    rec = _read_json(RELAY_HEALTH_PATH)
    if not isinstance(rec, dict) or rec.get("v") != 1:
        return {"verdict": "unknown", "text_he": RELAY_TEXT_HE["unknown"]}
    beat = _parse_iso(rec.get("heartbeat_at"))
    try:
        interval = max(10, min(600, int(rec.get("interval_s") or 60)))
    except (TypeError, ValueError):
        interval = 60
    tg = rec.get("telegram") if isinstance(rec.get("telegram"), dict) else {}
    tg = {"state": _relay_word(tg.get("state")), "error_code": _relay_word(tg.get("error_code")),
          "updated_at": tg.get("updated_at") if isinstance(tg.get("updated_at"), str)
          and _RELAY_ISO.fullmatch(tg.get("updated_at")) else None}
    age = None if beat is None else max(0, int(now - beat))
    if age is None or age > max(180, 3 * interval):
        verdict = "stale"
    elif tg.get("state") != "connected":
        verdict = "telegram_down"
    else:
        verdict = "ok"

    def _age(key):
        t = _parse_iso(rec.get(key))
        return None if t is None else max(0, int(now - t))
    return {"verdict": verdict, "heartbeat_age_s": age, "telegram_state": tg.get("state"),
            "telegram_error_code": tg.get("error_code"), "telegram_since": tg.get("updated_at"),
            "last_inbound_age_s": _age("last_inbound_at"), "last_relay_age_s": _age("last_relay_at"),
            "text_he": RELAY_TEXT_HE[verdict]}


OTP_WAIT_STATES = ("awaiting", "delivered", "timeout", "ambiguous")


def _otp_wait(now=None):
    """The runner's OTP progress mirror (spool/otp-wait.json): state words + times only, NEVER a code."""
    now = time.time() if now is None else now
    data = _read_json(SPOOL_DIR / "otp-wait.json")
    if not data or str(data.get("state")) not in OTP_WAIT_STATES:
        return None
    try:
        started = float(data.get("started_at") or 0)
        deadline = float(data.get("deadline_at") or 0)
    except (TypeError, ValueError):
        return None
    if not started or now - started > RUN_WINDOW:
        return None
    rid = str(data.get("run_id") or "")
    out = {"state": str(data["state"]), "run_id": rid if RUN_ID_RE.fullmatch(rid) else None,
           "started_at": _now_iso(started)}
    if out["state"] == "awaiting":
        left = max(0, int(deadline - now))
        out["seconds_left"] = left
        out["text"] = (f"הבנק ביקש קוד SMS — ממתין לקוד שיגיע דרך ה-relay (עוד כ-{left} שניות). "
                       "אל תתחבר לבנק בעצמך ואל תקליד את הקוד בצ׳אט.")
    return out


def _active_request(now=None):
    now = time.time() if now is None else now
    for name in ("running.json", "request.json"):
        data = _read_json(SPOOL_DIR / name)
        if data and RUN_ID_RE.fullmatch(str(data.get("run_id", ""))):
            approved = float(data.get("requested_at") or data.get("approved_at") or 0)
            if 0 < approved <= now + 5 and now - approved <= RUN_WINDOW:
                return dict(data, stage="running" if name == "running.json" else "queued")
    return None


def _stopped_today():
    last = _read_json(SPOOL_DIR / "last-status.json") or {}
    if last.get("stopForToday") and str(last.get("finishedAt") or "").startswith(""):
        # Prefer the runner's stop file mirror if present; else infer from today's last status.
        pass
    stop = SPOOL_DIR / f"stop-{_today()}"
    # The runner writes stop files under STATE_DIR; it also sets stopForToday on last-status.
    if last.get("stopForToday") is True:
        finished = float(last.get("finishedAt") or 0)
        if finished and _today(finished) == _today():
            return str(last.get("status") or "STOPPED_TODAY")
    return None


# The runner's built-in default (HAPOALIM_MAX_RUNS_PER_DAY in hapoalim-runner.py). Used ONLY when the
# runner has not published runs-today.json yet (older runner / never ran); then max_runs_source="default".
# The real max comes from the runner unit env (e.g. Ben's drop-in limits.conf), never from this env.
RUNNER_DEFAULT_MAX_RUNS = 3


def _next_midnight_iso(now=None):
    from datetime import timedelta
    now_dt = datetime.fromtimestamp(time.time() if now is None else now, TZ)
    nxt = (now_dt + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return nxt.isoformat()


def _daily_limit(now=None):
    """Runs counted today by the host runner (Asia/Jerusalem day, same boundary as the runner).

    Source: spool/runs-today.json written by the runner on every invocation and after each counted run.
      * missing → runs_today 0 (no run yet today / older runner), max = runner default, source "default";
        but if last-status.json says DAILY_LIMIT today, limit_reached (older runner, before runs-today.json).
      * date != today → yesterday's counter, ignored (runs_today 0); its max_runs is still used.
      * unreadable/corrupt and modified today → FAIL CLOSED (limit_reached, runs_state "corrupt"); a corrupt
        file from an earlier day is ignored so it cannot block forever.
    """
    now = time.time() if now is None else now
    today = _today(now)
    path = SPOOL_DIR / "runs-today.json"
    out = {"runs_today": 0, "max_runs": RUNNER_DEFAULT_MAX_RUNS, "max_runs_source": "default",
           "runs_state": "missing", "limit_reached": False, "resets_at": _next_midnight_iso(now)}
    data = None
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("not an object")
        except (OSError, ValueError):
            try:
                fresh = _today(path.stat().st_mtime) == today
            except OSError:
                fresh = True
            if fresh:
                out.update(runs_state="corrupt", limit_reached=True)
                return out
            out["runs_state"] = "stale_corrupt"
            data = None
    if data is not None:
        mx = data.get("max_runs")
        if isinstance(mx, int) and not isinstance(mx, bool) and 1 <= mx <= 100:
            out.update(max_runs=mx, max_runs_source="runner")
        runs = data.get("runs")
        if data.get("date") == today:
            if not (isinstance(runs, int) and not isinstance(runs, bool) and runs >= 0):
                out.update(runs_state="corrupt", limit_reached=True)
                return out
            out.update(runs_today=runs, runs_state="ok")
        else:
            out["runs_state"] = "previous_day"
    if out["runs_today"] > 0 and out["runs_today"] >= out["max_runs"]:
        out["limit_reached"] = True
    # Older runner (no runs-today.json yet): trust today's DAILY_LIMIT status. Once the runner publishes
    # runs-today.json, that file wins (e.g. after Ben raised the max with limits.conf the same day).
    last = _read_json(SPOOL_DIR / "last-status.json") or {} if out["runs_state"] in ("missing", "stale_corrupt") else {}
    if last.get("status") == "DAILY_LIMIT":
        try:
            finished = float(last.get("finishedAt") or 0)
        except (TypeError, ValueError):
            finished = 0
        if finished and _today(finished) == today:
            out["limit_reached"] = True
            if isinstance(last.get("maxRuns"), int) and out["max_runs_source"] == "default":
                out.update(max_runs=last["maxRuns"], max_runs_source="last_status")
            if isinstance(last.get("runsToday"), int) and last["runsToday"] > out["runs_today"]:
                out["runs_today"] = last["runsToday"]
    return out


def _limit_result(lim):
    return {
        "status": "DAILY_LIMIT",
        "runs_today": lim["runs_today"], "max_runs": lim["max_runs"],
        "max_runs_source": lim["max_runs_source"], "resets_at": lim["resets_at"],
        "retry_today": False,
        "text": ERROR_TEXT_HE["DAILY_LIMIT"] + f" ({lim['runs_today']}/{lim['max_runs']} היום)",
    }


def status(_payload=None, _query=None):
    last = _read_json(SPOOL_DIR / "last-status.json") or {}
    last = {key: last[key] for key in STATUS_FIELDS if key in last}
    active = _active_request()
    stopped = _stopped_today()
    lim = _daily_limit()
    out = {
        "last_run": last or None,
        "pending_run": {"run_id": active["run_id"], "stage": active["stage"],
                        "from": (active.get("actions") or [{}])[0].get("from") if active.get("actions") else None,
                        "to": (active.get("actions") or [{}])[0].get("to") if active.get("actions") else None}
        if active else None,
        "stopped_today": stopped,
        "can_run_today": not stopped and not active and not lim["limit_reached"],
        "runs_today": lim["runs_today"],
        "max_runs": lim["max_runs"],
        "max_runs_source": lim["max_runs_source"],
        "limit_reached": lim["limit_reached"],
        "runs_state": lim["runs_state"],
        "resets_at": lim["resets_at"],
        "out_dir": str(OUT_DIR),
        "archive_through": _archive_through(),
        "otp_wait": _otp_wait(),
        # hapoalim-fix-r2: the last run's real outcome (not the approval's) and the relay's liveness
        "last_run_ok": (last.get("status") in OK_STATUSES) if last else None,
        "last_run_text": outcome_text(last) if last else None,
        "relay_health": relay_health(),
        **_clock(),
    }
    if lim["limit_reached"]:
        out["error_text"] = _limit_result(lim)["text"]
    elif last.get("status") in ERROR_TEXT_HE and not (last.get("status") == "DAILY_LIMIT"):
        out["error_text"] = ERROR_TEXT_HE[last["status"]]
    elif stopped and stopped in ERROR_TEXT_HE:
        out["error_text"] = ERROR_TEXT_HE[stopped]
    return out



def _default_range(from_s, to_s):
    today = _today()
    to_s = to_s or today
    warnings = []
    if not from_s:
        from datetime import timedelta
        d = datetime.fromtimestamp(time.time(), TZ).date() - timedelta(
            days=int(os.environ.get("HAPOALIM_DAYS", "45") or "45"))
        from_s = d.isoformat()
    # Clamp to library cap (today - 1 year + 1 day).
    from datetime import date as _date, timedelta as _td
    t = datetime.fromtimestamp(time.time(), TZ).date()
    try:
        cap_d = t.replace(year=t.year - 1)
    except ValueError:  # Feb 29
        cap_d = _date(t.year - 1, 2, 28)
    cap = (cap_d + _td(days=1)).isoformat()
    if from_s < cap:
        warnings.append(f"from clamped to library max lookback {cap} (requested {from_s})")
        from_s = cap
    if to_s > today:
        to_s = today
    return from_s, to_s, warnings


def _plan_or_none(from_s, to_s):
    if not ARCHIVE_DIR.is_dir():
        return None
    try:
        return archive.plan_gaps(ARCHIVE_DIR, from_s, to_s, repull_days=max(0, REPULL_DAYS))
    except Exception:
        return None


def _validate_range(from_s, to_s):
    """Light check at propose-time; the container re-validates and clamps (lib/dates.mjs)."""
    if from_s is not None and from_s != "" and not ISO.fullmatch(str(from_s)):
        return "from must be YYYY-MM-DD"
    if to_s is not None and to_s != "" and not ISO.fullmatch(str(to_s)):
        return "to must be YYYY-MM-DD"
    if from_s and to_s and str(from_s) > str(to_s):
        return "from must be <= to"
    return None


def _sync_window(from_s, to_s):
    """Bug A. -> dict(mode, req_from, req_to, fetch_from, fetch_to, plan, warnings, to_ignored, archive_through).

    * A model-supplied `to` NEVER limits a bank fetch: any login fetches through TODAY (server clock). The library
      fetches through today anyway (lib/actions/checking_transactions.mjs), so this costs no extra login/SMS.
    * A model `from` later than the archive's last day is moved back to (archive_through - SYNC_OVERLAP_DAYS), so the
      monthly reminder or "sync until today" can never leave a hole between the archive and today.
    * mode "covered": the model asked for an explicit PAST range that the archive already has (no login, as before).
    """
    today = _today()
    warnings = []
    to_ignored = False
    if from_s and from_s > today:
        warnings.append(f"from {from_s} is after today {today} (server clock): ignored")
        from_s = None
    if to_s and to_s > today:
        warnings.append(f"to clamped to today {today} (server clock; requested {to_s})")
        to_s = today
    through = _archive_through()
    # 1) Explicit past range already archived -> COVERED, no login (historical questions stay login-free).
    #    r2 (review N1): only when BOTH ends are explicit. A past `to` alone is the bug-A shape (a stale model date
    #    as "until today"), so it is ignored and the sync runs through today.
    if to_s and to_s < today:
        if from_s:
            h_from, h_to, h_warn = _default_range(from_s, to_s)
            plan = _plan_or_none(h_from, h_to)
            if plan and plan.get("covered"):
                return {"mode": "covered", "req_from": h_from, "req_to": h_to, "plan": plan,
                        "warnings": warnings + h_warn, "to_ignored": False, "archive_through": through}
        to_ignored = True
        warnings.append(f"to {to_s} ignored: a bank sync always runs through today {today} (server clock)")
    req_from, req_to, clamp = _default_range(from_s, None)       # req_to = today
    warnings += clamp
    anchor = archive.add_days(through, 1 - SYNC_OVERLAP_DAYS) if through else None   # re-read the last N archived days
    if anchor and anchor < req_from:
        req_from, req_to, clamp2 = _default_range(anchor, None)   # library cap again
        warnings += [w for w in clamp2 if w not in warnings]
    plan = _plan_or_none(req_from, req_to)
    if plan and plan.get("covered"):
        return {"mode": "covered", "req_from": req_from, "req_to": req_to, "plan": plan, "warnings": warnings,
                "to_ignored": to_ignored, "archive_through": through}
    fetch_from = (plan or {}).get("fetch_from") or req_from
    if anchor and req_from <= anchor < fetch_from:
        fetch_from = anchor                                      # overlap: re-read the last archived days too
    return {"mode": "fetch", "req_from": req_from, "req_to": req_to, "fetch_from": fetch_from,
            "fetch_to": today, "plan": plan, "warnings": warnings, "to_ignored": to_ignored,
            "archive_through": through}


def propose_sync(payload, _query=None):
    payload = payload or {}
    from_s = str(payload.get("from") or "").strip() or None
    to_s = str(payload.get("to") or "").strip() or None
    err = _validate_range(from_s, to_s)
    if err:
        return {"status": "bad_request", "text": err, **_clock()}
    # Optional future: payload.actions = [{name, ...}]; default = checking_transactions.
    actions = payload.get("actions")
    if actions is not None:
        if not isinstance(actions, list) or not actions:
            return {"status": "bad_request", "text": "actions must be a non-empty list"}
        for a in actions:
            if not isinstance(a, dict) or not str(a.get("name") or "").strip():
                return {"status": "bad_request", "text": "each action needs a name"}
    else:
        actions = [{"name": "checking_transactions"}]

    stopped = _stopped_today()
    if stopped:
        return {"status": "stopped_today", "text": ERROR_TEXT_HE.get(stopped, ERROR_TEXT_HE["STOPPED_TODAY"]),
                **_clock()}
    if _active_request():
        return {"status": "already_pending", "text": "יש כבר סנכרון מאושר שממתין או רץ.", **_clock()}

    win = _sync_window(from_s, to_s)
    today = _today()
    if win["mode"] == "covered":
        plan = win["plan"]
        return {
            "status": "COVERED",
            "from": win["req_from"], "to": win["req_to"],
            "warnings": win["warnings"],
            "archive_through": win["archive_through"],
            "coverage": {"gaps": [], "accounts": plan.get("accounts"), "repull_days": plan.get("repull_days")},
            "text": (f"הטווח {win['req_from']} עד {win['req_to']} כבר בארכיון המקומי — בלי התחברות לבנק. "
                     f"היום (שעון השרת) {today}; הארכיון מכסה עד {win['archive_through'] or '—'}. "
                     "אפשר לקרוא עם hapoalim_read_month / hapoalim_read_range / hapoalim_list_archive."
                     + (f" יש אולי תנועות חדשות יותר ({win['archive_through'] or '—'} עד {today}): "
                        "אם בן רוצה עד היום, הצע hapoalim_sync בלי תאריכים."
                        if (win["archive_through"] or "") < today else "")),
            # r2 (review N1): say so explicitly, so the model can offer a sync through today
            "newer_data_possible": (win["archive_through"] or "") < today,
            **_clock(),
        }
    lim = _daily_limit()
    if lim["limit_reached"]:
        return dict(_limit_result(lim), **_clock())
    fetch_from, fetch_to = win["fetch_from"], win["fetch_to"]
    for a in actions:
        if isinstance(a, dict) and a.get("name") == "checking_transactions":
            a["from"] = fetch_from
            a["to"] = fetch_to

    window = f"{fetch_from} עד היום {fetch_to}"
    ident = approvals.create(ACTION, {"actions": actions, "from": from_s, "to": to_s,
                                      "fetch_from": fetch_from, "fetch_to": fetch_to,
                                      "server_today": today, "to_ignored": win["to_ignored"],
                                      "archive_through": win["archive_through"]})
    text = (f"לסנכרן עכשיו את עו״ש בנק הפועלים ({window})? התחברות אחת מה-NUC; "
            "אם הבנק יבקש, יישלח אליך SMS והקוד יוזן אוטומטית פעם אחת (ממתינים לו עד כ-4 דקות). "
            "אחרי זה הנתונים יישמרו בארכיון החודשי.")
    health = relay_health()
    if health["verdict"] in ("stale", "telegram_down"):
        # r2 (gateway liveness): never let Ben approve blind when the code cannot arrive
        text += (f" ⚠️ {health['text_he']} אם הבנק יבקש SMS, הריצה תיכשל ותינעל להיום. "
                 "עדיף קודם לטפל ב-Hermes (גבאי, במשפט של בן).")
    if win["to_ignored"] and to_s:
        text += f" (ביקשת עד {to_s}; הסנכרון תמיד מגיע עד היום לפי שעון השרת.)"
    if win["warnings"]:
        text += " (" + "; ".join(win["warnings"]) + ")"
    return {
        "status": "pending_approval", "approval_id": ident,
        "from": from_s, "to": to_s, "fetch_from": fetch_from, "fetch_to": fetch_to,
        "actions": [a.get("name") for a in actions],
        "gaps": (win["plan"] or {}).get("gaps"),
        "warnings": win["warnings"],
        "to_ignored": win["to_ignored"],
        "archive_through": win["archive_through"],
        "relay_health": health["verdict"],
        "text": text,
        **_clock(),
    }


def execute_sync(payload, ident=None):
    """Approved handler: queue ONE run for the host runner. Never talks to the bank here.
    r2 (bug C): a BACKGROUND action: with the approval id, a watcher thread keeps the approval "running" until the
    runner's status for this run exists, then finishes it executed (DONE/COVERED) or failed, with counts."""
    actions = (payload or {}).get("actions")
    if not isinstance(actions, list) or not actions:
        raise ValueError("bad actions")
    with _lock:
        if _stopped_today():
            raise ValueError("stopped_today")
        if _active_request():
            raise ValueError("already_pending")
        if _daily_limit()["limit_reached"]:
            raise ValueError("daily_limit")
        request = {
            "run_id": os.urandom(8).hex(),
            "requested_at": time.time(),
            "actions": actions,
        }
        if ident:
            # r3 (r2 review N5): remember which host run this approval follows, so a CC restart re-attaches the
            # watcher (resume_watchers) instead of failing a card whose run is still going on the NUC.
            # r4 (r3 review N8): bound BEFORE request.json is written, so there is no moment where the host run is
            # queued but the card has no ref (a restart there left the card "executing" forever).
            bind = getattr(approvals, "bind_ref", None)
            if bind is not None:
                bind(ident, request["run_id"])
        _atomic_write(SPOOL_DIR / "request.json", request)
    if ident:
        threading.Thread(target=_watch_run, args=(ident, request["run_id"]), name=f"hapoalim-watch-{ident}"[:40],
                         daemon=True).start()
    return {"queued": True, "run_id": request["run_id"],
            "text": "הסנכרון בתור. אם הבנק ישלח SMS — הקוד ייכנס אוטומטית. בדוק hapoalim_status בעוד כדקה."}


def _safe_csv_path(name):
    if not isinstance(name, str) or not CSV_NAME_RE.fullmatch(name):
        raise ValueError("bad csv name")
    path = (OUT_DIR / name).resolve()
    if OUT_DIR.resolve() not in path.parents and path != OUT_DIR.resolve():
        raise ValueError("csv path escapes out dir")
    if not path.is_file():
        raise ValueError("csv not found")
    return path


def read_csv(payload, _query=None):
    """Return the full CSV text (and parsed rows) for Hermes. Ben decided full details may reach the LLM."""
    payload = payload or {}
    name = payload.get("name") or (_read_json(SPOOL_DIR / "last-status.json") or {}).get("csv")
    if not name:
        return {"status": "no_csv", "text": "אין CSV אחרון. הרץ hapoalim_sync קודם."}
    try:
        path = _safe_csv_path(name)
    except ValueError as exc:
        return {"status": "bad_request", "text": str(exc)}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {"status": "not_found", "text": "לא הצלחתי לקרוא את הקובץ."}
    if len(text) > 2_000_000:
        return {"status": "too_large", "text": "הקובץ גדול מדי לקריאה ישירה."}
    rows = list(csv.DictReader(io.StringIO(text)))
    return {
        "status": "ok",
        "name": name,
        "path": str(path),
        "rows": rows,
        "row_count": len(rows),
        "text": f"קראתי {len(rows)} תנועות מ-{name}.",
    }



def _with_clock(result):
    if isinstance(result, dict):
        for k, v in _clock().items():
            result.setdefault(k, v)
    return result


def list_archive(_payload=None, _query=None):
    if not ARCHIVE_DIR.is_dir():
        return {"status": "no_archive", "files": [], "text": "אין ארכיון עדיין."}
    report = archive.list_archive(ARCHIVE_DIR)
    report["text"] = f"{len(report.get('files') or [])} קבצי חודש בארכיון."
    # Drop full coverage blob from tool response (keep names/meta only)
    report.pop("coverage", None)
    return _with_clock(report)


def read_month(payload, _query=None):
    payload = payload or {}
    ym = str(payload.get("month") or payload.get("yyyy_mm") or "").strip()
    account = str(payload.get("account") or "").strip() or None
    if not ym:
        return {"status": "bad_request", "text": "month (YYYY-MM) required"}
    try:
        return _with_clock(archive.read_month(ARCHIVE_DIR, ym, account=account))
    except ValueError as exc:
        return {"status": "bad_request", "text": str(exc), **_clock()}


def read_range(payload, _query=None):
    payload = payload or {}
    from_s = str(payload.get("from") or "").strip()
    to_s = str(payload.get("to") or "").strip()
    account = str(payload.get("account") or "").strip() or None
    if not from_s or not to_s:
        from_s, to_s, _ = _default_range(from_s or None, to_s or None)
    err = _validate_range(from_s, to_s)
    if err:
        return {"status": "bad_request", "text": err}
    try:
        return _with_clock(archive.read_range(ARCHIVE_DIR, from_s, to_s, account=account))
    except ValueError as exc:
        return {"status": "bad_request", "text": str(exc), **_clock()}


def coverage(_payload=None, _query=None):
    if not ARCHIVE_DIR.is_dir():
        return {"status": "no_archive", "files": [], "text": "אין ארכיון עדיין.", **_clock()}
    return _with_clock(dict(archive.coverage_report(ARCHIVE_DIR), archive_through=_archive_through()))


def register_routes(router):
    router.get("/v1/hapoalim/status", status)
    router.post("/v1/proposals/hapoalim-sync", propose_sync, 202)
    router.post("/v1/hapoalim/read-csv", read_csv)
    router.get("/v1/hapoalim/list-archive", list_archive)
    router.post("/v1/hapoalim/read-month", read_month)
    router.post("/v1/hapoalim/read-range", read_range)
    router.get("/v1/hapoalim/coverage", coverage)


def register_actions():
    # r2 (bug C): background, so "executed" means the bank run finished and reached the archive.
    approvals.register_action(ACTION, execute_sync, background=True)
    resume_watchers()


SETTLE_FAIL_TEXT = ("❌ Command Center הופעל מחדש בזמן שהסנכרון נכנס לתור — הריצה לא נמצאה בתור של ה-NUC. "
                    "hapoalim_status מראה את הריצה האחרונה; אפשר לבקש סנכרון שוב.")


def _run_known(run_id):
    """r4 (N8): the host knows this run: queued (request.json), taken (running.json / a refused claim), or finished
    (status-<run>.json). The runner writes status before it removes running.json, so there is no gap."""
    run_id = str(run_id or "")
    if not RUN_ID_RE.fullmatch(run_id):
        return False
    if (SPOOL_DIR / f"status-{run_id}.json").exists():
        return True
    names = [SPOOL_DIR / "request.json", SPOOL_DIR / "running.json", *sorted(SPOOL_DIR.glob(".refused-*.json"))]
    return any(str((_read_json(p) or {}).get("run_id", "")) == run_id for p in names)


RESUME_FAIL_TEXT = ("❌ Command Center הופעל מחדש ולא נמצא מזהה הריצה של הכרטיס הזה — התוצאה לא ידועה. "
                    "hapoalim_status מראה את הריצה האחרונה.")


def resume_watchers(now=None, start=None):
    """hapoalim-fix-r3 (r2 review N5): after a CC restart, every hapoalim_sync approval still "running" whose host run
    was recorded (approvals.bind_ref) gets its watcher back for the rest of its WATCH_MAX_S window. A run that already
    finished is settled on the first poll with its real outcome; one that never reports in time fails as before.
    -> number of watchers started."""
    refs = getattr(approvals, "running_refs", None)
    if refs is None:
        return 0
    now = time.time() if now is None else now
    # r4 (r3 review N8): cards the previous process left "executing" (it died inside execute_sync): a queued/known
    # host run -> "running" (followed below), anything else -> failed with SETTLE_FAIL_TEXT. Never stuck.
    settle = getattr(approvals, "settle_executing", None)
    if settle is not None:
        settle(ACTION, _run_known, SETTLE_FAIL_TEXT, now=now)
    start = start or (lambda ident, run_id, left: threading.Thread(
        target=_watch_run, args=(ident, run_id), kwargs={"max_s": left}, name=f"hapoalim-rewatch-{ident}"[:40],
        daemon=True).start())
    n = 0
    for ident, run_id, bound_at in refs(ACTION):
        if not RUN_ID_RE.fullmatch(str(run_id or "")):
            approvals.finish_background(ident, False, RESUME_FAIL_TEXT)
            continue
        start(ident, str(run_id), max(0.0, float(bound_at or 0) + WATCH_MAX_S - now))
        n += 1
    return n


# Kept so older imports of start_broker don't crash; OTP is now read by the host runner from codes.sqlite.
def start_broker():
    return None
