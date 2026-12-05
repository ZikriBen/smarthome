"""Command Center approvals for the Telegram adapter: one state machine for buttons AND chat replies.

Pure logic (stdlib only) so it is unit-testable without python-telegram-bot or the Hermes gateway.
The Telegram adapter injects two small I/O objects:

* ``cc``  — ``await cc.get(id) -> dict`` and ``await cc.decide(id, "approve"|"deny", via, actor) -> dict``
  (the Command Center HTTP API; it is the single source of truth and claims atomically).
* ``ui``  — ``await ui.edit_prompt(chat_id, message_id, text)`` (edit + remove the keyboard) and
  ``await ui.send_control(chat_id, text, reply_to_message_id)`` (a control reply, never sent to the LLM).

Background actions (e.g. the batched Super-Hist cart write): Command Center answers the decision with
``status="running"``. The prompt then says "⏳ מאושר, מבצע ברקע…" (never "✅ אושר ובוצע" before the work is
done) and the controller follows it: it polls the same ``cc.get`` view (the existing callback token; no new
secret, no new endpoint) until ``executed``/``failed``, re-edits the prompt and pushes the result text (what was
written / failed / changed in the app) as a control reply under the prompt. Followed again after a restart.

Rules
-----
* First decision wins. A local atomic claim stops a button tap and a chat reply racing inside this
  process; the Command Center claim (``UPDATE … WHERE status='pending'``) is authoritative across
  restarts. A later tap/reply gets "already decided (how/who/when)" and the prompt is re-edited.
* Every decided/expired prompt is edited to show the outcome and its buttons are removed.
* A chat reply is consumed only when it is a *pure* decision ("מאשר", "כן", "לא", "בטל הכל", "#2",
  "approve a3f9" …) AND it unambiguously targets pending prompts in this chat:
    - it replies to a prompt (or to the message that carried it), or
    - it names a short id / number, or
    - the pending prompts are *fresh*: sent after the last user message that went to the LLM.
  With several fresh prompts it needs "הכל"/"all", a number or a reply; otherwise it asks which.
  Anything else goes to the LLM unchanged.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

DEFAULT_TTL_SECONDS = 900
BATCH_THRESHOLD = 5  # more proposals than this in one reply → one grouped prompt

MARKER_RE = re.compile(r"\[\[CC_APPROVAL:([0-9a-f]{12,64})\]\]")


# --------------------------------------------------------------------------------------------- markers

def marker_ids(content: Optional[str]) -> List[str]:
    """Every approval id in ``content`` (anywhere, de-duplicated, in order)."""
    seen: List[str] = []
    for ident in MARKER_RE.findall(content or ""):
        if ident not in seen:
            seen.append(ident)
    return seen


def strip_markers(content: str) -> str:
    """Remove every marker; collapse the whitespace they leave behind."""
    text = MARKER_RE.sub("", content or "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# --------------------------------------------------------------------------------------------- parser

APPROVE_PHRASES = {
    "כן", "כן כן", "מאשר", "מאשרת", "מאשרים", "מאושר", "אשר", "תאשר", "תאשרי", "אישור", "אושר", "אשר הכל",
    "כן מאשר", "כן מאשרת", "אוקיי", "אוקי", "אוקיי מאשר", "סבבה", "בסדר", "יאללה", "קדימה", "תבצע", "בצע",
    "לך על זה", "סגור", "בטח", "ברור",
    "yes", "y", "yep", "yeah", "yup", "ok", "okay", "k", "sure", "approve", "approved", "confirm",
    "confirmed", "go", "go ahead", "do it", "yes please", "ok go",
}
DENY_PHRASES = {
    "לא", "לא לא", "לא מאשר", "לא מאשרת", "לא צריך", "לא תודה", "בטל", "תבטל", "תבטלי", "ביטול", "בטלי",
    "דחה", "תדחה", "דחייה", "דחיה", "נדחה", "אל תבצע", "אל תעשה", "לא לבצע", "עזוב", "עזבי", "עזוב את זה",
    "no", "n", "nope", "nah", "deny", "denied", "cancel", "reject", "stop", "dont", "do not", "no thanks",
}
ALL_WORDS = {"הכל", "הכול", "כולם", "כולן", "שניהם", "שתיהן", "שלושתם", "all", "both", "everything", "them"}
FILLER_WORDS = {"את", "זה", "זאת", "אותו", "אותה", "אותם", "בבקשה", "תודה", "please", "it", "this", "that",
                "the", "פשוט", "רק", "מספר", "number", "no.", "id", "קוד"}
EMOJI_MAP = {"✅": " approve ", "👍": " approve ", "👌": " approve ", "✔": " approve ", "☑": " approve ",
             "❌": " deny ", "👎": " deny ", "🚫": " deny ", "✖": " deny ", "⛔": " deny "}
MAX_WORDS = 7
# 0015 (Ben, 2026-10-25): a card with ``button_only`` (season downloads / season cancel) is approved ONLY by its
# button. A text reply never approves it: a pure yes gets a nudge and the card is re-sent at the bottom, without
# the LLM. A text deny ("לא" / "בטל") still denies a season_queue card (HERMES_SEASON_TEXT_DENY, default on);
# a season_cancel card is never decided by text (its buttons say exactly what happens).
NUDGE_TEXT = "כדי להוריד לחץ ⬇️ בכרטיס — אישור הורדה רק בכפתור."
CANCEL_NUDGE_TEXT = "לביטול לחץ ⏳ בכרטיס, או ↩️ המשך הורדה — הכרטיס כאן למטה."
MOVED_TEXT = "↓ הכרטיס נשלח מחדש למטה"
TEXT_DENY_ACTIONS = {"season_queue"}


def text_deny_enabled() -> bool:
    return os.environ.get("HERMES_SEASON_TEXT_DENY", "1").strip().lower() not in ("0", "false", "no", "off")


@dataclass
class Decision:
    decision: str                      # "approve" | "deny"
    all: bool = False
    index: Optional[int] = None        # 1-based "#2"
    short_id: Optional[str] = None     # hex prefix (>= 4 chars)


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    for emo, word in EMOJI_MAP.items():
        text = text.replace(emo, word)
    # Drop Hebrew niqqud/cantillation and variation selectors.
    text = "".join(ch for ch in text if not unicodedata.combining(ch) and ch not in "\ufe0f\u200d\u200f\u200e")
    text = text.lower().replace("’", "'").replace("׳", "'").replace("״", '"')
    text = text.replace("don't", "dont").replace("do n't", "dont")
    text = re.sub(r"[!?.,;:\"'()\[\]{}…~\-–—_*]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _match_phrase(words: List[str]) -> Optional[tuple]:
    """Longest decision phrase at the start or end of ``words`` → (decision, remaining words)."""
    for size in range(min(4, len(words)), 0, -1):
        for start in (0, len(words) - size):
            phrase = " ".join(words[start:start + size])
            rest = words[:start] + words[start + size:]
            # Negated forms first: "לא מאשר" must never be read as approve.
            if phrase in DENY_PHRASES:
                return "deny", rest
            if phrase in APPROVE_PHRASES:
                return "approve", rest
    return None


def parse_decision(text: str) -> Optional[Decision]:
    """Parse a *pure* approve/deny reply, or ``None`` if the message says anything else."""
    norm = _normalize(text)
    if not norm:
        return None
    words = norm.split(" ")
    if len(words) > MAX_WORDS:
        return None
    # Repeated emoji/words ("✅✅", "כן כן כן") collapse.
    deduped: List[str] = []
    for w in words:
        if not deduped or deduped[-1] != w:
            deduped.append(w)
    matched = _match_phrase(deduped)
    if matched is None:
        return None
    decision, rest = matched
    result = Decision(decision)
    for word in rest:
        if word in FILLER_WORDS:
            continue
        if word in ALL_WORDS:
            result.all = True
            continue
        m = re.fullmatch(r"#?(\d{1,3})", word)
        if m and result.index is None:
            result.index = int(m.group(1))
            continue
        m = re.fullmatch(r"#?([0-9a-f]{4,18})", word)
        if m and result.short_id is None and re.search(r"[a-f]", m.group(1)):
            result.short_id = m.group(1)
            continue
        if word in APPROVE_PHRASES or word in DENY_PHRASES:
            other = "deny" if word in DENY_PHRASES else "approve"
            if other != decision:
                return None  # "כן לא" — contradictory
            continue
        return None  # any other content → this is a real message for the LLM
    return result


# --------------------------------------------------------------------------------------------- registry

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cc_prompts (
  approval_id TEXT PRIMARY KEY,
  chat_id TEXT NOT NULL,
  prompt_message_id TEXT,
  carrier_message_id TEXT,
  batch_id TEXT,
  label INTEGER,
  summary TEXT NOT NULL DEFAULT '',
  seq INTEGER NOT NULL,
  expires_at REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  outcome TEXT, decided_via TEXT, decided_by TEXT, decided_at REAL, detail TEXT,
  button_only INTEGER NOT NULL DEFAULT 0, action TEXT, display TEXT, keyboards TEXT, toasts TEXT, footer TEXT,
  result_text TEXT
);
CREATE INDEX IF NOT EXISTS cc_prompts_chat ON cc_prompts(chat_id, status);
CREATE TABLE IF NOT EXISTS cc_chat_state (chat_id TEXT PRIMARY KEY, last_user_turn_seq INTEGER NOT NULL);
"""


