"""shabbat-r1: the Friday task list (fixed template + one instance per Friday) and the Friday 09:00 / «שבת שלום» scheduler.

Ben (relayed 11.11): the list lives on the home screen above «שירותים»; template edited occasionally; a fresh per-Friday instance
(Asia/Jerusalem) that resets every Friday. Hiding is UI-only (no hide endpoint): CC returns the list + the candle-lighting time.
All done -> «שבת שלום» web push to Ben and Partner; Fridays 09:00 -> the times message as web push. Both via shabbat_notify (gated,
push-r1.5 dependency). NO Telegram anywhere.
Faces: JSON for the web (/v1/shabbat/*, exact paths, reachable with the narrow callback token via the kit, like /v1/shopping/*),
Hebrew one-liners for the Hermes MCP tools (/v1/shabbat/hermes/*, full token only).
"""

import datetime as dt
import json
import os
import re
import sys
import threading
import time
import unicodedata
from pathlib import Path

from . import hebcal, jewish_cal, shabbat_notify
from . import shabbat_store as sst
from .router import HTTPResult

DATA_DIR = Path("/data/shabbat")
MAX_TEXT = 60
MAX_ITEMS = 30
ANNOUNCE_GRACE_S = 10          # הידור §5: «ביטול» in the snackbar swallows an accidental last tap; after that the announce is sticky
TIMES_AT = dt.time(9, 0)       # Ben 10.11 09:28: 09:00
TIMES_LATE_S = 30 * 60         # no catch-up: CC down at 09:00 and back after 09:30 = that day's message is skipped (logged)
TIMES_WAIT_HA_S = 20 * 60      # HA not answering at 09:00: wait up to 09:20 for real times, then send what there is
TICK_S = 5
USER_RX = re.compile(r"u_[0-9a-f]{12}")

_cfg = {"store": None}
_state = {"thread": None, "stop": None}


def log(*a):
    print("[shabbat]", *a, file=sys.stderr, flush=True)


def configure(store):
    _cfg["store"] = store


def store():
    if _cfg["store"] is None:
        raise RuntimeError("shabbat store not configured")
    return _cfg["store"]


def setup(data_dir=None, gid=None):
    d = Path(data_dir) if data_dir else DATA_DIR
    jewish_cal.configure(d)
    s = sst.Store(d / "shabbat.json", gid=gid)
    try:
        s.read()
        log("store: json (%s)" % s.path.name)
    except sst.StoreCorrupt as exc:
        log("store REFUSING writes:", exc)
    except OSError as exc:            # read-only / missing data dir: feature off (503 + no scheduler), CC itself keeps running
        configure(None)
        log("store unavailable, shabbat off:", type(exc).__name__)
        return None
    configure(s)
    return s


def today(now=None):
    return jewish_cal.today_il(now)


def _now_iso(now=None):
    return jewish_cal.iso(now or jewish_cal.now_il())


def new_id():
    return "t_" + os.urandom(6).hex()


def clean_text(s):
    s = unicodedata.normalize("NFC", str(s or ""))
    s = "".join(ch for ch in s if unicodedata.category(ch)[0] != "C")
    return " ".join(s.split())


# ---------------------------------------------------------------------- pure helpers on a state dict
def ensure_instance(st, d, rev):
    """Friday + no instance for today -> archive the old one, copy the template. -> True if created."""
    if d.weekday() != 4:
        return False
    inst = st.get("instance")
    if inst and inst.get("date") == d.isoformat():
        return False
    if inst:
        st["archive"].append({k: inst.get(k) for k in ("date", "items", "announced", "announced_at")})
    st["instance"] = {"date": d.isoformat(), "created_rev": rev, "template_rev": st["template_rev"],
                      "items": [{"id": t["id"], "text": t["text"], "done": False, "done_at": None, "done_by": None, "rev": rev}
                                for t in st["template"]],
                      "announced": False, "announced_at": None, "announced_ts": None, "shalom": None}
    return True


def current(st, d):
    inst = st.get("instance")
    return inst if inst and inst.get("date") == d.isoformat() else None


