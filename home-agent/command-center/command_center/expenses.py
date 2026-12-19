"""Expenses page (web "הוצאות"): READ-ONLY aggregates over the Hapoalim checking archive and the Cal card archive.

Sources (the existing read-only compose mounts; this module never writes, locks or syncs anything):
  * checking: hapoalim.ARCHIVE_DIR (/hapoalim-archive) month files hapoalim-<acct4>-YYYY-MM.csv (hapoalim_archive.py)
  * cards:    cal._archive_dir(<id>) for every Cal account in the runner's registry mirror (/cal-archive/cards/<id>/,
              legacy root for cal-main before the migration), cal-card-<last4>-YYYY-MM.csv + -pending.csv (cal_archive.py)
  * fetch status: the runners' sanitized spool files (last-status.json) via hapoalim.py / cal.py, read-only.

Dedupe: the archives' own keys (k2 / c1) are the truth: rows sharing (date, amount, reference) are distinct
transactions when their keys differ. Superseded checking rows and pending rows never count in totals.

Double counting: a checking debit that pays a Cal statement is matched to the itemized Cal rows (per card and per Cal
account, grouped by charge_date; |debit| within 1% of the group's net, dated -3..+5 days) and excluded. A
card-company-looking debit with no itemized match is "card_not_itemized" (other issuers) and counted once; one that sits
next to an UNMATCHED Cal group (closest one, within 20%) is "card_settlement_unmatched" and excluded (flagged).

Privacy: nothing that identifies an account or card leaves this module: no account/card digits, references, balances,
memo, dedupe keys or file names. Accounts/cards are labels + opaque ids (hapoalim-1, cal-main/card-1); transaction ids
are a hash of the archive key. Merchant names are normalized (digits stripped) and can be switched off.

Switches (env wins over the file; the file is re-read when it changes, no restart needed):
  EXPENSES_ENABLED        1 | 0                   /data/expenses.json {"enabled": bool}
  EXPENSES_SHOW_MERCHANTS 1 | 0                   {"show_merchants": bool}   0 = no merchant names anywhere (category only)
  EXPENSES_CAL_MONTH      charge | purchase        {"cal_month": "..."}       month a card row belongs to
  labels: {"labels": {"hapoalim-1": "עו״ש", "cal-main": "כאל", "cal-main/card-1": "כרטיס ראשי"}};
          defaults DEFAULT_LABELS = hapoalim-1 "עו״ש", cal-2 "כאל 2" (the file wins). 0021.1: a file label may end
          in ONE 4-digit group after a word (a card's last 4); any other run of 3+ digits is masked
"""

import hashlib
import json
import os
import re
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import cal
from . import cal_archive
from . import hapoalim
from . import hapoalim_archive
from . import expenses_rules
from . import expenses_v2
from . import expenses_insights
from . import expenses_r34 as R34
from .router import HTTPResult

TZ = ZoneInfo("Asia/Jerusalem")
CONFIG_PATH = Path(os.environ.get("EXPENSES_CONFIG", "/data/expenses.json"))
YM = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MATCH_TOL = 0.01
UNMATCHED_TOL = 0.20
WINDOW_BEFORE, WINDOW_AFTER = 3, 5
ILS = {"ILS", "NIS", "₪", ""}
SETTLEMENT_KEYWORDS = ("כאל", "כ.א.ל", "ויזה", "visa", "cal ", "ישראכרט", "isracard", "מקס", "max it", "max ",
                       "לאומי קארד", "לאומי ויזה", "אמריקן אקספרס", "אמקס", "amex", "דיינרס", "diners",
                       "כרטיסי אשראי", "כרטיס אשראי", "כרטיסי אשר", "חיוב כרטיס", "מסטרקארד", "mastercard")
TRANSFER_KEYWORDS = ("פקדון", "פיקדון", "חסכון", "חיסכון", "קופת גמל", "קרן השתלמות", "השקעה", "ני\"ע", "ניע ",
                     # r3.4 (live finding 08:33: 2,400 ₪ of «הפקדות קופ"ג» counted as spend in 09/2026; «= savings»: Ben via בלבוסטע's card, 22:51): savings, never spend
                     "קופ\"ג", "קופ״ג", "קופג ", "ני״ע", "ניירות ערך")   # r3.4b-r1 (איפכא): only «קרן השתלמות», never «השתלמות» alone (a course)
CHECKING_CATEGORY = "עו״ש — כללי"
CHECKING_LABEL = "עו״ש הפועלים"
MAX_MONTHS = 24
_lock = threading.Lock()
_cache = {"sig": None, "data": None}
_cfg_cache = {"sig": None, "cfg": {}}
_DEDUP = {"checking": 0, "credit": 0}     # r3.4: rows the read-time dedup collapsed in the last build (counts only)


# ------------------------------------------------------------------------------------------------- config
def _now():
    return time.time()


def _file_cfg():
    try:
        st = CONFIG_PATH.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    if _cfg_cache["sig"] != sig:
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            _cfg_cache["cfg"] = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            _cfg_cache["cfg"] = {}
        _cfg_cache["sig"] = sig
    return _cfg_cache["cfg"]


def _flag(env_name, key, default):
    v = os.environ.get(env_name, "").strip().lower()
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    fv = _file_cfg().get(key)
    return fv if isinstance(fv, bool) else default


# Ben's labels (2026-10-26). They win over the registry/default labels; the config file's "labels" wins over them.
DEFAULT_LABELS = {"hapoalim-1": "עו״ש", "cal-2": "כאל 2"}


