"""Shopping list v2 service layer over shopping_store (GROCERY_LIST_STORE=json).

Two faces over the same file:
- Hebrew one-liners for the Telegram/MCP tools (/v1/grocery/add|list|remove|check|uncheck|clear|clear-checked).
- JSON for the web screen (/v1/shopping/*, exact paths; reachable with the narrow callback token via the kit).
No Google Tasks, no legacy current_list.json. Categories: optional field only, never auto-filled.
"""

import difflib

from . import push
from . import shopping_store as ss
from .router import HTTPResult

_cfg = {"store": None, "defaults": None}
WEB_ACTOR = "web:ben"
TELEGRAM_ACTOR = "telegram"
MAX_TEXT = 500


def configure(store, defaults_path):
    _cfg.update(store=store, defaults=str(defaults_path) if defaults_path else None)


def store():
    if _cfg["store"] is None:
        raise RuntimeError("shopping store not configured")
    return _cfg["store"]


def _defaults():
    if not _cfg["defaults"]:
        return None
    try:
        from grocery.defaults import load_defaults
        return load_defaults(_cfg["defaults"])
    except Exception as exc:   # a broken defaults file must not block the list
        print(f"[shopping] defaults unavailable: {type(exc).__name__}", flush=True)
        return None


def _parse(text, d):
    from grocery.freetext import parse_text
    return parse_text(text, split=d.split_known if d is not None else None)


def _canon(text, d):
    if d is None:
        return text, False
    try:
        name = d.lookup(text)
    except Exception:
        name = None
    return (name, True) if name else (text, False)


def qty_txt(e):
    if e.get("qty") is None:
        return ""
    q = f"{e['qty']:g}"
    return f" ×{q} ק\"ג" if e.get("unit") == "kg" else f" ×{q}"


def _name(e):
    return f"{e['item']}{qty_txt(e)}"


# ---------------------------------------------------------------------- core ops (shared by both faces)
def _add_one(st, rev, text, qty, unit, actor, known, item=None, category=None, note=""):
    """-> (changed, status, entry). Merge rule: same canonical item open -> keep the larger qty (never lower);
    a checked one is unchecked (re-buy) and gets the new qty if given."""
    name = item or text
    ex = next((e for e in st["items"] if e["item"] == name and not e.get("checked")), None)
    if ex is None:
        ck = next((e for e in ss.checked_items(st) if e["item"] == name), None)
        if ck is not None:
            ss.set_checked(ck, False, rev)
            if qty is not None:
                ck["qty"], ck["unit"] = qty, unit
            return True, "rebuy", ck
        e = ss.new_item(text, name, qty, unit, rev, actor, known=known, category=category, note=note)
        st["items"].append(e)
        return True, "added", e
    same_unit = (ex.get("unit") or "unit") == (unit or "unit")
    if qty is None or (ex.get("qty") is not None and same_unit and qty <= ex["qty"]):
        return False, "exists", ex
    ex["qty"], ex["unit"] = qty, unit
    ss.touch(ex, rev)
    return True, "raised", ex


ENTERED = ("added", "rebuy", "restored")


def _push(out, adder=None):
    """push-r1: items that ENTERED the to-buy list -> push.notify_added (never raises). added / rebuy (an add of a checked
    item) / r1.4 restored (uncheck, or an undo that brings an open item back); never exists / raised / qty edits."""
    push.notify_added([e["id"] for s, e in out if s in ENTERED], adder)


def add_text(text, actor):
    text = str(text or "")[:MAX_TEXT]
    d = _defaults()
    parsed = _parse(text, d)

    def fn(st, rev):
        out, changed = [], False
        for pl in parsed:
            if d is not None:
                it = d.resolve_parsed(pl)
                name, known = it.name, it.source == "defaults"
            else:
                name, known = pl.text, False
            ch, status, e = _add_one(st, rev, pl.text, pl.qty, pl.qty_unit, actor, known, item=name)
            changed |= ch
            out.append((status, e))
        return changed, out
    return store().mutate(fn)