def sync_today(st, d, rev, now_ts):
    """v0.4 (Ben 5.12.2026: «שהעורך והבית יהיו תמיד זהים»): a template change also updates TODAY's Friday instance.
    Order = template order; an item whose id survives keeps done/done_at/done_by/rev (a rename changes only its text); a new
    template item is appended unchecked (rev=rev); an item removed from the template leaves today's list EVEN IF IT WAS CHECKED
    (Ben 5.12: «להוריד אותו גם מרשימת היום»). No instance today (Sat-Thu) -> nothing. -> True if the instance changed.
    Never ANNOUNCES («שבת שלום»): removing the last open item is not «הכל מוכן»; the next check decides. An edit that reopens an
    announced list within ANNOUNCE_GRACE_S (before «שבת שלום» was claimed) un-announces it, the same rule as an uncheck."""
    inst = current(st, d)
    if inst is None:
        return False
    old = {e["id"]: e for e in inst["items"]}
    items = []
    for t in st["template"]:
        e = old.get(t["id"])
        items.append({**e, "text": t["text"]} if e else
                     {"id": t["id"], "text": t["text"], "done": False, "done_at": None, "done_by": None, "rev": rev})
    changed = items != inst["items"]
    inst["items"], inst["template_rev"] = items, st["template_rev"]
    if (changed and inst["announced"] and not all(x["done"] for x in items) and inst.get("shalom") is None
            and now_ts - float(inst.get("announced_ts") or 0) < ANNOUNCE_GRACE_S):
        inst["announced"], inst["announced_at"], inst["announced_ts"] = False, None, None
    return changed


def _done_by_pub(db, user):
    """v0.3 (Ben, Q2): no names next to a checked item -> only who-kind and whether it was ME (no display-name map, no name key)."""
    if not isinstance(db, dict):
        return None
    u = db.get("user")
    return {"kind": db.get("kind") or "web", "me": bool(user and u == user)}


def payload(st, d, user=None, cal=None):
    inst = current(st, d)
    items = []
    if inst:
        items = [{"id": e["id"], "text": e["text"], "done": bool(e["done"]), "done_at": e.get("done_at"),
                  "done_by": _done_by_pub(e.get("done_by"), user)} for e in inst["items"]]
    c, src, issur = None, None, None
    if d.weekday() == 4:
        if cal is None:
            ok, vals, _ = jewish_cal.ha_values()
            cal = (ok, vals)
        ok, vals = cal
        c, src = jewish_cal.candle_lighting(d, vals, ok)
        issur = (vals.get("issur_melacha") if ok else None)
        if issur is None:
            issur = hebcal.is_yomtov(d)
    return {"rev": st["rev"], "today": d.isoformat(), "is_friday": d.weekday() == 4,
            "instance": None if not inst else {"date": inst["date"], "announced": bool(inst["announced"]),
                                                "announced_at": inst.get("announced_at"), "items": items},
            "counts": {"done": sum(1 for e in items if e["done"]), "total": len(items)},
            "template": [{"id": t["id"], "text": t["text"]} for t in st["template"]], "template_rev": st["template_rev"],
            "candle_lighting": jewish_cal.iso(c), "candle_lighting_hm": jewish_cal.hm(c), "candle_lighting_source": src,
            "issur_melacha": issur, "template_applies_today": True}   # v0.4: a template save also updates today's list


def _set_done(inst, item_id, done, actor, rev, base_rev, now_ts):
    """-> (changed, announced_now, item). Raises HTTPResult 404 / 409."""
    e = next((x for x in inst["items"] if x["id"] == item_id), None)
    if e is None:
        raise _Problem(404, "not_found")
    if base_rev is not None and e.get("rev", 0) > base_rev:
        raise _Problem(409, "conflict", kind="changed", id=item_id)
    if bool(e["done"]) == done:
        return False, False, e
    e["done"], e["rev"] = done, rev
    e["done_at"] = _now_iso() if done else None
    e["done_by"] = actor if done else None
    announced_now = False
    if done and not inst["announced"] and all(x["done"] for x in inst["items"]):
        inst["announced"], inst["announced_at"], inst["announced_ts"] = True, _now_iso(), now_ts
        announced_now = True
    elif (not done and inst["announced"] and inst.get("shalom") is None
          and now_ts - float(inst.get("announced_ts") or 0) < ANNOUNCE_GRACE_S):
        inst["announced"], inst["announced_at"], inst["announced_ts"] = False, None, None   # undo within the grace: never announced
    return True, announced_now, e


