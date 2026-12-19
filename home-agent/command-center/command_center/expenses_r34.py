"""expenses-insights r3.4 (part B, BE logic). Ben 2026-12-07 08:15 / 08:23 / 08:25 + live findings 08:33 + three decisions confirmed by
Ben via בלבוסטע's card, 22:51 (2×1,200 net 0; Cal recurring + instalments fixed; קופ"ג = savings); contract = CONTRACT-ANSWERS-he.md (עילוי, 09:45) + הידור's CONTRACT-ASK r7.2. Additive: every r3.3 field stays.

- Read-time dedup of the checking / Cal archives by a STABLE key + occurrence (REPORT #3/#10): rows that are the same transaction
  under a drifting raw key (trailing spaces, a missing reference, NFC) collapse; real twins (same day, amount and text, several
  occurrences in ONE pull) all stay. Nothing is ever written to an archive here.
- A bank debit returned by the bank («החזר חיוב…» of the same amount, same account, 0-3 days later) = kind "reversed": both rows
  are x_reversed (net 0), never spend, never savings, never income (the 2×1,200 of 09/2026; Ben via בלבוסטע's card, 22:51).
- «קבוע» per row: fixed_origin = manual (the merchant flag; false beats every auto source) > standing_order (bank text starts
  with הו"ק) / direct_debit (bank memo has «עבור:» and no «לטובת:» / «המבצע:») > recurrence (a Cal series or an instalment; Ben via בלבוסטע's card, 22:51) > category (COMMITMENT_SUBS).
- merchant_flags: the per-merchant is_fixed / fixed_kind (true | false | null = auto) in an ADDITIVE table of the rules DB (the r3.3
  code never reads it: rollback-safe, no ALTER). One audit row per change ("rule_fixed", target "flag:<merchant_id>"); undo here.
- source_ref {kind, card_id = cd_ + 12 hex HMAC(id_salt, account) — never derived from digits in a reversible way, label, issuer}.
No account / card digit ever leaves this module; the memo (may name a person) is used only for the «עבור:» marker, never shown."""
import hashlib
import hmac
import json
import re
import unicodedata

from . import expenses_rules as RS
from . import expenses_taxonomy as T

SCHEMA_VERSION = "3.4"
CAPABILITIES = ["trend", "distribution", "vs_avg", "unclassified_by_merchant", "tx_source", "reconciliation", "data_warnings",
                "commitments_by_kind", "savings", "rule_is_fixed"]
FIXED_ORIGINS = ("standing_order", "direct_debit", "recurrence", "manual", "category")
UNCLASSIFIED_SUBS = ("other.uncategorized", "other.misc")
UNCLASSIFIED_WARN_SHARE = 0.30
REVERSAL_RX = re.compile(r"החזר(?:ת)?\s*חיוב|ביטול\s*חיוב|חיוב\s*שבוטל")
REVERSAL_DAYS = 3
STANDING_ORDER_RX = re.compile(r'^\s*(?:הו["״\']?ק|הוראת\s*קבע)(?![\u0590-\u05FF])')
DIRECT_DEBIT_MEMO = "עבור:"
NOT_DIRECT_DEBIT_MEMO = ("לטובת:", "המבצע:")    # a transfer's memo («לטובת: … עבור: …») is not a direct debit (live finding 08:33)
INVESTMENT_RX = re.compile(r'ני["״]?ע|ניירות\s*ערך')
ISSUER_OF = (("מקס", re.compile(r"מקס|max", re.I)), ("ישראכרט", re.compile(r"ישראכרט|isracard", re.I)),
             ("אמריקן אקספרס", re.compile(r"אמריקן|אמקס|amex", re.I)), ("דיינרס", re.compile(r"דיינרס|diners", re.I)),
             ("לאומי קארד", re.compile(r"לאומי קארד|לאומי ויזה")))
FLAG_SCHEMA = """
CREATE TABLE IF NOT EXISTS merchant_flags (flag_id TEXT PRIMARY KEY, merchant_id TEXT NOT NULL UNIQUE,
  is_fixed INTEGER CHECK (is_fixed IS NULL OR is_fixed IN (0, 1)), fixed_kind TEXT, created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL);
"""
FLAG_COLS = ("flag_id", "merchant_id", "is_fixed", "fixed_kind", "created_ms", "updated_ms")


