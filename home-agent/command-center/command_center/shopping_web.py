"""0024: the web קניות tab's price compare + cart, reachable with the NARROW callback token (exact method + path).

POST /v1/shopping/compare          start (or reuse) ONE price-only weekly job over a snapshot of the unchecked list
GET  /v1/shopping/compare-status   poll it; when done, a web-shaped result (per-site totals, cheapest, differences)
POST /v1/shopping/cart             Rami Levy / Shufersal: cart links from the finished job (no site request);
                                   Super-Hist: creates ONE approval card (super_hist.propose_batch); never writes

Narrow on purpose: sites are only super_hist / rami_levy / shufersal; a web job never builds a cart and never logs in
(Super-Hist gate = super_hist.grocery_gate_check: logged out -> skipped, no SMS); no choices, no learning, no list
edits, no checkout. It reuses groceries' runner (one job at a time, shared with the chat's grocery_cart).
Contract: /workspace/ilui-shopping/CONTRACT.md (v1.0) + pkg-0026 CONTRACT-v1.2.md (Rami Levy cart fields)
          + pkg-0026-r6 CONTRACT-v1.8.md (Rami Levy replaces_cart / warning_code).
"""

import json
import re
import threading
import time

from . import grocery_db, groceries, shopping, shopping_store
from .database import connection
from .router import HTTPResult

SITES = ("super_hist", "rami_levy", "shufersal")
LINK_SITES = ("rami_levy", "shufersal")
NAMES = {"super_hist": "הסופר החברתי", "rami_levy": "רמי לוי", "shufersal": "שופרסל"}
REQUEST_ID_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
JOB_ID_RE = re.compile(r"[0-9a-f]{12}")
MIN_GAP = 60                 # seconds between NEW jobs
HOURLY_CAP = 6               # new jobs per rolling hour
REQUEST_ID_TTL = 24 * 3600
RECENT_SECONDS = 10 * 60     # a done job with the same rev + sites is reused for this long (unless fresh)
SH_PROPOSE_GAP = 30          # seconds between Super-Hist proposals of one job
SH_PER_JOB = 3               # Super-Hist proposal attempts per job (each reads the Super-Hist cart: site requests)
SH_HOURLY_CAP = 3            # Super-Hist proposal attempts per rolling hour, all web jobs together
QUEUED_GRACE = 60            # a job row whose runner row is not there yet reads "queued" this long
RETRY_AFTER = 5
SUBST_PREFIXES = ("אין מארז", "נמצא רק במונח חלופי", "סינון הקטגוריה הסיר הכל", "שווה ערך באותו גודל")   # r1: +equivalent
KOSHER_FAIL = ("לא נמצא מהדרין", "לא נמצא בד״ץ")
GATE_STATUS = {"not_logged_in": "login_required", "login_required": "login_required", "login_failed": "login_required",
               "site_blocked": "blocked", "site_error": "error"}
APPROVAL_STATE = {"pending": "pending_approval", "expired": "expired", "superseded": "expired", "denied": "denied",
                  "executing": "approved", "running": "running", "failed": "failed"}
OPEN_CART = ("pending_approval", "approved", "running")
# r6 (CONTRACT v1.8): Opening the Rami Levy link replaces the existing cart (Ben's report 2026-10-27, incl. a manual
# test via private window + login; not independently verified by us). Replaces the 0026/r4 "logged-in session
# merges" note. The same text is grocery.links.RAMI_REPLACE_WARNING (Telegram report); a test keeps them equal.
WARNING_REPLACES = "replaces_existing_cart"
RAMI_REPLACE_WARNING = "פתיחת הקישור תחליף את העגלה הקיימת"
RAMI_REPLACES_CART = True
# r3: closed enum for cart `picked[].unit` = the unit of `qty`: kg (sold by weight) | unit (packages)
PICKED_UNITS = ("kg", "unit")
# r4: closed enum for cart `picked[].chosen_by` (CONTRACT v1.6): how the product was chosen
CHOSEN_BY = ("pinned", "substitute", "exact", "auto_first", "default_price", "best_value")
HIGH_MATCH = 0.99    # r3: same threshold as picker._confidence "high" (name match)
# 0026: closed enum for cart `skipped[].reason_code` (CONTRACT v1.2)
SKIP_REASONS = ("not_found", "out_of_stock", "ambiguous", "limit", "low_confidence")

_lock = threading.Lock()


