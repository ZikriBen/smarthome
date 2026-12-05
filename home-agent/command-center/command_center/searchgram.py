"""SearchGram delivery and Telegram Downloader status capabilities."""

import collections
import json
import os
import re
import threading
import time
import urllib.request

from . import approvals
from .config import BROWSER_URL, DOWNLOADER_URL
from .database import approval_lock, connection

_delivery_lock = threading.Lock()


def internal_json(method, base, path, payload=None, timeout=90):
    if not base:
        raise ValueError("internal media service is not configured")
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def result_page(session_id, page):
    items = page.get("items")
    if not isinstance(items, list):
        raise ValueError("SearchGram returned an invalid result page")
    return {"search_id": session_id, "query": page.get("query"), "page": page.get("page"),
            "total_pages": page.get("total_pages"), "total_results": page.get("total_results"),
            "results": [{"number": index + 1, "title": item.get("title"), "size": item.get("size")}
                        for index, item in enumerate(items)]}


def load_session(session_id):
    row = connection.execute(
        "SELECT page_json,created FROM searchgram_sessions WHERE id=?", (session_id,)).fetchone()
    if not row:
        raise ValueError("unknown SearchGram search; search again")
    if int(time.time()) - row[1] > 900:
        raise ValueError("SearchGram search expired; search again")
    return json.loads(row[0])


def save_session(session_id, page):
    connection.execute("INSERT OR REPLACE INTO searchgram_sessions VALUES (?,?,?,?)",
                       (session_id, page.get("query", ""), json.dumps(page), int(time.time())))
    connection.commit()


def search(query):
    query = str(query).strip()
    if not query:
        raise ValueError("search query is empty")
    page = internal_json("POST", BROWSER_URL, "/api/search", {"query": query})
    session_id = os.urandom(9).hex()
    save_session(session_id, page)
    return result_page(session_id, page)


def navigate(session_id, direction):
    page = load_session(session_id)
    current = page.get("page")
    if isinstance(current, bool) or not isinstance(current, int):
        raise ValueError("SearchGram returned an invalid current page")
    candidates = []
    for navigation in page.get("navigation", []):
        callback = navigation.get("callback_data", "")
        if not callback.startswith("search#"):
            continue
        try:
            target = int(callback.rsplit("#", 1)[1])
        except (IndexError, ValueError):
            continue
        if (direction == "next" and target > current) or (direction == "previous" and target < current):
            candidates.append((target, callback))
    if not candidates:
        raise ValueError(f"no {direction} SearchGram page is available")
    _, callback = min(candidates) if direction == "next" else max(candidates)
    result = internal_json("POST", BROWSER_URL, "/api/search/navigate", {
        "message_id": page["message_id"], "callback_data": callback, "query": page["query"]})
    save_session(session_id, result)
    return result_page(session_id, result)


def _finish_delivery(audit_id, status, error=None, result=None):
    with approval_lock:
        row = connection.execute("SELECT payload FROM approvals WHERE id=?", (audit_id,)).fetchone()
        detail = json.loads(row[0]) if row else {}
        if error is not None:
            detail["delivery_error"] = str(error)
            detail["delivery_http_status"] = getattr(error, "code", None)
        if isinstance(result, dict) and isinstance(result.get("delivery"), dict):
            # 0015: the delivered Telegram message -> the telegram-downloader job (batch status / cancel)
            d = result["delivery"]
            if isinstance(d.get("chat_id"), int) and isinstance(d.get("message_id"), int):
                detail["delivery"] = {"chat_id": d["chat_id"], "message_id": d["message_id"]}
        connection.execute("UPDATE approvals SET payload=?,status=? WHERE id=?",
                           (json.dumps(detail), status, audit_id))
        connection.commit()


def create_delivery(*, query, title, size, message_id, callback_data, page_callback=None, extra=None, page=None):
    """Audit row (searchgram_download, processing = waiting) + the telegram-browser request body. 0015: split from
    start_delivery so a season queue can create every row first (status/cancel see them) and deliver in order."""
    audit_id = approvals.create("searchgram_download", {
        "query": query, "title": title, "size": size, **(extra or {})}, status="processing")
    body = {"message_id": message_id, "callback_data": callback_data}
    if page_callback or page:
        # 0015 G1: telegram-browser brings the result's page back on screen (±1 steps, or a new search) and
        # finds the result by title/size when its button is no longer on the message's keyboard.
        body.update(query=query, page_callback=page_callback, title=title, size=size)
        if isinstance(page, int) and not isinstance(page, bool):
            body["page"] = page
    return audit_id, body