_NEW_COLUMNS = (("button_only", "INTEGER NOT NULL DEFAULT 0"), ("action", "TEXT"), ("display", "TEXT"),
                ("keyboards", "TEXT"), ("toasts", "TEXT"), ("footer", "TEXT"), ("result_text", "TEXT"),
                ("mirror", "TEXT"))   # 0019: 'web' = a copy of a web (api_server) approval in Ben's DM


class Registry:
    """Which prompt lives where. Thread-safe; ``path=':memory:'`` for tests."""

    def __init__(self, path: str = ":memory:", clock=time.time):
        if path != ":memory:":
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEMA)
        have = {r[1] for r in self._db.execute("PRAGMA table_info(cc_prompts)")}
        for col, decl in _NEW_COLUMNS:                      # 0015: upgrade an existing cc_approvals.db in place
            if col not in have:
                self._db.execute(f"ALTER TABLE cc_prompts ADD COLUMN {col} {decl}")
        self._lock = threading.Lock()
        self._clock = clock
        self._seq = 0

    def next_seq(self) -> int:
        with self._lock:
            self._seq = max(self._seq + 1, time.time_ns())
            return self._seq

    def has(self, approval_id: str) -> bool:
        with self._lock:
            return self._db.execute("SELECT 1 FROM cc_prompts WHERE approval_id=?", (approval_id,)).fetchone() is not None

    def add(self, approval_id, chat_id, prompt_message_id, carrier_message_id, summary, expires_at,
            batch_id=None, label=None, mirror=None) -> bool:
        """Insert once (``INSERT OR IGNORE``): True only for the call that created the row."""
        seq = self.next_seq()
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO cc_prompts (approval_id,chat_id,prompt_message_id,carrier_message_id,batch_id,"
                "label,summary,seq,expires_at,mirror) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (approval_id, str(chat_id), _s(prompt_message_id), _s(carrier_message_id), batch_id, label,
                 summary or "", seq, float(expires_at), mirror))
            return cur.rowcount == 1

    def set_meta(self, approval_id, info: Dict[str, Any]) -> None:
        """0015: how a button-only card renders after a decision (texts / keyboards from Command Center)."""
        with self._lock:
            self._db.execute(
                "UPDATE cc_prompts SET button_only=?,action=?,display=?,keyboards=?,toasts=?,footer=? "
                "WHERE approval_id=?",
                (1 if info.get("button_only") else 0, info.get("action"),
                 json.dumps(info.get("display") or {}, ensure_ascii=False),
                 json.dumps(info.get("keyboards") or {}, ensure_ascii=False),
                 json.dumps(info.get("toasts") or {}, ensure_ascii=False), info.get("footer"), approval_id))

    def move(self, approval_id, prompt_message_id) -> None:
        """The card now lives in another message (re-sent at the bottom, or detached: ``None``)."""
        with self._lock:
            self._db.execute("UPDATE cc_prompts SET prompt_message_id=?,seq=? WHERE approval_id=?",
                             (_s(prompt_message_id), max(self._seq + 1, time.time_ns()), approval_id))
            self._seq = max(self._seq + 1, time.time_ns())

    def set_result(self, approval_id, text) -> None:
        with self._lock:
            self._db.execute("UPDATE cc_prompts SET result_text=? WHERE approval_id=?", (text, approval_id))

    def get(self, approval_id) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._db.execute("SELECT * FROM cc_prompts WHERE approval_id=?", (approval_id,)).fetchone()
        return dict(row) if row else None

    def batch(self, batch_id) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM cc_prompts WHERE batch_id=? ORDER BY seq", (batch_id,)).fetchall()
        return [dict(r) for r in rows]

    def pending(self, chat_id) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM cc_prompts WHERE chat_id=? AND status='pending' ORDER BY seq", (str(chat_id),)).fetchall()
        return [dict(r) for r in rows]

    def by_message(self, chat_id, message_id) -> List[Dict[str, Any]]:
        mid = _s(message_id)
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM cc_prompts WHERE chat_id=? AND (prompt_message_id=? OR carrier_message_id=?) ORDER BY seq",
                (str(chat_id), mid, mid)).fetchall()
        return [dict(r) for r in rows]

    def due(self, now: float, chat_id=None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM cc_prompts WHERE status='pending' AND expires_at<=?"
        args: list = [now]
        if chat_id is not None:
            sql += " AND chat_id=?"
            args.append(str(chat_id))
        with self._lock:
            rows = self._db.execute(sql + " ORDER BY seq", args).fetchall()
        return [dict(r) for r in rows]

    def claim(self, approval_id) -> bool:
        """pending → deciding, atomically. False if someone else already claimed/decided it."""
        with self._lock:
            cur = self._db.execute(
                "UPDATE cc_prompts SET status='deciding' WHERE approval_id=? AND status='pending'", (approval_id,))
            return cur.rowcount == 1

    def release(self, approval_id) -> None:
        with self._lock:
            self._db.execute("UPDATE cc_prompts SET status='pending' WHERE approval_id=? AND status='deciding'",
                             (approval_id,))

    def finish(self, approval_id, status, outcome=None, via=None, by=None, at=None, detail=None) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE cc_prompts SET status=?,outcome=?,decided_via=?,decided_by=?,decided_at=?,detail=? "
                "WHERE approval_id=?", (status, outcome, via, by, at, detail, approval_id))

    def settle(self, approval_id, status, from_statuses=("pending",), outcome=None, via=None, by=None, at=None,
               detail=None) -> bool:
        """0019: record an outcome decided ELSEWHERE (the web), only while the row is still in ``from_statuses``.
        Atomic: a local tap that already claimed the row ('deciding') or finished it always wins; never re-opens."""
        marks = ",".join("?" * len(from_statuses))
        with self._lock:
            cur = self._db.execute(
                "UPDATE cc_prompts SET status=?,outcome=?,decided_via=?,decided_by=?,decided_at=?,detail=? "
                f"WHERE approval_id=? AND status IN ({marks})",
                (status, outcome or status, via, by, at, detail, approval_id, *from_statuses))
            return cur.rowcount == 1

    def mirror_open(self) -> List[Dict[str, Any]]:
        """0019: mirrored web approvals whose Telegram card may still need an update (pending or running)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM cc_prompts WHERE mirror IS NOT NULL AND status IN ('pending','running') ORDER BY seq"
            ).fetchall()
        return [dict(r) for r in rows]

    def running(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM cc_prompts WHERE status='running' ORDER BY seq").fetchall()
        return [dict(r) for r in rows]

    def expire(self, approval_id) -> bool:
        with self._lock:
            cur = self._db.execute(
                "UPDATE cc_prompts SET status='expired',outcome='expired' WHERE approval_id=? AND status='pending'",
                (approval_id,))
            return cur.rowcount == 1

    def note_user_turn(self, chat_id) -> None:
        seq = self.next_seq()
        with self._lock:
            self._db.execute(
                "INSERT INTO cc_chat_state (chat_id,last_user_turn_seq) VALUES (?,?) "
                "ON CONFLICT(chat_id) DO UPDATE SET last_user_turn_seq=excluded.last_user_turn_seq", (str(chat_id), seq))

    def last_user_turn(self, chat_id) -> int:
        with self._lock:
            row = self._db.execute("SELECT last_user_turn_seq FROM cc_chat_state WHERE chat_id=?",
                                   (str(chat_id),)).fetchone()
        return int(row[0]) if row else 0


def _s(value) -> Optional[str]:
    return None if value is None else str(value)


# --------------------------------------------------------------------------------------------- text

STATUS_TEXT = {
    "executed": "✅ אושר ובוצע",
    "running": "⏳ מאושר, מבצע ברקע…",
    "denied": "❌ נדחה",
    "expired": "⌛ פג תוקף — לא בוצע",
    "failed": "⚠️ אושר, אבל הביצוע נכשל",
    "unknown": "⚠️ הבקשה לא נמצאה",
    "superseded": "🔁 הוחלף",
}
VIA_TEXT = {"button": "בכפתור", "chat": "בצ׳אט", "web": "באתר"}


def _clock_text(ts: Optional[float]) -> str:
    if not ts:
        return ""
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(float(ts), ZoneInfo("Asia/Jerusalem")).strftime("%H:%M")
    except Exception:  # no tzdata in the image → the IL offset beats UTC
        return time.strftime("%H:%M", time.gmtime(float(ts) + 3 * 3600))


def short_id(approval_id: str) -> str:
    return approval_id[:4]


def prompt_text(summary: str, approval_id: str, label: Optional[int] = None) -> str:
    head = f"⚠️ ממתין לאישור #{label}" if label else "⚠️ ממתין לאישור"
    body = f"{head} · {summary}" if summary else head
    return f"{body}\n(קוד {short_id(approval_id)} · לחץ, או ענה ״מאשר״ / ״לא״)"


def card_text(info: Dict[str, Any], approval_id: str) -> str:
    """A button-only card: Command Center's own text + footer (no "ענה מאשר" hint: text never approves)."""
    footer = info.get("footer") or f"(קוד {short_id(approval_id)} · אישור רק בכפתור)"
    return f"{info.get('summary') or ''}\n{footer}".strip()