def _now():
    return time.time()


with _lock:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS shopping_web_jobs (job_id TEXT PRIMARY KEY, request_id TEXT, rev INTEGER, "
        "sites TEXT NOT NULL, created INTEGER NOT NULL, eta INTEGER, snapshot_json TEXT, "
        "sh_cart_json TEXT, sh_proposed INTEGER, fresh INTEGER NOT NULL DEFAULT 0)")
    connection.execute("CREATE INDEX IF NOT EXISTS shopping_web_jobs_req ON shopping_web_jobs(request_id)")
    # r1: every Super-Hist proposal ATTEMPT (job, time): per-job and hourly caps survive restarts.
    connection.execute("CREATE TABLE IF NOT EXISTS shopping_web_sh_attempts (job_id TEXT NOT NULL, ts INTEGER NOT NULL)")
    connection.commit()


# --------------------------------------------------------------------------- helpers
def _bad(detail):
    raise HTTPResult(400, {"error": "bad_request", "detail": detail})


def _body(p, allowed):
    p = dict(p or {})
    p.pop("_via", None)
    extra = sorted(set(p) - set(allowed))
    if extra:
        _bad("unknown key(s): " + ", ".join(extra))
    return p


def _enabled():
    if not shopping.enabled():
        raise HTTPResult(503, {"error": "shopping_unavailable", "detail": "GROCERY_LIST_STORE is not json"})


def _read_list():
    try:
        return shopping.store().read()
    except shopping_store.StoreCorrupt as exc:
        raise HTTPResult(503, {"error": "store_corrupt", "detail": str(exc)})


def _row(job_id):
    cur = connection.execute("SELECT job_id,request_id,rev,sites,created,eta,snapshot_json,sh_cart_json,sh_proposed "
                             "FROM shopping_web_jobs WHERE job_id=?", (job_id,))
    r = cur.fetchone()
    if r is None:
        return None
    return dict(zip(("job_id", "request_id", "rev", "sites", "created", "eta", "snapshot_json", "sh_cart_json",
                     "sh_proposed"), r))


def _rows(where, args=()):
    cur = connection.execute(f"SELECT job_id FROM shopping_web_jobs WHERE {where} ORDER BY created DESC, rowid DESC",
                             args)
    return [r[0] for r in cur.fetchall()]


def _run(job_id):
    """(status, error, run row) with the 30-minute stale rule of groceries.cart_status."""
    row = grocery_db.get_run(connection, job_id)
    if row is None:
        web = _row(job_id)
        if web is not None and _now() - web["created"] < QUEUED_GRACE:
            return "queued", None, None          # r1: the job row is written before the runner starts
        return "failed", "run record missing", None
    status, error = row["status"], row["error"]
    if status == "running" and _now() - row["started"] > groceries.STALE_SECONDS:
        status, error = "failed", "run exceeded 30 minutes"
    extra = json.loads(row["extra_json"]) if row.get("extra_json") else {}
    if status == "done" and extra.get("web_error"):
        status, error = "failed", extra["web_error"]
    if status == "done" and "web" not in extra:
        status, error = "failed", "no web result"
    return status, error, dict(row, extra=extra)


# --------------------------------------------------------------------------- result shape (runs in the job thread)
def _usable(line):
    return (line is not None and line.get("price") is not None and line.get("product_id") and line.get("qty")
            and not line.get("to_check") and not line.get("needs_choice") and not line.get("error")
            and line.get("confidence") in ("high", "medium")
            and not any(f in KOSHER_FAIL for f in line.get("flags") or []))


def _cost(line):
    return round(float(line["price"]) * float(line["qty"]), 2)


def _cell(line):
    if line is None or line.get("price") is None or not line.get("product_id") or line.get("error"):
        return {"state": "missing", "note": (line or {}).get("error") or None}
    flags = [str(f) for f in line.get("flags") or []]
    base = {"name": line.get("product_name"), "pack": line.get("pack"), "price": line.get("price"),
            "qty": line.get("qty"), "cost": _cost(line) if line.get("qty") else None,
            "unit_price": round(line["unit_price"], 2) if line.get("unit_price") is not None else None}
    if line.get("needs_choice"):
        return dict(base, state="choice", note="❓ לבחירה — כמה מוצרים מתאימים")
    if not _usable(line):
        note = next((f for f in flags if f in KOSHER_FAIL), None) or "לא בטוח בהתאמה"
        return dict(base, state="review", note=note)
    sub = [f for f in flags if f.startswith(SUBST_PREFIXES)]
    if sub:
        return dict(base, state="substituted", note="; ".join(sub)[:160])
    return dict(base, state="ok", note=None)