# ------------------------------------------------------------------------------------------------- dedup (read time)
def norm_text(s):
    """k3 text: NFC, strip, collapse spaces (REPORT #3)."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", str(s or ""))).strip()


def _variant(key):
    """The raw-key lineage of a row: its archive key without the trailing :<occurrence>."""
    k = str(key or "")
    head, sep, tail = k.rpartition(":")
    return head if sep and tail.isdigit() else k


def dedup_rows(rows, group_of, ref_of):
    """-> (kept rows in input order, dropped count). group_of(r) = the stable k3 key (no reference); ref_of(r) = the reference or ''.
    Inside one k3 group: rows with DIFFERENT non-empty references are different transactions; per reference the variant (raw-key
    lineage) with the MOST rows wins (= the max occurrence one pull saw; real twins keep all their occurrences); rows without a
    reference are the same transactions seen without it, so they only add rows beyond what the referenced variants already hold."""
    groups = {}
    for i, r in enumerate(rows):
        groups.setdefault(group_of(r), []).append(i)
    keep = set()
    dropped = 0
    for idx in groups.values():
        if len(idx) == 1:
            keep.add(idx[0])
            continue
        by_ref = {}
        for i in idx:
            ref = str(ref_of(rows[i]) or "").strip()
            by_ref.setdefault(ref, {}).setdefault(_variant(rows[i].get("key")), []).append(i)
        n_ref = 0
        for ref, vs in by_ref.items():
            if ref == "":
                continue
            best = max(vs.values(), key=lambda v: (len(v), -v[0]))
            keep.update(best)
            n_ref += len(best)
        if "" in by_ref:
            best = max(by_ref[""].values(), key=lambda v: (len(v), -v[0]))
            extra = len(best) - n_ref
            if extra > 0:
                keep.update(best[:extra])
        dropped += len(idx) - sum(1 for i in idx if i in keep)
    return [r for i, r in enumerate(rows) if i in keep], dropped


def checking_k3(r):
    return ("checking", r["account_id"], r["date"], round(r["amount"] * 100), norm_text(r["desc"]).lower())


def card_k3(r):
    inst = r.get("installment") or {}
    return ("credit", r["account_id"], r.get("card"), r.get("billing_month") or "", r.get("charge_date") or "", r["date"],
            round(r["amount"] * 100), f"{inst.get('n', '')}/{inst.get('of', '')}", norm_text(r["desc"]).lower())


# ------------------------------------------------------------------------------------------------- reversals
def mark_reversals(checking):
    """Ben via בלבוסטע's card, 22:51: a debit the bank returned («החזר חיוב-טכני» of the same amount, same account, 0..3 days later) is net 0.
    Both rows get kind "reversed" (-> x_reversed, excluded, not income). One-to-one, deterministic (closest date, then row order)."""
    from datetime import date
    n = 0
    debits = [r for r in checking if r["amount"] < 0 and r["ils"] and r["status"] != "pending"
              and r.get("kind") in ("spend", "transfer")]
    for c in sorted((r for r in checking if r["amount"] > 0 and r["ils"] and r["status"] != "pending" and r.get("kind") == "income"
                     and REVERSAL_RX.search(norm_text(r["desc"]))), key=lambda r: (r["date"], r["key"])):
        cd = date.fromisoformat(c["date"])
        best = None
        for d in debits:
            if d.get("kind") == "reversed" or d["account_id"] != c["account_id"] or round(-d["amount"] * 100) != round(c["amount"] * 100):
                continue
            k = (cd - date.fromisoformat(d["date"])).days
            if 0 <= k <= REVERSAL_DAYS and (best is None or (k, d["key"]) < best[0]):
                best = ((k, d["key"]), d)
        if best:
            best[1]["kind"] = c["kind"] = "reversed"
            n += 1
    return n


# ------------------------------------------------------------------------------------------------- labels / source_ref
def clean_label(s):
    """CONTRACT-ANSWERS א.1 (r6 account_label): no run of 3+ digits anywhere (masked like 0021 _mask) and no trailing number group
    after a word («<issuer> 0000» -> «<issuer>»); the 0021.1 «last-4 in a config label» exception is gone."""
    s = re.sub(r"\d{3,}", "…", str(s or ""))
    s = re.sub(r"[\s\-–:#/]*…[\s…]*$", "", s).strip()
    return s


def issuer_of(text):
    t = str(text or "")
    for name, rx in ISSUER_OF:
        if rx.search(t):
            return name
    return None


def card_id(salt, what):
    return "cd_" + hmac.new(bytes.fromhex(salt), ("card|v1|" + what).encode("utf-8"), hashlib.sha256).hexdigest()[:12]


def card_refs(ds, salt):
    """{account_id: source_ref} for every card account: «כאל A», «כאל B» by account order (one letter per issuer)."""
    out, n = {}, {}
    for aid in sorted(ds.get("card_accounts") or {}):
        iss = "כאל"
        i = n.get(iss, 0)
        n[iss] = i + 1
        out[aid] = {"kind": "card", "card_id": card_id(salt, "acct|" + aid), "label": f"{iss} {chr(ord('A') + i)}", "issuer": iss}
    return out


def source_ref(ds, r, salt, refs=None):
    refs = card_refs(ds, salt) if refs is None else refs
    if r["source"] == "credit":
        return dict(refs.get(r["account_id"]) or {"kind": "card", "card_id": card_id(salt, "acct|" + r["account_id"]), "label": None,
                                                   "issuer": None})
    if r.get("kind") == "card_not_itemized":     # a bank debit of a card that has no itemization here (Max…)
        iss = issuer_of(r["desc"])
        cid = card_id(salt, "issuer|" + (iss or "other"))
        if not (ds.get("settings") or {}).get("show_merchants", True):   # 0021 show_merchants: no bank text, not even the issuer
            return {"kind": "card", "card_id": cid, "label": "כרטיס אחר", "issuer": None}
        return {"kind": "card", "card_id": cid, "label": iss or "כרטיס אחר", "issuer": iss}
    return {"kind": "bank", "card_id": None, "label": None, "issuer": None}


# ------------------------------------------------------------------------------------------------- merchant flags store
def _ensure(st):
    c = st.conn()
    if not getattr(st, "_r34_flags", False):
        with st.lock:
            c.executescript(FLAG_SCHEMA)
        st._r34_flags = True
    return c


def flags(st=None):
    st = st or RS.store()
    _ensure(st)
    out = {}
    for r in st.read("SELECT * FROM merchant_flags"):
        d = dict(r)
        d["is_fixed"] = None if d["is_fixed"] is None else bool(d["is_fixed"])
        out[d["merchant_id"]] = d
    return out


def flag_by_id(flag_id, st=None):
    return next((f for f in flags(st).values() if f["flag_id"] == flag_id), None)


def set_flag(merchant_id, is_fixed, fixed_kind, session_hash=None, affected=None, st=None, flag_id=None):
    """One audit row "rule_fixed" (before/after = the flag row or null). is_fixed None AND fixed_kind None = back to auto: the row
    is deleted (undo puts it back exactly)."""
    st = st or RS.store()
    _ensure(st)

    def fn(c):
        cur = c.execute("SELECT * FROM merchant_flags WHERE merchant_id=?", (merchant_id,)).fetchone()
        cur = dict(cur) if cur else None
        now = RS._now_ms()
        c.execute("DELETE FROM merchant_flags WHERE merchant_id=?", (merchant_id,))
        new = None
        if is_fixed is not None or fixed_kind is not None:
            new = {"flag_id": cur["flag_id"] if cur else (flag_id or RS._rid("r_")), "merchant_id": merchant_id,
                   "is_fixed": None if is_fixed is None else int(bool(is_fixed)), "fixed_kind": fixed_kind,
                   "created_ms": cur["created_ms"] if cur else now, "updated_ms": now}
            c.execute(f"INSERT INTO merchant_flags ({','.join(FLAG_COLS)}) VALUES ({','.join('?' * len(FLAG_COLS))})",
                      tuple(new[k] for k in FLAG_COLS))
        return "rule_fixed", "flag:" + merchant_id, cur, new, True, new or cur
    return st._write(fn, session_hash, affected)


def undo_flag(audit_id, session_hash=None, now_ms=None, st=None):
    """undo of a "rule_fixed" audit row: same rules as RS.Store.undo (10 min, 410 already_undone / expired, 409 superseded)."""
    st = st or RS.store()
    _ensure(st)
    now_ms = now_ms or RS._now_ms()

    def fn(c):
        a = c.execute("SELECT * FROM audit WHERE audit_id=?", (audit_id,)).fetchone()
        if a is None or a["action"] != "rule_fixed":
            raise RS.NotFound()
        if a["undone_by"]:
            raise RS.Gone("already_undone")
        if now_ms - a["at_ms"] > RS.UNDO_WINDOW_MS:
            raise RS.Gone("expired")
        later = c.execute("SELECT audit_id FROM audit WHERE target_key=? AND action!='undo' AND undone_by IS NULL AND "
                          "(at_ms > ? OR (at_ms = ? AND rowid > (SELECT rowid FROM audit WHERE audit_id=?))) ORDER BY at_ms DESC LIMIT 1",
                          (a["target_key"], a["at_ms"], a["at_ms"], audit_id)).fetchone()
        if later:
            raise RS.Conflict("superseded", by_audit_id=later["audit_id"])
        mid = a["target_key"].partition(":")[2]
        before = json.loads(a["before_json"]) if a["before_json"] else None
        c.execute("DELETE FROM merchant_flags WHERE merchant_id=?", (mid,))
        if before:
            c.execute(f"INSERT INTO merchant_flags ({','.join(FLAG_COLS)}) VALUES ({','.join('?' * len(FLAG_COLS))})",
                      tuple(before[k] for k in FLAG_COLS))
        new_id = "u_" + audit_id
        c.execute("UPDATE audit SET undone_by=? WHERE audit_id=?", (new_id, audit_id))
        return "undo", a["target_key"], {"audit_id": audit_id}, None, True, {"audit_id": audit_id, "action": a["action"],
                                                                             "target": a["target_key"]}
    return st._write(fn, session_hash)


def is_flag_audit(audit_id, st=None):
    st = st or RS.store()
    a = st.audit_row(audit_id)
    return bool(a) and a["action"] == "rule_fixed"


# ------------------------------------------------------------------------------------------------- fixed (per row)
# r3.4b-r1: kinds that are system / non-spend rows; superset of expenses_v2.HARD_KINDS (a test keeps them in sync)
NOT_MARKER_KINDS = frozenset({"card_settlement_matched", "card_settlement_unmatched", "card_refund_settled", "card_not_itemized",
                              "cal_delta", "cal_refund", "cal_no_detail", "reversed", "income"})


def is_system_row(r):
    """A system / non-spend row: a system kind, a HARD category or a cards_unitemized.* row (never classifiable, never «קבוע»)."""
    cat = r.get("cat") or ""
    return r.get("source") == "system" or r.get("kind") in NOT_MARKER_KINDS or cat in T.HARD or cat.startswith("cards_unitemized")


def checking_marker(r):
    """standing_order = the bank text starts with הו"ק / הוראת קבע; direct_debit = the bank memo has «עבור:» (live finding 08:33:
    the Hapoalim export has no transaction-type code). None otherwise."""
    if r.get("source") != "checking" or is_system_row(r):
        return None     # r3.4b-r1 (איפכא): a system row (a Max debit with «עבור:», a settlement, a reversal…) is never «קבוע»
    if STANDING_ORDER_RX.search(norm_text(r.get("desc"))):
        return "standing_order"
    memo = norm_text(r.get("memo"))
    if DIRECT_DEBIT_MEMO in memo and not any(m in memo for m in NOT_DIRECT_DEBIT_MEMO):
        return "direct_debit"
    return None


def fixed_of(r, flag, recurring_ids):
    """-> (is_fixed, fixed_origin, fixed_kind) for one COUNTED row (caller checks contrib). A system row is never fixed; for every
    other row manual always wins (false too)."""
    cat = r.get("cat") or ""
    if is_system_row(r):
        # r3.4b-r2 (איפכא nit 2): a system row is never «קבוע» by any origin, also not as «recurrence» when it happens to form a
        # fixed-amount checking series (e.g. the same Max debit every month), and a merchant flag does not apply to it either
        return False, None, None
    if flag is not None and flag.get("is_fixed") is not None:
        if not flag["is_fixed"]:
            return False, None, None
        return True, "manual", flag.get("fixed_kind") or T.fixed_kind_of(cat)
    kind_hint = flag.get("fixed_kind") if flag else None
    m = checking_marker(r)
    if m:
        return True, m, kind_hint or T.fixed_kind_of(cat)
    if r.get("source") == "credit":
        if r.get("installment"):
            return True, "recurrence", kind_hint or "installment"
        if r.get("series_id") in recurring_ids:
            k = T.fixed_kind_of(cat)
            return True, "recurrence", kind_hint or (k if k != "other" else "subscription")
    if cat in T.COMMITMENT_SUBS:
        return True, "category", kind_hint or T.fixed_kind_of(cat)
    if r.get("source") != "credit" and r.get("series_id") in recurring_ids:   # r3.3 kept: an unmarked fixed monthly checking series
        return True, "recurrence", kind_hint or T.fixed_kind_of(cat)
    return False, None, None