class _Problem(Exception):
    def __init__(self, status, error, **conflict):
        super().__init__(error)
        self.status, self.error, self.conflict = status, error, conflict


def _template_from(items, old):
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise HTTPResult(400, {"error": "bad_request", "detail": f"items: a list of at most {MAX_ITEMS}"})
    known = {t["id"]: t for t in old}
    out, seen = [], set()
    for it in items:
        if isinstance(it, str):
            it = {"text": it}
        if not isinstance(it, dict) or set(it) - {"id", "text"}:
            raise HTTPResult(400, {"error": "bad_request", "detail": "item: {id?, text}"})
        text = clean_text(it.get("text"))
        if not 1 <= len(text) <= MAX_TEXT:
            raise HTTPResult(400, {"error": "bad_request", "detail": f"text: 1..{MAX_TEXT} characters"})
        if text in seen:
            raise HTTPResult(400, {"error": "bad_request", "detail": "duplicate item"})
        seen.add(text)
        iid = it.get("id")
        iid = iid if isinstance(iid, str) and iid in known and iid not in {x["id"] for x in out} else new_id()
        out.append({"id": iid, "text": text})
    return out


# ---------------------------------------------------------------------- web JSON face (/v1/shabbat/*)
def _actor(p):
    if p.get("_via") == "web":
        u = p.get("_user")
        return {"kind": "web", "user": u if isinstance(u, str) and USER_RX.fullmatch(u) else None}
    return {"kind": "hermes", "user": None}


def _base_rev(p):
    v = p.get("base_rev")
    if v is None or v == "":
        return None
    if isinstance(v, bool) or not isinstance(v, int):
        raise HTTPResult(400, {"error": "bad_request", "detail": "base_rev must be an integer"})
    return v


def _wrap(fn):
    def handler(p, q):
        if _cfg["store"] is None:
            raise HTTPResult(503, {"error": "shabbat_unavailable"})
        with jewish_cal.deadline():   # r1b N2: all HA reads of this request share one ~6 s deadline (kit timeout 8 s)
            try:
                return fn(p or {}, q)
            except _Problem as exc:
                # r1b N3: the instance fn created was rolled back with the error -> build the list from a store that HAS today's
                # instance (first touch on a Friday), so the error body never shows instance=null.
                try:
                    d = today()
                    body = {"error": exc.error, "list": payload(_ensure_today(d), d, (p or {}).get("_user"))}
                except sst.StoreCorrupt as exc2:
                    raise HTTPResult(503, {"error": "store_corrupt", "detail": str(exc2)}) from None
                if exc.conflict:
                    body["conflict"] = exc.conflict
                raise HTTPResult(exc.status, body) from None
            except sst.StoreCorrupt as exc:
                raise HTTPResult(503, {"error": "store_corrupt", "detail": str(exc)}) from None
    return handler


def _ensure_today(d):
    st, _ = store().mutate(lambda st, rev: (ensure_instance(st, d, rev), None))
    return st


def w_list(p, _q):
    d = today()
    return payload(_ensure_today(d), d, p.get("_user"))


def _w_set(done):
    def h(p, _q):
        item_id = str(p.get("id") or "").strip()
        if not item_id:
            raise HTTPResult(400, {"error": "bad_request", "detail": "id is required"})
        base, actor, d = _base_rev(p), _actor(p), today()
        ts = time.time()

        def fn(st, rev):
            created = ensure_instance(st, d, rev)
            inst = current(st, d)
            if inst is None:
                raise _Problem(409, "not_friday")
            ch, ann, _e = _set_done(inst, item_id, done, actor, rev, base, ts)
            return ch or created, ann
        st, announced_now = store().mutate(fn)
        out = {"ok": True, "rev": st["rev"], "list": payload(st, d, p.get("_user"))}
        if done:
            out["announced_now"] = bool(announced_now)
        return out
    return h