def _skip_reason(line):
    """None if the line goes into the cart link, else (reason_code in SKIP_REASONS, Hebrew reason)."""
    if line is None:
        return "not_found", "אין תוצאה לפריט"
    if line.get("error"):
        return "limit", "החיפוש באתר נכשל או הוגבל — לנסות שוב מאוחר יותר"
    if line.get("needs_choice"):
        return "ambiguous", "כמה מוצרים מתאימים — צריך לבחור"
    if not line.get("product_id") or line.get("price") is None:
        if (line.get("stats") or {}).get("not_in_store"):
            return "out_of_stock", "נמצא באתר אך לא זמין בסניף"
        return "not_found", "לא נמצא מוצר מתאים"
    if not line.get("link_code") or not (line.get("link_qty") or line.get("qty")):
        return "not_found", "אין ברקוד או כמות לקישור"
    if not _usable(line):
        flags = line.get("flags") or []
        return "low_confidence", next((f for f in flags if f in KOSHER_FAIL), None) or "לא בטוח בהתאמה"
    return None


def _norm(t):
    return re.sub(r"\s+", " ", str(t or "")).strip()


def _low_confidence(line):
    """r3: true when the line's confidence is "low"/"none", or its name match is below the "high" threshold
    (0.99). Free text is capped at "medium" by design; an exact free-text name match is NOT low confidence."""
    m = line.get("match")
    return line.get("confidence") in ("low", "none") or (m is not None and float(m) < HIGH_MATCH)


def _picked(line, line_id):
    brand = (line.get("brand") or "").strip()
    wanted = [_norm(b) for b in line.get("brand_wanted") or [] if _norm(b)]
    off_brand = bool(wanted) and not any(w in _norm(f"{brand} {line.get('product_name') or ''}") for w in wanted)
    sub_for = line.get("substitute_for") or None                    # r2: same-size equivalent of a missing pin
    subst = off_brand or bool(sub_for) or any(str(f).startswith(SUBST_PREFIXES) for f in line.get("flags") or [])
    return {"line_id": line_id, "text": line.get("input") or line.get("item"), "name": line.get("product_name"),
            "barcode": str(line["link_code"]) if line.get("link_code") else None, "brand": brand or None,
            "size": line.get("pack"), "price_agorot": int(round(float(line["price"]) * 100)),
            "qty": line.get("link_qty", line.get("qty")), "substituted": subst,
            "auto_picked": bool(line.get("auto_picked")),                 # r1 (CONTRACT v1.3)
            "chosen_by": line.get("chosen_by") if line.get("chosen_by") in CHOSEN_BY else "default_price",   # r4
            "alternatives": int(line.get("same_size_alternatives") or 0),  # r5 (CONTRACT v1.7): badge if > 0
            "by_weight": bool(line.get("by_weight")),                     # r3 (CONTRACT v1.5)
            "unit": "kg" if line.get("by_weight") else "unit",
            "low_confidence": _low_confidence(line),
            "substitute_for": ({"product_id": sub_for.get("product_id"), "name": sub_for.get("name"),
                                "barcode": str(sub_for["barcode"]) if sub_for.get("barcode") else None,
                                "size": sub_for.get("size"), "size_source": sub_for.get("size_source")}
                               if sub_for else None)}   # r2 (CONTRACT v1.4), size_source r3


def link_parts(site_lines, line_ids=None):
    """0026: (lines that go into the link, picked[], skipped[]) — every line not linked is listed with a reason."""
    use, picked, skipped = [], [], []
    for i, line in enumerate(site_lines):
        lid = line_ids[i] if line_ids and i < len(line_ids) else None
        why = _skip_reason(line)
        if why is None:
            use.append(line)
            picked.append(_picked(line, lid))
        else:
            skipped.append({"line_id": lid, "text": (line or {}).get("input") or (line or {}).get("item"),
                            "reason_code": why[0], "reason": why[1]})
    return use, picked, skipped