def _candidates(st, query, pool):
    """Locate within pool (list of entries): id, 1-based index, canonical/alias, exact text, unique substring,
    then a unique close match (difflib). -> (entry|None, [ambiguous entries])."""
    s = str(query).strip()
    if not s:
        return None, []
    byid = next((e for e in pool if e["id"] == s), None)
    if byid:
        return byid, []
    if s.isdigit():
        i = int(s) - 1
        return (pool[i] if 0 <= i < len(pool) else None), []
    name, _known = _canon(s, _defaults())
    exact = [e for e in pool if e["item"] in (name, s) or e["text"] == s]
    if len(exact) == 1:
        return exact[0], []
    if exact:
        return None, exact
    sub = [e for e in pool if s in e["item"] or s in e["text"] or e["item"] in s]
    if len(sub) == 1:
        return sub[0], []
    if sub:
        return None, sub
    names = [e["item"] for e in pool]
    close = difflib.get_close_matches(s, names, n=3, cutoff=0.7)
    hits = [e for e in pool if e["item"] in close]
    if len(hits) == 1:
        return hits[0], []
    return None, hits


def _check_by_name(query, checked):
    hint = {}

    def fn(st, rev):
        pool = ss.checked_items(st) if not checked else ss.open_items(st)
        e, amb = _candidates(st, query, pool)
        if e is None:
            other = ss.open_items(st) if not checked else ss.checked_items(st)
            oe, _ = _candidates(st, query, other)
            hint.update(amb=amb, already=oe)
            return False, None
        hint["changed"] = ss.set_checked(e, checked, rev)   # r1.4: True only for a real checked <-> open transition
        return hint["changed"], e
    st, e = store().mutate(fn)
    return st, e, hint


def _remove_by_name(query):
    hint = {}

    def fn(st, rev):
        pool = ss.open_items(st) + ss.checked_items(st)
        e, amb = _candidates(st, query, pool)
        if e is None:
            hint["amb"] = amb
            return False, None
        ss.tombstone(st, e, rev)
        return True, e
    st, e = store().mutate(fn, snapshot_reason="remove")
    return st, e, hint


def _clear(kind, undo, base_rev=None, restored=None):
    """kind: 'all' (grocery_clear) or 'checked' (clear-checked). Undo restores the last clear of the same kind.
    base_rev (web): refuse (Conflict, inside the lock) if an item was checked after the screen's rev.
    restored (r1.4, a list): filled with the entries an undo brought back OPEN (to-buy); checked ones come back checked."""
    def fn(st, rev):
        if base_rev is not None and not undo:
            late = [e for e in ss.checked_items(st) if e["rev"] > base_rev]
            if late:
                raise ss.Conflict("checked", late[0]["id"])
        if undo:
            lc = st.get("last_cleared")
            if not lc or lc["kind"] != kind:
                return False, -1
            have = {e["item"] for e in st["items"]}
            back = [e for e in lc["items"] if e["item"] not in have]
            for e in back:
                ss.touch(e, rev)
                st["items"].append(e)
            if restored is not None:
                restored.extend(e for e in back if not e.get("checked"))
            st["last_cleared"] = None
            return True, len(back)
        gone = [e for e in st["items"] if kind == "all" or e.get("checked")]
        if not gone:
            return False, 0
        for e in gone:
            ss.tombstone(st, e, rev)
        st["last_cleared"] = {"kind": kind, "rev": rev, "at": ss.now_iso(), "items": gone}
        return True, len(gone)
    return store().mutate(fn, snapshot_reason=None if undo else f"clear-{kind}")


# ---------------------------------------------------------------------- Telegram / MCP text face
def _counts(st):
    n_open = sum(1 for e in st["items"] if not e.get("checked"))
    n_ck = len(st["items"]) - n_open
    return f"(לקנות: {n_open}" + (f", מסומנים: {n_ck})" if n_ck else ")")


