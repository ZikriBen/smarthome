"""pw-hermes-tools (hrr3-cal round): Hermes reads the NEW price tracker (pricewatch r8.2's pricewatch-api) and proposes
adds to it through Command Center. Replaces nothing: the old price_watches tools stay retired (a7-r6.1 0003).

- Read: GET /v1/pricewatch/status -> the tracked items + their status, per-store counts, the AliExpress cap, today's
  Israeli-store add budget. No approval (read-only).
- Propose: POST /v1/proposals/pricewatch-add {url, target_price?} -> validates the URL against pricewatch's own store
  allowlist (GET /pricewatch/stores), refuses an AliExpress add at ALIEXPRESS_MAX_ITEMS live items, and creates ONE
  approval `pricewatch_add` (Ben's existing card). Nothing is added before Ben approves.
- Approved: execute_add -> POST /api/v1/pricewatch/items {url, target_price} on pricewatch-api (the same call the kit's
  מחירים tab makes through proxy.py). pricewatch-api queues the worker's first reading; this module never fetches a store
  and never talks to Bright Data.

Config (env; anything missing = fail closed, status not_configured, nothing sent):
  PRICEWATCH_API_URL         default http://pricewatch-api:8091 (internal network only)
  PRICEWATCH_API_TOKEN_FILE  the existing front-token file (compose secret, read per call; never logged or returned)
  PRICEWATCH_CC_ORIGIN       an origin that pricewatch-api's PRICEWATCH_ALLOWED_ORIGINS allows (writes only)
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from . import approvals

ACTION = "pricewatch_add"
ALIEXPRESS_MAX_ITEMS = 20          # Ben: at most 20 live AliExpress items (checked at the proposal AND again on approve)
PW_HOST = "pricewatch-api:8091"    # = pricewatch-api PRICEWATCH_ALLOWED_HOSTS
TIMEOUT = 10.0
MAX_URL = 2048
MAX_LIST = 50                      # items returned to Hermes (newest first; the tracker caps at 300)
_ID_RE = re.compile(r"^[0-9]{1,9}$")


class NotConfigured(RuntimeError):
    pass


class Unavailable(RuntimeError):
    pass


def _cfg(write=False):
    url = (os.environ.get("PRICEWATCH_API_URL") or "http://pricewatch-api:8091").rstrip("/")
    if not re.fullmatch(r"http://[a-z0-9.-]{1,63}(:[0-9]{1,5})?", url):
        raise NotConfigured("PRICEWATCH_API_URL")
    path = os.environ.get("PRICEWATCH_API_TOKEN_FILE", "")
    try:
        with open(path, "rb") as f:
            tok = f.read().strip()
    except OSError:
        tok = b""
    if len(tok) < 24 or not path:
        raise NotConfigured("PRICEWATCH_API_TOKEN_FILE")
    origin = (os.environ.get("PRICEWATCH_CC_ORIGIN") or "").strip().rstrip("/")
    if write and not re.fullmatch(r"https?://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?", origin):
        raise NotConfigured("PRICEWATCH_CC_ORIGIN")
    return url, tok.decode("ascii", "replace"), origin


def _call(method, path, body=None):
    """-> (status, json dict). Raises NotConfigured / Unavailable. The token is never part of an error."""
    base, tok, origin = _cfg(write=method != "GET")
    headers = {"Host": PW_HOST, "Authorization": "Bearer " + tok, "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if method != "GET":
        headers["Origin"] = origin                    # Sec-Fetch-Site absent = a non-browser caller (pricewatch m-4)
    req = urllib.request.Request(base + "/api/v1/pricewatch" + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            raw = r.read(2 * 1024 * 1024)
            return r.status, (json.loads(raw or b"{}") if raw else {})
    except urllib.error.HTTPError as e:
        try:
            out = json.loads(e.read(64 * 1024) or b"{}")
        except Exception:
            out = {}
        return e.code, out if isinstance(out, dict) else {}
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise Unavailable(type(e).__name__) from None


def _fail(e):
    if isinstance(e, NotConfigured):
        return {"status": "not_configured", "missing": str(e),
                "text": "מעקב המחירים עוד לא מחובר ל-Command Center (הגדרה של בן ב-NUC)."}
    return {"status": "unavailable", "text": "שירות מעקב המחירים לא זמין כרגע; לנסות שוב מאוחר יותר."}


def _problem(st, out):
    code = str(out.get("code") or out.get("error") or f"http_{st}")[:40]
    return {"status": "refused", "code": re.sub(r"[^a-z0-9_]", "", code.lower()) or f"http_{st}",
            "http": st, "text": str(out.get("label_he") or out.get("title") or code)[:200]}


def _stores():
    st, out = _call("GET", "/stores")
    if st != 200 or not isinstance(out.get("stores"), list):
        raise Unavailable(f"stores {st}")
    return out["stores"]


def _items():
    st, out = _call("GET", "/items")
    if st != 200 or not isinstance(out.get("items"), list):
        return st, out, None
    return st, out, out["items"]


def _ali_count(items):
    return sum(1 for i in items if isinstance(i, dict) and i.get("store") == "aliexpress")


def _item_view(i):
    keep = ("id", "title", "store", "store_name_he", "url", "status", "status_label_he", "reason_label_he",
            "current_price", "currency", "start_price", "target_price", "delta", "pct", "direction_label_he",
            "in_stock", "last_checked_at")
    return {k: i.get(k) for k in keep if k in i}


def status(payload, _query=None):
    """Read-only: what is tracked and how it is doing (no approval, no store call)."""
    try:
        st, out, items = _items()
    except (NotConfigured, Unavailable) as e:
        return _fail(e)
    if items is None:
        return _problem(st, out)
    per = {}
    for i in items:
        per[i.get("store") or "?"] = per.get(i.get("store") or "?", 0) + 1
    u = out.get("unlocker") if isinstance(out.get("unlocker"), dict) else {}
    return {"status": "ok", "count": len(items), "per_store": per,
            "aliexpress": {"count": _ali_count(items), "max": ALIEXPRESS_MAX_ITEMS,
                           "can_add": _ali_count(items) < ALIEXPRESS_MAX_ITEMS},
            "israeli_store_adds_remaining_today": u.get("adds_remaining"),
            "next_check_at": out.get("next_check_at"), "last_checked_at": out.get("last_checked_at"),
            "items": [_item_view(i) for i in items[:MAX_LIST]], "truncated": len(items) > MAX_LIST}


def _target(v):
    if v in (None, ""):
        return None
    try:
        t = float(v)
    except (TypeError, ValueError):
        raise ValueError("target_price") from None
    if not (0 < t < 10_000_000) or t != t:
        raise ValueError("target_price")
    return round(t, 2)


def _store_for(url, stores):
    if not isinstance(url, str) or not url.strip() or len(url) > MAX_URL or any(c.isspace() for c in url.strip()):
        return None, "invalid_url"
    try:
        u = urllib.parse.urlsplit(url.strip())
        _ = u.port
    except ValueError:
        return None, "invalid_url"
    if u.scheme != "https" or u.username or u.password or not u.hostname:
        return None, "invalid_url"
    host = u.hostname.lower().rstrip(".")
    s = next((s for s in stores if host in (s.get("hosts") or [])), None)
    return (s, None) if s else (None, "unsupported_store")


# bidi overrides / isolates / marks + C0 / C1 controls: never shown on Ben's approval card (the URL path is model-controlled)
_UNSAFE = re.compile("[\u0000-\u001f\u007f-\u009f\u061c\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069\ufeff]")


def _clean(text, limit):
    return _UNSAFE.sub("", str(text or ""))[:limit]


def _summary(store, url, target):
    u = urllib.parse.urlsplit(url)
    host = _clean((u.hostname or "").lower().rstrip("."), 80) or "?"
    seg = _clean(urllib.parse.unquote(u.path.rstrip("/").rsplit("/", 1)[-1]), 40) or "?"
    tgt = f" (יעד {target:g})" if target is not None else ""
    name = _clean(store.get("name_he") or store.get("name"), 40)
    return _clean(f"הוספת מעקב מחיר ב{name}: {host} · {seg}{tgt} (קריאה ראשונה אחרי האישור)", 160)   # = approvals._clip(…, 160)


def propose_add(payload, _query=None):
    """Propose (do not execute) ONE add. Returns pending_approval + approval_id, or a reason (nothing created)."""
    p = payload if isinstance(payload, dict) else {}
    url = p.get("url")
    try:
        target = _target(p.get("target_price"))
    except ValueError:
        return {"status": "invalid_target", "text": "מחיר יעד חייב להיות מספר חיובי (או ריק)."}
    try:
        stores = _stores()
        store, why = _store_for(url, stores)
        if why == "invalid_url":
            return {"status": "invalid_url", "text": "קישור לא תקין: רק https לעמוד מוצר."}
        if why == "unsupported_store":
            return {"status": "unsupported_store", "allowed": [s.get("name_he") or s.get("name") for s in stores],
                    "text": "החנות לא נתמכת במעקב המחירים."}
        if store.get("id") == "aliexpress":
            st, out, items = _items()
            if items is None:
                return _problem(st, out)
            n = _ali_count(items)
            if n >= ALIEXPRESS_MAX_ITEMS:
                return {"status": "ALIEXPRESS_CAP", "count": n, "max": ALIEXPRESS_MAX_ITEMS,
                        "text": f"כבר יש {n} פריטי עלי אקספרס במעקב (המקסימום {ALIEXPRESS_MAX_ITEMS}); צריך להסיר אחד קודם."}
    except (NotConfigured, Unavailable) as e:
        return _fail(e)
    body = {"url": url.strip(), "target_price": target, "store": store.get("id"),
            "summary": _summary(store, url.strip(), target)}
    ident = approvals.create(ACTION, body)
    return {"status": "pending_approval", "approval_id": ident, "text": body["summary"]}


def execute_add(payload):
    """Approved by Ben: ONE POST /items on pricewatch-api. A refusal raises (the approval shows it as failed)."""
    p = payload if isinstance(payload, dict) else {}
    url, target = str(p.get("url") or ""), p.get("target_price")
    try:
        if p.get("store") == "aliexpress":
            st, out, items = _items()
            if items is None:
                raise RuntimeError(_problem(st, out)["text"])
            if _ali_count(items) >= ALIEXPRESS_MAX_ITEMS:
                raise RuntimeError(f"ALIEXPRESS_CAP: כבר {ALIEXPRESS_MAX_ITEMS} פריטי עלי אקספרס במעקב")
        st, out = _call("POST", "/items", {"url": url, "target_price": target})
    except NotConfigured as e:
        raise RuntimeError(f"not_configured: {e}") from None
    except Unavailable:
        raise RuntimeError("unavailable: שירות מעקב המחירים לא זמין") from None
    if st != 202 or not isinstance(out.get("item"), dict):
        pr = _problem(st, out)
        raise RuntimeError(f"{pr['code']}: {pr['text']}")
    item = out["item"]
    iid = str(item.get("id") or "")
    return {"added": True, "item_id": iid if _ID_RE.fullmatch(iid) else None,
            "job_id": str(out.get("job_id") or "")[:12] or None,
            "text": f"נוסף למעקב ({item.get('store_name_he') or item.get('store')}); הקריאה הראשונה תוך כמה דקות."}


def register_routes(router):
    router.get("/v1/pricewatch/status", status)
    router.post("/v1/pricewatch/status", status)
    router.post("/v1/proposals/pricewatch-add", propose_add, 202)


def register_actions():
    approvals.register_action(ACTION, execute_add)