def build_result(r, want, pre_skipped, gate, line_ids=None):
    """weekly() output -> (public result, private cart data). Pure; unit-tested on fixture runs.
    line_ids (0026): the snapshot's list line ids, in line order, for cart picked[] / skipped[]."""
    lines = r.get("lines") or {}
    errors = r.get("site_errors") or {}
    blocked = r.get("blocked") or {}
    n = int(r.get("items") or 0)
    sites = {}
    for s in SITES:
        reason = None
        if s not in want:
            status = "skipped"
        elif s in pre_skipped:
            status, reason = "blocked", pre_skipped[s]
        elif s == "super_hist" and gate.get("status") not in (None, "logged_in"):
            status, reason = GATE_STATUS.get(gate["status"], "error"), gate.get("text")
        elif s in blocked:
            status, reason = "blocked", str(blocked[s])[:160]
        elif s in errors or s not in lines:
            status, reason = "error", str(errors.get(s) or "no result")[:160]
        else:
            status = "ok"
        sites[s] = {"name": NAMES[s], "status": status, "reason": reason}
    ok = [s for s in SITES if sites[s]["status"] == "ok"]
    texts = [None] * n
    for s in ok:
        for i, line in enumerate(lines[s][:n]):
            texts[i] = texts[i] or (line.get("item"), line.get("input"), line.get("qty"))
    items = []
    for i in range(n):
        name, raw, qty = texts[i] or (f"#{i + 1}", None, None)
        per = {}
        for s in ok:
            per[s] = _cell(lines[s][i] if i < len(lines[s]) else None)
        items.append({"item": name, "list_text": raw or name, "qty": qty, "per_site": per})
    usable = {s: [i for i in range(n) if i < len(lines[s]) and _usable(lines[s][i])] for s in ok}
    common = [i for i in range(n) if ok and all(i in usable[s] for s in ok)]
    for s in ok:
        found = usable[s]
        sites[s].update(found=len(found), missing=n - len(found),
                        total=round(sum(_cost(lines[s][i]) for i in found), 2),
                        common_total=round(sum(_cost(lines[s][i]) for i in common), 2))
    cheapest = savings = None
    if len(ok) >= 2 and common:
        lo = min(ok, key=lambda s: (sites[s]["common_total"], SITES.index(s)))
        hi = max(ok, key=lambda s: (sites[s]["common_total"], -SITES.index(s)))
        cheapest = {"site": lo, "common_total": sites[lo]["common_total"]}
        savings = {"vs_most_expensive": round(sites[hi]["common_total"] - sites[lo]["common_total"], 2),
                   "most_expensive": hi}
    for s in SITES:
        st = sites[s]
        if st["status"] != "ok":
            st.update(found=None, missing=None, total=None, common_total=None, delta_vs_cheapest=None)
        else:
            st["delta_vs_cheapest"] = (round(st["common_total"] - cheapest["common_total"], 2) if cheapest else None)
        st["cart"] = {"kind": "approval" if s == "super_hist" else "link",
                      "available": st["status"] == "ok" and bool(usable.get(s))}
        if s == "rami_levy":
            st["cart"]["replaces_cart"] = RAMI_REPLACES_CART   # r6: Ben's report 2026-10-27
        elif s == "shufersal":
            st["cart"]["replaces_cart"] = False
    differs, missing, substituted, review = [], [], [], []
    for it in items:
        packs = {s: c.get("pack") for s, c in it["per_site"].items() if c["state"] != "missing" and c.get("pack")}
        if len(set(packs.values())) > 1:
            differs.append({"item": it["item"], "packs": packs})
        gone = [s for s, c in it["per_site"].items() if c["state"] == "missing"]
        if gone:
            missing.append({"item": it["item"], "sites": gone})
        for s, c in it["per_site"].items():
            if c["state"] == "substituted":
                substituted.append({"item": it["item"], "site": s, "got": c.get("name"), "note": c.get("note")})
            elif c["state"] in ("review", "choice"):
                review.append({"item": it["item"], "site": s, "reason": c.get("note")})
    res = r.get("result") or {}
    sh, other = res.get("super_hist") or {}, res.get("other") or None
    recommended = {
        "super_hist": ({"lines": len(sh.get("lines") or []), "total": sh.get("total")}
                       if sites["super_hist"]["status"] == "ok" and sh.get("lines") else None),
        "other": ({"site": other["site"], "lines": len(other.get("lines") or []), "items_total": other.get("items_total"),
                   "fee": other.get("fee"), "final": other.get("final")} if other and other.get("lines") else None)}
    result = {"sites": sites, "common_items": len(common), "cheapest": cheapest, "savings": savings,
              "recommended": recommended, "items": items, "differs": differs, "missing": missing,
              "substituted": substituted, "review": review}
    carts = {}
    from grocery import links as L
    for s in LINK_SITES:
        if s in ok:
            use, picked, skipped = link_parts(lines[s][:n] if n else lines[s], line_ids)
            urls, miss = L.site_urls(s, use, "רשימת קניות")
            carts[s] = {"all": {"urls": urls, "not_in_link": [x["text"] for x in skipped] + miss,
                                "items_in_link": len(use) - len(miss), "picked": picked, "skipped": skipped}}
            if s == "rami_levy":
                from grocery.sites import rami_levy as RL
                carts[s]["all"]["store"], carts[s]["all"]["store_source"] = RL.store_config()
            if other and other.get("site") == s and (r.get("urls") or {}).get(s):
                rem = len(other.get("lines") or [])
                carts[s]["remainder"] = {"urls": r["urls"][s], "not_in_link": [], "items_in_link": rem}
    if "super_hist" in ok and sh.get("lines"):
        carts["super_hist"] = [{"product_id": x["product_id"], "quantity": x["qty"], "name": x["name"],
                                "price": x["price"], "weighted": x["by_weight"], "item": x["item"]} for x in sh["lines"]]
    return result, carts


