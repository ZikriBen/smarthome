"""Price-tracker notification OUTBOX (pricewatch r1).

Command Center does not talk to Telegram itself; Hermes' Telegram adapter delivers. So:

* POST /v1/notify/price          pricewatch-worker -> CC. Auth: its OWN narrow token (COMMAND_CENTER_PRICE_NOTIFY_TOKEN),
                                 accepted on this exact route only. Stores one validated notification. 202.
* GET  /v1/notify/price/pending  Hermes -> CC (the existing callback token, or the full token). Up to 20 pending.
* POST /v1/notify/price/ack      Hermes -> CC {"id", "status"}: status "delivered" (default) or, r8 (איפכא r7 m-2),
                                 "dead" = Hermes will never send it (malformed). Both are terminal: pending never lists
                                 the row again, so dead rows can't block the head of the outbox. The first terminal
                                 status wins; a repeated ack is a no-op that returns the stored status (idempotent).

The recipient is FIXED to Ben's DM ("ben_dm"). The payload cannot name a chat, a user or a group: any field other than
kind/text/item_id/dedupe_key is a 400. No chat id is stored here; Hermes maps "ben_dm" to the owner's private chat and
must never send these to a group.

Rate limits (r2, איפכא m-1) apply to EVERY kind: 5/min and 30 per rolling 24 h in total. On top of that the system kinds
(credit_guard / vendor_inactive) ignore the client's dedupe_key: the key is forced to "<kind>:<Israel date>", so each
can be stored at most once per day whatever the caller sends."""
import re
import secrets
import threading
import time
from datetime import datetime, timezone

try:
    from zoneinfo import ZoneInfo
    _IL = ZoneInfo("Asia/Jerusalem")
except Exception:          # no tz database in the image: fall back to UTC days (documented)
    _IL = timezone.utc

from .database import connection
from .router import HTTPResult

RECIPIENT = "ben_dm"
KINDS = {"price_drop", "target_hit", "back_in_stock", "credit_guard", "vendor_inactive"}
SYSTEM_KINDS = {"credit_guard", "vendor_inactive"}
FIELDS = {"kind", "text", "item_id", "dedupe_key"}
MAX_TEXT = 1000
PER_MIN, PER_DAY = 5, 30
DEDUPE = re.compile(r"[A-Za-z0-9:_.-]{1,100}")
_lock = threading.Lock()
_recent = []

connection.execute(
    "CREATE TABLE IF NOT EXISTS price_notifications ("
    " id TEXT PRIMARY KEY, kind TEXT NOT NULL, text TEXT NOT NULL, item_id INTEGER,"
    " dedupe_key TEXT NOT NULL UNIQUE, recipient TEXT NOT NULL DEFAULT 'ben_dm',"
    " status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL, delivered_at TEXT)")
connection.commit()


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _bad(detail):
    raise HTTPResult(400, {"error": "bad_request", "detail": detail})


def enqueue(payload, _query=None):
    if not isinstance(payload, dict):
        _bad("JSON object expected")
    extra = set(payload) - FIELDS
    if extra:
        _bad("unknown field(s): " + ",".join(sorted(extra)[:5]))   # e.g. chat_id / recipient / group: never accepted
    kind, text = payload.get("kind"), payload.get("text")
    item_id, key = payload.get("item_id"), payload.get("dedupe_key")
    if kind not in KINDS:
        _bad("kind")
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        _bad("text")
    if item_id is not None and (isinstance(item_id, bool) or not isinstance(item_id, int) or item_id < 0):
        _bad("item_id")
    if key is not None and (not isinstance(key, str) or not DEDUPE.fullmatch(key)):
        _bad("dedupe_key")
    il_day = datetime.now(_IL).date().isoformat()
    if kind in SYSTEM_KINDS:
        key = f"{kind}:{il_day}"            # forced: at most one per kind per Israel day
    elif key is None:
        key = f"{kind}:{item_id}:{il_day}"
    with _lock:
        row = connection.execute("SELECT id, status FROM price_notifications WHERE dedupe_key=?", (key,)).fetchone()
        if row:
            raise HTTPResult(409, {"error": "duplicate", "id": row[0], "status": row[1]})
        now = time.monotonic()
        _recent[:] = [t for t in _recent if now - t < 60]
        since = datetime.now(timezone.utc).timestamp() - 86400
        day_count = connection.execute("SELECT COUNT(*) FROM price_notifications WHERE created_at >= ?",
                                       (datetime.fromtimestamp(since, timezone.utc).isoformat(timespec="seconds"),)).fetchone()[0]
        if len(_recent) >= PER_MIN or day_count >= PER_DAY:      # every kind counts (m-1)
            raise HTTPResult(429, {"error": "rate_limited", "retry_after_s": 60})
        _recent.append(now)
        ident = secrets.token_hex(9)
        connection.execute("INSERT INTO price_notifications(id,kind,text,item_id,dedupe_key,recipient,created_at) VALUES(?,?,?,?,?,?,?)",
                           (ident, kind, text.strip(), item_id, key, RECIPIENT, _now()))
        connection.commit()
    return {"id": ident, "status": "pending", "recipient": RECIPIENT}


def pending(_payload=None, _query=None):
    rows = connection.execute("SELECT id, kind, text, item_id, created_at FROM price_notifications WHERE status='pending' "
                              "ORDER BY created_at, id LIMIT 20").fetchall()
    return {"recipient": RECIPIENT, "items": [{"id": r[0], "kind": r[1], "text": r[2], "item_id": r[3], "created_at": r[4],
                                               "recipient": RECIPIENT} for r in rows]}


ACK_STATUSES = ("delivered", "dead")


def ack(payload, _query=None):
    ident = payload.get("id") if isinstance(payload, dict) else None
    if not isinstance(ident, str) or not re.fullmatch(r"[0-9a-f]{18}", ident):
        _bad("id")
    status = payload.get("status", "delivered")
    if status not in ACK_STATUSES:
        _bad("status")
    with _lock:
        row = connection.execute("SELECT status FROM price_notifications WHERE id=?", (ident,)).fetchone()
        if not row:
            raise HTTPResult(404, {"error": "not found"})
        if row[0] == "pending":
            connection.execute("UPDATE price_notifications SET status=?, delivered_at=? WHERE id=? AND status='pending'",
                               (status, _now() if status == "delivered" else None, ident))
            connection.commit()
            return {"id": ident, "status": status}
    return {"id": ident, "status": row[0]}


NOTIFY_ROUTE = ("POST", "/v1/notify/price")
CALLBACK_ROUTES = {("GET", "/v1/notify/price/pending"), ("POST", "/v1/notify/price/ack")}


def register_routes(router):
    router.post("/v1/notify/price", enqueue, status=202)
    router.get("/v1/notify/price/pending", pending)
    router.post("/v1/notify/price/ack", ack)