def t_add(text):
    st, out = add_text(text, TELEGRAM_ACTOR)
    _push(out)                       # Telegram: no web user -> everyone (בלבוסטע decision 1)
    if not out:
        return "לא זוהו פריטים"
    label = {"added": "", "exists": " (כבר ברשימה)", "raised": " (עודכן)", "rebuy": " (הוחזר לרשימה)"}
    parts = [_name(e) + label[s] + ("" if s != "added" or e.get("known") else " (חדש — חיפוש חופשי)")
             for s, e in out]
    return "נוסף: " + " · ".join(parts) + " " + _counts(st)


def t_list(show_checked=False):
    st = store().read()
    op, ck = ss.open_items(st), ss.checked_items(st)
    if not op and not ck:
        return "הרשימה ריקה"
    lines = [f"לקנות ({len(op)}): " + (" · ".join(f"{i}. {_name(e)}" for i, e in enumerate(op, 1)) or "—")]
    if ck and show_checked:
        lines.append(f"✓ נקנו ({len(ck)}): " + " · ".join(_name(e) for e in ck))
    elif ck:
        lines.append(f"(+{len(ck)} מסומנים כנקנו)")
    return "\n".join(lines)


def _amb_txt(amb):
    return " · ".join(e["item"] for e in amb[:5])


def t_check(item):
    st, e, hint = _check_by_name(item, True)
    if e is not None:
        return f"✓ סומן כנקנה: {_name(e)} {_counts(st)} — לביטול: grocery_uncheck"
    if hint.get("amb"):
        return f"יש כמה התאמות: {_amb_txt(hint['amb'])} — איזה?"
    if hint.get("already"):
        return f"כבר מסומן: {_name(hint['already'])}"
    return f"לא נמצא ברשימה: {item}"


def t_uncheck(item):
    st, e, hint = _check_by_name(item, False)
    if e is not None and hint.get("changed"):
        _push([("restored", e)])         # r1.4: Telegram/MCP: no web user -> everyone, the sender too (בלבוסטע decision 1)
    if e is not None:
        return f"↩️ הוחזר לרשימה: {_name(e)} {_counts(st)}"
    if hint.get("amb"):
        return f"יש כמה מסומנים שמתאימים: {_amb_txt(hint['amb'])} — איזה?"
    if hint.get("already"):
        return f"כבר ברשימה (לא מסומן): {_name(hint['already'])}"
    return f"לא נמצא בין המסומנים: {item}"


def t_remove(item):
    st, e, hint = _remove_by_name(item)
    if e is not None:
        return f"הוסר: {e['item']} {_counts(st)}"
    if hint.get("amb"):
        return f"יש כמה התאמות: {_amb_txt(hint['amb'])} — איזה?"
    return f"לא נמצא ברשימה: {item}"


def t_clear(undo=False):
    back = []
    st, n = _clear("all", undo, restored=back)
    _push([("restored", e) for e in back])   # r1.4: an undo that brings open items back (Telegram: everyone)
    if undo:
        return "אין ניקוי אחרון לשחזר" if n < 0 else f"שוחזרו {n} פריטים {_counts(st)}"
    if n == 0:
        return "הרשימה כבר ריקה"
    return f"הרשימה נוקתה ({n} פריטים) — אפשר לשחזר (grocery_clear undo=true)"


def t_clear_checked(undo=False):
    back = []
    st, n = _clear("checked", undo, restored=back)
    _push([("restored", e) for e in back])   # r1.4: always empty today (cleared checked items come back checked)
    if undo:
        return "אין ניקוי מסומנים לשחזר" if n < 0 else f"שוחזרו {n} מסומנים {_counts(st)}"
    if n == 0:
        return "אין פריטים מסומנים"
    return f"נוקו {n} מסומנים — אפשר לשחזר (grocery_clear_checked undo=true) {_counts(st)}"