def _approvals():
    from . import approvals
    return approvals


def _sh_gate():
    """The check-only Super-Hist gate (never logs in). Offline fixture runs never touch the site (tests patch this)."""
    if groceries.FIXTURES:
        return None
    from . import super_hist
    return super_hist.grocery_gate_check


# --------------------------------------------------------------------------- job view
def _sh_cart(row, extra):
    if not row["sh_cart_json"]:
        return None
    c = json.loads(row["sh_cart_json"])
    if c.get("status") == "pending_approval" and c.get("approval_id"):
        a = _approvals().get(c["approval_id"]).get("status")
        state = APPROVAL_STATE.get(a)
        if a == "executed" or a in ("running", "failed"):
            done = extra.get("super_hist_cart_result") or {}
            state = done.get("status") or state or "running"
            if done:
                c.update(written=len(done.get("written") or []), failed=len(done.get("failed") or []))
        c["status"] = state or "pending_approval"
    return c


def job_view(job_id):
    row = _row(job_id)
    if row is None:
        return None
    status, error, run = _run(job_id)
    extra = (run or {}).get("extra") or {}
    snap = json.loads(row["snapshot_json"] or "{}")
    now = int(_now())
    finished = (run or {}).get("finished")
    created = row["created"]
    out = {"job_id": job_id, "status": status, "error": error, "created_at": created,
           "finished_at": finished if status not in ("running", "queued") else None,
           "elapsed_seconds": (finished or now) - created if status not in ("running", "queued") else now - created,
           "eta_seconds": max(0, (row["eta"] or 0) - (now - created)) if status in ("running", "queued") else 0,
           "retry_after": RETRY_AFTER if status in ("running", "queued") else None,
           "sites_requested": row["sites"].split(","),
           "snapshot": {"rev": row["rev"], "count": len(snap.get("items") or []), "items": snap.get("items") or []},
           "result": extra.get("web") if status == "done" else None,
           "super_hist_cart": _sh_cart(row, extra)}
    return out


# --------------------------------------------------------------------------- routes
def _sites(p):
    raw = p.get("sites", list(SITES))
    if not isinstance(raw, list) or not raw or len(raw) > len(SITES):
        _bad("sites must be a non-empty array of super_hist / rami_levy / shufersal")
    for s in raw:
        if not isinstance(s, str) or s not in SITES:
            _bad(f"unknown site: {str(s)[:40]}")
    if len(set(raw)) != len(raw):
        _bad("duplicate site")
    return [s for s in SITES if s in raw]