def _j(value) -> Dict[str, Any]:
    try:
        out = json.loads(value) if value else {}
    except (TypeError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


def button_only_text(row: Dict[str, Any]) -> str:
    """The card after a decision: Command Center's wording for the state, then who/how/when."""
    status = row.get("status") or ""
    display = _j(row.get("display"))
    if status in ("executed", "failed") and row.get("result_text"):
        head = row["result_text"]
    else:
        head = display.get(status) or STATUS_TEXT.get(status, "⚠️ כבר לא ממתין")
    who = " · ".join(x for x in (row.get("decided_by") or "", VIA_TEXT.get(row.get("decided_via") or "", ""),
                                 _clock_text(row.get("decided_at"))) if x) if status not in ("expired",
                                                                                            "superseded") else ""
    return head + (f"\n{who}" if who else "")


def batch_prompt_text(rows_or_summaries: List[str], batch_id: str) -> str:
    lines = [f"⚠️ ממתינות לאישור {len(rows_or_summaries)} פעולות:"]
    shown = rows_or_summaries[:8]
    lines += [f"{i}. {s}" for i, s in enumerate(shown, 1)]
    if len(rows_or_summaries) > len(shown):
        lines.append(f"… ועוד {len(rows_or_summaries) - len(shown)}")
    lines.append("(כפתור אחד לכולן, או ענה ״מאשר הכל״ / ״בטל הכל״)")
    return "\n".join(lines)


def decided_text(summary: str, status: str, via: Optional[str], by: Optional[str], at: Optional[float],
                 detail: Optional[str] = None) -> str:
    head = STATUS_TEXT.get(status, "⚠️ כבר לא ממתין")
    first = f"{head} · {summary}" if summary else head
    who = " · ".join(x for x in (by or "", VIA_TEXT.get(via or "", via or ""), _clock_text(at)) if x)
    out = first + (f"\n{who}" if who else "")
    if detail and status == "failed":
        out += f"\n{detail[:300]}"
    return out


# --------------------------------------------------------------------------------------------- 0019 web mirror texts

MIRROR_HEAD = "🌐 בקשה מהאתר"
MIRROR_DECIDED_VIA = {"web": "הוכרע ב-web", "button": "הוכרע בטלגרם", "chat": "הוכרע בטלגרם"}
MIRROR_TEXT_NUDGE = "🌐 זו בקשה מהאתר: מחליטים עליה רק בכפתור שבכרטיס, או באתר."
MIRROR_NOT_OWNER = "רק בן יכול להחליט על בקשה מהאתר."


def mirror_prompt_text(summary: str, approval_id: str) -> str:
    body = f"{MIRROR_HEAD} · ממתין לאישור"
    if summary:
        body += f"\n{summary}"
    return f"{body}\n(קוד {short_id(approval_id)} · כפתור כאן או באתר; ההחלטה הראשונה קובעת)"


def mirror_decided_text(row: Dict[str, Any]) -> str:
    """A mirrored card after the outcome: what happened, then WHERE it was decided (web / Telegram)."""
    status = row.get("status") or ""
    if status in ("executed", "failed") and row.get("result_text"):
        head = str(row["result_text"]).split("\n")[0][:300]
    else:
        head = STATUS_TEXT.get(status, "⚠️ כבר לא ממתין")
    summary = row.get("summary") or ""
    first = f"{MIRROR_HEAD} · {head}" + (f"\n{summary}" if summary else "")
    if status in ("expired", "superseded", "unknown"):
        return first
    via = row.get("decided_via") or ""
    where = MIRROR_DECIDED_VIA.get(via, "הוכרע במקום אחר")
    by = row.get("decided_by") or ""
    who = " · ".join(x for x in (where, by if via != "web" else "", _clock_text(row.get("decided_at"))) if x)
    out = f"{first}\n{who}"
    if row.get("detail") and status == "failed":
        out += f"\n{str(row['detail'])[:300]}"
    return out


# --------------------------------------------------------------------------------------------- controller

@dataclass
class TextResult:
    handled: bool
    reply: Optional[str] = None
    decided: List[str] = field(default_factory=list)


def _cc_status(result: Dict[str, Any]) -> str:
    status = str(result.get("status") or "")
    if status == "executing":      # claimed, handler still starting: same as running for the prompt
        return "running"
    return status if status in STATUS_TEXT else "unknown"


FOLLOW_POLL_SECONDS = 15.0
FOLLOW_MAX_SECONDS = 30 * 60
STILL_RUNNING_TEXT = ("⚠️ העדכון עדיין לא הסתיים אחרי 30 דק׳ — לא ידוע מה נכתב. "
                      "בדוק את העגלה באפליקציה או ב-grocery_cart_status.")


class ApprovalController:
    def __init__(self, registry: Registry, cc, ui, clock=time.time, ttl: int = DEFAULT_TTL_SECONDS,
                 spawn=None, sleep=None, poll_seconds: float = FOLLOW_POLL_SECONDS,
                 follow_seconds: float = FOLLOW_MAX_SECONDS):
        self.registry, self.cc, self.ui, self.clock, self.ttl = registry, cc, ui, clock, ttl
        self.spawn = spawn or self._default_spawn      # spawn(coroutine) → task (the adapter tracks it)
        self.sleep = sleep or asyncio.sleep
        self.poll_seconds, self.follow_seconds = poll_seconds, follow_seconds
        self._following: set = set()
        self._tasks: set = set()

    def _default_spawn(self, coro):
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # ---- background results
    def watch(self, approval_id: str) -> bool:
        """Follow one running approval until its result arrives (once per process)."""
        if approval_id in self._following:
            return False
        self._following.add(approval_id)
        try:
            self.spawn(self.follow(approval_id))
        except Exception:
            self._following.discard(approval_id)
            return False
        return True

    def resume_running(self) -> List[str]:
        """After a Hermes restart: keep following prompts that were left running."""
        return [r["approval_id"] for r in self.registry.running() if self.watch(r["approval_id"])]

    async def follow(self, approval_id: str) -> Optional[str]:
        """Poll Command Center's approval view until executed/failed, then edit the prompt and push the result."""
        deadline = self.clock() + self.follow_seconds
        try:
            while True:
                await self.sleep(self.poll_seconds)
                try:
                    info = await self.cc.get(approval_id)
                except Exception:          # Command Center unreachable for a moment: keep trying until the deadline
                    info = None
                status = str((info or {}).get("status") or "") if isinstance(info, dict) else ""
                row = self.registry.get(approval_id)
                if row is None or row.get("status") != "running":
                    return None            # finished elsewhere
                if status in ("", "running", "executing"):
                    if self.clock() >= deadline:
                        await self.ui.send_control(row["chat_id"], STILL_RUNNING_TEXT, row.get("prompt_message_id"))
                        return "timeout"
                    continue
                final = status if status in STATUS_TEXT and status != "running" else "unknown"
                decided = info.get("decided") or {}
                text = str(info.get("result_text") or decided.get("error") or "").strip()
                self.registry.finish(approval_id, final, outcome=final, via=row.get("decided_via"),
                                     by=row.get("decided_by"), at=row.get("decided_at"),
                                     detail=(text.split("\n")[0][:300] or None) if final == "failed" else None)
                if row.get("button_only"):
                    # 0015: the card itself shows the result; push a line only if the chat moved on since
                    if text:
                        self.registry.set_result(approval_id, text.split("\n")[0][:300])
                    await self._render(self.registry.get(approval_id) or row)
                    if self.registry.last_user_turn(row["chat_id"]) > int(row.get("seq") or 0) or \
                            not row.get("prompt_message_id"):
                        await self.ui.send_control(row["chat_id"], text or STATUS_TEXT.get(final, final),
                                                   row.get("prompt_message_id"))
                    return final
                await self._render(self.registry.get(approval_id) or row)
                summary = row.get("summary") or ""
                push = text or decided_text(summary, final, None, None, None)
                await self.ui.send_control(row["chat_id"], push, row.get("prompt_message_id"))
                return final
        finally:
            self._following.discard(approval_id)

    # ---- outbound
    async def summary_for(self, approval_id: str) -> Dict[str, Any]:
        try:
            info = await self.cc.get(approval_id)
            return info if isinstance(info, dict) else {}
        except Exception:
            return {}

    def wanted(self, ids: List[str]) -> List[str]:
        """Ids that still need a prompt (a re-sent/re-edited reply must not duplicate controls)."""
        return [i for i in ids if not self.registry.has(i)]

    def plan(self, ids: List[str]) -> str:
        return "batch" if len(ids) > BATCH_THRESHOLD else "single"

    def register(self, chat_id, approval_id, prompt_message_id, carrier_message_id, info: Dict[str, Any],
                 batch_id=None, label=None) -> None:
        expires = float(info.get("expires_at") or (self.clock() + self.ttl))
        self.registry.add(approval_id, chat_id, prompt_message_id, carrier_message_id,
                          str(info.get("summary") or ""), expires, batch_id=batch_id, label=label)
        if info.get("button_only"):
            self.registry.set_meta(approval_id, info)

    # ---- decisions
    async def _decide_one(self, approval_id: str, decision: str, via: str, actor: str) -> Dict[str, Any]:
        """Claim locally, decide in Command Center, record and return the final local row."""
        row = self.registry.get(approval_id)
        if row is None:
            return {"approval_id": approval_id, "status": "unknown"}
        if not self.registry.claim(approval_id):
            return dict(self.registry.get(approval_id) or row, already=True)
        try:
            result = await self.cc.decide(approval_id, decision, via, actor)
        except Exception as exc:  # network: the decision did not happen; leave it pending for a retry
            self.registry.release(approval_id)
            return dict(row, status="pending", error=str(exc)[:200])
        status = _cc_status(result)
        decided = result.get("decided") or {}
        already = bool(result.get("already_decided"))
        self.registry.finish(
            approval_id, status if status != "unknown" else "unknown", outcome=status,
            via=decided.get("via") or via, by=decided.get("actor") or actor,
            at=decided.get("decided_at") or self.clock(), detail=result.get("error"))
        final = self.registry.get(approval_id) or row
        if status == "running":
            self.watch(approval_id)
        return dict(final, already=already)

    async def _render(self, row: Dict[str, Any]) -> None:
        if not row.get("prompt_message_id"):
            return
        if row.get("mirror"):                     # 0019: always text-only after a decision (no buttons left)
            await self.ui.edit_prompt(row["chat_id"], row["prompt_message_id"], mirror_decided_text(row),
                                      keyboard=None)
            return
        if row.get("batch_id"):
            return await self._render_batch(row["batch_id"])
        if row.get("button_only"):
            keyboard = _j(row.get("keyboards")).get(row.get("status") or "") or None
            await self.ui.edit_prompt(row["chat_id"], row["prompt_message_id"], button_only_text(row),
                                      keyboard=keyboard)
            return
        await self.ui.edit_prompt(row["chat_id"], row["prompt_message_id"], decided_text(
            row.get("summary") or "", row.get("status") or "", row.get("decided_via"), row.get("decided_by"),
            row.get("decided_at"), row.get("detail")))

    async def _render_batch(self, batch_id: str) -> None:
        rows = self.registry.batch(batch_id)
        if not rows or any(r["status"] in ("pending", "deciding") for r in rows):
            return
        counts: Dict[str, int] = {}
        for r in rows:
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        first = rows[0]
        parts = [f"{STATUS_TEXT.get(k, k)}: {v}" for k, v in counts.items()]
        last = max(rows, key=lambda r: r.get("decided_at") or 0)
        who = " · ".join(x for x in (last.get("decided_by") or "", VIA_TEXT.get(last.get("decided_via") or "", ""),
                                     _clock_text(last.get("decided_at"))) if x)
        await self.ui.edit_prompt(first["chat_id"], first["prompt_message_id"],
                                  f"{len(rows)} פעולות — " + " | ".join(parts) + (f"\n{who}" if who else ""))

    # 0019: set by the adapter to a callable(user_id, chat_id) -> bool that is True only for Ben in his DM.
    mirror_owner_check = None

    async def on_button(self, approval_id: str, decision: str, actor: str,
                        chat_id=None, message_id=None, user_id=None) -> str:
        """A tap on ``cc:a|d:<id>``. Returns the toast text."""
        row = self.registry.get(approval_id)
        if row is not None and row.get("mirror"):
            check = self.mirror_owner_check
            if check is None or not check(user_id, chat_id):    # fail closed: no checker = nobody decides here
                return MIRROR_NOT_OWNER
        await self.expire_due()
        row = self.registry.get(approval_id)
        if row is None:
            # Prompt sent before this registry existed (old buttons after a deploy): still decide via
            # Command Center and still edit the tapped message, so legacy buttons get cleaned up too.
            info = await self.summary_for(approval_id)
            self.registry.add(approval_id, str(chat_id or "?"), message_id, None,
                              str(info.get("summary") or ""), float(info.get("expires_at") or self.clock() + self.ttl))
            row = self.registry.get(approval_id)
        toasts = _j(row.get("toasts"))
        if row["status"] == "expired":
            await self._render(row)
            return toasts.get("expired") or STATUS_TEXT["expired"]
        final = await self._decide_one(approval_id, decision, "button", actor)
        if final.get("status") == "pending":
            return "לא הצלחתי להגיע ל-Command Center. נסה שוב."
        await self._render(final)
        status = final.get("status")
        if final.get("button_only"):
            if final.get("already") or status in ("superseded", "expired"):
                return toasts.get(status) or ("כבר אושר" if status in ("running", "executed", "failed")
                                              else STATUS_TEXT.get(status, "⚠️ כבר לא ממתין"))
            return {"running": "⏳ מאושר", "denied": "❌ בוטל"}.get(status, STATUS_TEXT.get(status, status))
        label = STATUS_TEXT.get(status, "⚠️ כבר לא ממתין")
        return f"כבר הוחלט: {label}" if final.get("already") else label

    async def on_batch_button(self, batch_id: str, decision: str, actor: str) -> str:
        await self.expire_due()
        rows = self.registry.batch(batch_id)
        if not rows:
            return STATUS_TEXT["unknown"]
        results = [await self._decide_one(r["approval_id"], decision, "button", actor)
                   for r in rows if r["status"] == "pending"]
        await self._render_batch(batch_id)
        if not results:
            return "כבר הוחלט"
        if any(r.get("status") == "pending" for r in results):
            return "חלק לא הגיעו ל-Command Center. נסה שוב."
        if decision == "approve" and any(r.get("status") == "running" for r in results):
            return STATUS_TEXT["running"]
        return STATUS_TEXT["executed" if decision == "approve" else "denied"]

    async def on_text(self, chat_id, text: str, reply_to_message_id, actor: str) -> TextResult:
        """A plain chat message. ``handled=False`` → forward it to the LLM unchanged."""
        chat_id = str(chat_id)
        parsed = parse_decision(text or "")
        if parsed is None:
            self.registry.note_user_turn(chat_id)
            return TextResult(False)
        await self.expire_due(chat_id)

        targets: List[Dict[str, Any]] = []
        if reply_to_message_id is not None:
            replied = self.registry.by_message(chat_id, reply_to_message_id)
            if replied and all(r.get("mirror") for r in replied):
                # 0019: a web approval's copy is decided by its button (or on the web) only, never by text.
                await self.ui.send_control(chat_id, MIRROR_TEXT_NUDGE, reply_to_message_id)
                return TextResult(True, reply=MIRROR_TEXT_NUDGE)
            replied = [r for r in replied if not r.get("mirror")]
            if replied:
                pending = [r for r in replied if r["status"] == "pending"]
                if not pending:
                    last = replied[-1]
                    await self._render(last)
                    note = decided_text(last.get("summary") or "", last["status"], last.get("decided_via"),
                                        last.get("decided_by"), last.get("decided_at"))
                    await self.ui.send_control(chat_id, f"כבר לא ממתין:\n{note}", reply_to_message_id)
                    return TextResult(True, reply=note)
                targets = pending if (parsed.all or len(pending) == 1 or pending[0].get("batch_id")) else \
                    self._pick(pending, parsed)
                if not targets:
                    return await self._ask_which(chat_id, pending, reply_to_message_id)
        if not targets:
            all_pending = [r for r in self.registry.pending(chat_id) if not r.get("mirror")]   # 0019: buttons only
            if not all_pending:
                self.registry.note_user_turn(chat_id)
                return TextResult(False)
            if parsed.short_id:
                targets = [r for r in all_pending if r["approval_id"].startswith(parsed.short_id)]
                if len(targets) != 1:
                    return await self._ask_which(chat_id, all_pending, None)
            else:
                fresh = [r for r in all_pending if r["seq"] > self.registry.last_user_turn(chat_id)]
                if not fresh:
                    cards = [r for r in all_pending if r.get("button_only")]
                    if cards and parsed.decision == "approve":
                        # a yes long after a season card: still never an approval and never the LLM's to act on
                        return await self._nudge(chat_id, cards[-1])
                    # The conversation moved on since the prompt: a bare "כן" is for the LLM, not an old prompt.
                    self.registry.note_user_turn(chat_id)
                    return TextResult(False)
                batches = {r.get("batch_id") for r in fresh}
                if parsed.index is not None:
                    targets = self._pick(fresh, parsed)
                    if not targets:
                        return await self._ask_which(chat_id, fresh, None)
                elif len(fresh) == 1 or parsed.all or (len(batches) == 1 and None not in batches):
                    targets = fresh
                else:
                    return await self._ask_which(chat_id, fresh, None)

        cards = [r for r in targets if r.get("button_only")]
        if cards:
            if parsed.decision == "approve":
                return await self._nudge(chat_id, cards[-1])               # text NEVER approves (G2)
            if not text_deny_enabled() or any(r.get("action") not in TEXT_DENY_ACTIONS for r in cards):
                return await self._nudge(chat_id, cards[-1], CANCEL_NUDGE_TEXT
                                         if any(r.get("action") == "season_cancel" for r in cards) else NUDGE_TEXT)

        decided, lines = [], []
        for row in targets:
            final = await self._decide_one(row["approval_id"], parsed.decision, "chat", actor)
            if final.get("status") == "pending":
                lines.append(f"לא הצלחתי להגיע ל-Command Center ({short_id(row['approval_id'])}). נסה שוב.")
                continue
            decided.append(row["approval_id"])
            if not final.get("batch_id"):
                await self._render(final)
            lines.append(("כבר הוחלט קודם: " if final.get("already") else "") + decided_text(
                final.get("summary") or "", final.get("status") or "", final.get("decided_via"),
                final.get("decided_by"), final.get("decided_at"), final.get("detail")).split("\n")[0])
        for b in {r.get("batch_id") for r in targets if r.get("batch_id")}:
            await self._render_batch(b)
        reply = "\n".join(lines[:10]) + (f"\n… ועוד {len(lines) - 10}" if len(lines) > 10 else "")
        anchor = targets[0].get("prompt_message_id")
        await self.ui.send_control(chat_id, reply, anchor)
        return TextResult(True, reply=reply, decided=decided)

    # ---- 0015 button-only cards (season)
    async def _nudge(self, chat_id, row: Dict[str, Any], text: str = NUDGE_TEXT) -> TextResult:
        """Say that only the button decides and bring the card to the bottom (same approval id). No LLM."""
        await self.ui.send_control(chat_id, text, None)
        await self.resend_card(chat_id, row)
        return TextResult(True, reply=text)

    async def resend_card(self, chat_id, row: Dict[str, Any]) -> Optional[str]:
        info = await self.summary_for(row["approval_id"])
        if info.get("status") not in (None, "pending") or not hasattr(self.ui, "send_card"):
            return None
        mid = await self.ui.send_card(chat_id, card_text(info, row["approval_id"]), info.get("keyboard") or [])
        if mid is None:
            return None
        old = row.get("prompt_message_id")
        self.registry.move(row["approval_id"], mid)
        if old and str(old) != str(mid):
            await self.ui.edit_prompt(chat_id, old, f"{info.get('summary') or ''}\n{MOVED_TEXT}".strip(),
                                      keyboard=None)
        return str(mid)

    async def present_button_only(self, chat_id, ids: List[str], infos: Dict[str, Dict[str, Any]], carrier,
                                  send) -> List[str]:
        """Send each button-only card on its own (never batched) with Command Center's keyboard. An id that is
        already registered and still pending (Hermes re-emitted the same card) is moved to the bottom.
        ``send(text, keyboard_rows) -> message_id``. Returns the ids handled here."""
        handled = []
        for ident in ids:
            info = infos.get(ident) or {}
            if not info.get("button_only"):
                continue
            handled.append(ident)
            row = self.registry.get(ident)
            if row is not None:
                if row.get("status") == "pending":
                    mid = await send(card_text(info, ident), info.get("keyboard") or [])
                    old = row.get("prompt_message_id")
                    self.registry.move(ident, mid)
                    if old and str(old) != str(mid):
                        await self.ui.edit_prompt(chat_id, old, f"{info.get('summary') or ''}\n{MOVED_TEXT}".strip(),
                                                  keyboard=None)
                continue
            if info.get("status") not in (None, "pending"):
                continue
            mid = await send(card_text(info, ident), info.get("keyboard") or [])
            self.register(chat_id, ident, mid, carrier, info)
        if handled:
            await self.sync_cards(chat_id, keep=handled)
        return handled

    async def sync_cards(self, chat_id, keep: List[str] = ()) -> None:
        """Pending button-only cards that Command Center already closed (superseded by a newer card, a cancel
        card closed by ↩️ …): render their final state so no live-looking old ⬇️ stays in the chat."""
        for row in self.registry.pending(chat_id):
            if not row.get("button_only") or row["approval_id"] in keep:
                continue
            info = await self.summary_for(row["approval_id"])
            status = str(info.get("status") or "")
            if status and status not in ("pending", "executing"):
                decided = info.get("decided") or {}
                self.registry.finish(row["approval_id"], _cc_status(info), outcome=status,
                                     via=decided.get("via"), by=decided.get("actor"), at=decided.get("decided_at"))
                if info.get("result_text"):
                    self.registry.set_result(row["approval_id"], str(info["result_text"]).split("\n")[0][:300])
                await self._render(self.registry.get(row["approval_id"]) or row)

    async def on_season_tap(self, chat_id, message_id, body: Dict[str, Any]) -> str:
        """An ``sq:`` tap: Command Center returns the next screen; edit the tapped message and keep the registry
        in step (which approval this message now shows, which cards were superseded or resolved). No LLM."""
        try:
            res = await self.cc.season_card(body)
        except Exception:
            return "לא הצלחתי להגיע ל-Command Center. נסה שוב."
        if not isinstance(res, dict):
            return "⚠️"
        if res.get("text") is None:
            return str(res.get("toast") or "")
        await self.ui.edit_prompt(chat_id, message_id, res["text"], keyboard=res.get("keyboard") or [])
        attach = res.get("attach")
        for row in self.registry.by_message(chat_id, message_id):
            if row["approval_id"] != attach and str(row.get("prompt_message_id")) == str(message_id):
                self.registry.move(row["approval_id"], None)            # this message shows another screen now
        if attach:
            info = res.get("approval") or await self.summary_for(attach)
            if self.registry.has(attach):
                self.registry.move(attach, message_id)
            else:
                self.register(chat_id, attach, message_id, None, dict(info, button_only=True))
        for item in [{"approval_id": i, "status": "superseded"} for i in res.get("superseded") or []] + \
                list(res.get("resolved") or []):
            row = self.registry.get(item.get("approval_id"))
            if row is None or row.get("status") not in ("pending", "running"):
                continue
            self.registry.finish(row["approval_id"], item.get("status") or "unknown", outcome=item.get("status"),
                                 via="button", by=body.get("actor"), at=self.clock())
            if row.get("prompt_message_id") and str(row["prompt_message_id"]) != str(message_id):
                await self._render(self.registry.get(row["approval_id"]) or row)
        return str(res.get("toast") or "")

    @staticmethod
    def _pick(rows: List[Dict[str, Any]], parsed: Decision) -> List[Dict[str, Any]]:
        if parsed.short_id:
            return [r for r in rows if r["approval_id"].startswith(parsed.short_id)][:1]
        if parsed.index is not None:
            labelled = [r for r in rows if r.get("label") == parsed.index]
            if labelled:
                return labelled[:1]
            if 1 <= parsed.index <= len(rows):
                return [rows[parsed.index - 1]]
        return []

    async def _ask_which(self, chat_id, rows, reply_to) -> TextResult:
        listing = "\n".join(
            f"{('#' + str(r['label'])) if r.get('label') else short_id(r['approval_id'])} · {r.get('summary') or ''}"
            for r in rows[:8])
        text = ("יש כמה בקשות שממתינות לאישור. איזו?\n" + listing +
                "\nענה בתגובה (reply) להודעה, או כתוב למשל ״מאשר 2״ / ״בטל הכל״.")
        await self.ui.send_control(str(chat_id), text, reply_to)
        return TextResult(True, reply=text)

    async def expire_due(self, chat_id=None) -> List[str]:
        """Edit the buttons away from every prompt whose approval window has passed."""
        expired = []
        for row in self.registry.due(self.clock(), chat_id):
            if self.registry.expire(row["approval_id"]):
                expired.append(row["approval_id"])
                row = self.registry.get(row["approval_id"]) or row
                if row.get("batch_id"):
                    await self._render_batch(row["batch_id"])
                else:
                    await self._render(row)
        return expired


# --------------------------------------------------------------------------------------------- 0019 web mirror
# Ben (2026-10-25 21:08): a Command Center approval created from a WEB request (an api_server session of the live
# kit, ``weblive_*``, no Telegram chat) is ALSO sent as a card to Ben's Telegram DM. First decision wins (web or
# Telegram; Command Center's atomic claim is the authority); the other card shows where it was decided and loses its
# buttons; an expired approval is marked expired. Never auto-approved. Never sent anywhere but Ben's DM: the target
# comes from ONE env var and is refused (fail closed, logged without ids) unless it is a private-chat id that is an
# allowed user and is not the home chat. Source of truth for "which approvals came from the web": the session
# store behind api_server (GET /api/sessions?source=api_server, /api/sessions/{id}/messages — the same read-only
# surface the live kit uses), scanned for Command Center approval ids; Command Center decides what is pending.

# Ben's DM id lives ONLY in hermes/.env on the NUC (bind-mounted as /opt/data/.env; Hermes' gateway loads that file into
# its own process env at start, overriding the container env). It is never in git or compose.yaml. Empty/unset = off.
MIRROR_TARGET_ENV = "HERMES_WEB_APPROVAL_DM_CHAT_ID"
# The home chat (Ben's wife is in it). Never a mirror target, whatever the env/config says.
NEVER_TARGET_SUFFIXES = ("4868",)
WEB_ID_RE = re.compile(r"\[\[CC_APPROVAL:([0-9a-f]{18})\]\]|\"approval_id\"\s*:\s*\"([0-9a-f]{18})\"")
_DM_ID_RE = re.compile(r"[1-9][0-9]{4,15}")          # a private chat (user) id; groups/channels are negative
_CFG_ID_RE = re.compile(r"^\s*(?:chat_id|user_id)\s*:\s*['\"]?(-?\d{5,20})['\"]?\s*(?:#.*)?$", re.M)
MIRROR_SESSION_PREFIX = "weblive_"
MIRROR_SKIP_SESSIONS = {"weblive_preflight"}
MIRROR_MAX_SEND_ATTEMPTS = 3
# 0025: Command Center's list of web-created approvals (GET /v1/approvals/web-origin): ids only, at most this many a tick.
ORIGIN_ID_RE = re.compile(r"[0-9a-f]{18}")
ORIGIN_MAX_PER_TICK = 20


def config_home_ids(config_text: str) -> List[str]:
    """Every ``chat_id:`` / ``user_id:`` value in Hermes' config.yaml (home_channel & co): never mirror targets."""
    return _CFG_ID_RE.findall(config_text or "")


def _digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


@dataclass
class MirrorTarget:
    chat_id: Optional[str]
    reason: str

    def allows(self, chat_id) -> bool:
        """The last gate before every send: exactly the resolved DM, never a home-chat id."""
        return bool(self.chat_id) and str(chat_id) == self.chat_id and not self.chat_id.endswith(NEVER_TARGET_SUFFIXES)


def resolve_mirror_target(env, home_ids=()) -> MirrorTarget:
    """Ben's DM from ``HERMES_WEB_APPROVAL_DM_CHAT_ID``, or ``chat_id=None`` + a reason WITHOUT any id in it."""
    raw = str(env.get(MIRROR_TARGET_ENV) or "").strip()
    if not raw:
        return MirrorTarget(None, f"{MIRROR_TARGET_ENV} is not set")
    if not _DM_ID_RE.fullmatch(raw):
        return MirrorTarget(None, f"{MIRROR_TARGET_ENV} is not a private-chat id")
    if raw.endswith(NEVER_TARGET_SUFFIXES):
        return MirrorTarget(None, f"{MIRROR_TARGET_ENV} is the home chat")
    homes = {_digits(h) for h in list(home_ids) + [env.get("TELEGRAM_HOME_CHANNEL")] if _digits(h)}
    if raw in homes:
        return MirrorTarget(None, f"{MIRROR_TARGET_ENV} is a home-channel/config chat id")
    allowed = {x for x in re.split(r"[,;\s]+", str(env.get("TELEGRAM_ALLOWED_USERS") or "")) if x}
    if raw not in allowed:
        return MirrorTarget(None, f"{MIRROR_TARGET_ENV} is not in TELEGRAM_ALLOWED_USERS")
    return MirrorTarget(raw, "ok")


def _content_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, dict):
                out.append(str(part.get("text") or part.get("content") or ""))
            elif isinstance(part, str):
                out.append(part)
        return "\n".join(out)
    if isinstance(content, dict):
        return str(content.get("text") or content.get("content") or "")
    return ""