def settings():
    """Defaults (Ben 2026-10-26): enabled, merchants shown, Cal by charge month, DEFAULT_LABELS."""
    cm = os.environ.get("EXPENSES_CAL_MONTH", "").strip().lower() or str(_file_cfg().get("cal_month") or "").lower()
    labels = _file_cfg().get("labels")
    merged = dict(DEFAULT_LABELS)
    if isinstance(labels, dict):
        merged.update({str(k): _mask_label(str(v))[:LABEL_MAX] for k, v in labels.items()})   # mask FIRST, then cut
    return {"enabled": _flag("EXPENSES_ENABLED", "enabled", True),
            "show_merchants": _flag("EXPENSES_SHOW_MERCHANTS", "show_merchants", True),
            "cal_month": cm if cm in ("charge", "purchase") else "charge",
            "labels": merged}


# ------------------------------------------------------------------------------------------------- helpers
def _mask(s):
    """Any run of 3+ digits becomes '…' (labels / merchant names never carry an account or card number)."""
    return re.sub(r"\d{3,}", "…", s or "")


# r3.4 (CONTRACT-ANSWERS א.1, Ben 09:40 «account_label must not end in 4 digits»): the 0021.1 exception (a config label could keep
# a card's last 4, "כאל 0000") is GONE. No label carries a run of 3+ digits; a trailing number group is dropped («כאל 0000» -> «כאל»).
LABEL_MAX = 40


def _mask_label(s):
    """Labels from Ben's own config file and the registry: R34.clean_label (3+ digits masked, a trailing masked group dropped).
    Cut to LABEL_MAX only AFTER cleaning, so a cut can never expose part of a number."""
    return R34.clean_label(s or "") or "—"


def _r2(x):
    return round(float(x) + 0.0, 2)


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def _ym_now(now=None):
    return datetime.fromtimestamp(_now() if now is None else now, TZ).strftime("%Y-%m")


def _today(now=None):
    return datetime.fromtimestamp(_now() if now is None else now, TZ).strftime("%Y-%m-%d")


def _add_months(ym, n):
    return cal_archive.add_months(ym, n)


def _month_end(ym):
    return cal_archive.month_end(ym)


def _add_days(d, n):
    return (date.fromisoformat(d) + timedelta(days=n)).isoformat()