def compare(p, _q):
    _enabled()
    p = _body(p, ("sites", "base_rev", "request_id", "fresh"))
    sites = _sites(p)
    base_rev = p.get("base_rev")
    if base_rev is not None and (isinstance(base_rev, bool) or not isinstance(base_rev, int) or base_rev < 0):
        _bad("base_rev must be a non-negative integer")
    rid = p.get("request_id")
    if rid is not None and (not isinstance(rid, str) or not REQUEST_ID_RE.fullmatch(rid)):
        _bad("request_id must match [A-Za-z0-9_-]{8,64}")
    fresh = p.get("fresh", False)
    if not isinstance(fresh, bool):
        _bad("fresh must be true or false")
    key = ",".join(sites)
    with _lock:
        now = _now()
        if rid:
            hit = connection.execute("SELECT job_id, sites, fresh FROM shopping_web_jobs WHERE request_id=? AND created>? "
                                     "ORDER BY created DESC LIMIT 1", (rid, int(now - REQUEST_ID_TTL))).fetchone()
            if hit:
                if hit[1] != key or bool(hit[2]) != fresh:
                    # r1 (s7): the same request_id with another body is a client bug, not a retry
                    raise HTTPResult(409, {"error": "request_id_mismatch", "job_id": hit[0]})
                return {"created": False, "reused": "request_id", "job": job_view(hit[0])}
        st = _read_list()
        if base_rev is not None and base_rev != st["rev"]:
            raise HTTPResult(409, {"error": "list_changed", "rev": st["rev"]})
        for jid in _rows("rev=? AND sites=?", (st["rev"], key))[:1]:
            view = job_view(jid)
            if view["status"] in ("running", "queued"):
                return {"created": False, "reused": "running", "job": view}
            if (view["status"] == "done" and not fresh and view["finished_at"]
                    and now - view["finished_at"] < RECENT_SECONDS):
                return {"created": False, "reused": "recent", "job": view}
        if not shopping_store.open_items(st):
            raise HTTPResult(422, {"error": "list_empty"})
        if groceries._run_lock.locked():
            busy = groceries.running_run_id()
            raise HTTPResult(409, {"error": "job_running", "job_id": busy if busy and _row(busy) else None,
                                   "retry_after": RETRY_AFTER})
        recent = connection.execute("SELECT COUNT(*), MAX(created) FROM shopping_web_jobs WHERE created>?",
                                    (int(now - 3600),)).fetchone()
        wait = 0
        if recent[1] is not None and now - recent[1] < MIN_GAP:
            wait = MIN_GAP - (now - recent[1])
        if recent[0] >= HOURLY_CAP:
            oldest = connection.execute("SELECT created FROM shopping_web_jobs WHERE created>? ORDER BY created "
                                        "LIMIT 1 OFFSET ?", (int(now - 3600), recent[0] - HOURLY_CAP)).fetchone()
            wait = max(wait, oldest[0] + 3600 - now)
        if wait > 0:
            raise HTTPResult(429, {"error": "rate_limited", "retry_after": max(1, int(wait + 0.999))})
        snap = {}

        def snapshot():
            s2 = _read_list()
            entries = [{"text": e["text"], "item": e["item"], "qty": e.get("qty"), "qty_unit": e.get("unit"),
                        "known": bool(e.get("known"))} for e in shopping_store.open_items(s2)]
            snap.update(rev=s2["rev"], items=[{"id": e["id"], "text": e["text"], "qty": e.get("qty"),
                                               "unit": e.get("unit")} for e in shopping_store.open_items(s2)])
            return entries, snap

        gate_box = {}
        gate = _sh_gate()

        def gate_fn():
            out = gate() or {}
            gate_box.update(status=out.get("status"), text=out.get("text"))
            return out

        def shape(r, skipped):
            pre = {s: w for s, w in skipped.items() if s in sites}   # 24 h breaker (not-selected = "skipped")
            result, carts = build_result(r, sites, pre, gate_box,
                                         line_ids=[e.get("id") for e in snap.get("items") or []])
            return {"web": result, "web_carts": carts}

        def register(ident, eta):
            # r1 (s8): the job row is written BEFORE the runner row and the thread: rate limit / status / verify
            # always see it; if this INSERT fails nothing has started.
            connection.execute("INSERT INTO shopping_web_jobs(job_id,request_id,rev,sites,created,eta,snapshot_json,"
                               "fresh) VALUES (?,?,?,?,?,?,?,?)", (ident, rid, snap.get("rev"), key, int(now), eta,
                                                                    json.dumps(snap, ensure_ascii=False), int(fresh)))
            connection.commit()

        try:
            out = groceries.start_web_compare(sites, snapshot, gate_fn if gate else None, shape, register=register)
        except groceries.RunnerBusy:
            raise HTTPResult(409, {"error": "job_running", "job_id": None, "retry_after": RETRY_AFTER})
        if not out["run_id"]:
            raise HTTPResult(422, {"error": "list_empty"})
        raise HTTPResult(202, {"created": True, "job": job_view(out["run_id"])})