def w_template_save(p, _q):
    base, d, ts = _base_rev(p), today(), time.time()
    if base is None:
        raise HTTPResult(400, {"error": "bad_request", "detail": "base_rev is required"})

    def fn(st, rev):
        created = ensure_instance(st, d, rev)
        if base != st["template_rev"]:
            raise _Problem(409, "conflict", kind="template")
        new = _template_from(p.get("items"), st["template"])
        if new == st["template"]:
            return sync_today(st, today(), rev, ts) or created, False   # v0.4: a no-op save also heals a stale list
        st["template"], st["template_rev"] = new, st["template_rev"] + 1
        sync_today(st, today(), rev, ts)   # v0.4: today's Friday list follows the template (today() under the lock: a save
        #                                    begun Thu 23:59:59 that commits after Friday's instance was made still reaches it)
        return True, True
    st, _ = store().mutate(fn)
    return {"ok": True, "rev": st["rev"], "list": payload(st, d, p.get("_user"))}


ROUTES = (
    ("GET", "/v1/shabbat/tasks", w_list),
    ("POST", "/v1/shabbat/tasks/check", _w_set(True)),
    ("POST", "/v1/shabbat/tasks/uncheck", _w_set(False)),
    ("POST", "/v1/shabbat/template/save", w_template_save),
)
CALLBACK_ROUTES = frozenset((m, path) for m, path, _ in ROUTES)


# ---------------------------------------------------------------------- Hermes text face (/v1/shabbat/hermes/*, full token only)
def _find(items, query):
    s = clean_text(query)
    if not s:
        return None, []
    by = next((e for e in items if e["id"] == s), None)
    if by:
        return by, []
    if s.isdigit():
        i = int(s) - 1
        return (items[i] if 0 <= i < len(items) else None), []
    exact = [e for e in items if e["text"] == s]
    if len(exact) == 1:
        return exact[0], []
    sub = [e for e in items if s in e["text"] or e["text"] in s]
    if len(sub) == 1:
        return sub[0], []
    return None, exact or sub


def _line(st, d):
    inst = current(st, d)
    if inst is None:
        return None
    done = sum(1 for e in inst["items"] if e["done"])
    return f"סומנו {done} מתוך {len(inst['items'])}"


def t_view(_p=None, _q=None):
    d = today()
    st = _ensure_today(d)
    tpl = " · ".join(f"{i}. {t['text']}" for i, t in enumerate(st["template"], 1)) or "ריקה"
    inst = current(st, d)
    if inst is None:
        return {"text": f"רשימת המטלות מופיעה רק בשישי. התבנית ({len(st['template'])}): {tpl}"}
    if not inst["items"]:
        return {"text": "התבנית ריקה, אין מטלות לשישי הזה. אפשר להוסיף: shabbat_template_edit action=add"}
    rows = " · ".join(f"{i}. {'✓ ' if e['done'] else ''}{e['text']}" for i, e in enumerate(inst["items"], 1))
    c, _src = jewish_cal.candle_lighting(d)
    return {"text": f"מטלות לשישי ({_line(st, d)}): {rows}" + (f" · הדלקת נרות {jewish_cal.hm(c)}" if c else "")}


def _t_set(done):
    def h(p, _q):
        query, d, ts = p.get("item"), today(), time.time()
        hint = {}

        def fn(st, rev):
            created = ensure_instance(st, d, rev)
            inst = current(st, d)
            if inst is None:
                hint["not_friday"] = True
                return created, None
            e, amb = _find(inst["items"], query)
            if e is None:
                hint["amb"] = amb
                return created, None
            ch, ann, e = _set_done(inst, e["id"], done, {"kind": "hermes", "user": None}, rev, None, ts)
            hint["changed"], hint["announced"] = ch, ann
            return ch or created, e
        st, e = store().mutate(fn)
        if hint.get("not_friday"):
            return {"text": "רשימת המטלות פעילה רק בשישי"}
        if e is None:
            if hint.get("amb"):
                return {"text": "יש כמה התאמות: " + " · ".join(x["text"] for x in hint["amb"][:5]) + " — איזו?"}
            return {"text": f"לא נמצאה ברשימה: {clean_text(query)}"}
        if not hint.get("changed"):
            return {"text": ("כבר מסומן: " if done else "כבר לא מסומן: ") + e["text"]}
        text = ("✓ סימנתי " if done else "↩️ ביטלתי את הסימון של ") + e["text"] + f". {_line(st, d)}."
        if hint.get("announced"):
            text += " 🎉 הכל מוכן לשבת. שבת שלום!"
        return {"text": text}
    return h