def _norm(s):
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def merchant_name(desc):
    """Display/grouping name: digits and punctuation runs stripped, legal suffixes dropped, <= 40 chars."""
    s = re.sub(r"\d+", " ", str(desc or ""))
    s = re.sub(r"\bבע\"?מ\b|\bבעמ\b|\bltd\.?\b|\bינ'?\b", " ", s, flags=re.I)
    s = re.sub(r"[\*#_/\\|,;:!?()\[\]{}<>~^=+]+", " ", s)
    s = re.sub(r"[-.'\"]+(?=\s|$)", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -.'\"")
    return s[:40] or "—"


def _is_settlement(desc):
    d = " " + _norm(desc) + " "
    return any(k in d for k in SETTLEMENT_KEYWORDS)


def _is_transfer(desc):
    d = " " + _norm(desc) + " "
    return any(k in d for k in TRANSFER_KEYWORDS)


def _tx_id(key):
    return "tx_" + hashlib.sha256(("expenses|" + str(key)).encode()).hexdigest()[:16]


def _iso_ts(v):
    x = _f(v)
    if not x or x <= 0:
        return None
    return datetime.fromtimestamp(x, TZ).isoformat(timespec="seconds")


# ------------------------------------------------------------------------------------------------- sources
def _hap_dir():
    return Path(hapoalim.ARCHIVE_DIR)


def _cal_accounts():
    """[(id, label, dir)] from the registry mirror (cal-main only when missing)."""
    out = []
    try:
        reg = cal._registry()["accounts"]
    except Exception:
        reg = [{"id": "cal-main", "label": "Cal"}]
    for a in reg:
        try:
            d = cal._archive_dir(a["id"])
        except Exception:
            continue
        out.append((a["id"], a.get("label") or a["id"], Path(d)))
    return out


def _files_sig():
    sig = []
    hd = _hap_dir()
    if hd.is_dir():
        for p in sorted(hd.glob("hapoalim-????-????-??.csv")) + [hd / hapoalim_archive.COVERAGE_NAME]:
            try:
                st = p.stat()
                sig.append((str(p), st.st_mtime_ns, st.st_size))
            except OSError:
                pass
    for aid, label, d in _cal_accounts():
        sig.append(("acct", aid, label, str(d)))
        if d.is_dir():
            for p in sorted(d.glob("cal-card-*.csv")) + [d / cal_archive.COVERAGE_NAME]:
                try:
                    st = p.stat()
                    sig.append((str(p), st.st_mtime_ns, st.st_size))
                except OSError:
                    pass
    s = settings()
    sig.append(("cfg", s["cal_month"], s["show_merchants"], json.dumps(s["labels"], sort_keys=True)))
    sig.append(("month", _ym_now()))
    return tuple(sig)


def _load_checking(labels):
    hd = _hap_dir()
    accts, rows, pending = {}, [], []
    if not hd.is_dir():
        return accts, rows, pending, False
    by_acct = {}
    for p in sorted(hd.glob("hapoalim-????-????-??.csv")):
        m = hapoalim_archive.ARCHIVE_NAME_RE.match(p.name)
        if m:
            by_acct.setdefault(m.group(1), []).append((m.group(2), p))
    for i, acct4 in enumerate(sorted(by_acct), 1):
        aid = f"hapoalim-{i}"
        label = labels.get(aid) or (CHECKING_LABEL if len(by_acct) == 1 else f"{CHECKING_LABEL} {i}")
        accts[aid] = {"account_id": aid, "account_label": label, "source": "checking", "acct4": acct4,
                      "months": [], "rows": 0}
        for ym, p in sorted(by_acct[acct4]):
            accts[aid]["months"].append(ym)
            for r in hapoalim_archive.read_month_rows(p):
                st = r.get("status") or "completed"
                if st == "superseded":
                    continue
                amt = _f(r.get("amount"))
                if amt is None or not ISO.fullmatch(str(r.get("date") or "")):
                    continue
                cur = str(r.get("currency") or "ILS").strip().upper()
                row = {"source": "checking", "account_id": aid, "date": r["date"], "month": r["date"][:7],
                       "amount": amt, "desc": r.get("description") or "", "key": r.get("dedupe_key") or "",
                       "category": None, "ils": cur in ILS, "currency": cur, "status": st,
                       "card": None, "installment": None, "charge_date": None,
                       # r3.4: internal only, never published (the memo may name a person): the «עבור:» marker + dedup
                       "memo": r.get("memo") or "", "ref": str(r.get("reference") or "").strip()}
                if st == "pending":
                    pending.append(row)
                else:
                    rows.append(row)
    # r3.4 (REPORT #3, Ben: stable key + occurrence): the same transaction under a drifting raw key is counted once
    rows, dropped = R34.dedup_rows(rows, R34.checking_k3, lambda r: r["ref"])
    for a in accts.values():
        a["rows"] = sum(1 for r in rows if r["account_id"] == a["account_id"])
    _DEDUP["checking"] = dropped
    return accts, rows, pending, True


def _load_cards(labels, cal_month):
    accts, rows, pending, any_dir = {}, [], [], False
    for aid, reg_label, d in _cal_accounts():
        if not d.is_dir():
            continue
        any_dir = True
        cards = sorted({m.group(1) for p in d.glob("cal-card-*.csv")
                        for m in [cal_archive.MONTH_NAME_RE.match(p.name) or cal_archive.PENDING_NAME_RE.match(p.name)] if m})
        card_alias = {c: f"card-{i}" for i, c in enumerate(cards, 1)}
        label = labels.get(aid) or ("כאל" if reg_label in ("Cal", aid) and aid == "cal-main" else _mask_label(reg_label))
        node = {"account_id": aid, "account_label": label, "source": "credit", "dir": d, "months": set(), "rows": 0,
                "cards": {card_alias[c]: labels.get(f"{aid}/{card_alias[c]}") or f"כרטיס {i}"
                          for i, c in enumerate(cards, 1)}}
        accts[aid] = node
        for p in sorted(d.glob("cal-card-*.csv")):
            m = cal_archive.MONTH_NAME_RE.match(p.name)
            pm = cal_archive.PENDING_NAME_RE.match(p.name)
            if not (m or pm):
                continue
            card = (m or pm).group(1)
            if m:
                node["months"].add(m.group(2))
            for r in cal_archive.read_rows(p):
                amt = _f(r.get("amount"))
                if amt is None:
                    continue
                st = r.get("status") or "completed"
                bm = r.get("billing_month") or ""
                cd, pd = r.get("charge_date") or "", r.get("purchase_date") or ""
                if cal_month == "purchase" and ISO.fullmatch(pd):
                    month = pd[:7]
                elif ISO.fullmatch(cd):
                    month = cd[:7]
                else:
                    month = bm or (pd[:7] if ISO.fullmatch(pd) else "")
                n, t = r.get("installment_number") or "", r.get("installment_total") or ""
                inst = {"n": int(n), "of": int(t)} if n.isdigit() and t.isdigit() and int(t) > 1 else None
                cur = str(r.get("currency") or "ILS").strip().upper()
                row = {"source": "credit", "account_id": aid, "card": card_alias[card], "date": pd or cd,
                       "month": month, "billing_month": bm, "charge_date": cd or None, "amount": amt,
                       "desc": r.get("description") or "", "key": r.get("dedupe_key") or "",
                       "category": (r.get("category") or "").strip() or None, "ils": cur in ILS, "currency": cur,
                       "status": st, "installment": inst, "ident": str(r.get("identifier") or "").strip()}
                if st == "pending" or pm:
                    row["status"] = "pending"
                    pending.append(row)
                elif YM.fullmatch(month):
                    rows.append(row)
                    node["rows"] += 1
        node["months"] = sorted(node["months"])
    # r3.4 (REPORT #10): Cal keys hold the raw description too; same stable-key collapse (identifier = the reference)
    rows, dropped = R34.dedup_rows(rows, R34.card_k3, lambda r: r.get("ident") or "")
    for a in accts.values():
        a["rows"] = sum(1 for r in rows if r["account_id"] == a["account_id"])
    _DEDUP["credit"] = dropped
    return accts, rows, pending, any_dir


# ------------------------------------------------------------------------------------------------- matching
def classify(checking, cards):
    """Mark checking rows: kind in spend|income|transfer|card_settlement_matched|card_settlement_unmatched|
    card_not_itemized. Returns stats. Card rows get kind spend|refund."""
    for r in cards:
        r["kind"] = "refund" if r["amount"] > 0 else "spend"
    debits = [r for r in checking if r["amount"] < 0]
    for r in checking:
        r["kind"] = "income" if r["amount"] > 0 else "spend"
        r["_used"] = False
    groups = {}
    today = _today()
    stats = {"groups": 0, "matched_card_level": 0, "matched_account_level": 0, "unmatched_groups": 0,
             "future_groups": 0}
    for r in cards:
        if r["ils"] and r.get("charge_date") and ISO.fullmatch(r["charge_date"]):
            if r["charge_date"] > today:     # statement not debited yet (upcoming billing month): nothing to match
                stats["future_groups"] += (r["account_id"], r["card"], r["charge_date"]) not in groups
            groups.setdefault((r["account_id"], r["card"], r["charge_date"]), []).append(r)
    groups = {g: v for g, v in groups.items() if g[2] <= today}

    def best_for(net, cd):
        lo, hi = _add_days(cd, -WINDOW_BEFORE), _add_days(cd, WINDOW_AFTER)
        best = None
        for r in debits:
            if r["_used"] or not (lo <= r["date"] <= hi):
                continue
            rel = abs(abs(r["amount"]) - net) / net
            key = (rel, 0 if _is_settlement(r["desc"]) else 1, r["date"])
            if best is None or key < best[0]:
                best = (key, r)
        return best

    matched = set()
    for g in sorted(groups, key=lambda k: -abs(sum(x["amount"] for x in groups[k]))):
        net = -sum(x["amount"] for x in groups[g])
        if net < 0.005:
            continue
        stats["groups"] += 1
        b = best_for(net, g[2])
        if b and b[0][0] <= MATCH_TOL:
            b[1]["_used"] = True
            b[1]["kind"] = "card_settlement_matched"
            matched.add(g)
            stats["matched_card_level"] += 1
    acc_groups = {}
    for g in groups:
        if g not in matched:
            acc_groups.setdefault((g[0], g[2]), []).append(g)
    unmatched_windows = []
    for (aid, cd), gs in sorted(acc_groups.items()):
        net = -sum(x["amount"] for g in gs for x in groups[g])
        if net < 0.005:
            continue
        b = best_for(net, cd)
        if b and b[0][0] <= MATCH_TOL:
            b[1]["_used"] = True
            b[1]["kind"] = "card_settlement_matched"
            stats["matched_account_level"] += len(gs)
        else:
            stats["unmatched_groups"] += len(gs)
            unmatched_windows.append((net, cd))
    # An unmatched Cal statement still has to be paid from checking: the ONE closest card-company-looking debit in
    # its window (within 20%) is taken as its settlement and excluded, so the itemized rows are not counted twice.
    for net, cd in unmatched_windows:
        lo, hi = _add_days(cd, -WINDOW_BEFORE), _add_days(cd, WINDOW_AFTER)
        cands = [(abs(abs(r["amount"]) - net) / net, r["date"], id(r), r) for r in debits
                 if r["kind"] == "spend" and lo <= r["date"] <= hi and _is_settlement(r["desc"])]
        cands = [c for c in cands if c[0] <= UNMATCHED_TOL]
        if cands:
            min(cands, key=lambda c: c[:3])[3]["kind"] = "card_settlement_unmatched"
    for r in checking:
        if r["kind"] != "spend":
            continue
        if _is_settlement(r["desc"]):
            r["kind"] = "card_not_itemized"
        elif _is_transfer(r["desc"]):
            r["kind"] = "transfer"
    for r in checking:
        r.pop("_used", None)
    stats["settlements_matched"] = sum(1 for r in checking if r["kind"] == "card_settlement_matched")
    stats["settlements_unmatched_near_cal"] = sum(1 for r in checking if r["kind"] == "card_settlement_unmatched")
    stats["card_not_itemized"] = sum(1 for r in checking if r["kind"] == "card_not_itemized")
    return stats


COUNTED = {"spend", "refund", "card_not_itemized", "cal_delta", "cal_no_detail", "cal_refund"}   # 0028: + the ledger's system rows


def _contrib(r):
    """ILS amount this row adds to spend (positive = spend), or None when it does not count."""
    if not r["ils"] or r["status"] == "pending" or r["kind"] not in COUNTED:
        return None
    return -r["amount"]


# ------------------------------------------------------------------------------------------------- dataset
def _build():
    s = settings()
    chk_accts, chk, chk_pend, has_h = _load_checking(s["labels"])
    card_accts, crd, crd_pend, has_c = _load_cards(s["labels"], s["cal_month"])
    stats = classify(chk, crd)
    stats["reversed_pairs"] = R34.mark_reversals(chk)        # r3.4 (Ben via בלבוסטע's card, 22:51): a debit the bank returned = net 0
    stats["dedup_dropped"] = dict(_DEDUP)
    # 0028: the B1-r6 card ledger replaces 0021's settlement labels (incl. the 20% fallback); system rows for the gaps
    tmp = {"card_accounts": card_accts}
    gmonths = {}
    for r in crd:
        if r["ils"] and r["status"] != "pending" and ISO.fullmatch(r.get("charge_date") or ""):
            gmonths.setdefault(r["charge_date"][:7], set()).add(r["account_id"])
    partial, missing, seen = set(), set(), set()
    for m in sorted(gmonths):
        if seen - gmonths[m]:
            missing.add(m)
        seen |= gmonths[m]
        try:
            if _card_coverage(m, tmp) != "complete":
                partial.add(m)
        except Exception:
            partial.add(m)
    led = expenses_v2.apply_ledger(chk, crd, _synced_through(chk), frozenset(partial), frozenset(missing))
    stats["ledger"] = led["stats"]
    return {"settings": s, "checking_accounts": chk_accts, "card_accounts": card_accts, "rows": chk + crd + led["synthetic"],
            "pending": chk_pend + crd_pend, "has_checking": has_h, "has_cards": has_c, "match": stats,
            "ledger": {"months": led["months"], "recon": led["recon"]}}


def _synced_through(chk):
    """0028: last date the checking archive covers = the newer of the newest completed row and the last OK fetch day."""
    best = max((r["date"] for r in chk), default=None)
    try:
        last = hapoalim._read_json(Path(hapoalim.SPOOL_DIR) / "last-status.json") or {}
        if str(last.get("status") or "") in ("DONE", "COVERED") and _f(last.get("finishedAt")):
            d = datetime.fromtimestamp(_f(last["finishedAt"]), TZ).date().isoformat()
            best = max(best or d, min(d, _today()))
    except Exception:
        pass
    return best


def dataset():
    sig = _files_sig()
    with _lock:
        if _cache["sig"] != sig or _cache["data"] is None:
            _cache["data"] = _build()
            _cache["sig"] = sig
        return _cache["data"]


def _require():
    s = settings()
    if not s["enabled"]:
        raise HTTPResult(503, {"error": "expenses_disabled"})
    ds = dataset()
    if not ds["has_checking"] and not ds["has_cards"]:
        raise HTTPResult(503, {"error": "archive_unavailable"})
    try:
        expenses_v2.annotate(ds)      # 0028: categories (rules/overrides) are part of every total
    except expenses_rules.StoreError:
        raise HTTPResult(503, {"error": "rules_store_unreadable"})
    return ds


# ------------------------------------------------------------------------------------------------- coverage
def _checking_coverage(ym, ds, now=None):
    now = _now() if now is None else now
    if not ds["has_checking"] or not ds["checking_accounts"]:
        return "none"
    cur = _ym_now(now)
    if ym > cur:
        return "none"
    gaps = hapoalim_archive.uncovered_gaps(_hap_dir(), f"{ym}-01", _month_end(ym), now=now)
    has_file = any(ym in a["months"] for a in ds["checking_accounts"].values())
    if not gaps:
        return "to_date" if ym == cur else "complete"
    full = gaps == [{"from": f"{ym}-01", "to": min(_month_end(ym), _today(now))}]
    return "partial" if (has_file or not full) else "none"


def _card_coverage(ym, ds, now=None):
    now = _now() if now is None else now
    if not ds["card_accounts"]:
        return "none"
    states = []
    for a in ds["card_accounts"].values():
        cov = cal_archive.load_coverage(a["dir"])
        cards = list(cov.get("cards_seen") or sorted(cov.get("cards") or {}))
        st = cal_archive.month_state(cov, ym, cards, now)
        has = ym in a["months"]
        if ym > _ym_now(now):
            states.append("upcoming" if has else "none")
        elif st["covered"]:
            states.append("complete")
        elif st["open"]:
            states.append("open" if has else "none")
        else:
            states.append("partial" if has else "none")
    if all(v == "complete" for v in states):
        return "complete"
    if all(v == "none" for v in states):
        return "none"
    for v in ("partial", "open", "upcoming"):
        if v in states:
            return v
    return "partial"


# ------------------------------------------------------------------------------------------------- aggregation
def _month_totals(ds, ym):
    t = {"checking": 0.0, "credit": 0.0, "card_not_itemized": 0.0, "income": 0.0, "transfers_excluded": 0.0,
         "settlements_excluded": 0.0, "non_ils_count": 0, "count": 0, "user_excluded": 0.0}
    for r in ds["rows"]:
        if r["month"] != ym:
            continue
        if not r["ils"]:
            t["non_ils_count"] += 1
            continue
        k = r["kind"]
        if k in COUNTED and r["status"] != "pending" and (r.get("cat") or "").startswith("x_"):
            t["user_excluded"] += -r["amount"]      # 0028: moved out of spend by a rule / override (x_savings, x_own_transfer, x_loan_repayment)
            continue
        if k in ("cal_delta", "cal_no_detail", "cal_refund"):
            t["card_not_itemized"] += -r["amount"]  # 0028: cards_unitemized system rows (Cal gap / no-detail month / Cal refund)
            t["count"] += 1
            continue
        if k == "card_refund_settled":
            t["settlements_excluded"] += -r["amount"]
            continue
        if k == "reversed":                         # r3.4: a returned debit and its return, net 0: not spend, not income
            continue
        if k == "income":
            t["income"] += r["amount"]
        elif k == "transfer":
            t["transfers_excluded"] += -r["amount"]
        elif k in ("card_settlement_matched", "card_settlement_unmatched"):
            t["settlements_excluded"] += -r["amount"]
        elif k == "card_not_itemized":
            t["card_not_itemized"] += -r["amount"]
            t["count"] += 1
        elif r["source"] == "checking":
            t["checking"] += -r["amount"]
            t["count"] += 1
        else:
            t["credit"] += -r["amount"]
            t["count"] += 1
    pend = [r for r in ds["pending"] if r["ils"] and (r["month"] == ym or (not r["month"] and ym == _ym_now()))]
    return {"total_ils": _r2(t["checking"] + t["credit"] + t["card_not_itemized"]),
            "by_source": {"checking": _r2(t["checking"]), "credit": _r2(t["credit"])},
            "card_not_itemized": _r2(t["card_not_itemized"]), "income": _r2(t["income"]),
            "transfers_excluded": _r2(t["transfers_excluded"]), "settlements_excluded": _r2(t["settlements_excluded"]),
            "transactions": t["count"], "non_ils_count": t["non_ils_count"], "user_excluded": _r2(t["user_excluded"]),
            "pending": {"count": len(pend), "ils": _r2(sum(-r["amount"] for r in pend))}}


def _month_entry(ds, ym, now=None):
    out = {"month": ym, **_month_totals(ds, ym),
           "coverage": {"checking": _checking_coverage(ym, ds, now), "credit": _card_coverage(ym, ds, now)},
           "upcoming": ym > _ym_now(now), "partial": ym >= _ym_now(now), **expenses_v2.month_flags(ds, ym)}   # 0028 (r6 §5 + R6-1)
    return out


def _upcoming_months(ds, now=None):
    cur = _ym_now(now)
    return sorted({r["month"] for r in ds["rows"] if r["month"] > cur})


def _show(ds, name):
    return name if ds["settings"]["show_merchants"] else None


def _category(r):
    """r1 (REPORT §4B): the TAXONOMY label (sub label for a row) — no longer Cal's raw sector (that stays in issuer_category)."""
    ref = expenses_v2._ref(r.get("cat"))
    if ref:
        return ref["label"]
    return r["category"] or (CHECKING_CATEGORY if r["source"] == "checking" else "ללא קטגוריה")


def _group_of(r):
    """r1: (group id, group label) of a counted row from the taxonomy; x_* / uncategorized-less rows -> the "other" group."""
    cat = r.get("cat") or ""
    if cat in expenses_v2.T.SUBS:
        g = expenses_v2.T.SUBS[cat][0]
        return g, expenses_v2.T.GROUP_LABEL[g]
    return "other", expenses_v2.T.GROUP_LABEL["other"]


def _rows_in(ds, ym):
    return [r for r in ds["rows"] if r["month"] == ym and expenses_v2.contrib(r) is not None]


def _recurring(ds, now=None):
    cur = _ym_now(now)
    months = [_add_months(cur, -i) for i in range(1, 5)]
    per = {}
    for r in ds["rows"]:
        if r["month"] in months and _contrib(r) is not None and r["kind"] == "spend" and not r["installment"]:
            per.setdefault(merchant_name(r["desc"]), {}).setdefault(r["month"], 0.0)
            per[merchant_name(r["desc"])][r["month"]] += _contrib(r)
    out = []
    for name, mm in per.items():
        vals = sorted(v for v in mm.values() if v > 0)
        if len(vals) < 3:
            continue
        med = vals[len(vals) // 2]
        if med <= 0 or (vals[-1] - vals[0]) > 0.15 * med:
            continue
        cats = [_category(r) for r in ds["rows"] if merchant_name(r["desc"]) == name and r["month"] in months]
        out.append({"merchant": _show(ds, name), "category": max(set(cats), key=cats.count) if cats else None,
                    "monthly": _r2(med), "months_seen": len(vals), "last_month": max(mm)})
    out.sort(key=lambda x: -x["monthly"])
    return out[:20]


def _installments(ds, ym):
    out = []
    for r in ds["rows"]:
        if r["month"] == ym and r["installment"] and _contrib(r) is not None:
            n, of = r["installment"]["n"], r["installment"]["of"]
            out.append({"merchant": _show(ds, merchant_name(r["desc"])), "category": _category(r),
                        "per_month": _r2(_contrib(r)), "n": n, "of": of, "remaining_months": max(0, of - n),
                        "account_id": r["account_id"]})
    out.sort(key=lambda x: -x["per_month"])
    return out


def _anomalies(ds, ym):
    """Categories well above their own history. A category is averaged only over the previous months in which its
    source (checking / credit) has data, so a card archive that starts later is not a spike."""
    prev = [_add_months(ym, -i) for i in range(1, 7)]
    cur, hist, srcs = {}, {}, {}
    for r in ds["rows"]:
        c = _contrib(r)
        if c is None:
            continue
        name = _group_of(r)[1]                     # r1: taxonomy groups (was Cal's raw sector)
        if r["month"] == ym:
            cur[name] = cur.get(name, 0.0) + c
            srcs.setdefault(name, set()).add(r["source"])
        elif r["month"] in prev:
            hist.setdefault(name, {}).setdefault(r["month"], 0.0)
            hist[name][r["month"]] += c
    data_months = {}
    for r in ds["rows"]:
        if r["month"] in prev:
            data_months.setdefault(r["source"], set()).add(r["month"])
    out = []
    for name, v in cur.items():
        months = set().union(*(data_months.get(s, set()) for s in srcs.get(name, ())))
        if len(months) < 2:
            continue
        avg = sum((hist.get(name) or {}).values()) / len(months)
        if avg > 0 and v > 1.4 * avg and v - avg >= 100:
            out.append({"kind": "category_above_avg", "name": name, "spend": _r2(v), "avg": _r2(avg),
                        "pct": _r2(100.0 * (v - avg) / avg), "avg_months": len(months)})
    out.sort(key=lambda x: -x["pct"])
    return out[:5]


# ------------------------------------------------------------------------------------------------- endpoints
def _q1(query, name, default=None):
    v = (query or {}).get(name)
    return v[0] if isinstance(v, list) and v else default


def _accounts_pub(ds):
    out = [{"account_id": a["account_id"], "account_label": a["account_label"], "source": "checking"}
           for a in ds["checking_accounts"].values()]
    out += [{"account_id": a["account_id"], "account_label": a["account_label"], "source": "credit",
             "cards": [{"card_id": f"{a['account_id']}/{k}", "card_label": v} for k, v in sorted(a["cards"].items())]}
            for a in ds["card_accounts"].values()]
    return out


def summary(_payload=None, query=None):
    ds = _require()
    raw = _q1(query, "months", "12")
    if not str(raw).isdigit() or not 1 <= int(raw) <= MAX_MONTHS:
        raise HTTPResult(400, {"error": "bad_request", "detail": f"months must be 1..{MAX_MONTHS}"})
    n = int(raw)
    cur = _ym_now()
    months = [_add_months(cur, -i) for i in range(n - 1, -1, -1)]
    series = [_month_entry(ds, m) for m in months]
    upcoming = [_month_entry(ds, m) for m in _upcoming_months(ds)]
    past = [e for e in series if e["month"] < cur and e["coverage"]["checking"] != "none" and e["transactions"]][-6:]
    return {"generated_at": datetime.fromtimestamp(_now(), TZ).isoformat(timespec="seconds"), "currency": "ILS",
            "current_month": cur, "cal_month": ds["settings"]["cal_month"],
            "months": series, "upcoming": upcoming,
            "avg_6m_total_ils": _r2(sum(e["total_ils"] for e in past) / len(past)) if past else None,
            "avg_months": len(past),
            "double_count": {k: ds["match"][k] for k in ("settlements_matched", "settlements_unmatched_near_cal",
                                                           "card_not_itemized", "unmatched_groups", "future_groups")},
            "accounts": _accounts_pub(ds)}


def month(_payload=None, query=None):
    ds = _require()
    ym = _q1(query, "month", "")
    if not YM.fullmatch(str(ym)):
        raise HTTPResult(400, {"error": "bad_request", "detail": "month must be YYYY-MM"})
    entry = _month_entry(ds, ym)
    rows = _rows_in(ds, ym)

    def tot(m):
        return _month_totals(ds, m)["total_ils"]
    prev = tot(_add_months(ym, -1))
    hist = [tot(_add_months(ym, -i)) for i in range(1, 7)]
    hist = [h for h in hist if h > 0]
    avg6 = sum(hist) / len(hist) if hist else 0
    by_acct = {}
    for r in rows:
        by_acct[r["account_id"]] = by_acct.get(r["account_id"], 0.0) + expenses_v2.contrib(r)
    labels = {a["account_id"]: a["account_label"] for a in _accounts_pub(ds)}
    cats, merch = {}, {}
    card_rows = [r for r in ds["rows"] if r["source"] == "credit" and r["month"] == ym]
    filled = sum(1 for r in card_rows if r["category"])
    for r in rows:
        c = _group_of(r)                            # r1 (REPORT §4B): (group id, label) from the taxonomy, not Cal's sector
        cats.setdefault(c, [0.0, 0])
        cats[c][0] += expenses_v2.contrib(r)
        cats[c][1] += 1
        if r["kind"] not in ("card_not_itemized", "cal_delta", "cal_no_detail", "cal_refund"):
            mn = merchant_name(r["desc"])
            merch.setdefault(mn, [0.0, 0, {}])
            merch[mn][0] += expenses_v2.contrib(r)
            merch[mn][1] += 1
            merch[mn][2][c] = merch[mn][2].get(c, 0) + 1
    fill = (filled / len(card_rows)) if card_rows else 0.0
    top = sorted(merch.items(), key=lambda kv: -kv[1][0])[:10] if ds["settings"]["show_merchants"] else []
    return {**entry, "cal_month": ds["settings"]["cal_month"],
            "delta_prev_pct": _r2(100.0 * (entry["total_ils"] - prev) / prev) if prev > 0 else None,
            "delta_avg6_pct": _r2(100.0 * (entry["total_ils"] - avg6) / avg6) if avg6 > 0 else None,
            "by_account": sorted(({"account_id": k, "account_label": labels.get(k, k), "total_ils": _r2(v)}
                                  for k, v in by_acct.items()), key=lambda x: -x["total_ils"]),
            "categories": {"available": bool(rows), "basis": "taxonomy", "fill_rate": _r2(fill),   # r1: every counted row has a group
                           "items": sorted(({"id": k[0], "name": k[1], "total_ils": _r2(v[0]), "count": v[1]} for k, v in cats.items()),
                                           key=lambda x: (-x["total_ils"], x["id"]))},
            "top_merchants": [{"merchant": k, "total_ils": _r2(v[0]), "count": v[1],
                               "category": max(v[2], key=lambda g: (v[2][g], g))[1],
                               "category_id": max(v[2], key=lambda g: (v[2][g], g))[0]} for k, v in top],
            "merchants_hidden": not ds["settings"]["show_merchants"],
            "recurring": _recurring(ds), "installments": _installments(ds, ym), "anomalies": _anomalies(ds, ym),
            **expenses_v2.month_extra(ds, ym), "data_version": expenses_v2.data_version(ds),
            "insights": expenses_insights.build(ds, ym)}          # r1 (REPORT §1): the same object as GET /v1/expenses/insights


def _tx_pub(ds, r, labels, cards, rules=None):
    amt = r["amount"]
    item = {"id": expenses_v2.tx_id(r),
            "date": r["date"], "month": r["month"], "source": r["source"],
            "merchant": _show(ds, merchant_name(r["desc"])), "category": _category(r),   # r1: the taxonomy label (raw sector = issuer_category)
            "amount": _r2(abs(amt)), "direction": "in" if amt > 0 else "out", "kind": r.get("kind") or "pending",
            "status": r["status"], "account_id": r["account_id"], "account_label": labels.get(r["account_id"]),
            "excluded_from_total": expenses_v2.contrib(r) is None}
    item.update(expenses_v2.tx_extra(ds, r, rules))   # 0028 (r4 §4, r5 §4): category fields, editable, system label/reason_label; r1: rule_template
    if r["source"] == "credit":
        item["card_label"] = cards.get(r["account_id"], {}).get(r["card"])
        item["charge_date"] = r.get("charge_date")
        item["installment"] = r["installment"]
    if not r["ils"]:
        item["currency"] = r["currency"]
    return item


def transactions(_payload=None, query=None):
    ds = _require()
    ym = _q1(query, "month", "")
    src = _q1(query, "source", "all")
    lim = _q1(query, "limit", "50")
    cur = _q1(query, "cursor", "") or ""
    if not YM.fullmatch(str(ym)):
        raise HTTPResult(400, {"error": "bad_request", "detail": "month must be YYYY-MM"})
    if src not in ("all", "checking", "credit"):
        raise HTTPResult(400, {"error": "bad_request", "detail": "source must be all|checking|credit"})
    if not str(lim).isdigit() or not 1 <= int(lim) <= 200:
        raise HTTPResult(400, {"error": "bad_request", "detail": "limit must be 1..200"})
    m = re.fullmatch(r"o(\d{1,6})", cur) if cur else None
    if cur and not m:
        raise HTTPResult(400, {"error": "bad_request", "detail": "bad cursor"})
    off = int(m.group(1)) if m else 0
    rows = [r for r in ds["rows"] if r["month"] == ym]
    rows += [r for r in ds["pending"] if r["month"] == ym or (not r["month"] and ym == _ym_now())]
    if src != "all":
        rows = [r for r in rows if r["source"] == src]
    rows = expenses_v2.tx_filter(rows, query)     # 0028: group / category / uncategorized / merchant_id / series_id
    rows.sort(key=lambda r: (r["date"] or "", r.get("charge_date") or "", r["key"]), reverse=True)
    labels = {a["account_id"]: a["account_label"] for a in _accounts_pub(ds)}
    cards = {a["account_id"]: a["cards"] for a in ds["card_accounts"].values()}
    page = rows[off:off + int(lim)]
    nxt = off + int(lim)
    st = expenses_rules.store()
    rules = st.rules()                            # r1: once per page (rule_template.existing_rule_id)
    out = {"month": ym, "source": src, "total": len(rows), "merchants_hidden": not ds["settings"]["show_merchants"],
           "rules_version": st.rules_version(), "data_version": expenses_v2.data_version(ds),
           "items": [_tx_pub(ds, r, labels, cards, rules) for r in page],
           "next_cursor": f"o{nxt}" if nxt < len(rows) else None, "schema_version": R34.SCHEMA_VERSION}
    if _q1(query, "uncategorized", None) == "1":    # r3.4 (הידור §9): by merchant + totals over the whole filtered list
        out["by_merchant"], out["totals"] = expenses_v2.unclassified_by_merchant(ds, rows)
    return out


def _fetch_state(active, last):
    if active:
        return "running"
    if not last:
        return None
    return "ok" if str(last.get("status") or "") in ("DONE", "COVERED") else "error"


def status(_payload=None, _query=None):
    s = settings()
    if not s["enabled"]:
        raise HTTPResult(503, {"error": "expenses_disabled"})
    ds = dataset()
    out = []
    h_last = hapoalim._read_json(Path(hapoalim.SPOOL_DIR) / "last-status.json") or {}
    h_active = hapoalim._active_request()
    for a in ds["checking_accounts"].values():
        out.append({"account_id": a["account_id"], "account_label": a["account_label"], "source": "checking",
                    "last_fetch_at": _iso_ts(h_last.get("finishedAt")),
                    "last_fetch_status": _fetch_state(h_active, h_last),
                    "documents_count": a["rows"], "files_count": len(a["months"]),
                    "months": [a["months"][0], a["months"][-1]] if a["months"] else None,
                    "missing_months": _missing(a["months"]),
                    "coverage_current_month": _checking_coverage(_ym_now(), ds)})
    if not ds["checking_accounts"]:
        out.append({"account_id": None, "account_label": CHECKING_LABEL, "source": "checking",
                    "last_fetch_at": _iso_ts(h_last.get("finishedAt")), "last_fetch_status": _fetch_state(h_active, h_last),
                    "documents_count": 0, "files_count": 0, "months": None, "missing_months": [],
                    "coverage_current_month": "none"})
    c_active = cal._active_request()
    for a in ds["card_accounts"].values():
        last = cal._read_json(cal._spool(a["account_id"]) / "last-status.json") or {}
        mine = c_active if c_active and c_active.get("account") == a["account_id"] else None
        out.append({"account_id": a["account_id"], "account_label": a["account_label"], "source": "credit",
                    "last_fetch_at": _iso_ts(last.get("finishedAt")), "last_fetch_status": _fetch_state(mine, last),
                    "documents_count": a["rows"], "files_count": len(a["months"]),
                    "months": [a["months"][0], a["months"][-1]] if a["months"] else None,
                    "missing_months": _missing(a["months"]),
                    "cards": [{"card_id": f"{a['account_id']}/{k}", "card_label": v} for k, v in sorted(a["cards"].items())]})
    chk = [r for r in ds["rows"] if r["source"] == "checking"]
    crd = [r["date"] for r in ds["rows"] if r["source"] == "credit" and r.get("date") and r["date"] <= _today()]
    synced = {"checking": _synced_through(chk) if ds.get("has_checking") else None,   # r1 (FE r2 N-7): «עו״ש מעודכן עד …»
              "credit": max(crd, default=None)}                                       # newest card charge date in the archive
    return {"accounts": out, "current_month": _ym_now(), "upcoming_billing_months": _upcoming_months(ds), "synced_to": synced,
            "settings": {"show_merchants": s["show_merchants"], "cal_month": s["cal_month"]}}


def _missing(months):
    if not months:
        return []
    ms, out, ym = set(months), [], months[0]
    while ym <= months[-1] and len(out) < 240:
        if ym not in ms:
            out.append(ym)
        ym = _add_months(ym, 1)
    return out


ROUTES = (
    ("GET", "/v1/expenses/summary", summary),
    ("GET", "/v1/expenses/month", month),
    ("GET", "/v1/expenses/transactions", transactions),
    ("GET", "/v1/expenses/status", status),
) + expenses_v2.ROUTES + expenses_insights.ROUTES  # 0028: categories, breakdown, recurring, rules, rules/preview (GET); r1: insights
# The ONLY expenses routes the narrow callback token may reach (exact method + path; query strings allowed).
CALLBACK_ROUTES = frozenset((m, p) for m, p, _ in ROUTES)


def register_routes(router):
    for method, path, fn in ROUTES:
        router.get(path, fn)