def compare_status(_p, q):
    _enabled()
    q = q or {}
    jid = (q.get("job_id") or [None])[0] if isinstance(q.get("job_id"), list) else q.get("job_id")
    if jid in (None, ""):
        latest = _rows("1=1")[:1]
        if not latest:
            raise HTTPResult(404, {"error": "unknown_job"})
        jid = latest[0]
    if not isinstance(jid, str) or not JOB_ID_RE.fullmatch(jid):
        _bad("job_id must be 12 hex characters")
    view = job_view(jid)
    if view is None:
        raise HTTPResult(404, {"error": "unknown_job"})
    return {"job": view}


def cart(p, _q):
    _enabled()
    p = _body(p, ("job_id", "site", "scope"))
    jid, site, scope = p.get("job_id"), p.get("site"), p.get("scope", "all")
    if not isinstance(jid, str) or not JOB_ID_RE.fullmatch(jid):
        _bad("job_id must be 12 hex characters")
    if site not in SITES:
        _bad("site must be super_hist, rami_levy or shufersal")
    if scope not in ("all", "remainder") or (scope == "remainder" and site == "super_hist"):
        _bad("scope must be all or remainder (remainder: rami_levy / shufersal only)")
    with _lock:
        row = _row(jid)
        if row is None:
            raise HTTPResult(404, {"error": "unknown_job"})
        status, _error, run = _run(jid)
        if status != "done":
            raise HTTPResult(409, {"error": "job_not_done", "status": status})
        extra = run["extra"]
        site_st = ((extra.get("web") or {}).get("sites") or {}).get(site) or {}
        carts = extra.get("web_carts") or {}
        if site in LINK_SITES:
            c = (carts.get(site) or {}).get(scope)
            if site_st.get("status") != "ok" or not c or not c["urls"]:
                raise HTTPResult(409, {"error": "site_unavailable", "site": site})
            out = {"site": site, "kind": "link", "scope": scope, "urls": c["urls"], "parts": len(c["urls"]),
                   "items_in_link": c["items_in_link"], "not_in_link": c["not_in_link"],
                   "replaces_cart": RAMI_REPLACES_CART if site == "rami_levy" else False,   # r6
                   "note": (RAMI_REPLACE_WARNING if site == "rami_levy"
                            else "נפתחת רשימה מסומנת; לוחצים \"הוסף לסל\" פעם אחת (מתווסף לעגלה הקיימת)"),
                   # 0026 (CONTRACT v1.2, additive): exact chosen products + every excluded line with a reason
                   "picked": c.get("picked") or [], "skipped": c.get("skipped") or []}
            if site == "rami_levy":
                out.update(warning_code=WARNING_REPLACES, warning=RAMI_REPLACE_WARNING,
                           store=c.get("store"), store_source=c.get("store_source"))
            return out
        cand = carts.get("super_hist")
        if site_st.get("status") != "ok" or not cand:
            raise HTTPResult(409, {"error": "site_unavailable", "site": site})
        current = _sh_cart(row, extra)
        if current and current.get("status") in OPEN_CART:
            return {"site": site, "kind": "approval", "created": False, **current}
        now = _now()
        if row["sh_proposed"] and now - row["sh_proposed"] < SH_PROPOSE_GAP:
            raise HTTPResult(429, {"error": "rate_limited",
                                   "retry_after": max(1, int(SH_PROPOSE_GAP - (now - row["sh_proposed"]) + 0.999))})
        # r1 (s5): at most SH_PER_JOB attempts per job and SH_HOURLY_CAP per rolling hour (all jobs); 429 beyond.
        per_job = connection.execute("SELECT COUNT(*) FROM shopping_web_sh_attempts WHERE job_id=?", (jid,)).fetchone()[0]
        if per_job >= SH_PER_JOB:
            raise HTTPResult(429, {"error": "proposal_cap", "detail": "הגעת למספר ההצעות המרבי להשוואה הזו; "
                                   "אפשר להריץ השוואה חדשה", "retry_after": None})
        hour = connection.execute("SELECT ts FROM shopping_web_sh_attempts WHERE ts>? ORDER BY ts",
                                  (int(now - 3600),)).fetchall()
        if len(hour) >= SH_HOURLY_CAP:
            wait = hour[len(hour) - SH_HOURLY_CAP][0] + 3600 - now
            raise HTTPResult(429, {"error": "rate_limited", "retry_after": max(1, int(wait + 0.999))})
        # Reserve the slot (a second tap within SH_PROPOSE_GAP -> 429, never a second card), then propose OUTSIDE
        # the lock: propose_batch reads the Super-Hist cart (paced site requests) and must not block compare calls.
        connection.execute("UPDATE shopping_web_jobs SET sh_proposed=? WHERE job_id=?", (int(now), jid))
        connection.execute("INSERT INTO shopping_web_sh_attempts(job_id, ts) VALUES (?,?)", (jid, int(now)))
        connection.commit()
    from . import super_hist
    out = super_hist.propose_batch(cand, run_id=jid) or {}
    st = out.get("status")
    with _lock:
        if st == "login_required":
            raise HTTPResult(409, {"error": "login_required", "detail": "לא מחובר לסופר החברתי; אפשר להתחבר דרך הצ'אט"})
        if st == "site_blocked":
            raise HTTPResult(503, {"error": "site_blocked", "detail": str(out.get("text") or "")[:200]})
        if st not in ("pending_approval", "no_changes"):
            raise HTTPResult(503, {"error": "site_error", "status": st, "detail": str(out.get("text") or "")[:200]})
        keep = {"status": st, "approval_id": out.get("approval_id"), "headline": out.get("headline"),
                "expected_total": out.get("expected_total"), "changes": len(out.get("changes") or []),
                "skipped": [{"name": x.get("name"), "reason": x.get("reason")} for x in out.get("skipped") or []],
                "cart_url": out.get("cart_url") or super_hist.CART_URL, "updated_at": int(now)}
        connection.execute("UPDATE shopping_web_jobs SET sh_cart_json=? WHERE job_id=?",
                           (json.dumps(keep, ensure_ascii=False), jid))
        connection.commit()
        body = {"site": site, "kind": "approval", "created": st == "pending_approval", **keep}
        raise HTTPResult(202 if st == "pending_approval" else 200, body)


