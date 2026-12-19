"""0028 expenses-classify: card ledger (B1-r6), categories, breakdown, recurring, rules and writes on top of 0021 expenses.py.

Contract: expenses-plan-r1 API-r4 (f948aeec…) + API-r5 (c11a1b03…) + API-r6 (976ad8b1…), PLAN-r6 (21c698cb…).
Privacy as 0021: no account/card digits leave this module; merchant ids are HMAC(salt) ids; merchant names follow show_merchants.
Writes are reached ONLY with the kit's narrow write token (api.py); this module never sees a credential.
expenses-insights r1 (REPORT 2026-12-06 §2/§4; its rule-vs-override newest-wins was dropped in r2, see below): every editable
transaction carries a ready rule_template (the default «כלל לבית העסק, רטרואקטיבי» flow posts it to POST /rules with no extra key, so
the kit allowlist is unchanged); data_version on every GET and write; «התחייבויות קבועות» by category (fixed_ils = commitments).
expenses-insights r2: Ben 2026-12-06 13:50 «הסיווג הידני גובר על הכלל» — a single-charge edit ALWAYS beats a merchant rule (as 0028;
r1's newest-wins is gone): a rule never re-classifies a row the user set by hand. Every rule write and preview reports those rows
(skipped_manual_count / skipped_manual) so the UI can say so; clearing one = POST transactions/<id>/category {"category": null}.
Multi-rule order = most specific, then newest created, then rule_id (N5).
expenses-insights r3.4 (Ben 2026-12-07; CONTRACT-ANSWERS-he.md; expenses_r34.py): «קבוע» per row (fixed_origin / fixed_kind / is_fixed;
manual merchant flag > הו"ק / «עבור:» > Cal recurrence and instalments > category), the merchant flag on POST rules / update / undo,
schema_version "3.4" + capabilities, month: distribution / unclassified / unitemized / savings / fixed / commitments.by_kind /
reconciliation / data_warnings / vs_avg (complete months only); breakdown: trend; transactions: source_ref, suggested_category,
by_merchant for «לא מסווג». Every r3.3 field stays."""
import hashlib
import hmac
import itertools
import math
import re
import statistics
import threading
from datetime import date, timedelta

from . import expenses_ledger as LG
from . import expenses_r34 as R34
from . import expenses_rules as RS
from . import expenses_taxonomy as T
from .router import HTTPResult


def X():
    from . import expenses
    return expenses


MAX_BODY = 4096
SYS_LABEL = {"cal_delta": "פער: חיוב כאל מול הפירוט", "cal_no_detail": "כאל — חודש בלי פירוט", "cal_refund": "זיכוי מכאל"}
REASON_LABEL = {"account_missing": "חסר פירוט לחשבון כאל אחד", "partial": "פירוט החודש עדיין חלקי",
                "fees_or_unknown": "עמלה/ריבית או חיוב שלא פורט", "pending": "ממתין לחיוב בבנק",
                "no_detail": "אין פירוט כאל לחודש הזה; נספר החיוב מהבנק", "refund": "זיכוי מכאל בעו״ש בלי פירוט תואם"}
REVIEW_LABEL = {"carry_ambiguous": "יתרת זיכוי קודמת או עמלה", "orphan_match": "חיוב כאל עם עמלה גבוהה או באיחור",
                "cross_month_leftover": "חיוב שנספר בחודש סמוך", "unexplained_statement": "פירוט כאל בלי חיוב בבנק"}
CARRY_LABEL = "יתרת זיכוי קודמת או עמלה — לבדיקה"
OTHER_ISSUER_RX = re.compile(r"ישראכרט|isracard|מקס|max it|(?<![a-z])max(?![a-z])|לאומי קארד|לאומי ויזה|אמריקן אקספרס|אמקס|amex|דיינרס|diners")
HARD_KINDS = {"card_settlement_matched": "x_card_settlement", "card_settlement_unmatched": "x_card_settlement",
              "card_refund_settled": "x_refund_card", "cal_delta": "cards_unitemized.cal_delta",
              "cal_refund": "cards_unitemized.cal_delta", "cal_no_detail": "cards_unitemized.cal_no_detail",
              # הידור r3 shot 09: «כרטיס אחר» is a system row too (not classifiable, never in the queue); see OPEN-QUESTIONS
              "card_not_itemized": "cards_unitemized.other_issuer",
              "reversed": "x_reversed"}       # r3.4 (Ben via בלבוסטע's card, 22:51): a debit the bank returned, and its return: net 0
SYSTEM_KINDS = {"cal_delta", "cal_no_detail", "cal_refund"}


# ------------------------------------------------------------------------------------------------- ledger (build time)
def apply_ledger(checking, cards, synced_through, partial_months=frozenset(), missing_months=frozenset()):
    """Re-label Cal-looking checking rows with the B1-r6 ledger (replaces 0021's 20% fallback) and return
    {"synthetic": [rows], "months": flags, "recon": [...], "stats": {...}}. Mutates row["kind"]."""
    x = X()
    for r in checking:                       # undo 0021's settlement labels; the ledger decides now
        if r["kind"] in ("card_settlement_matched", "card_settlement_unmatched", "card_not_itemized"):
            r["kind"] = "spend" if r["amount"] < 0 else "income"
    groups = {}
    for r in cards:
        if r["ils"] and r["status"] != "pending" and r.get("charge_date") and x.ISO.fullmatch(r["charge_date"]):
            groups[(r["account_id"], r["charge_date"])] = groups.get((r["account_id"], r["charge_date"]), 0) + LG.agorot(-r["amount"])
    glist = sorted((a, cd, n) for (a, cd), n in groups.items())
    cand, idx, stats = [], [], {"other_issuer": 0, "loan_fee_rows": 0, "cal_candidates": 0}
    for r in checking:
        if not r["ils"] or r["status"] == "pending" or not x._is_settlement(r["desc"]):
            continue
        d = " " + x._norm(r["desc"]) + " "
        if OTHER_ISSUER_RX.search(d):
            if r["amount"] < 0:
                r["kind"] = "card_not_itemized"
                stats["other_issuer"] += 1
            continue
        amt = LG.agorot(r["amount"])
        if T.is_loan_or_fee(r["desc"]) and not _has_statement_pair(glist, r["date"], amt):
            stats["loan_fee_rows"] += 1        # r5 §1.1: ordinary spend (loans.loan / authorities.bank_fees by keyword)
            continue
        cand.append((r["date"], amt))
        idx.append(r)
    stats["cal_candidates"] = len(cand)
    res = LG.reconcile(glist, cand, synced_through, partial_months, missing_months)
    for r, st in zip(idx, res["rows"]):
        if st["state"] == "refund":
            r["kind"] = "cal_refund"
        elif r["amount"] > 0:
            r["kind"] = "card_refund_settled"
        else:
            r["kind"] = "card_settlement_matched"
        r["ledger"] = st["state"]
    synthetic = []
    for s in res["synthetic"]:
        synthetic.append({"source": "system", "account_id": "cal", "date": s["date"], "month": s["month"],
                          "amount": -s["amount_agorot"] / 100.0, "desc": SYS_LABEL[s["code"]], "key": s["tx_id"],
                          "category": None, "ils": True, "currency": "ILS", "status": "completed", "card": None,
                          "installment": None, "charge_date": s["date"], "kind": s["code"], "reason": s["reason"],
                          "sys_tx_id": s["tx_id"]})
    for r in idx:
        if r["kind"] == "cal_refund":
            r["reason"] = "refund"
    return {"synthetic": synthetic, "months": res["months"], "recon": res["recon"], "stats": stats,
            "counted_cal_agorot": res["counted_cal"]}


def _has_statement_pair(glist, d, amt):
    """0028 r2 (איפכא N3): the SAME pair tolerance as the ledger's PAIR edge: exact (|diff| <= 1%) or a fee 0 < diff <= 10%
    (LOOSE_TOL), inside [cd-3, cd+12]. A keyword row that pairs this way stays a statement debit (never spend + itemized twice).
    Beyond 10% it stays ordinary spend; the statement then has no debit, so a settled month is flagged needs_review
    [unexplained_statement] by the ledger itself (pinned by test_n3_*)."""
    dd = date.fromisoformat(d)
    for _a, cd, net in glist:
        k = (dd - date.fromisoformat(cd)).days
        if not (-LG.PAIR_BEFORE <= k <= LG.PAIR_AFTER and net and (net > 0) == (-amt > 0)):
            continue
        diff = abs(amt) - abs(net)
        if abs(diff) <= LG.TOL * abs(net) or 0 < diff <= LG.LOOSE_TOL * abs(net):
            return True
    return False