def web_approval_ids(messages) -> List[str]:
    """Command Center approval ids in a web session's assistant replies / tool results (de-duplicated, in order)."""
    seen: List[str] = []
    for m in messages or []:
        if not isinstance(m, dict) or m.get("role") not in ("assistant", "tool"):
            continue
        for a, b in WEB_ID_RE.findall(_content_text(m.get("content"))):
            ident = a or b
            if ident not in seen:
                seen.append(ident)
    return seen


def _num(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


class ApiServerSessions:
    """Read-only client of Hermes' own api_server (loopback, API_SERVER_KEY): web sessions and their messages."""

    def __init__(self, base_url: str, key: str, timeout: float = 5.0, limit: int = 30, msg_limit: int = 60):
        self.base_url, self._key, self.timeout = base_url.rstrip("/"), key, timeout
        self.limit, self.msg_limit = limit, msg_limit

    def _get(self, path: str) -> Dict[str, Any]:
        import urllib.request
        req = urllib.request.Request(self.base_url + path, method="GET",
                                     headers={"Authorization": "Bearer " + self._key, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
        return data if isinstance(data, dict) else {}

    async def list_sessions(self) -> List[Dict[str, Any]]:
        j = await asyncio.to_thread(self._get, f"/api/sessions?source=api_server&limit={int(self.limit)}")
        return [s for s in (j.get("data") or []) if isinstance(s, dict)]

    async def messages(self, session_id: str) -> List[Dict[str, Any]]:
        import urllib.error
        import urllib.parse
        sid = urllib.parse.quote(session_id, safe="")
        try:
            j = await asyncio.to_thread(self._get, f"/api/sessions/{sid}/messages?limit={int(self.msg_limit)}&order=latest")
        except urllib.error.HTTPError as exc:
            if exc.code != 400:                      # an older api_server without order=latest: the kit's query
                raise
            j = await asyncio.to_thread(self._get, f"/api/sessions/{sid}/messages?limit=200&order=oldest")
        return [m for m in (j.get("data") or []) if isinstance(m, dict)]


class WebMirror:
    """Discover web approvals, send ONE card per approval to the DM, keep the card in step with Command Center."""

    def __init__(self, ctl: "ApprovalController", sessions, target: MirrorTarget, send_card, *, clock=None,
                 prefix: str = MIRROR_SESSION_PREFIX, poll_seconds: float = 5.0, log=None, origin_source=None):
        self.ctl, self.sessions, self.target, self.send_card = ctl, sessions, target, send_card
        # 0025: optional async () -> [approval ids] from Command Center (cards created by a web ROUTE, e.g. the קניות
        # tab's Super-Hist cart, never appear in a web chat session). Same path as a discovered id: one card per id.
        self.origin_source = origin_source
        self.clock = clock or ctl.clock
        self.prefix, self.poll_seconds = prefix, poll_seconds
        self.log = log or (lambda *a: None)
        self._scanned: Dict[str, float] = {}       # session id -> last_active already scanned
        self._attempts: Dict[str, int] = {}        # approval id -> failed sends
        self._lock = asyncio.Lock()
        ctl.mirror_owner_check = self.owner_check

    @property
    def enabled(self) -> bool:
        return bool(self.target.chat_id)

    def owner_check(self, user_id, chat_id) -> bool:
        """A mirrored card is decided only by Ben (user id == the DM id) tapping in his DM."""
        return self.enabled and str(user_id or "") == self.target.chat_id and self.target.allows(chat_id)

    async def tick(self) -> Dict[str, int]:
        stats = {"sent": 0, "synced": 0, "expired": 0}
        if not self.enabled:
            return stats
        async with self._lock:                     # one tick at a time: discovery is idempotent per approval id
            stats["sent"] = await self._discover_origin()   # first: an api_server outage must not hold these back
            stats["sent"] += await self._discover()
            stats["synced"] = await self._sync()
            stats["expired"] = len(await self.ctl.expire_due(self.target.chat_id))
        return stats

    def _web_session(self, s: Dict[str, Any]) -> bool:
        sid = str(s.get("id") or "")
        if not sid or s.get("source") != "api_server" or sid in MIRROR_SKIP_SESSIONS:
            return False
        if s.get("chat_id"):                       # bound to a messaging chat: not a web request
            return False
        return not self.prefix or sid.startswith(self.prefix)

    async def _discover(self) -> int:
        now, sent = self.clock(), 0
        window = self.ctl.ttl + 120
        for s in await self.sessions.list_sessions():
            if not self._web_session(s):
                continue
            sid = str(s["id"])
            active = _num(s.get("last_active")) or _num(s.get("started_at")) or now
            if active < now - window or self._scanned.get(sid) == active:
                continue
            done = True
            for ident in web_approval_ids(await self.sessions.messages(sid)):
                ok, did_send = await self._mirror_one(ident, now)
                done, sent = done and ok, sent + did_send
            if done:
                self._scanned[sid] = active
        return sent

    async def _discover_origin(self) -> int:
        """0025: web-origin ids from Command Center. Any failure = nothing this tick (retried next tick, never raised)."""
        if self.origin_source is None:
            return 0
        try:
            ids = await self.origin_source()
        except Exception:                          # Command Center briefly unreachable: the session scan still runs
            return 0
        now, sent, seen = self.clock(), 0, set()
        for ident in ids if isinstance(ids, (list, tuple)) else ():
            if not isinstance(ident, str) or not ORIGIN_ID_RE.fullmatch(ident) or ident in seen:
                continue
            seen.add(ident)
            if len(seen) > ORIGIN_MAX_PER_TICK:
                break
            _ok, did_send = await self._mirror_one(ident, now)
            sent += did_send
        return sent

    async def _mirror_one(self, ident: str, now: float):
        """→ (settled, sent). ``settled=False`` = retry on the next tick (Command Center or Telegram unreachable)."""
        if self.ctl.registry.has(ident) or self._attempts.get(ident, 0) >= MIRROR_MAX_SEND_ATTEMPTS:
            return True, 0
        info = await self.ctl.summary_for(ident)
        if not info:
            self._attempts[ident] = self._attempts.get(ident, 0) + 1
            return False, 0
        expires = _num(info.get("expires_at"))
        if info.get("status") != "pending" or (expires and expires <= now):
            return True, 0                         # decided / expired / unknown: nothing to approve any more
        chat = self.target.chat_id
        if not self.target.allows(chat):
            return True, 0
        summary = str(info.get("summary") or "")
        rows = [[{"label": "✅ אשר", "data": f"cc:a:{ident}"}, {"label": "❌ דחה", "data": f"cc:d:{ident}"}]]
        mid = await self.send_card(chat, mirror_prompt_text(summary, ident), rows)
        if mid is None:
            self._attempts[ident] = self._attempts.get(ident, 0) + 1
            return False, 0
        if not self.ctl.registry.add(ident, chat, mid, None, summary, expires or now + self.ctl.ttl, mirror="web"):
            # registered by someone else between the check and the send: our copy must not stay clickable
            await self.ctl.ui.edit_prompt(chat, mid, f"{MIRROR_HEAD} · {STATUS_TEXT['superseded']}", keyboard=None)
            return True, 0
        self.log("web approval mirrored to the DM")
        return True, 1

    async def _sync(self) -> int:
        """Outcomes decided elsewhere (web first, expiry in Command Center, a background run finishing)."""
        changed = 0
        for row in self.ctl.registry.mirror_open():
            ident = row["approval_id"]
            if ident in self.ctl._following:      # a Telegram approve running in background: follow() owns the card
                continue
            info = await self.ctl.summary_for(ident)
            raw = str(info.get("status") or "")
            if not raw or raw == "pending":
                continue                           # unreachable, or still open (expire_due owns the clock)
            status = _cc_status(info)
            if row["status"] == "running" and status == "running":
                continue
            decided = info.get("decided") or {}
            text = str(info.get("result_text") or decided.get("error") or "").strip()
            if self.ctl.registry.settle(
                    ident, status, from_statuses=("pending", "running"), outcome=raw, via=decided.get("via"),
                    by=decided.get("actor"), at=decided.get("decided_at"),
                    detail=(text.split("\n")[0][:300] or None) if status == "failed" else None):
                if text and status in ("executed", "failed") and info.get("result_text"):
                    self.ctl.registry.set_result(ident, text.split("\n")[0][:300])
                await self.ctl._render(self.ctl.registry.get(ident) or row)
                changed += 1
        return changed


# --------------------------------------------------------------------------------------------- HRR1 monthly reminder
# Ben (2026-10-29 15:42, «כן, תבנו את התזכורת החודשית»): once a month (from the 1st at HR_DUE_HOUR Israel time; if Hermes
# was down then, on its next start up to day HR_GRACE_DAYS) the adapter asks Command Center
# ``POST /v1/hapoalim/monthly-check`` (the existing narrow callback token). Command Center checks coverage from the local
# archive only (no bank contact) and, only if data is missing, raises the EXISTING ``hapoalim_sync`` approval card. The
# reminder then sends THAT card (the usual prompt text + approve / deny buttons) to Ben's DM only and registers it with
# the ApprovalController above, so a tap or a "מאשר" goes the usual way (Command Center -> request.json ->
# hapoalim-run.path -> runner -> one SMS code relayed outside the LLM, single use).
# Never: an LLM turn, an auto-approval, a bank call, an SMS code, a second card in a month (Command Center records the
# month before it proposes; the registry refuses a second prompt for one approval id). The DM is the web-approval DM
# (resolve_mirror_target: a private chat, an allowed user, never the home chat). Logs: status words only (no chat id,
# token, account, amount or approval id). Soft off without a restart: the file HR_OFF_FILE in HERMES_HOME.
# Lives in this module because hermes/.dockerignore ships only the files it lists (no Dockerfile/.dockerignore change).
HR_PATH = "/v1/hapoalim/monthly-check"
HR_DUE_HOUR = 10                 # Israel time on the 1st (Ben's phone at hand for the SMS)
HR_GRACE_DAYS = 7
HR_POLL_SECONDS = 300.0          # local clock check only; Command Center is called once a month (+ retries)
HR_RETRY_SECONDS = 3600.0        # deferred (a card pending, stopped today, daily limit, Command Center down)
HR_STATE_FILE = "hapoalim_reminder.json"
HR_OFF_FILE = "hapoalim_reminder.off"
HR_FINAL = {"covered", "no_archive"}
_HR_ID_RE = re.compile(r"^[0-9a-f]{18}$")
HR_HEAD_TEXT = ("📅 תזכורת חודשית: בארכיון עו״ש בנק הפועלים חסרים נתונים{span}.\n"
                "אישור = הסנכרון הרגיל: התחברות אחת מה-NUC ו-SMS אחד לטלפון שלך. בלי אישור לא קורה כלום.")


def _hr_tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("Asia/Jerusalem")
    except Exception:  # no tzdata in the image → Israel standard time (at worst an hour late)
        from datetime import timedelta, timezone
        return timezone(timedelta(hours=2))


HR_TZ = _hr_tz()


def hr_due_month(ts: float) -> Optional[str]:
    """'YYYY-MM' while this month's reminder window is open (1st from HR_DUE_HOUR .. day HR_GRACE_DAYS), else None."""
    from datetime import datetime
    d = datetime.fromtimestamp(ts, HR_TZ)
    if d.day > HR_GRACE_DAYS or (d.day == 1 and d.hour < HR_DUE_HOUR):
        return None
    return d.strftime("%Y-%m")


def hr_head_text(res: Dict[str, Any]) -> str:
    missing = res.get("missing") if isinstance(res.get("missing"), list) else []
    first = missing[0] if missing and isinstance(missing[0], dict) else {}
    frm = str(first.get("from") or "")
    span = f" (החל מ-{frm})" if re.fullmatch(r"\d{4}-\d{2}-\d{2}", frm) else ""
    return HR_HEAD_TEXT.format(span=span)


class HapoalimReminderState:
    """{"month": "YYYY-MM", "result": "..."} for the last month handled (no id, no account, no amount)."""

    def __init__(self, path: str):
        self.path = path

    def load(self) -> Dict[str, Any]:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def done(self, month: str) -> bool:
        return self.load().get("month") == month

    def mark(self, month: str, result: str) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = f"{self.path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"month": month, "result": result, "at": int(time.time())}, fh)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)


class CCHapoalimReminderClient:
    """POST /v1/hapoalim/monthly-check with the existing callback token (Command Center, compose network only)."""

    def __init__(self, base_url: str, timeout: float = 20.0):
        self.base_url, self.timeout = base_url.rstrip("/"), timeout

    def _post(self, month: str) -> Dict[str, Any]:
        import urllib.request
        req = urllib.request.Request(
            self.base_url + HR_PATH, data=json.dumps({"month": month}).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json",
                     "X-Command-Center-Callback": os.environ.get("COMMAND_CENTER_CALLBACK_TOKEN", "")})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
        return data if isinstance(data, dict) else {}

    async def check(self, month: str) -> Dict[str, Any]:
        return await asyncio.to_thread(self._post, month)


class HapoalimReminder:
    """One tick = at most one Command Center call and at most one card (the existing approval id) to the DM."""

    def __init__(self, cc, ctl: "ApprovalController", target: MirrorTarget, send_card, state: HapoalimReminderState, *,
                 off_file: str = "", clock=time.time, on_card=None, log=None):
        self.cc, self.ctl, self.target, self.send_card, self.state = cc, ctl, target, send_card, state
        self.off_file, self.clock, self.on_card = off_file, clock, on_card
        self.log = log or (lambda msg: None)
        self.poll_s = HR_POLL_SECONDS
        self._retry_at = 0.0

    def _defer(self, why: str) -> str:
        self._retry_at = self.clock() + HR_RETRY_SECONDS
        self.log(f"hapoalim reminder: deferred ({why}); retry in {int(HR_RETRY_SECONDS)}s")
        return "deferred"

    async def tick(self) -> str:
        if self.off_file and os.path.exists(self.off_file):
            return "off"
        now = self.clock()
        month = hr_due_month(now)
        if month is None or self.state.done(month):
            return "idle"
        if now < self._retry_at:
            return "waiting"
        try:
            res = await self.cc.check(month)
        except Exception as e:  # Command Center briefly unreachable
            return self._defer(f"command center {type(e).__name__}")
        status = str(res.get("status") or "")
        if status in HR_FINAL:
            self.state.mark(month, status)
            self.log(f"hapoalim reminder: {status}, no card")
            return status
        if status in ("card", "already_done"):
            ident = str(res.get("approval_id") or "")
            if status == "already_done" and not _HR_ID_RE.fullmatch(ident):
                self.state.mark(month, str(res.get("result") or "done")[:20])
                return "done"
            if not _HR_ID_RE.fullmatch(ident):
                return self._defer("bad response")
            out = await self.deliver(ident, res)
            if out == "send_failed":
                return self._defer("send failed")
            self.state.mark(month, "card")
            self.log(f"hapoalim reminder: card {out}")
            return out
        return self._defer(re.sub(r"[^a-zA-Z_]", "", str(res.get("reason") or status or "unknown"))[:40])

    async def deliver(self, ident: str, res: Dict[str, Any]) -> str:
        """One card per approval id, to the DM only → sent | exists | not_pending | refused | send_failed."""
        if self.ctl.registry.has(ident):
            return "exists"
        info = await self.ctl.summary_for(ident)
        expires = _num(info.get("expires_at")) if isinstance(info, dict) else 0.0
        if not isinstance(info, dict) or info.get("status") != "pending" or (expires and expires <= self.clock()):
            return "not_pending"
        chat = self.target.chat_id
        if not chat or not self.target.allows(chat):
            return "refused"
        text = hr_head_text(res) + "\n\n" + prompt_text(str(info.get("summary") or ""), ident)
        rows = [[{"label": "✅ אשר", "data": f"cc:a:{ident}"}, {"label": "❌ דחה", "data": f"cc:d:{ident}"}]]
        mid = await self.send_card(chat, text, rows)
        if mid is None:
            return "send_failed"
        self.ctl.register(chat, ident, mid, None, info)
        if self.on_card is not None:
            self.on_card(info)
        return "sent"


async def hr_run_loop(rem: HapoalimReminder, log, sleep=asyncio.sleep) -> None:
    failures = 0
    while True:
        try:
            await rem.tick()
            failures = 0
        except asyncio.CancelledError:
            raise
        except Exception as e:  # never kill the adapter; quiet, no ids
            failures += 1
            if failures in (1, 10) or failures % 100 == 0:
                log(f"hapoalim reminder tick failed ({failures}): {type(e).__name__}")
        await sleep(rem.poll_s)


# --------------------------------------------------------------------------------------------- hrr3-cal monthly reminder
# Ben's GO (relayed 2026-11-01): the monthly reminder also covers Cal. From the 11th at CR_DUE_HOUR Israel time (the first
# day the previous statement can be final, cal-run.service CAL_REPULL_DAYS=10; if Hermes was down, up to day
# CR_LAST_DAY) the adapter asks Command Center ``POST /v1/cal/monthly-check`` (the same narrow callback token). Command
# Center checks the local card archive only (no Cal contact) and, per account and strictly one at a time (cal-main, then
# cal-2), raises the EXISTING ``card_sync`` approval card only if data is missing. The reminder sends THAT card (the usual
# prompt + approve / deny buttons) to Ben's DM only and registers it with the ApprovalController, so a tap goes the usual
# way (Command Center -> request.json -> cal-run.path -> runner -> one login; an SMS only if Cal asks, relayed outside the
# LLM, single use). The next account's card comes only after Command Center sees the previous run finished.
# PROVIDER_STOPPED_TODAY / stopped_today / DAILY_LIMIT: no card and no new call until the next day at CR_DUE_HOUR.
# Never: an LLM turn, an auto-approval, a Cal call, an SMS code, two cards at once. Logs: status words and account ids only
# (no chat id, token, card number, amount or approval id). Soft off without a restart: CR_OFF_FILE in HERMES_HOME.
# The Hapoalim reminder above is unchanged and independent (its own state, off file and schedule).
CR_PATH = "/v1/cal/monthly-check"
CR_DUE_DAY = 11
CR_DUE_HOUR = 10
CR_LAST_DAY = 20
CR_POLL_SECONDS = 300.0          # local clock check
CR_FOLLOW_SECONDS = 300.0        # a card out / a run in progress: ask again soon (the next account waits for it)
CR_RETRY_SECONDS = 3600.0        # deferred (Command Center down, coverage unreadable, ...)
CR_STATE_FILE = "cal_reminder.json"
CR_OFF_FILE = "cal_reminder.off"
_CR_ACCOUNT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,23}$")
_CR_YM_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
CR_HEAD_TEXT = ("📅 תזכורת חודשית: בארכיון כאל ({account}) חסרים חודשי חיוב{span}.\n"
                "אישור = הסנכרון הרגיל של כאל לחשבון הזה בלבד: התחברות אחת מה-NUC; SMS יגיע רק אם כאל תבקש קוד. "
                "בלי אישור לא קורה כלום.{nxt}")


def cr_due_month(ts: float) -> Optional[str]:
    """'YYYY-MM' while this month's Cal window is open (the 11th from CR_DUE_HOUR .. day CR_LAST_DAY), else None."""
    from datetime import datetime
    d = datetime.fromtimestamp(ts, HR_TZ)
    if d.day < CR_DUE_DAY or d.day > CR_LAST_DAY or (d.day == CR_DUE_DAY and d.hour < CR_DUE_HOUR):
        return None
    return d.strftime("%Y-%m")


def cr_next_day(ts: float) -> float:
    """The next Israel day at CR_DUE_HOUR (a day block never retries the same day)."""
    from datetime import datetime, timedelta
    d = datetime.fromtimestamp(ts, HR_TZ) + timedelta(days=1)
    return d.replace(hour=CR_DUE_HOUR, minute=0, second=0, microsecond=0).timestamp()


def cr_head_text(res: Dict[str, Any]) -> str:
    acct = str(res.get("account") or "")
    acct = acct if _CR_ACCOUNT_RE.fullmatch(acct) else "cal-main"
    missing = [m for m in (res.get("missing") if isinstance(res.get("missing"), list) else []) if _CR_YM_RE.fullmatch(str(m))]
    span = f" (החל מחודש החיוב {missing[0]})" if missing else ""
    nxt = [a for a in (res.get("next_accounts") if isinstance(res.get("next_accounts"), list) else [])
           if _CR_ACCOUNT_RE.fullmatch(str(a))]
    tail = ("\nאחרי שהסנכרון הזה יסתיים (או אם תדחה) יגיע כרטיס נפרד ל-" + ", ".join(nxt) + ".") if nxt else ""
    return CR_HEAD_TEXT.format(account=acct, span=span, nxt=tail)


class CalReminderState(HapoalimReminderState):
    """{"month": "YYYY-MM", "result": "done"} once every Cal account is finished for the month (no id, no card, no amount)."""


class CCCalReminderClient(CCHapoalimReminderClient):
    """POST /v1/cal/monthly-check with the existing callback token (Command Center, compose network only)."""

    def _post(self, month: str) -> Dict[str, Any]:
        import urllib.request
        req = urllib.request.Request(
            self.base_url + CR_PATH, data=json.dumps({"month": month}).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json",
                     "X-Command-Center-Callback": os.environ.get("COMMAND_CENTER_CALLBACK_TOKEN", "")})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
        return data if isinstance(data, dict) else {}