# --------------------------------------------------------------------------- 0025: web-origin approvals (TG mirror)
WEB_ORIGIN_PATH = "/v1/approvals/web-origin"
WEB_ORIGIN_MAX = 20
APPROVAL_ID_RE = re.compile(r"[0-9a-f]{18}")
APPROVAL_TTL = 900           # approvals.TTL_SECONDS (read here without importing approvals: tests stub that module)


def web_origin_ids():
    """0025: ids of the approvals POST /v1/shopping/cart created (origin = web; recorded in shopping_web_jobs) that are
    still PENDING, of action super_hist_cart_batch and inside the TTL; oldest first, at most WEB_ORIGIN_MAX. Ids only:
    no payload, no summary (the mirror reads the summary through GET /v1/approvals/<id>, as for every card)."""
    now = int(_now())
    with _lock:
        rows = connection.execute("SELECT sh_cart_json FROM shopping_web_jobs WHERE sh_cart_json IS NOT NULL AND created>?",
                                  (now - REQUEST_ID_TTL,)).fetchall()
        cand = set()
        for (raw,) in rows:
            try:
                ident = (json.loads(raw) or {}).get("approval_id")
            except ValueError:
                continue
            if isinstance(ident, str) and APPROVAL_ID_RE.fullmatch(ident):
                cand.add(ident)
        if not cand:
            return {"ids": [], "ttl_seconds": APPROVAL_TTL}
        marks = ",".join("?" * len(cand))
        ids = [r[0] for r in connection.execute(
            f"SELECT id FROM approvals WHERE id IN ({marks}) AND action='super_hist_cart_batch' AND status='pending' "
            f"AND created>? ORDER BY created, id LIMIT ?", (*sorted(cand), now - APPROVAL_TTL, WEB_ORIGIN_MAX))]
    return {"ids": ids, "ttl_seconds": APPROVAL_TTL}


ROUTES = (
    ("POST", "/v1/shopping/compare", compare),
    ("GET", "/v1/shopping/compare-status", compare_status),
    ("POST", "/v1/shopping/cart", cart),
)
# The ONLY extra routes the narrow callback token may reach for 0024 (exact method + path).
CALLBACK_ROUTES = frozenset((m, path) for m, path, _ in ROUTES)


def register_routes(router):
    for method, path, fn in ROUTES:
        (router.get if method == "GET" else router.post)(path, fn)