def t_template(p, _q):
    action, d, ts = p.get("action"), today(), time.time()
    item, new_text, pos = p.get("item") or "", clean_text(p.get("new_text")), p.get("position") or 0
    if action not in ("add", "remove", "rename", "move"):
        raise HTTPResult(400, {"error": "bad_request", "detail": "action: add | remove | rename | move"})
    msg = {}

    def fn(st, rev):
        created = ensure_instance(st, d, rev)
        tpl = [dict(t) for t in st["template"]]
        if action == "add":
            text = clean_text(item)
            if not 1 <= len(text) <= MAX_TEXT:
                msg["t"] = f"טקסט של 1 עד {MAX_TEXT} תווים"
                return created, None
            if any(t["text"] == text for t in tpl):
                msg["t"] = f"כבר בתבנית: {text}"
                return created, None
            if len(tpl) >= MAX_ITEMS:
                msg["t"] = f"התבנית מלאה ({MAX_ITEMS})"
                return created, None
            tpl.append({"id": new_id(), "text": text})
            msg["t"] = f"נוסף לתבנית: {text}"
        else:
            e, amb = _find(tpl, item)
            if e is None:
                msg["t"] = ("יש כמה התאמות: " + " · ".join(x["text"] for x in amb[:5])) if amb else f"לא נמצא בתבנית: {clean_text(item)}"
                return created, None
            if action == "remove":
                tpl = [t for t in tpl if t["id"] != e["id"]]
                msg["t"] = f"הוסר מהתבנית: {e['text']}"
            elif action == "rename":
                if not 1 <= len(new_text) <= MAX_TEXT or any(t["text"] == new_text for t in tpl if t["id"] != e["id"]):
                    msg["t"] = "שם חדש לא תקין או כפול"
                    return created, None
                e["text"] = new_text
                msg["t"] = f"שונה בתבנית: {new_text}"
            else:
                try:
                    i = int(pos)
                except (TypeError, ValueError):
                    i = 0
                if not 1 <= i <= len(tpl):
                    msg["t"] = f"מקום 1 עד {len(tpl)}"
                    return created, None
                tpl = [t for t in tpl if t["id"] != e["id"]]
                tpl.insert(i - 1, e)
                msg["t"] = f"{e['text']}: מקום {i} מתוך {len(tpl)}"
        st["template"], st["template_rev"] = tpl, st["template_rev"] + 1
        sync_today(st, today(), rev, ts)                          # v0.4: today's Friday list follows the template
        return True, True
    store().mutate(fn)
    return {"text": msg["t"]}


HERMES_ROUTES = (
    ("POST", "/v1/shabbat/hermes/view", t_view),
    ("POST", "/v1/shabbat/hermes/check", _t_set(True)),
    ("POST", "/v1/shabbat/hermes/uncheck", _t_set(False)),
    ("POST", "/v1/shabbat/hermes/template", t_template),
)


def register_routes(router):
    for method, path, fn in ROUTES + HERMES_ROUTES:
        (router.get if method == "GET" else router.post)(path, _wrap(fn))


# ---------------------------------------------------------------------- scheduler (09:00 times message + «שבת שלום» dispatch)
def times_message(d, st, info):
    """-> (title, body) for the 09:00 push (הידור §4 msg-push)."""
    sh = info.get("shabbat") or {}
    title = sh.get("title") or ("שבת" if d.weekday() == 4 else "ערב חג")
    c, h = sh.get("candle_lighting_hm"), sh.get("havdalah_hm")
    out_word = "צאת שבת" if sh.get("kind", "shabbat") in ("shabbat", "both") else "צאת החג"
    body = f"הדלקת נרות {c}, {out_word} {h}." if c and h else f"הדלקת נרות {c}." if c else "זמני השבת לא זמינים כרגע."
    inst = current(st, d)
    if inst and inst["items"]:
        left = sum(1 for e in inst["items"] if not e["done"])
        body += f" {len(inst['items'])} מטלות לשישי מחכות לסימון." if left == len(inst["items"]) else \
            f" נשארו {left} מתוך {len(inst['items'])} מטלות." if left else " כל המטלות הושלמו."
    return title, body


def _times_day(d):
    if d.weekday() == 4:
        return True
    return os.environ.get("SHABBAT_TIMES_EREV_CHAG", "1") == "1" and hebcal.is_erev_yomtov(d)