def run_delivery(audit_id, body, extra=None):
    """Deliver one waiting row (serialized). Honours hold (season_hold) and cancel. Never raises."""
    # 0015 hold: a held season delivery waits here, outside the lock, until resumed or cancelled. Nothing is
    # sent to SearchGram while held. Deliveries already in flight are not touched.
    while HOLD_CHECK is not None and _safe_hold(extra):
        if _is_cancelled(audit_id):
            return "cancelled"
        time.sleep(HOLD_POLL_SECONDS)
    with _delivery_lock:
        if not _claim_delivery(audit_id):
            return "cancelled"               # 0015: cancelled while waiting for its turn
        try:
            result = internal_json("POST", BROWSER_URL, "/api/search/download", body)
        except Exception as exc:  # noqa: BLE001 - recorded on the audit row
            _finish_delivery(audit_id, "failed", exc)
            return "failed"
        _finish_delivery(audit_id, "executed", result=result)
        return "executed"


def start_delivery(*, query, title, size, message_id, callback_data, page_callback=None, extra=None, page=None):
    """Audit row (searchgram_download, processing) + one serialized background delivery. Returns the audit id."""
    audit_id, body = create_delivery(query=query, title=title, size=size, message_id=message_id,
                                     callback_data=callback_data, page_callback=page_callback, extra=extra,
                                     page=page)
    threading.Thread(target=run_delivery, args=(audit_id, body, extra), daemon=True).start()
    return audit_id


HOLD_CHECK = None          # set by season.py: callable(extra) -> True while that season search is on hold
HOLD_POLL_SECONDS = 2.0


def _safe_hold(extra):
    try:
        return bool(HOLD_CHECK(extra or {}))
    except Exception:  # noqa: BLE001 - a broken hold check must not block deliveries forever
        return False


def _is_cancelled(audit_id):
    row = connection.execute("SELECT status FROM approvals WHERE id=?", (audit_id,)).fetchone()
    return bool(row) and row[0] == "cancelled"


def _claim_delivery(audit_id):
    """Mark a waiting delivery as started (under the shared lock, so cancel and start never race)."""
    with approval_lock:
        row = connection.execute("SELECT payload,status FROM approvals WHERE id=?", (audit_id,)).fetchone()
        if not row or row[1] != "processing":
            return False
        detail = json.loads(row[0])
        detail["delivery_started"] = int(time.time())
        connection.execute("UPDATE approvals SET payload=? WHERE id=?", (json.dumps(detail), audit_id))
        connection.commit()
    return True


def _audit_rows(audit_ids):
    rows = {}
    for audit_id in audit_ids:
        row = connection.execute("SELECT payload,status FROM approvals WHERE id=? AND action='searchgram_download'",
                                 (audit_id,)).fetchone()
        rows[audit_id] = (json.loads(row[0]), row[1]) if row else None
    return rows


def downloader_jobs(audit_ids):
    """{audit_id: downloader job status or None} for executed deliveries, one POST /jobs/status per chat."""
    by_chat = collections.defaultdict(dict)
    for audit_id, row in _audit_rows(audit_ids).items():
        d = (row or ({}, None))[0].get("delivery") if row else None
        if d:
            by_chat[d["chat_id"]][d["message_id"]] = audit_id
    out = {}
    for chat_id, msgs in by_chat.items():
        try:
            jobs = internal_json("POST", DOWNLOADER_URL, "/jobs/status",
                                 {"chat_id": chat_id, "message_ids": list(msgs)}).get("jobs") or {}
        except Exception:
            jobs = {}
        for message_id, audit_id in msgs.items():
            out[audit_id] = (jobs.get(str(message_id)) or {}).get("status")
    return out