def t_sync():
    st = store().read()
    return f"רשימה מקומית (shopping.json, rev {st['rev']}) — אין סנכרון חיצוני {_counts(st)}"


# ---------------------------------------------------------------------- web JSON face (/v1/shopping/*)
def _base_rev(p):
    v = p.get("base_rev")
    if v is None or v == "":
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        raise HTTPResult(400, {"error": "bad_request", "detail": "base_rev must be an integer"})


def _actor(p):
    return WEB_ACTOR if p.get("_via") == "web" else str(p.get("_via") or "api")


def _wrap(fn):
    """Map store errors to HTTP results with the current list attached (the screen re-renders from it)."""
    def handler(p, q):
        try:
            return fn(p or {}, q)
        except ss.Conflict as exc:
            raise HTTPResult(409, {"error": "conflict", "conflict": {"kind": exc.kind, "id": exc.item_id},
                                   "list": ss.payload(store().read())})
        except ss.NotFound as exc:
            raise HTTPResult(404, {"error": "not_found", "detail": str(exc), "list": ss.payload(store().read())})
        except ss.StoreCorrupt as exc:
            raise HTTPResult(503, {"error": "store_corrupt", "detail": str(exc)})
    return handler


def _ok(st, text, **extra):
    out = {"ok": True, "rev": st["rev"], "text": text, "list": ss.payload(st)}
    out.update(extra)
    return out


def w_list(_p, _q):
    return ss.payload(store().read())


def w_add(p, _q):
    actor = _actor(p)
    if p.get("text"):
        st, out = add_text(p["text"], actor)
        _push(out, p.get("_user"))   # push-r1: the web user who added is not notified (None = everyone)
        if not out:
            raise HTTPResult(400, {"error": "bad_request", "detail": "no items recognized"})
        return _ok(st, t_line(out), items=[{"status": s, "item": ss.public_item(e)} for s, e in out])
    name = str(p.get("item") or "").strip()[:MAX_TEXT]
    if not name:
        raise HTTPResult(400, {"error": "bad_request", "detail": "text or item is required"})
    qty, unit = _qty(p)
    canon, known = _canon(name, _defaults())

    def fn(st, rev):
        ch, s, e = _add_one(st, rev, name, qty, unit, actor, known, item=canon,
                            category=_cat(p), note=str(p.get("note") or "")[:200])
        return ch, (s, e)
    st, (s, e) = store().mutate(fn)
    _push([(s, e)], p.get("_user"))
    return _ok(st, t_line([(s, e)]), items=[{"status": s, "item": ss.public_item(e)}])


def t_line(out):
    label = {"added": "נוסף", "exists": "כבר ברשימה", "raised": "עודכן", "rebuy": "הוחזר לרשימה"}
    return " · ".join(f"{label[s]}: {_name(e)}" for s, e in out)


def _qty(p):
    qty, unit = p.get("qty"), p.get("unit")
    if qty in (None, ""):
        return None, None
    try:
        qty = float(qty)
    except (TypeError, ValueError):
        raise HTTPResult(400, {"error": "bad_request", "detail": "qty must be a number"})
    if not 0 < qty <= 1000:
        raise HTTPResult(400, {"error": "bad_request", "detail": "qty out of range"})
    unit = unit or "unit"
    if unit not in ss.UNITS:
        raise HTTPResult(400, {"error": "bad_request", "detail": f"unit must be one of {list(ss.UNITS)}"})
    return qty, unit


def _cat(p):
    c = p.get("category")
    return str(c).strip()[:40] or None if c not in (None, "") else None


def _id(p):
    i = str(p.get("id") or "").strip()
    if not i:
        raise HTTPResult(400, {"error": "bad_request", "detail": "id is required"})
    return i