def tick(now=None, ts=None):
    """One scheduler step (the thread calls it every 5 s; tests call it directly). Idempotent: every decision is persisted
    BEFORE the push is handed over (at-most-once: a crash in between loses that message rather than doubling it)."""
    with jewish_cal.deadline():   # r1b N2: bounded HA time per tick too
        return _tick(now, ts)


def _tick(now, ts):
    now = now or jewish_cal.now_il()
    ts = time.time() if ts is None else ts
    d = now.date()
    done = []
    # 1) «שבת שלום» (10 s after the announce, once per instance, only if still complete)
    sh = {}

    def claim_shalom(st, rev):
        created = ensure_instance(st, d, rev)
        inst = current(st, d)
        if not inst or not inst["announced"] or inst.get("shalom") is not None:
            return created, None
        if ts - float(inst.get("announced_ts") or 0) < ANNOUNCE_GRACE_S:
            return created, None
        complete = all(e["done"] for e in inst["items"]) and inst["items"]
        inst["shalom"] = "claimed" if complete else "skipped_incomplete"
        sh["n"] = len(inst["items"])
        return True, inst["shalom"]
    st, claim = store().mutate(claim_shalom)
    if claim == "claimed":
        c, _src = jewish_cal.candle_lighting(d)
        body = f"כל {sh['n']} המטלות של שישי הושלמו." + (f" הדלקת נרות ב־{jewish_cal.hm(c)}." if c else "")
        out = shabbat_notify.emit("shabbat_shalom", d.isoformat(), "שבת שלום!", body, renotify=True)
        store().mutate(lambda st, rev: _mark_shalom(st, d, out))
        done.append(("shabbat_shalom", out))
    # 2) the 09:00 times message
    if _times_day(d) and now.time() >= TIMES_AT:
        late = (dt.datetime.combine(d, TIMES_AT, tzinfo=now.tzinfo) + dt.timedelta(seconds=TIMES_LATE_S)) <= now
        sched = st.get("sched") or {}
        if sched.get("times_date") != d.isoformat():
            info = jewish_cal.day(None, now=now)
            wait_ha = (not info["ha_available"] and jewish_cal.configured() and
                       now < dt.datetime.combine(d, TIMES_AT, tzinfo=now.tzinfo) + dt.timedelta(seconds=TIMES_WAIT_HA_S))
            issur = info.get("issur_melacha")
            if issur is None:
                issur = hebcal.is_yomtov(d)          # HA unknown: a Yom Tov day itself (a Friday that is Yom Tov) = no push
            if issur:
                decision = "skipped_issur_melacha"
            elif late:
                decision = "skipped_late"
            elif wait_ha:
                decision = None
            else:
                decision = "claimed"
            if decision:
                def claim_times(st, rev):
                    s = st.setdefault("sched", {})
                    if s.get("times_date") == d.isoformat():
                        return False, None
                    s["times_date"], s["times_outcome"] = d.isoformat(), decision
                    return True, decision
                st2, got = store().mutate(claim_times)
                if got == "claimed":
                    title, body = times_message(d, st2, info)
                    out = shabbat_notify.emit("friday_times", d.isoformat(), title, body)
                    store().mutate(lambda st, rev: _mark_times(st, d, out))
                    done.append(("friday_times", out))
                elif got:
                    log(f"times {got} date={d.isoformat()}")
                    done.append(("friday_times", got))
    return done


def _mark_shalom(st, d, out):
    inst = current(st, d)
    if inst:
        inst["shalom"] = out
    return bool(inst), None


def _mark_times(st, d, out):
    st.setdefault("sched", {})["times_outcome"] = out
    return True, None


def _loop(stop):
    while not stop.wait(TICK_S):
        try:
            tick()
        except Exception as exc:   # noqa: BLE001
            log("scheduler error", type(exc).__name__)


def start():
    """api.run(): the scheduler thread (always on; sending is gated in shabbat_notify). No catch-up: see TIMES_LATE_S."""
    if _cfg["store"] is None:
        return False
    if _state["thread"] is None:
        _state["stop"] = threading.Event()
        _state["thread"] = threading.Thread(target=_loop, args=(_state["stop"],), name="shabbat-sched", daemon=True)
        _state["thread"].start()
    log("scheduler on; push " + ("enabled" if shabbat_notify.enabled() else "disabled (SHABBAT_PUSH_ENABLED!=1)"))
    return True