def cancel_deliveries(audit_ids):
    """0015: cancel SearchGram deliveries. Waiting in Command Center (not started) -> cancelled here; already
    delivered -> the telegram-downloader job is cancelled only while still QUEUED. A delivery in flight, a
    running/finished download or a failed one is reported and left alone. Idempotent; never raises per item."""
    results, to_downloader = [], collections.defaultdict(dict)
    for audit_id in audit_ids:
        with approval_lock:
            row = connection.execute("SELECT payload,status FROM approvals WHERE id=? AND "
                                     "action='searchgram_download'", (audit_id,)).fetchone()
            if not row:
                results.append({"audit_id": audit_id, "outcome": "unknown"})
                continue
            detail, status = json.loads(row[0]), row[1]
            item = {"audit_id": audit_id, "title": detail.get("title"), "episodes": detail.get("episodes")}
            if status == "processing" and not detail.get("delivery_started"):
                detail["cancelled_at"] = int(time.time())
                connection.execute("UPDATE approvals SET payload=?,status='cancelled' WHERE id=?",
                                   (json.dumps(detail), audit_id))
                connection.commit()
                results.append(dict(item, outcome="cancelled"))
                continue
        if status == "cancelled":
            results.append(dict(item, outcome="already_cancelled"))
        elif status == "processing":
            results.append(dict(item, outcome="in_delivery"))
        elif status == "failed":
            results.append(dict(item, outcome="failed"))
        elif detail.get("delivery"):
            d = detail["delivery"]
            to_downloader[d["chat_id"]][d["message_id"]] = item
            results.append(item)
        else:
            results.append(dict(item, outcome="unknown"))
    for chat_id, msgs in to_downloader.items():
        try:
            jobs = internal_json("POST", DOWNLOADER_URL, "/jobs/cancel",
                                 {"chat_id": chat_id, "message_ids": list(msgs)}).get("jobs") or {}
        except Exception:
            jobs = {}
        for message_id, item in msgs.items():
            job = jobs.get(str(message_id)) or {}
            if job.get("cancelled"):
                item["outcome"] = "cancelled_in_downloader"
            else:
                item["outcome"] = {"CANCELLED": "already_cancelled", "DOWNLOADING": "downloading",
                                   "PROCESSING": "downloading", "AVAILABLE": "available", "FAILED": "failed",
                                   "RETRY_WAIT": "retry_wait"}.get(job.get("status"), "unknown")
    return results


def queue_result(session_id, result_number):
    page = load_session(session_id)
    if isinstance(result_number, bool) or not isinstance(result_number, int) or result_number < 1:
        raise ValueError("result number must be a positive integer")
    items = page.get("items", [])
    if result_number > len(items):
        raise ValueError("result number is not on the current SearchGram page")
    item = items[result_number - 1]
    audit_id = start_delivery(query=page["query"], title=item.get("title"), size=item.get("size"),
                              message_id=page["message_id"], callback_data=item["callback_data"])
    return {"audit_id": audit_id,
            "queued_result": {"title": item.get("title"), "size": item.get("size")},
            "status": "processing", "follow_up_after_seconds": 30}


def delivery_status(audit_id, wait_seconds=0):
    if not isinstance(audit_id, str) or not re.fullmatch(r"[0-9a-f]{18}", audit_id):
        raise ValueError("a valid SearchGram delivery audit ID is required")
    if isinstance(wait_seconds, bool):
        raise ValueError("wait_seconds must be between 0 and 90")
    wait_seconds = max(0, min(int(wait_seconds), 90))
    deadline = time.monotonic() + wait_seconds
    while True:
        row = connection.execute(
            "SELECT payload,status,created FROM approvals WHERE id=? AND action='searchgram_download'",
            (audit_id,)).fetchone()
        if not row or row[1] != "processing" or time.monotonic() >= deadline:
            break
        time.sleep(2)
    if not row:
        raise ValueError("SearchGram delivery was not found")
    detail = json.loads(row[0])
    delivery = {"audit_id": audit_id, "title": detail.get("title"), "size": detail.get("size"),
                "status": row[1], "created": row[2], "error": detail.get("delivery_error"),
                "http_status": detail.get("delivery_http_status")}
    return {"delivery": delivery, "downloader": internal_json("GET", DOWNLOADER_URL, "/status")}


def download_status():
    deliveries = []
    for audit_id, payload, status, created in connection.execute(
            "SELECT id,payload,status,created FROM approvals WHERE action='searchgram_download' "
            "ORDER BY created DESC LIMIT 10"):
        detail = json.loads(payload)
        deliveries.append({"audit_id": audit_id, "title": detail.get("title"),
                           "size": detail.get("size"), "status": status, "created": created,
                           "error": detail.get("delivery_error"),
                           "http_status": detail.get("delivery_http_status")})
    return {"downloader": internal_json("GET", DOWNLOADER_URL, "/status"),
            "recent_searchgram_deliveries": deliveries}


def register_routes(router):
    from . import season  # full-season finder routes live with SearchGram (lazy: season imports this module)
    season.register_routes(router)
    router.get("/v1/media/download-status", lambda _p, _q: download_status())
    router.post("/v1/searchgram/search", lambda p, _q: search(p["query"]))
    router.post("/v1/searchgram/next-page", lambda p, _q: navigate(p["search_id"], "next"))
    router.post("/v1/searchgram/previous-page",
                lambda p, _q: navigate(p["search_id"], "previous"))
    router.post("/v1/searchgram/queue",
                lambda p, _q: queue_result(p["search_id"], p["result_number"]), 202)
    router.post("/v1/searchgram/delivery-status",
                lambda p, _q: delivery_status(p["audit_id"], p.get("wait_seconds", 0)))