# ------------------------------------------------------------------------------------------------- ids
def merchant_key(desc):
    s = re.sub(r"\d+", " ", str(desc or "")).lower()
    s = re.sub(r"[\*#_/\\|,;:!?()\[\]{}<>~^=+\"'.-]+", " ", s)
    s = re.sub(r"\bבע\s*מ\b|\bltd\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _h(salt, text, n=12):
    return hmac.new(bytes.fromhex(salt), text.encode("utf-8"), hashlib.sha256).hexdigest()[:n]


def _series_id(salt, r, mk, b):
    """The series key (account, merchant text, amount band or None). r3.4b-r4: shared by annotate and generic_audit."""
    return None if r["source"] == "system" else "s_" + _h(salt, f"v1|{r['account_id']}|{mk}|{b}")


def band_of(ag):
    return int(math.floor(math.log(max(abs(ag), 1)) / math.log(1.25)))


def band_bounds(b):
    return (math.ceil(1.25 ** b) / 100.0, math.floor(1.25 ** (b + 1)) / 100.0)


# ------------------------------------------------------------------------------------------------- annotation
_ann_lock = threading.RLock()
# r3 (איפכא r2 review, test_hide_merchants): the cache holds the dataset it annotated and hits ONLY for that same object (`is`). It was
# keyed by id(ds): a rebuilt dataset that got a freed dataset's id was served the old result (its rows never got 'cat' -> KeyError ->
# 500, or the old categories). Holding the reference also means that id can never be reused while it is cached. "gen" = a monotonic
# annotation generation, bumped on every full annotate; the series cache keys on it.
_ann = {"key": None, "ds": None, "out": None, "gen": 0}
_ANN_GEN = itertools.count(1)
GEN = [0]          # bumped on every write in this process (cache key together with rules_version)


def tx_id(r):
    if r.get("sys_tx_id"):
        return r["sys_tx_id"]
    x = X()
    return x._tx_id(r["key"] or f"{r['source']}|{r['date']}|{r['amount']}|{x._norm(r['desc'])}")


def _rule_sort_key(rule):
    has_band = rule["scope"] == "merchant_amount"
    width = (rule["amount_max_ag"] - rule["amount_min_ag"]) if has_band else 0
    # r2 (N5): most specific first (an amount band, the narrower the better; then one account over all accounts), then the NEWEST
    # created, then rule_id. Deterministic for any rule set.
    return (0 if has_band else 1, width, 0 if rule["account_id"] else 1, -rule["created_ms"], rule["rule_id"])


def _same_match(a, b):
    return all(a[k] == b[k] for k in RS.MATCH_COLS)


def _rule_hits(rule, r):
    if rule["merchant_id"] != r["merchant_id"]:
        return False
    if rule["account_id"] and rule["account_id"] != r["account_id"]:
        return False
    if rule["scope"] == "merchant_amount":
        ag = abs(LG.agorot(r["amount"]))
        return rule["amount_min_ag"] <= ag <= rule["amount_max_ag"]
    return True


def categorize(r, overrides, rules, in_spend):
    """-> (category id, category_source, rule_id, suggestion). Precedence r4 §7 (deterministic)."""
    k = r.get("kind")
    if k in HARD_KINDS:
        return HARD_KINDS[k], "system", None, None
    if k == "income" or r["status"] == "pending":
        return None, "none", None, None
    cat, src, rid, sugg = None, None, None, None
    tid = r["tx_id"]
    ov = overrides.get(tid)
    if isinstance(ov, tuple):
        ov = ov[0]
    if ov is not None:
        cat, src = ov, "user_tx"                 # r2 (Ben 13:50): a single-charge edit ALWAYS beats a rule, whatever the times
    else:
        hit = next((rule for rule in rules if _rule_hits(rule, r)), None)
        if hit is not None:
            cat, src, rid = hit["sub_key"], "user_rule", hit["rule_id"]
    kw, direct = T.keyword_hit(r["desc"], "checking" if r["source"] == "checking" else "credit")
    if cat is None and kw:
        if direct and (r["source"] != "checking" or kw in T.CHECKING_DIRECT):
            cat, src = kw, "keyword"
        else:
            sugg = (kw, "keyword")
    if cat is None and r["source"] == "credit" and (r.get("category") or "") in T.ISSUER_MAP:
        cat, src = T.ISSUER_MAP[r["category"]], "issuer"
    if cat is None and k == "transfer":
        cat, src = ("x_investments" if R34.INVESTMENT_RX.search(r["desc"] or "") else "x_savings"), "type"   # r3.4: ני"ע apart
    if cat is None:
        cat, src = "other.uncategorized", "none"
    if cat == "loans.loan" and not in_spend.get("loans", True):
        cat = T.X_LOAN[0]
    if sugg is None and r["source"] == "credit" and (r.get("category") or "") in T.ISSUER_MAP and src not in ("issuer",):
        sugg = (T.ISSUER_MAP[r["category"]], "issuer")
    return cat, src, rid, sugg


def in_spend_cfg():
    v = X()._file_cfg().get("group_in_spend")
    out = dict(T.GROUP_IN_SPEND_DEFAULT)
    if isinstance(v, dict) and isinstance(v.get("loans"), bool):
        out["loans"] = v["loans"]
    return out


def annotate(ds, extra_rule=None):
    """Sets r['cat'], r['cat_source'], r['rule_id'], r['tx_id'], r['merchant_id'], r['series_key'] on every row
    (ds rows + pending). Cached per (the SAME dataset object, rules_version, in-process write generation, in_spend config)."""
    st = RS.store()
    salt = st.salt()
    rules = sorted(st.rules(), key=_rule_sort_key)
    if extra_rule:   # r2: the virtual rule REPLACES a stored rule with the same match (preview of 409 -> update)
        rules = sorted([q for q in rules if q["rule_id"] != extra_rule["rule_id"] and not _same_match(q, extra_rule)] + [extra_rule],
                       key=_rule_sort_key)
    key = (st.rules_version(), GEN[0], tuple(sorted(in_spend_cfg().items())))
    with _ann_lock:
        if extra_rule is None and _ann["ds"] is ds and _ann["key"] == key:
            return _ann["out"]
        overrides = st.overrides()
        gis = in_spend_cfg()
        rows = ds["rows"] + ds["pending"]
        out = {}
        for r in rows:
            if "merchant_id" not in r:
                r["tx_id"] = tx_id(r)
                mk = merchant_key(r["desc"])
                r["mkey"] = mk
                r["merchant_id"] = None if r["source"] == "system" else "m_" + _h(salt, f"v1|{r['source']}|{mk}")
                r["generic"] = T.is_generic_row(r["source"], r["desc"])   # r3.4b-r4: card BIT / PAYBOX / העברה too (was: checking only)
                b = band_of(LG.agorot(r["amount"])) if r["generic"] else None
                r["band"] = b
                r["series_id"] = _series_id(salt, r, mk, b)
            c = categorize(r, overrides, rules, gis)
            out[id(r)] = c
        if extra_rule is None:
            _ann.update(key=key, ds=ds, out=out, gen=next(_ANN_GEN))
            for r in rows:
                r["cat"], r["cat_source"], r["rule_id"], r["sugg"] = out[id(r)]
        return out


def contrib(r):
    """₪ this row adds to spend (category-aware: an x_* category never counts), or None."""
    c = X()._contrib(r)
    if c is None or (r.get("cat") or "").startswith("x_"):
        return None
    return c


# ------------------------------------------------------------------------------------------------- recurring
def _gaps_ok(gaps, lo, hi, kmax=3):
    return all(any(k * lo <= g <= k * hi for k in range(1, kmax + 1)) for g in gaps)


def detect_series(ds, today):
    """{series_id: info} over counted spend rows (no installments, no system rows); Cal rows by purchase date."""
    by = {}
    for r in ds["rows"]:
        if r["source"] == "system" or r.get("kind") in HARD_KINDS or r["installment"] or r["amount"] >= 0 or X()._contrib(r) is None:
            continue
        if r["source"] == "credit" and (r.get("category") or "") in T.NO_SERIES_SECTORS:
            continue
        by.setdefault(r["series_id"], []).append(r)
    out = {}
    for sid, xs in by.items():
        xs.sort(key=lambda r: (r["date"], r["tx_id"]))
        ds_ = [date.fromisoformat(r["date"]) for r in xs]
        if len(xs) < 3:
            continue
        gaps = [(b - a).days for a, b in zip(ds_, ds_[1:])]
        if any(g < 4 for g in gaps):
            continue
        g = statistics.median(gaps)
        if 25 <= g <= 35 and _gaps_ok(gaps, 25, 35):
            cad, eg = "monthly", 31
        elif 55 <= g <= 70 and _gaps_ok(gaps, 55, 70, 2):
            cad, eg = "bimonthly", 62
        else:
            continue
        amts = [abs(LG.agorot(r["amount"])) for r in xs]
        last3 = amts[-3:]
        med3 = statistics.median(last3)
        spread = max(last3) - min(last3)
        if spread <= 0.05 * med3 or spread <= 200:
            kind = "fixed"
        elif spread <= 0.25 * med3:
            kind = "variable"
        else:
            continue
        pc = None
        early = amts[:-3]
        if len(early) >= 2:
            me = statistics.median(early)
            if (max(early) - min(early)) <= max(0.05 * me, 200) and abs(me - med3) > max(0.05 * med3, 200):
                pc = {"from_ils": me / 100.0, "to_ils": med3 / 100.0, "since": xs[-3]["date"][:7]}
        nxt = ds_[-1] + timedelta(days=int(round(g)))
        out[sid] = {"rows": xs, "cadence": cad, "amount_kind": kind, "price_change": pc, "median_ag": med3,
                    "min_ag": min(last3), "max_ag": max(last3), "monthly_equiv_ag": med3 if cad == "monthly" else med3 / 2.0,
                    "day_of_month": ds_[-1].day, "next_expected": nxt.isoformat(),
                    "lapsed": (today - ds_[-1]).days > eg + 10}
    return out


def _series_cache(ds):
    """r3: keyed by the annotation generation of THIS dataset (annotate is a no-op when ds is already the annotated one), not id(ds)."""
    x = X()
    with _ann_lock:
        annotate(ds)
        key = (_ann["gen"], x._today())
        c = ds.setdefault("_series", {})
        if c.get("key") != key:
            c.update(key=key, data=detect_series(ds, date.fromisoformat(x._today())))
        return c["data"]


def fixed_series(ds):
    """r1 (REPORT §2 bug 1): only series whose amount is FIXED (amount_kind) and not dismissed; variable ones are «חוזר», not «קבוע»."""
    dis = RS.store().dismissed()
    return {sid for sid, info in _series_cache(ds).items() if sid not in dis and info["amount_kind"] == "fixed"}


def recurring_series(ds):
    dis = RS.store().dismissed()
    return {sid for sid in _series_cache(ds) if sid not in dis}


def _to_classify(info, dismissed, sid):
    if sid in dismissed:
        return False
    rs = info["rows"]
    if all(r["cat_source"] == "user_tx" for r in rs):
        return False
    last = rs[-1]
    src = last["cat_source"]
    if src in ("user_rule", "user_tx"):
        return any(r["cat_source"] not in ("user_rule", "user_tx") for r in rs) and src == "user_tx"
    if src in ("none", "type"):
        return True
    if src == "issuer" and (last.get("category") or "") in T.COARSE_SECTORS:
        return True
    if last.get("sugg") and last["sugg"][1] == "keyword" and last["source"] == "checking":
        return True
    return False


# ------------------------------------------------------------------------------------------------- helpers
def _r2(x):
    return X()._r2(x)


def _ils(ag):
    return round(ag / 100.0, 2)


def _labels(ds):
    x = X()
    return {a["account_id"]: a["account_label"] for a in x._accounts_pub(ds)}


def _card_label(ds, r):
    if r["source"] != "credit":
        return None
    return (ds["card_accounts"].get(r["account_id"]) or {}).get("cards", {}).get(r["card"])


def _ref(cat):
    return T.ref(cat) if cat else None


def month_flags(ds, ym):
    f = ds.get("ledger", {}).get("months", {}).get(ym) or {}
    return {"provisional": bool(f.get("provisional")), "needs_review": bool(f.get("needs_review")),
            "review_reasons": list(f.get("review_reasons") or [])}


def is_partial(ym, now=None):
    return ym >= X()._ym_now(now)


def require():
    x = X()
    ds = x._require()
    try:
        annotate(ds)
    except RS.StoreError:
        raise HTTPResult(503, {"error": "rules_store_unreadable"})
    return ds


def _q1(query, name, default=None):
    return X()._q1(query, name, default)


def _bad(detail):
    raise HTTPResult(400, {"error": "bad_request", "detail": detail})


# ------------------------------------------------------------------------------------------------- month additions
def commitment_basis(r, fixed):
    """r3.4: the row's fixed_origin (standing_order | direct_debit | recurrence | manual | category) or None. `fixed` = fixed_map(ds)
    (was: COMMITMENT_SUBS or a fixed-amount series). A manual is_fixed:false makes it None whatever the auto sources say."""
    f = fixed.get(id(r))
    return f[1] if f and f[0] else None


def fixed_map(ds):
    """r3.4: {id(row): (is_fixed, fixed_origin, fixed_kind)} for every COUNTED row (expenses_r34.fixed_of). Cached per annotation
    generation + rules_version (every flag write bumps it) + today."""
    x = X()
    st = RS.store()
    with _ann_lock:
        annotate(ds)
        key = (_ann["gen"], st.rules_version(), GEN[0], x._today())
        c = ds.setdefault("_fixed", {})
        if c.get("key") == key:
            return c["data"]
        fl = R34.flags(st)
        # Ben via בלבוסטע's card, 22:51: a Cal recurrence counts — a FIXED-amount series (r1 REPORT §2 bug 1: a variable one, e.g. fuel, is «חוזר», not «קבוע»)
        rec = fixed_series(ds)
        out = {}
        for r in ds["rows"]:
            if contrib(r) is None:
                continue
            out[id(r)] = R34.fixed_of(r, fl.get(r.get("merchant_id")), rec)
        c.update(key=key, data=out)
        return out


def group_totals_month(ds, ym, fixed):
    """"fixed" = «התחייבויות קבועות» since r1 (was: any detected series, fixed or variable amount)."""
    g = {}
    for r in ds["rows"]:
        if r["month"] != ym:
            continue
        c = contrib(r)
        if c is None or c == 0:     # r3.4 (live finding: Cal's cancelled-fee 0 ₪ rows): a 0 ₪ row is never a «charge» in a count
            continue
        cat = r["cat"]
        gid = T.SUBS[cat][0]
        e = g.setdefault(gid, {"total": 0.0, "count": 0, "fixed": 0.0, "subs": {}, "src": {}})
        f = commitment_basis(r, fixed) is not None
        src = "checking" if r["source"] == "checking" else "credit"
        e["total"] += c
        e["count"] += 1
        e["fixed"] += c if f else 0.0
        e["src"][src] = e["src"].get(src, 0.0) + c
        s = e["subs"].setdefault(cat, [0.0, 0, 0.0, {}])
        s[0] += c
        s[1] += 1
        s[2] += c if f else 0.0
        s[3][src] = s[3].get(src, 0.0) + c
    return g


def _sources(d):
    """FE r2 (CONTRACT-NEEDS N-2): ₪ by source; checking + credit = total (other card-like sources count as credit)."""
    return {"checking_ils": _r2(d.get("checking", 0.0)), "credit_ils": _r2(d.get("credit", 0.0))}


def month_extra(ds, ym):
    """Fields 0028 adds to GET /v1/expenses/month (r4 §5, r5 §4, r6 §5)."""
    fixed = fixed_map(ds)
    cur = group_totals_month(ds, ym, fixed)
    total = sum(e["total"] for e in cur.values())
    prev = [X()._add_months(ym, -i) for i in range(1, 7)]
    hist = {m: group_totals_month(ds, m, fixed) for m in prev}
    groups = []
    for gid, gl, _subs in T.GROUPS:
        if gid not in cur:
            continue
        e = cur[gid]
        hv = [hist[m][gid]["total"] for m in prev if gid in hist[m] and hist[m][gid]["total"] > 0]
        avg = sum(hv) / len(hv) if hv else None
        groups.append({"id": gid, "label": gl, "system": gid in T.SYSTEM_GROUPS, "total_ils": _r2(e["total"]), "count": e["count"],
                       "share": round(e["total"] / total, 4) if total else 0.0, "fixed_ils": _r2(e["fixed"]),
                       "variable_ils": _r2(e["total"] - e["fixed"]), "sources": _sources(e["src"]),
                       "avg_ils": _r2(avg) if avg is not None else None,
                       "avg_months": len(hv), "delta_avg_pct": _r2(100.0 * (e["total"] - avg) / avg) if avg else None,
                       "uncategorized": "other.uncategorized" in e["subs"],
                       "subcategories": [{"id": s, "label": T.SUBS[s][2], "total_ils": _r2(v[0]), "count": v[1], "fixed_ils": _r2(v[2]),
                                          "variable_ils": _r2(v[0] - v[2]), "sources": _sources(v[3])}
                                         for s, v in sorted(e["subs"].items(), key=lambda kv: (-kv[1][0], kv[0]))]})
    groups.sort(key=lambda g: (g["system"], -g["total_ils"]))
    exc = {}
    for r in ds["rows"]:
        if r["month"] == ym and r["ils"] and r["status"] != "pending" and (r.get("cat") or "").startswith("x_"):
            e = exc.setdefault(r["cat"], [0.0, 0])
            e[0] += abs(r["amount"])
            e[1] += 1
    labels = _labels(ds)
    recon = []
    for i, c in enumerate(x for x in ds.get("ledger", {}).get("recon", []) if x["month"] == ym):
        item = {"window": f"{ym}/{i + 1}", "charge_date": c["charge_date"], "account_id": c["account_id"],
                "account_label": labels.get(c["account_id"], c["account_id"]), "itemized_ils": _ils(c["itemized_agorot"]),
                "cal_debits_ils": _ils(c["cal_debits_agorot"]), "match": c["match"], "status": c["status"],
                "carry_ambiguous": c["carry_ambiguous"]}
        if c["carry_ambiguous"]:
            item["label"] = CARRY_LABEL
        recon.append(item)
    notes = [{"month": ym, "code": r["kind"] if r["kind"] != "cal_refund" else "cal_delta", "reason": r.get("reason"),
              "reason_label": REASON_LABEL.get(r.get("reason")), "total_ils": _r2(-r["amount"])}
             for r in ds["rows"] if r["month"] == ym and r["kind"] in SYSTEM_KINDS]
    fx = sum(e["fixed"] for e in cur.values())
    return {"partial": is_partial(ym), **month_flags(ds, ym), "commitments": commitments(ds, ym, fixed, total),
            "review_labels": {k: REVIEW_LABEL[k] for k in month_flags(ds, ym)["review_reasons"] if k in REVIEW_LABEL},
            "groups_total_ils": _r2(total), "fixed_ils": _r2(fx), "variable_ils": _r2(total - fx), "groups": groups,
            "excluded": [{"id": k, "label": (T.ref(k) or {}).get("label"), "total_ils": _r2(v[0]), "count": v[1]}
                         for k, v in sorted(exc.items())],
            "card_reconciliation": recon, "notes": notes, **r34_month(ds, ym, cur, total, fixed)}


def _salt():
    return RS.store().salt()


def r34_reconciliation(ds, ym):
    """הידור §3 / CONTRACT-ANSWERS ב.§3: per card account (Cal: the ledger's windows of the month) and per other issuer seen only as a
    bank debit (Max…): bank_card_debits_ils, card_detail_sum_ils, gap_ils, status matched | pending_detail | missing_detail | mismatch.
    A card with nothing in the month is hidden (it stays in coverage). Card totals live ONLY here, never in a breakdown."""
    salt = _salt()
    refs = R34.card_refs(ds, salt)
    acc = {}
    for c in ds.get("ledger", {}).get("recon", []):
        if c["month"] != ym:
            continue
        a = acc.setdefault(c["account_id"], {"deb": 0, "det": 0, "st": set(), "as_of": None})
        a["deb"] += c["cal_debits_agorot"]
        a["det"] += c["itemized_agorot"]
        a["st"].add("matched" if c["status"] == "matched" or (c["status"] == "no_debit" and not c["itemized_agorot"]) else
                    "pending_detail" if c["status"] == "pending" else "mismatch")
        a["as_of"] = max(a["as_of"] or "", c["charge_date"])
    for r in ds["rows"]:
        if r["month"] == ym and r.get("kind") == "cal_no_detail":
            a = acc.setdefault(r["account_id"] if r["account_id"] in refs else "cal", {"deb": 0, "det": 0, "st": set(), "as_of": None})
            a["st"].add("missing_detail")
    cards = []
    for aid in sorted(acc):
        a = acc[aid]
        if not a["deb"] and not a["det"] and a["st"] <= {"matched"}:
            continue
        ref = refs.get(aid) or {"card_id": R34.card_id(salt, "acct|" + aid), "label": "כאל", "issuer": "כאל"}
        st = next((x for x in ("mismatch", "missing_detail", "pending_detail") if x in a["st"]), "matched")
        cards.append({"card_id": ref["card_id"], "label": ref["label"], "issuer": ref["issuer"], "bank_card_debits_ils": _ils(a["deb"]),
                      "card_detail_sum_ils": _ils(a["det"]), "gap_ils": _ils(a["deb"] - a["det"]), "status": st, "as_of": a["as_of"]})
    other = {}
    for r in ds["rows"]:
        if r["month"] == ym and r.get("kind") == "card_not_itemized" and r["ils"] and r["status"] != "pending":
            ref = R34.source_ref(ds, r, salt, refs)
            o = other.setdefault(ref["card_id"], {**ref, "deb": 0, "as_of": None})
            o["deb"] += -LG.agorot(r["amount"])
            o["as_of"] = max(o["as_of"] or "", r["date"])
    for cid in sorted(other):
        o = other[cid]
        cards.append({"card_id": cid, "label": o["label"], "issuer": o["issuer"], "bank_card_debits_ils": _ils(o["deb"]),
                      "card_detail_sum_ils": 0.0, "gap_ils": _ils(o["deb"]), "status": "missing_detail", "as_of": o["as_of"]})
    deb = sum(c["bank_card_debits_ils"] for c in cards)
    det = sum(c["card_detail_sum_ils"] for c in cards)
    st = next((x for x in ("mismatch", "missing_detail", "pending_detail") if any(c["status"] == x for c in cards)), "matched")
    return {"bank_card_debits_ils": _r2(deb), "card_detail_sum_ils": _r2(det), "gap_ils": _r2(deb - det), "status": st, "cards": cards}


def complete_month(ds, ym):
    """r3.4 (REPORT #7): ONE coverage-based flag: both sides covered (checking complete, card detail covered as a baseline month)."""
    return ym < X()._ym_now() and checking_ok(ds, ym) and credit_ok(ds, ym, baseline=True)


def vs_avg(ds, ym, cur):
    """REPORT #6 / הידור §11: per group, the average of the last 6 COMPLETE months before ym (a 0 counts), at least 3, else null."""
    x = X()
    fixed = fixed_map(ds)
    prev = [m for m in (x._add_months(ym, -i) for i in range(1, 7)) if complete_month(ds, m)]
    hist = {m: group_totals_month(ds, m, fixed) for m in prev}
    rows = []
    for gid, gl, _subs in T.GROUPS:
        if gid in T.NOT_A_GROUP or (gid not in cur and not any(gid in h for h in hist.values())):
            continue
        c = cur.get(gid, {}).get("total", 0.0)
        vals = [hist[m].get(gid, {}).get("total", 0.0) for m in prev]
        avg = sum(vals) / len(vals) if len(vals) >= 3 else None
        rows.append({"group": gid, "label": gl, "current_ils": _r2(c), "avg_ils": _r2(avg) if avg is not None else None,
                     "months_used": len(vals), "delta_abs_ils": _r2(c - avg) if avg is not None else None,
                     "delta_pct": _r2(100.0 * (c - avg) / abs(avg)) if avg else None, "avg_to_day_ils": None,
                     "hidden": not complete_month(ds, ym)})
    rows.sort(key=lambda r: (-r["current_ils"], r["group"]))
    return {"months_window": 6, "min_months": 3, "months": prev, "rows": rows}


def r34_month(ds, ym, cur, total, fixed):
    """r3.4 additions to GET month (additive)."""
    x = X()
    dist = []
    for gid, gl, _subs in T.GROUPS:
        if gid in T.NOT_A_GROUP or gid not in cur:
            continue
        e = cur[gid]
        dist.append({"kind": "group", "id": gid, "label": gl, "amount_ils": _r2(e["total"]),
                     "share": round(e["total"] / total, 4) if total else 0.0, "tx_count": e["count"]})
    dist.sort(key=lambda d: (-d["amount_ils"], d["id"]))
    un, ui = cur.get("other", {"total": 0.0, "count": 0}), cur.get("cards_unitemized", {"total": 0.0, "count": 0})
    dist.append({"kind": "unclassified", "amount_ils": _r2(un["total"]), "share": round(un["total"] / total, 4) if total else 0.0,
                 "tx_count": un["count"]})
    dist.append({"kind": "unitemized", "amount_ils": _r2(ui["total"]), "share": round(ui["total"] / total, 4) if total else 0.0,
                 "tx_count": ui["count"]})
    sav = {}
    for r in ds["rows"]:
        if r["month"] == ym and r["ils"] and r["status"] != "pending" and r.get("cat") in T.SAVINGS_IDS:
            e = sav.setdefault(r["cat"], [0.0, 0])
            e[0] += -r["amount"]
            e[1] += 1
    savings = {"total_ils": _r2(sum(v[0] for v in sav.values())),
               "items": [{"category": k, "label": (T.ref(k) or {}).get("label"), "amount_ils": _r2(v[0]), "tx_count": v[1]}
                         for k, v in sorted(sav.items())]}
    origins = {o: 0.0 for o in R34.FIXED_ORIGINS}
    for r in ds["rows"]:
        if r["month"] == ym:
            f = fixed.get(id(r))
            if f and f[0]:
                origins[f[1]] += contrib(r)
    ftot = sum(origins.values())
    rec = r34_reconciliation(ds, ym)
    warn = []
    ushare = un["total"] / total if total else 0.0
    if ushare > R34.UNCLASSIFIED_WARN_SHARE:
        warn.append({"code": "unclassified_share", "severity": "warn", "value": round(ushare, 4)})
    if not credit_ok(ds, ym):
        warn.append({"code": "credit_not_final", "severity": "info", "value": None})
    if not checking_ok(ds, ym):
        warn.append({"code": "checking_stale_days", "severity": "info", "value": None})
    mm = [c for c in rec["cards"] if c["status"] == "mismatch"]
    if mm:
        warn.append({"code": "recon_mismatch", "severity": "info", "value": _r2(sum(abs(c["gap_ils"]) for c in mm))})
    dd = sum((ds.get("match", {}).get("dedup_dropped") or {}).values())
    if dd:
        warn.append({"code": "near_duplicates", "severity": "info", "value": dd})
    return {"schema_version": R34.SCHEMA_VERSION, "capabilities": list(R34.CAPABILITIES), "as_of": x._today(),
            "complete": complete_month(ds, ym),
            "distribution": {"total_ils": _r2(total), "rows": dist},
            "unclassified": {"amount_ils": _r2(un["total"]), "tx_count": un["count"], "share": round(ushare, 4)},
            "unitemized": {"amount_ils": _r2(ui["total"]), "tx_count": ui["count"]},
            "savings": savings,
            "fixed": {"total_ils": _r2(ftot), "share": round(ftot / total, 4) if total else 0.0,
                      "by_origin": {o: _r2(v) for o, v in origins.items()}},
            "reconciliation": rec, "data_warnings": warn, "vs_avg": vs_avg(ds, ym, cur)}


CHECKING_OK = ("complete", "to_date")


def checking_ok(ds, ym):
    """r1: True when checking has no gap in ym (or there is no checking source at all)."""
    if not ds.get("has_checking") or not ds.get("checking_accounts"):
        return True
    return X()._checking_coverage(ym, ds) in CHECKING_OK


CREDIT_OK = ("complete", "open")    # the states that CAN count as covered; "open" only for the current month (credit_state_ok)


def credit_state_ok(state, ym, baseline=False):
    """r3 (איפכא r2 review n2; the same rule the FE uses): the card detail of ym counts as covered when it is "complete", or when it is "open"
    AND ym is the CURRENT month (its running statement). An "open" month used as history (baseline=True: baseline / credit-share
    months), or any month other than the current one, is NOT covered: its statement still lacks rows, so it would lower the average
    and fake a «rise»."""
    if state not in CREDIT_OK:
        return False
    return state == "complete" or (not baseline and ym == X()._ym_now())


def credit_ok(ds, ym, baseline=False):
    """r2 (N2): True when the card detail for ym is covered (credit_state_ok), or there is no card source."""
    return (not ds.get("card_accounts")) or credit_state_ok(X()._card_coverage(ym, ds), ym, baseline)


def commitments(ds, ym, fixed, total):
    """«התחייבויות קבועות» (r1 shape kept) — r3.4: a row counts when its effective is_fixed is true (fixed_map: manual flag >
    standing_order / direct_debit > recurrence > category). r6 fields: groups (the category part), extras (every other origin, per
    merchant), by_group (basis "category" | "series"). r3.4 (CONTRACT-ANSWERS א.2, הידור §6): by_kind[{kind, amount_ils, share,
    tx_count, items[{merchant, merchant_id, rule_id, amount_ils, tx_count, fixed_origin, category}]}] in FIXED_KINDS order, and
    by_origin{standing_order, direct_debit, recurrence, manual, category} (₪). share = of the month's spend (savings never in it)."""
    x = X()
    rec = recurring_series(ds)
    by, tot, rec_tot, extras, kinds, origins = {}, 0.0, 0.0, {}, {}, {o: 0.0 for o in R34.FIXED_ORIGINS}
    rules = {q["rule_id"] for q in RS.store().rules()}
    fl = R34.flags()
    for r in ds["rows"]:
        if r["month"] != ym:
            continue
        c = contrib(r)
        if c is None:
            continue
        if r.get("series_id") in rec:
            rec_tot += c
        f = fixed.get(id(r))
        if not f or not f[0]:
            continue
        _is, b, kind = f
        origins[b] += c
        mname = x._show(ds, x.merchant_name(r["desc"]))
        k = kinds.setdefault(kind, {"amount": 0.0, "count": 0, "items": {}})
        k["amount"] += c
        k["count"] += 1
        it = k["items"].setdefault((r.get("merchant_id"), b), {"merchant": mname, "merchant_id": r.get("merchant_id"),
                                                              "rule_id": r.get("rule_id") if r.get("rule_id") in rules else
                                                              (fl.get(r.get("merchant_id")) or {}).get("flag_id"),
                                                              "amount_ils": 0.0, "tx_count": 0, "fixed_origin": b, "category": r["cat"]})
        it["amount_ils"] += c
        it["tx_count"] += 1
        if b != "category":
            ex = extras.setdefault(r.get("series_id") or r.get("merchant_id"), {
                "series_id": r.get("series_id"), "merchant_id": r.get("merchant_id"), "merchant": mname, "category": r["cat"],
                "amount_ils": 0.0, "count": 0, "fixed_origin": b, "fixed_kind": kind})
            ex["amount_ils"] += c
            ex["count"] += 1
        gid = T.SUBS[r["cat"]][0]
        e = by.setdefault(gid, {"total": 0.0, "count": 0, "subs": {}})
        e["total"] += c
        e["count"] += 1
        s = e["subs"].setdefault(r["cat"], {"total": 0.0, "count": 0, "basis": set()})
        s["total"] += c
        s["count"] += 1
        s["basis"].add(b)
        tot += c
    groups = []
    for gid, gl, _subs in T.GROUPS:
        if gid not in by:
            continue
        e = by[gid]
        groups.append({"id": gid, "label": gl, "total_ils": _r2(e["total"]), "count": e["count"],
                       "subcategories": [{"id": s, "label": T.SUBS[s][2], "total_ils": _r2(v["total"]), "count": v["count"],
                                          "basis": "category" if "category" in v["basis"] else "series",
                                          "fixed_origins": sorted(v["basis"])}
                                         for s, v in sorted(e["subs"].items(), key=lambda kv: (-kv[1]["total"], kv[0]))]})
    groups.sort(key=lambda g: (-g["total_ils"], g["id"]))
    ck_inc, cr_inc = not checking_ok(ds, ym), not credit_ok(ds, ym)     # r2 (N2): credit detail counts too
    inc = ck_inc or cr_inc
    cg = []
    for g in groups:
        subs = [{"id": s["id"], "label": s["label"], "total_ils": s["total_ils"]} for s in g["subcategories"] if s["basis"] == "category"]
        if subs:
            cg.append({"id": g["id"], "label": g["label"], "total_ils": _r2(sum(s["total_ils"] for s in subs)), "subs": subs})
    ex = [{**e, "amount_ils": _r2(e["amount_ils"]), "label": e["merchant"] or T.SUBS[e["category"]][2],
           "category_ref": _ref(e["category"])}
          for e in sorted(extras.values(), key=lambda e: (-e["amount_ils"], e["series_id"] or e["merchant_id"] or ""))]
    share = round(tot / total, 4) if total else 0.0
    by_kind = []
    for kind in T.FIXED_KINDS:
        if kind not in kinds:
            continue
        k = kinds[kind]
        items = sorted(({**v, "amount_ils": _r2(v["amount_ils"])} for v in k["items"].values()),
                       key=lambda v: (-v["amount_ils"], v["merchant_id"] or "", v["fixed_origin"]))
        by_kind.append({"kind": kind, "amount_ils": _r2(k["amount"]), "share": round(k["amount"] / total, 4) if total else 0.0,
                        "tx_count": k["count"], "items": items})
    return {"label": "התחייבויות קבועות", "total_ils": _r2(tot), "other_ils": _r2(total - tot),
            "share": share, "share_pct": _r2(100.0 * tot / total) if total else 0.0, "partial": inc,
            "categories": sorted(T.COMMITMENT_SUBS), "groups": cg, "extras": ex,
            "recurring_ils": _r2(rec_tot), "by_group": groups, "by_kind": by_kind,
            "by_origin": {o: _r2(v) for o, v in origins.items()},
            "incomplete": inc, "incomplete_reason": "checking_not_synced" if ck_inc else ("credit_not_synced" if cr_inc else None),
            "incomplete_sources": [s for s, b in (("checking", ck_inc), ("credit", cr_inc)) if b],
            "note_he": ("העו״ש לא מעודכן לחודש הזה: משכנתא, הלוואות והוראות קבע מהבנק חסרים, אז ההתחייבויות חלקיות" if ck_inc else
                        "פירוט האשראי לחודש הזה חלקי: ביטוחים, תקשורת ומנויים בכרטיס עלולים לחסור, אז ההתחייבויות חלקיות" if cr_inc else
                        "הוראות קבע והרשאות לחיוב מהבנק, חיובים חוזרים ותשלומים בכרטיס, משכנתא, הלוואות, ביטוחים ומנויים,"
                        " ומה שסימנת כקבוע")}


def data_version(ds):
    """r1: an opaque etag of everything a GET depends on: archive files signature, taxonomy, rules version, the audit log mark (every
    write and undo), in-spend config and today's date. Equal on reads; changes after any write/undo or a new sync. Never content."""
    x = X()
    st = RS.store()
    raw = "|".join(str(v) for v in (x._cache.get("sig"), T.VERSION, st.rules_version(), st.audit_mark(),
                                     sorted(in_spend_cfg().items()), x._today()))
    return "dv_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _rule_key_match(rule, f):
    return (rule["merchant_id"] == f["merchant_id"] and rule["scope"] == f["scope"] and rule["account_id"] is None
            and rule["amount_min_ag"] == f["amount_min_ag"] and rule["amount_max_ag"] == f["amount_max_ag"])


def rule_template(ds, r, rules=None):
    """r1 (REPORT §4A): the body for POST /v1/expenses/rules that makes a merchant rule from this row (all accounts; a generic
    checking text gets its amount band), plus existing_rule_id when that exact rule exists (then POST …/rules/<id>/update).
    None for a row that cannot be edited."""
    if r["status"] == "pending" or r.get("kind") in HARD_KINDS or r.get("kind") == "income" or r["source"] == "system":
        return None
    if not r.get("merchant_id"):
        return None
    if r.get("generic"):
        lo, hi = band_bounds(r["band"])
        t = {"merchant_id": r["merchant_id"], "scope": "merchant_amount", "amount_min_ils": lo, "amount_max_ils": hi, "accounts": "all"}
        f = {"merchant_id": r["merchant_id"], "scope": "merchant_amount", "amount_min_ag": LG.agorot(lo), "amount_max_ag": LG.agorot(hi)}
    else:
        t = {"merchant_id": r["merchant_id"], "scope": "merchant", "amount_min_ils": None, "amount_max_ils": None, "accounts": "all"}
        f = {"merchant_id": r["merchant_id"], "scope": "merchant", "amount_min_ag": None, "amount_max_ag": None}
    rules = RS.store().rules() if rules is None else rules
    t["existing_rule_id"] = next((q["rule_id"] for q in rules if _rule_key_match(q, f)), None)
    return t


# ------------------------------------------------------------------------------------------------- GET handlers
def categories(_payload=None, _query=None):
    X()._require()
    out = T.categories(in_spend_cfg())
    if isinstance(out, dict):   # r2 (contract delta): the «התחייבויות קבועות» list lives in CC; the UI drops its hard-coded copy
        out = {**out, "commitment_subs": sorted(T.COMMITMENT_SUBS), "schema_version": R34.SCHEMA_VERSION,
               "capabilities": list(R34.CAPABILITIES), "fixed_kinds": list(T.FIXED_KINDS), "fixed_origins": list(R34.FIXED_ORIGINS),
               "savings_ids": list(T.SAVINGS_IDS)}
    return out


def breakdown(_payload=None, query=None):
    ds = require()
    x = X()
    raw = _q1(query, "months", "12")
    if not str(raw).isdigit() or not 1 <= int(raw) <= x.MAX_MONTHS:
        _bad(f"months must be 1..{x.MAX_MONTHS}")
    end = _q1(query, "end", None) or x._ym_now()
    if not x.YM.fullmatch(str(end)):
        _bad("end must be YYYY-MM")
    grp = _q1(query, "group", None)
    if grp is not None and grp not in T.GROUP_LABEL:
        _bad("unknown group")
    months = [x._add_months(end, -i) for i in range(int(raw) - 1, -1, -1)]
    series, whole, gtot, unc = {}, [], [], []
    for i, m in enumerate(months):
        tot, gt, u = 0.0, 0.0, 0
        for r in ds["rows"]:
            if r["month"] != m:
                continue
            c = contrib(r)
            if c is None:
                continue
            tot += c
            cat = r["cat"]
            u += cat == "other.uncategorized"
            gid = T.SUBS[cat][0]
            if grp is None:
                key = gid
            elif gid == grp:
                key = cat
                gt += c
            else:
                continue
            series.setdefault(key, [0.0] * len(months))[i] += c
        whole.append(_r2(tot))
        gtot.append(_r2(gt) if grp else None)
        unc.append(u)
    out_series = []
    for k, vals in series.items():
        label = T.GROUP_LABEL[k] if grp is None else T.SUBS[k][2]
        out_series.append({"id": k, "label": label, "values": [_r2(v) for v in vals], "total_ils": _r2(sum(vals))})
    out_series.sort(key=lambda s: (s["id"] in T.SYSTEM_GROUPS, -s["total_ils"], s["id"]))
    info = [{"month": m, "partial": is_partial(m), **month_flags(ds, m),
             "coverage": {"checking": x._checking_coverage(m, ds), "credit": x._card_coverage(m, ds)}} for m in months]
    notes = [{"month": r["month"], "code": "cal_delta" if r["kind"] == "cal_refund" else r["kind"], "reason": r.get("reason"),
              "total_ils": _r2(-r["amount"])} for r in ds["rows"] if r["month"] in months and r["kind"] in SYSTEM_KINDS]
    trend = []
    if grp is None:     # r3.4 (הידור §10): per month total, by_group, complete, classified_share (by amount), unclassified, unitemized
        fx = fixed_map(ds)
        for i, m in enumerate(months):
            g = group_totals_month(ds, m, fx)
            t = sum(e["total"] for e in g.values())
            u, ui = g.get("other", {}).get("total", 0.0), g.get("cards_unitemized", {}).get("total", 0.0)
            trend.append({"month": m, "total_ils": _r2(t), "by_group": {k: _r2(v["total"]) for k, v in sorted(g.items()) if k not in T.NOT_A_GROUP},
                          "partial": is_partial(m), "complete": complete_month(ds, m), "as_of": None,
                          "classified_share": round(1 - u / t, 4) if t else None, "unclassified_ils": _r2(u), "unitemized_ils": _r2(ui),
                          "fixed_ils": _r2(sum(e["fixed"] for e in g.values()))})
    return {"generated_at": x.datetime.fromtimestamp(x._now(), x.TZ).isoformat(timespec="seconds"), "currency": "ILS",
            "data_version": data_version(ds), "level": "group" if grp is None else "subcategory", "group": grp, "end": end, "months": months, "month_info": info,
            "series": out_series, "month_totals": whole, "whole_month_totals": whole,
            "group_totals": gtot if grp else None, "uncategorized_count": unc, "notes": notes,
            "schema_version": R34.SCHEMA_VERSION, "trend": trend}


def _series_item(ds, sid, info, dismissed, salt=None):
    rs = info["rows"]
    last = rs[-1]
    labels = _labels(ds)
    sugg = []
    for r in reversed(rs):
        if r.get("sugg"):
            sugg.append({"id": r["sugg"][0], "why": r["sugg"][1]})
            break
    if last["cat_source"] == "keyword":
        sugg.insert(0, {"id": last["cat"], "why": "keyword"})
    band = None
    if last["generic"]:
        lo, hi = band_bounds(last["band"])
        band = {"min_ils": lo, "max_ils": hi}
    m_rows = [r for r in ds["rows"] if r["merchant_id"] == last["merchant_id"] and r["status"] != "pending" and X()._contrib(r) is not None
              and (not band or band["min_ils"] <= abs(r["amount"]) <= band["max_ils"])]
    return {"series_id": sid, "merchant_id": last["merchant_id"], "merchant": X()._show(ds, X().merchant_name(last["desc"])),
            "source": last["source"], "account_id": last["account_id"], "account_label": labels.get(last["account_id"]),
            "card_label": _card_label(ds, last), "issuer_category": last.get("category") if last["source"] == "credit" else None,
            "cadence": info["cadence"], "amount_kind": info["amount_kind"], "price_change": info["price_change"],
            "amount_median_ils": _ils(info["median_ag"]), "amount_min_ils": _ils(info["min_ag"]), "amount_max_ils": _ils(info["max_ag"]),
            "monthly_equiv_ils": _r2(info["monthly_equiv_ag"] / 100.0), "amount_band": band,
            "day_of_month": info["day_of_month"], "hits": len(rs), "first_date": rs[0]["date"], "last_date": last["date"],
            "next_expected": info["next_expected"], "lapsed": info["lapsed"],
            "category_ref": _ref(last["cat"]), "category_source": last["cat_source"], "suggestions": sugg[:2],
            "default_scope": "merchant_amount" if band else "merchant", "match_rows": len(m_rows),
            "match_total_ils": _r2(sum(abs(r["amount"]) for r in m_rows)),
            "user_overrides": sum(1 for r in rs if r["cat_source"] == "user_tx"),
            "dismissed": sid in dismissed, "to_classify": _to_classify(info, dismissed, sid),
            "recent": [{"tx_id": r["tx_id"], "date": r["date"], "amount_ils": _r2(abs(r["amount"]))} for r in rs[-3:]]}


def recurring_view(ds):
    data = _series_cache(ds)
    dis = RS.store().dismissed()
    items = [_series_item(ds, sid, info, dis) for sid, info in data.items()]
    items.sort(key=lambda i: (-i["monthly_equiv_ils"], i["series_id"]))
    tc = [i for i in items if i["to_classify"]]
    return items, {"to_classify": len(tc), "monthly_equiv_to_classify_ils": _r2(sum(i["monthly_equiv_ils"] for i in tc)),
                   "all": len(items), "dismissed": sum(1 for i in items if i["dismissed"])}


def recurring(_payload=None, query=None):
    ds = require()
    st = _q1(query, "status", "to_classify")
    if st not in ("to_classify", "all", "dismissed"):
        _bad("status must be to_classify|all|dismissed")
    items, totals = recurring_view(ds)
    if st == "to_classify":
        items = [i for i in items if i["to_classify"]]
    elif st == "dismissed":
        items = [i for i in items if i["dismissed"]]
    return {"as_of": X()._today(), "data_version": data_version(ds), "items": items, "totals": totals}


def _flag_pub(fl):
    if not fl:
        return {"is_fixed": None, "fixed_kind": None}
    return {"is_fixed": fl["is_fixed"], "fixed_kind": fl["fixed_kind"]}


def _flag_rule_pub(ds, fl):
    """r3.4 (CONTRACT-ANSWERS ג.7): a «fixed only» merchant flag (no category rule) is listed as a rule with category_ref null."""
    rows = [r for r in ds["rows"] if r.get("merchant_id") == fl["merchant_id"]]
    name = next((X().merchant_name(r["desc"]) for r in rows), None)
    return {"rule_id": fl["flag_id"], "merchant_id": fl["merchant_id"], "merchant": X()._show(ds, name) if name else None,
            "account_id": None, "account_label": None, "category_ref": None, "category": None, "scope": "merchant",
            "amount_min_ils": None, "amount_max_ils": None, "note": None, "match_rows": len(rows),
            "match_total_ils": _r2(sum(abs(r["amount"]) for r in rows)), "created": fl["created_ms"], "updated": fl["updated_ms"],
            "fixed_only": True, **_flag_pub(fl)}


def _rule_pub(ds, rule):
    if "flag_id" in rule and "sub_key" not in rule:
        return _flag_rule_pub(ds, rule)
    labels = _labels(ds)
    hits = [r for r in ds["rows"] if r.get("rule_id") == rule["rule_id"]]
    name = next((X().merchant_name(r["desc"]) for r in ds["rows"] if r.get("merchant_id") == rule["merchant_id"]), None)
    return {"rule_id": rule["rule_id"], "merchant_id": rule["merchant_id"], "merchant": X()._show(ds, name) if name else None,
            "account_id": rule["account_id"], "account_label": labels.get(rule["account_id"]) if rule["account_id"] else None,
            "category_ref": _ref(rule["sub_key"]), "scope": rule["scope"],
            "amount_min_ils": _ils(rule["amount_min_ag"]) if rule["amount_min_ag"] is not None else None,
            "amount_max_ils": _ils(rule["amount_max_ag"]) if rule["amount_max_ag"] is not None else None,
            "note": rule["note"], "match_rows": len(hits), "match_total_ils": _r2(sum(abs(r["amount"]) for r in hits)),
            "created": rule["created_ms"], "updated": rule["updated_ms"],
            "fixed_only": False, **_flag_pub(R34.flags().get(rule["merchant_id"]))}


def rules_list(_payload=None, _query=None):
    ds = require()
    st = RS.store()
    rules = sorted(st.rules(), key=_rule_sort_key)
    with_rule = {q["merchant_id"] for q in rules}
    only = [f for f in sorted(R34.flags(st).values(), key=lambda f: f["flag_id"]) if f["merchant_id"] not in with_rule]
    return {"items": [_rule_pub(ds, q) for q in rules] + [_flag_rule_pub(ds, f) for f in only], "rules_version": st.rules_version(),
            "schema_version": R34.SCHEMA_VERSION}


# ------------------------------------------------------------------------------------------------- rule validation
_MID = re.compile(r"m_[0-9a-f]{12}")
_AMT = re.compile(r"\d{1,7}(\.\d{1,2})?")


def _amount(v, name):
    if v is None:
        return None
    s = str(v) if not isinstance(v, bool) else ""
    if isinstance(v, float):
        s = f"{v:.2f}".rstrip("0").rstrip(".") if v >= 0 else "-"
    if not _AMT.fullmatch(s):
        _bad(f"{name} must be a non-negative amount")
    return LG.agorot(float(s))


FIXED_KEYS = ("is_fixed", "fixed_kind")


def _fixed_fields(body):
    """r3.4 (CONTRACT-ANSWERS א.2 / ג.4: the kit only checks the key names, CC checks the values): is_fixed in true|false|null
    (null = auto), fixed_kind in FIXED_KINDS or null; fixed_kind needs is_fixed true. -> (is_fixed, fixed_kind)."""
    fx, fk = body.get("is_fixed"), body.get("fixed_kind")
    if fx is not None and not isinstance(fx, bool):
        _bad("is_fixed must be true|false|null")
    if fk is not None and fk not in T.FIXED_KINDS:
        _bad("fixed_kind must be one of " + "|".join(T.FIXED_KINDS) + " or null")
    if fk is not None and fx is not True:
        _bad("fixed_kind needs is_fixed true")
    return fx, fk


def _generic_mid(ds, mid):
    """r3.4b-r4: True when a row of this merchant is generic (checking: GENERIC_RX; card: BIT / PAYBOX / «העברה», see
    T.is_generic_row; a card «הו"ק» row is NOT generic) — a merchant-wide rule or «קבוע» mark would hit every such charge."""
    return any(r.get("generic") for r in ds["rows"] + ds["pending"] if r.get("merchant_id") == mid)


def _generic_mids(ds):
    """r3.4b-r5: the set of merchant_ids with at least one generic row (= _generic_mid for every merchant at once). Cached on the
    dataset object by its row count (rows get merchant_id / generic once, in annotate, and never change)."""
    rows = ds["rows"] + ds["pending"]
    c = ds.get("_generic_mids")
    if c is None or c[0] != len(rows):
        c = (len(rows), frozenset(r["merchant_id"] for r in rows if r.get("generic") and r.get("merchant_id")))
        ds["_generic_mids"] = c
    return c[1]


def _no_generic_fixed(ds, mid, fx, fk):
    """r3.4b-r4 (איפכא r8.1 review, server-side defense; the FE already blocks it): a «קבוע» flag is merchant-wide with no amount
    band, so setting is_fixed / fixed_kind on a generic merchant -> 400 generic_descriptor_no_fixed. Clearing it (both null = back to
    auto) stays allowed, so a flag saved before can still be removed."""
    if (fx is not None or fk is not None) and mid and _generic_mid(ds, mid):
        raise HTTPResult(400, {"error": "bad_request", "detail": "generic_descriptor_no_fixed", "code": "generic_descriptor_no_fixed"})


def _rule_fields(ds, body, partial=False):
    allowed = {"merchant_id", "category", "scope", "amount_min_ils", "amount_max_ils", "accounts", "note"}
    if not set(body) <= allowed:
        _bad("unknown keys")
    out = {}
    rows = None
    if not partial or "merchant_id" in body:
        mid = body.get("merchant_id")
        if not isinstance(mid, str) or not _MID.fullmatch(mid):
            _bad("merchant_id")
        rows = [r for r in ds["rows"] + ds["pending"] if r.get("merchant_id") == mid]
        if not rows:
            raise HTTPResult(404, {"error": "not_found", "detail": "unknown merchant_id"})
        out.update(merchant_id=mid, merchant_key=rows[0]["mkey"], key_version=1, source=rows[0]["source"])
    if not partial or "category" in body:
        cat = body.get("category")
        if cat not in T.ASSIGNABLE:
            _bad("category is not assignable")
        out["sub_key"] = cat
    if not partial or "scope" in body or "amount_min_ils" in body or "amount_max_ils" in body:
        scope = body.get("scope", "merchant")
        if scope not in ("merchant", "merchant_amount"):
            _bad("scope must be merchant|merchant_amount")
        lo, hi = _amount(body.get("amount_min_ils"), "amount_min_ils"), _amount(body.get("amount_max_ils"), "amount_max_ils")
        if scope == "merchant":
            if lo is not None or hi is not None:
                _bad("amounts only with scope merchant_amount")
            if rows and any(r.get("generic") for r in rows):
                raise HTTPResult(400, {"error": "bad_request", "detail": "generic_descriptor_needs_amount", "code": "generic_descriptor_needs_amount"})
        else:
            if lo is None or hi is None or lo > hi:
                _bad("merchant_amount needs 0 <= amount_min_ils <= amount_max_ils")
        out.update(scope=scope, amount_min_ag=lo, amount_max_ag=hi)
    if not partial or "accounts" in body:
        acc = body.get("accounts", "all")
        if acc != "all" and acc not in _labels(ds):
            _bad("accounts must be all or a known account_id")
        out["account_id"] = None if acc == "all" else acc
    if "note" in body:
        n = body["note"]
        if n is not None and (not isinstance(n, str) or len(n) > 120):
            _bad("note: string up to 120 chars")
        out["note"] = n
    return out


def preview(_payload=None, query=None):
    ds = require()
    body = {}
    for k in ("merchant_id", "category", "scope", "amount_min_ils", "amount_max_ils", "accounts"):
        v = _q1(query, k, None)
        if v is not None:
            body[k] = v
    f = _rule_fields(ds, body)
    st = RS.store()
    rep = next((q for q in st.rules() if q["merchant_id"] == f["merchant_id"] and q["scope"] == f["scope"]
                and q["amount_min_ag"] == f["amount_min_ag"] and q["amount_max_ag"] == f["amount_max_ag"]
                and q["account_id"] == f["account_id"]), None)
    virt = {**{k: None for k in RS.RULE_COLS}, **f, "rule_id": "r_preview00000", "created_ms": 2 ** 62, "updated_ms": 2 ** 62}
    before = {id(r): r["cat"] for r in ds["rows"]}
    after = annotate(ds, extra_rule=virt)
    changes, rows, total, months = {}, 0, 0.0, set()
    for r in ds["rows"]:
        a = after[id(r)][0]
        if a != before[id(r)]:
            k = (before[id(r)], a)
            e = changes.setdefault(k, [0, 0.0])
            e[0] += 1
            e[1] += abs(r["amount"])
            rows += 1
            total += abs(r["amount"])
            months.add(r["month"])
    return {"affected": {"rows": rows, "total_ils": _r2(total), "months": sorted(months)},
            "changes": [{"from": _ref(a), "to": _ref(b), "rows": v[0], "total_ils": _r2(v[1])} for (a, b), v in sorted(changes.items(), key=str)],
            "replaces_rule": rep["rule_id"] if rep else None,
            # r2: rows this rule matches but will NOT change, because they carry a manual category (Ben 13:50)
            "skipped_manual_count": sum(1 for r in ds["rows"] if r.get("cat_source") == "user_tx" and _rule_hits(virt, r))}


# ------------------------------------------------------------------------------------------------- writes
WRITE_RX = [
    (re.compile(r"/v1/expenses/rules"), "rule_create", {"merchant_id", "category", "scope", "amount_min_ils", "amount_max_ils", "accounts", "note",
                                                        "is_fixed", "fixed_kind"}),
    (re.compile(r"/v1/expenses/rules/(r_[0-9a-f]{12})/update"), "rule_update",
     {"rules_version", "merchant_id", "category", "scope", "amount_min_ils", "amount_max_ils", "accounts", "note", "is_fixed", "fixed_kind"}),
    (re.compile(r"/v1/expenses/rules/(r_[0-9a-f]{12})/delete"), "rule_delete", {"rules_version"}),
    (re.compile(r"/v1/expenses/transactions/(tx_[0-9a-f]{16}|tx_cal_[0-9a-f]{16})/category"), "tx_category", {"category"}),
    (re.compile(r"/v1/expenses/recurring/(s_[0-9a-f]{12})/dismiss"), "dismiss", {"dismissed"}),
    (re.compile(r"/v1/expenses/undo"), "undo", {"audit_id"}),
]


def write_route(path):
    for rx, name, keys in WRITE_RX:
        m = rx.fullmatch(path)
        if m:
            return name, (m.group(1) if m.groups() else None), keys
    return None


def _diff(ds, before):
    rows, total, months = 0, 0.0, set()
    for r in ds["rows"]:
        if before.get(id(r)) != r["cat"]:
            rows += 1
            total += abs(r["amount"])
            months.add(r["month"])
    return {"rows": rows, "total_ils": _r2(total), "months": sorted(months)}


def _series_env(ds, sid):
    if not sid:
        return None
    data = _series_cache(ds)
    dis = RS.store().dismissed()
    info = data.get(sid)
    tc = sum(1 for s, i in data.items() if _to_classify(i, dis, s))
    return {"series_id": sid, "still_to_classify": bool(info) and _to_classify(info, dis, sid), "to_classify_total": tc}


def handle_write(path, payload, session_hash=None):
    """-> (status, body). Caller (api.py) has checked the write token, the body size and that payload is a dict."""
    hit = write_route(path)
    if hit is None:
        return 404, {"error": "not_found"}
    name, arg, keys = hit
    if not isinstance(payload, dict) or not set(payload) <= keys:
        return 400, {"error": "bad_request", "detail": "unknown keys"}
    ds = require()
    st = RS.store()
    before = {id(r): r["cat"] for r in ds["rows"]}
    sh = session_hash if isinstance(session_hash, str) and re.fullmatch(r"[0-9a-f]{16}", session_hash or "") else None
    extra, sid = {}, None
    fx_on = any(k in payload for k in FIXED_KEYS)          # r3.4: the merchant flag (is_fixed / fixed_kind)
    fx, fk = _fixed_fields(payload) if fx_on else (None, None)
    plain = {k: v for k, v in payload.items() if k not in FIXED_KEYS}
    flag_write = False
    try:
        if name == "rule_create":
            if fx_on:
                _no_generic_fixed(ds, plain.get("merchant_id"), fx, fk)   # r3.4b-r4
            if "category" in plain or not fx_on:
                f = _rule_fields(ds, plain)
                aid, rv, rule = st.create_rule(f, sh)
                if fx_on:       # one more audit row (undo of it = the flag only; the rule has its own audit_id)
                    extra["rule_audit_id"] = aid
                    aid, rv, _ = R34.set_flag(rule["merchant_id"], fx, fk, sh)
                    flag_write = True
            else:               # CONTRACT-ANSWERS ג.7: a «fixed only» rule = a merchant flag, never classifies a row
                if plain.get("scope", "merchant") != "merchant" or plain.get("accounts", "all") != "all" or \
                        any(plain.get(k) is not None for k in ("amount_min_ils", "amount_max_ils", "note")):
                    _bad("a fixed-only rule is per merchant, all accounts (scope merchant, accounts all)")
                f = _rule_fields(ds, {"merchant_id": plain.get("merchant_id")}, partial=True)
                aid, rv, rule = R34.set_flag(f["merchant_id"], fx, fk, sh)
                if rule is None:
                    rule = {"flag_id": None, "merchant_id": f["merchant_id"], "is_fixed": None, "fixed_kind": None,
                            "created_ms": None, "updated_ms": None}
                flag_write = True
            status = 201
        elif name in ("rule_update", "rule_delete"):
            rvq = payload.get("rules_version")
            if not isinstance(rvq, int) or isinstance(rvq, bool):
                _bad("rules_version (int) required")
            cur = st.rule(arg)
            fl = R34.flag_by_id(arg, st) if cur is None else None
            if fl is not None:      # r3.4: the id of a fixed-only rule (merchant flag)
                if set(plain) - {"rules_version"}:
                    _bad("a fixed-only rule takes only rules_version, is_fixed, fixed_kind")
                if rvq != st.rules_version():
                    raise RS.Conflict("stale_rules_version", rules_version=st.rules_version())
                if name == "rule_update":
                    _no_generic_fixed(ds, fl["merchant_id"], fx, fk)
                    aid, rv, rule = R34.set_flag(fl["merchant_id"], fx, fk, sh)
                else:
                    aid, rv, rule = R34.set_flag(fl["merchant_id"], None, None, sh)
                rule = rule or fl
                flag_write = True
            elif name == "rule_update":
                body = {k: v for k, v in plain.items() if k != "rules_version"}
                if cur and ("amount_min_ils" in body or "amount_max_ils" in body) and "scope" not in body:
                    body["scope"] = cur["scope"]
                if cur:
                    # r3.4b-r4 (איפכא pkg-b4 review N1): check the EFFECTIVE target of the update = the body's merchant_id / scope
                    # when given, else the rule's own. Before, only cur["merchant_id"] was checked, so a body merchant_id=<a generic
                    # merchant> could move a rule (merchant-wide, or with is_fixed) onto it.
                    tgt = body.get("merchant_id", cur["merchant_id"])
                    eff = body.get("scope", cur["scope"])
                    if fx_on:
                        _no_generic_fixed(ds, tgt, fx, fk)
                    # merchant-wide on a generic merchant -> 400, as on create. A category / note / accounts-only update of an older
                    # merchant-wide rule (neither merchant_id nor scope in the body) stays allowed: it is not rewritten or widened.
                    if ("merchant_id" in body or "scope" in body) and eff == "merchant" and isinstance(tgt, str) and _generic_mid(ds, tgt):
                        raise HTTPResult(400, {"error": "bad_request", "detail": "generic_descriptor_needs_amount", "code": "generic_descriptor_needs_amount"})
                if body or not fx_on:
                    f = _rule_fields(ds, body, partial=True) if body else {}
                    aid, rv, rule = st.update_rule(arg, rvq, f, sh)
                    if fx_on:
                        extra["rule_audit_id"] = aid
                        aid, rv, _ = R34.set_flag(rule["merchant_id"], fx, fk, sh)
                        flag_write = True
                else:           # הידור §7.2: {rules_version, is_fixed, fixed_kind} only -> the category does not change
                    if cur is None:
                        raise RS.NotFound()
                    if rvq != st.rules_version():
                        raise RS.Conflict("stale_rules_version", rules_version=st.rules_version())
                    aid, rv, _ = R34.set_flag(cur["merchant_id"], fx, fk, sh)
                    rule, flag_write = cur, True
            else:
                aid, rv, rule = st.delete_rule(arg, rvq, sh)
            status = 200
        elif name == "tx_category":
            cat = payload.get("category", "__missing__")
            if cat == "__missing__" or (cat is not None and cat not in T.ASSIGNABLE):
                _bad("category is not assignable")
            row = next((r for r in ds["rows"] + ds["pending"] if r.get("tx_id") == arg), None)
            if row is None:
                return 404, {"error": "not_found"}
            if row["status"] == "pending":
                return 409, {"error": "conflict", "code": "pending_row"}
            if row.get("cat") in T.HARD or row.get("kind") in HARD_KINDS:
                return 409, {"error": "conflict", "code": "system_row"}
            if row.get("kind") == "income":
                return 409, {"error": "conflict", "code": "system_row"}
            sid = row.get("series_id")
            aid, rv, _ = st.set_override(arg, cat, sh)
            rule, status = None, 200
        elif name == "dismiss":
            d = payload.get("dismissed")
            if not isinstance(d, bool):
                _bad("dismissed must be true|false")
            if arg not in _series_cache(ds):
                return 404, {"error": "not_found"}
            sid = arg
            aid, rv, _ = st.set_dismissed(arg, d, sh)
            rule, status = None, 200
        else:  # undo
            a = payload.get("audit_id")
            if not isinstance(a, str) or not re.fullmatch(r"a_[0-9a-f]{12}", a):
                _bad("audit_id")
            aid, rv, und = R34.undo_flag(a, sh) if R34.is_flag_audit(a) else st.undo(a, sh)
            GEN[0] += 1
            annotate(ds)
            return 200, {"undone": und, "audit_id": aid, "affected": _diff(ds, before), "rules_version": rv, "data_version": data_version(ds)}
    except RS.Conflict as e:
        body = {"error": "conflict", "code": e.code}
        if "rule" in e.extra and e.extra["rule"]:
            body["rule"] = _rule_pub(ds, e.extra["rule"])
        if "rules_version" in e.extra:
            body["rules_version"] = e.extra["rules_version"]
        if "by_audit_id" in e.extra:
            body["by_audit_id"] = e.extra["by_audit_id"]
        return 409, body
    except RS.Gone as e:
        return 410, {"error": "gone", "code": e.code}
    except RS.NotFound:
        return 404, {"error": "not_found"}
    except RS.StoreError:
        return 503, {"error": "rules_store_unreadable"}
    GEN[0] += 1
    annotate(ds)
    env = {"audit_id": aid, "affected": _diff(ds, before), "rules_version": rv, "data_version": data_version(ds)}
    if flag_write:      # r3.4 (הידור §7.3): affected.rows = the merchant's charges (no category changes)
        mrows = [r for r in ds["rows"] if r.get("merchant_id") == rule["merchant_id"] and contrib(r) is not None]
        env["affected"] = {"rows": len(mrows), "total_ils": _r2(sum(abs(r["amount"]) for r in mrows)),
                           "months": sorted({r["month"] for r in mrows}), "category_rows": env["affected"]["rows"]}
    if name.startswith("rule_"):
        rid = rule.get("rule_id") or rule.get("flag_id")
        env["rule"] = _rule_pub(ds, rule) if name != "rule_delete" else {"rule_id": rid}
        env.update(_manual_skipped(ds, rule if name != "rule_delete" and "sub_key" in rule else None))
        sids = {r["series_id"] for r in ds["rows"] if r.get("merchant_id") == rule["merchant_id"] and r.get("series_id")}
        sid = next((s for s in sorted(sids) if s in _series_cache(ds)), None)
    if name == "tx_category":
        row = next(r for r in ds["rows"] + ds["pending"] if r.get("tx_id") == arg)
        env["category_ref"] = _ref(row["cat"])
    se = _series_env(ds, sid)
    if se:
        env["series"] = se
    env.update(extra)
    return status, env


SKIPPED_MAX = 50


def _manual_skipped(ds, rule):
    """r2 (Ben 13:50 «הסיווג הידני גובר על הכלל»; הידור): rows the rule matches that it did NOT change because the user set their
    category by hand. skipped_manual_count = all of them; skipped_manual = the first 50 (newest first) with tx_id, date, amount_ils and
    the manual category_ref. To let one follow the rule: POST transactions/<tx_id>/category {"category": null} (its own audit_id/undo).
    overrides_superseded stays in the envelope for old UIs and is always 0 now (a rule never supersedes a manual edit)."""
    rows = [] if rule is None else [r for r in ds["rows"] if r.get("cat_source") == "user_tx" and _rule_hits(rule, r)]
    rows.sort(key=lambda r: (r["date"], r["tx_id"]), reverse=True)
    return {"overrides_superseded": 0, "skipped_manual_count": len(rows),
            "skipped_manual": [{"tx_id": r["tx_id"], "date": r["date"], "amount_ils": _r2(abs(r["amount"])), "category_ref": _ref(r["cat"])}
                               for r in rows[:SKIPPED_MAX]]}


# ------------------------------------------------------------------------------------------------- transactions additions
def tx_extra(ds, r, rules=None):
    e = {"tx_id": r["tx_id"], "category_ref": _ref(r.get("cat")), "category_source": r.get("cat_source") or "none",
         "rule_id": r.get("rule_id"), "merchant_id": r.get("merchant_id"),
         "issuer_category": r.get("category") if r["source"] == "credit" else None, "series_id": r.get("series_id"),
         "editable": r["status"] != "pending" and r.get("kind") not in HARD_KINDS and r.get("kind") != "income" and r["source"] != "system",
         "excluded_from_total": contrib(r) is None, "rule_template": rule_template(ds, r, rules)}
    t = e["rule_template"]   # FE r2 (CONTRACT-NEEDS N-4): the same facts as plain fields
    e["generic"] = bool(t and t["scope"] == "merchant_amount")
    e["amount_band"] = {"min_ils": t["amount_min_ils"], "max_ils": t["amount_max_ils"]} if e["generic"] else None
    # r3.4b-r5 (FE r8.2 GENERIC_MODE): the MERCHANT's generic flag, the same on every charge of the merchant_id. A generic merchant
    # is classified per charge (POST transactions/<tx_id>/category); no merchant-wide rule, no «קבוע» (both 400 since r3.4b-r4).
    e["merchant_generic"] = bool(r.get("merchant_id")) and r["merchant_id"] in _generic_mids(ds)
    if r["source"] == "system" or r.get("kind") in SYSTEM_KINDS:
        e.update(label=SYS_LABEL.get(r["kind"]), reason=r.get("reason"), reason_label=REASON_LABEL.get(r.get("reason")))
        if r["source"] == "system":
            e.update(merchant=None, category_source="system", editable=False)
    e.update(r34_tx(ds, r))
    return e


def suggestion(r):
    """r3.4 (CONTRACT-ANSWERS ג.9): (suggested_category group.sub, suggest_reason keyword | recurrence | card_category) for an
    unclassified row, else (None, None)."""
    if (r.get("cat") or "") not in R34.UNCLASSIFIED_SUBS:
        return None, None
    sg = r.get("sugg")
    if sg and sg[0] in T.SUBS:
        return sg[0], {"keyword": "keyword", "issuer": "card_category"}.get(sg[1], sg[1])
    return None, None


def r34_tx(ds, r, fixed=None, refs=None):
    """r3.4 row fields: source_ref, is_fixed (effective boolean), fixed_kind, fixed_origin, suggested_category, suggest_reason."""
    salt = _salt()
    fixed = fixed_map(ds) if fixed is None else fixed
    f = fixed.get(id(r)) or (False, None, None)
    sc, why = suggestion(r)
    return {"source_ref": R34.source_ref(ds, r, salt, refs), "is_fixed": bool(f[0]), "fixed_kind": f[2] if f[0] else None,
            "fixed_origin": f[1] if f[0] else None, "suggested_category": sc, "suggest_reason": why}


def unclassified_by_merchant(ds, rows):
    """הידור §9: «לא מסווג» grouped by merchant, largest first (rows = the filtered list, before paging)."""
    x = X()
    salt = _salt()
    refs = R34.card_refs(ds, salt)
    dis = RS.store().dismissed()
    by = {}
    for r in rows:
        if (r.get("cat") or "") not in R34.UNCLASSIFIED_SUBS or not contrib(r):    # 0 ₪ rows are not «to classify»
            continue
        e = by.setdefault(r.get("merchant_id"), {"merchant": x._show(ds, x.merchant_name(r["desc"])), "merchant_id": r.get("merchant_id"),
                                                 "amount_ils": 0.0, "tx_count": 0, "tx_ids": [], "sources": set(),
                                                 "suggested_category": None, "suggest_reason": None, "dismissed": False})
        e["amount_ils"] += contrib(r)
        e["tx_count"] += 1
        e["tx_ids"].append(r["tx_id"])
        e["sources"].add(R34.source_ref(ds, r, salt, refs)["kind"])
        sc, why = suggestion(r)
        if sc and not e["suggested_category"]:
            e["suggested_category"], e["suggest_reason"] = sc, why
        e["dismissed"] = e["dismissed"] or r.get("series_id") in dis
    items = sorted(({**e, "amount_ils": _r2(e["amount_ils"]), "sources": sorted(e["sources"])} for e in by.values()),
                   key=lambda e: (-e["amount_ils"], e["merchant_id"] or ""))
    return items, {"amount_ils": _r2(sum(e["amount_ils"] for e in items)), "tx_count": sum(e["tx_count"] for e in items),
                   "classified_amount_ils": None}


def tx_filter(rows, query):
    g, c = _q1(query, "group", None), _q1(query, "category", None)
    u, mid, sid = _q1(query, "uncategorized", None), _q1(query, "merchant_id", None), _q1(query, "series_id", None)
    if g is not None and g not in T.GROUP_LABEL:
        _bad("unknown group")
    if c is not None and c not in T.SUBS and c not in T.EXCLUDED_IDS:
        _bad("unknown category")
    if u not in (None, "1"):
        _bad("uncategorized must be 1")
    if mid is not None and not _MID.fullmatch(mid):
        _bad("merchant_id")
    if sid is not None and not re.fullmatch(r"s_[0-9a-f]{12}", sid):
        _bad("series_id")
    out = []
    for r in rows:
        cat = r.get("cat") or ""
        if g and not cat.startswith(g + "."):
            continue
        if c and cat != c:
            continue
        if u and cat not in R34.UNCLASSIFIED_SUBS:     # r3.4: «לא מסווג» = other.uncategorized + any other.misc left
            continue
        if mid and r.get("merchant_id") != mid:
            continue
        if sid and r.get("series_id") != sid:
            continue
        out.append(r)
    return out


ROUTES = (
    ("GET", "/v1/expenses/categories", categories),
    ("GET", "/v1/expenses/breakdown", breakdown),
    ("GET", "/v1/expenses/recurring", recurring),
    ("GET", "/v1/expenses/rules", rules_list),
    ("GET", "/v1/expenses/rules/preview", preview),
)


# ------------------------------------------------------------------------------------------------- r3.4b-r4: read-only audit (check F)
def generic_audit(ds, db_path=None):
    """READ-ONLY counts for READ-ONLY-NUC-CHECKS F (r3.4b-r4, איפכא pkg-b4 review N3 / N6). ds = expenses._build() (raw rows; it is
    NOT annotated here, because RS.store() runs the schema on open). The rules DB is opened with sqlite mode=ro. Returns counts
    only: no merchant text, id or amount.
    - rules on a generic merchant by (source, scope); merchant_flags on a generic merchant, with and without a rule;
    - recurring_dismissed: how many still match a series now, and how many match an OLD series id of a card row that is generic now
      (the r3.4b / pkg-b3 key: no band on card rows). Such an old dismissal no longer matches (the series is per band now). It is
      'mappable' when every row of that old series falls into exactly ONE new band series (a deterministic 1 -> 1 mapping), else
      'ambiguous'. Nothing is rewritten: a mapping is only proposed (OPEN-QUESTIONS), off."""
    import os
    import sqlite3
    from collections import Counter
    path = str(db_path or os.environ.get("EXPENSES_RULES_DB", str(RS.DB_PATH)))
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        def q(sql):
            return list(c.execute(sql))
        tables = {r[0] for r in q("SELECT name FROM sqlite_master WHERE type='table'")}
        salt = (q("SELECT v FROM meta WHERE k='id_salt'") or [[None]])[0][0] if "meta" in tables else None
        rules = q("SELECT merchant_id, source, scope FROM rules") if "rules" in tables else []
        flags = q("SELECT merchant_id, is_fixed, fixed_kind FROM merchant_flags") if "merchant_flags" in tables else []
        dis = {r[0] for r in q("SELECT series_id FROM recurring_dismissed")} if "recurring_dismissed" in tables else set()
    finally:
        c.close()
    out = {"rows": 0, "generic_rows": Counter(), "generic_merchants": 0, "rules_on_generic": Counter(), "rules_total": len(rules),
           "flags_total": len(flags), "flags_set": sum(1 for f in flags if f[1] is not None or f[2] is not None),
           "flags_on_generic_with_rule": 0, "flags_on_generic_without_rule": 0, "flags_set_on_generic": 0,
           "dismissed_total": len(dis), "dismissed_matching_now": 0, "dismissed_old_card_series": 0,
           "dismissed_old_mappable": 0, "dismissed_old_ambiguous": 0, "salt": bool(salt)}
    if not salt:
        return out
    gen, now_sids, old = set(), set(), {}
    for r in ds["rows"] + ds["pending"]:
        if r["source"] == "system":
            continue
        mk = merchant_key(r["desc"])
        mid = "m_" + _h(salt, f"v1|{r['source']}|{mk}")
        g = T.is_generic_row(r["source"], r["desc"])
        b = band_of(LG.agorot(r["amount"])) if g else None
        sid = _series_id(salt, r, mk, b)
        now_sids.add(sid)
        out["rows"] += 1
        if g:
            gen.add(mid)
            out["generic_rows"][r["source"]] += 1
            if r["source"] == "credit":   # the pkg-b3 key of this row: card rows had no band
                old.setdefault(_series_id(salt, r, mk, None), set()).add(sid)
    out["generic_merchants"] = len(gen)
    ruled = {m for m, _, _ in rules}
    for m, src, scope in rules:
        if m in gen:
            out["rules_on_generic"][f"{src}/{scope}"] += 1
    for m, fx, fk in flags:
        if m in gen:
            out["flags_on_generic_with_rule" if m in ruled else "flags_on_generic_without_rule"] += 1
            out["flags_set_on_generic"] += fx is not None or fk is not None
    for s in dis:
        if s in now_sids:
            out["dismissed_matching_now"] += 1
        elif s in old:
            out["dismissed_old_card_series"] += 1
            out["dismissed_old_mappable" if len(old[s]) == 1 else "dismissed_old_ambiguous"] += 1
    out["generic_rows"] = dict(out["generic_rows"]); out["rules_on_generic"] = dict(out["rules_on_generic"])
    return out