def w_update(p, _q):
    item_id, base = _id(p), _base_rev(p)
    fields = {}
    if "qty" in p or "unit" in p:
        fields["qty"], fields["unit"] = _qty(p)
    if "category" in p:
        fields["category"] = _cat(p)
    if "note" in p:
        fields["note"] = str(p.get("note") or "")[:200]
    if p.get("text"):
        fields["text"] = str(p["text"]).strip()[:MAX_TEXT]
    if not fields:
        raise HTTPResult(400, {"error": "bad_request", "detail": "nothing to update"})

    def fn(st, rev):
        e = ss.guard(st, item_id, base)
        if all(e.get(k) == v for k, v in fields.items()):
            return False, e
        e.update(fields)
        ss.touch(e, rev)
        return True, e
    st, e = store().mutate(fn)
    return _ok(st, f"עודכן: {_name(e)}", item=ss.public_item(e))


def _w_set(checked):
    def h(p, _q):
        item_id, base = _id(p), _base_rev(p)

        moved = {}

        def fn(st, rev):
            e = ss.guard(st, item_id, base)
            moved["changed"] = ss.set_checked(e, checked, rev)
            return moved["changed"], e
        st, e = store().mutate(fn)
        if not checked and moved.get("changed"):
            _push([("restored", e)], p.get("_user"))   # r1.4: «נקנו» -> לקנות on the web; the user who did it is not notified
        return _ok(st, ("✓ סומן: " if checked else "↩️ הוחזר: ") + _name(e), item=ss.public_item(e))
    return h


def w_remove(p, _q):
    item_id, base = _id(p), _base_rev(p)
    st0 = store().read()
    if ss.find(st0, item_id) is None:
        tomb = next((t for t in st0["tombstones"] if t["id"] == item_id), None)
        if tomb and (base is None or tomb["rev"] <= base):
            return _ok(st0, "כבר הוסר", already_removed=True)   # a repeated remove is harmless

    def fn(st, rev):
        e = ss.guard(st, item_id, base)
        ss.tombstone(st, e, rev)
        return True, e
    st, e = store().mutate(fn, snapshot_reason="remove")
    return _ok(st, f"הוסר: {e['item']}", item=ss.public_item(e))


def w_clear_checked(p, _q):
    base, undo = _base_rev(p), bool(p.get("undo", False))
    back = []
    st, n = _clear("checked", undo, base, restored=back)
    _push([("restored", e) for e in back], p.get("_user"))   # r1.4: always empty today (they come back checked)
    if undo:
        if n < 0:
            raise HTTPResult(409, {"error": "nothing_to_undo", "list": ss.payload(st)})
        return _ok(st, f"שוחזרו {n} מסומנים", restored=n)
    return _ok(st, f"נוקו {n} מסומנים" if n else "אין פריטים מסומנים", cleared=n)


ROUTES = (
    ("GET", "/v1/shopping/list", w_list),
    ("POST", "/v1/shopping/add", w_add),
    ("POST", "/v1/shopping/update", w_update),
    ("POST", "/v1/shopping/check", _w_set(True)),
    ("POST", "/v1/shopping/uncheck", _w_set(False)),
    ("POST", "/v1/shopping/remove", w_remove),
    ("POST", "/v1/shopping/clear-checked", w_clear_checked),
)
# The ONLY routes the narrow callback token may reach besides approvals/season-card (exact method + path).
CALLBACK_ROUTES = frozenset((m, path) for m, path, _ in ROUTES)


def enabled():
    return _cfg["store"] is not None


def register_web_routes(router):
    """Always registered (exact paths); 503 shopping_unavailable unless setup() configured the json store."""
    for method, path, fn in ROUTES:
        h = _guarded(_wrap(fn))
        (router.get if method == "GET" else router.post)(path, h)


def _guarded(h):
    def g(p, q):
        if not enabled():
            raise HTTPResult(503, {"error": "shopping_unavailable", "detail": "GROCERY_LIST_STORE is not json"})
        return h(p, q)
    return g