class CalReminder:
    """One tick = at most one Command Center call and at most one card (the existing approval id) to the DM."""

    def __init__(self, cc, ctl: "ApprovalController", target: MirrorTarget, send_card, state: CalReminderState, *,
                 off_file: str = "", clock=time.time, on_card=None, log=None):
        self.cc, self.ctl, self.target, self.send_card, self.state = cc, ctl, target, send_card, state
        self.off_file, self.clock, self.on_card = off_file, clock, on_card
        self.log = log or (lambda msg: None)
        self.poll_s = CR_POLL_SECONDS
        self._retry_at = 0.0

    def _wait(self, seconds: float) -> None:
        self._retry_at = self.clock() + seconds

    def _defer(self, why: str, *, day_block: bool = False) -> str:
        if day_block:
            self._retry_at = cr_next_day(self.clock())
            self.log(f"cal reminder: deferred ({why}); no card and no retry today")
        else:
            self._wait(CR_RETRY_SECONDS)
            self.log(f"cal reminder: deferred ({why}); retry in {int(CR_RETRY_SECONDS)}s")
        return "deferred"

    async def tick(self) -> str:
        if self.off_file and os.path.exists(self.off_file):
            return "off"
        now = self.clock()
        month = cr_due_month(now)
        if month is None or self.state.done(month):
            return "idle"
        if now < self._retry_at:
            return "waiting"
        try:
            res = await self.cc.check(month)
        except Exception as e:  # Command Center briefly unreachable
            return self._defer(f"command center {type(e).__name__}")
        status = str(res.get("status") or "")
        if status in ("done", "already_done"):
            self.state.mark(month, "done")
            self.log("cal reminder: month done")
            return "done"
        if status == "card":
            ident = str(res.get("approval_id") or "")
            if not _HR_ID_RE.fullmatch(ident):
                return self._defer("bad response")
            out = await self.deliver(ident, res)
            if out == "send_failed":
                return self._defer("send failed")
            self._wait(CR_FOLLOW_SECONDS)
            acct = str(res.get("account") or "")
            self.log(f"cal reminder: card {out} ({acct if _CR_ACCOUNT_RE.fullmatch(acct) else 'account?'})")
            return out
        reason = re.sub(r"[^a-zA-Z_]", "", str(res.get("reason") or status or "unknown"))[:40]
        if status == "deferred" and res.get("retry_today") is False:
            return self._defer(reason, day_block=True)
        if status == "deferred" and reason in ("run_in_progress", "pending_card"):
            self._wait(CR_FOLLOW_SECONDS)
            return "waiting_run" if reason == "run_in_progress" else "waiting_card"
        return self._defer(reason)

    async def deliver(self, ident: str, res: Dict[str, Any]) -> str:
        """One card per approval id, to the DM only → sent | exists | not_pending | refused | send_failed."""
        if self.ctl.registry.has(ident):
            return "exists"
        info = await self.ctl.summary_for(ident)
        expires = _num(info.get("expires_at")) if isinstance(info, dict) else 0.0
        if not isinstance(info, dict) or info.get("status") != "pending" or (expires and expires <= self.clock()):
            return "not_pending"
        chat = self.target.chat_id
        if not chat or not self.target.allows(chat):
            return "refused"
        text = cr_head_text(res) + "\n\n" + prompt_text(str(info.get("summary") or ""), ident)
        rows = [[{"label": "✅ אשר", "data": f"cc:a:{ident}"}, {"label": "❌ דחה", "data": f"cc:d:{ident}"}]]
        mid = await self.send_card(chat, text, rows)
        if mid is None:
            return "send_failed"
        self.ctl.register(chat, ident, mid, None, info)
        if self.on_card is not None:
            self.on_card(info)
        return "sent"


async def cr_run_loop(rem: CalReminder, log, sleep=asyncio.sleep) -> None:
    failures = 0
    while True:
        try:
            await rem.tick()
            failures = 0
        except asyncio.CancelledError:
            raise
        except Exception as e:  # never kill the adapter; quiet, no ids
            failures += 1
            if failures in (1, 10) or failures % 100 == 0:
                log(f"cal reminder tick failed ({failures}): {type(e).__name__}")
        await sleep(rem.poll_s)
