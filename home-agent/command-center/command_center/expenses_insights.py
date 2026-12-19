"""expenses-insights r1: the «תובנות» object (REPORT 2026-12-06 §1; scope approved by Ben 2026-12-06 11:51).

GET /v1/expenses/insights?month=YYYY-MM, and the SAME object as `insights` inside GET /v1/expenses/month (the kit already allows that
route, so the UI needs no new kit row). Schema "expenses.insights/1" (API-CONTRACT.md §5). Read-only: computed from the dataset that
expenses.py already holds (rows annotated by expenses_v2); never writes, never calls out, no LLM.

Coverage first (REPORT §1.1): when checking (עו״ש) has a gap in the month, the month is compared on CREDIT rows only (current month and
baseline alike), groups fed mostly by checking are suppressed (greyed, never a card), checking merchants are not ranked, and a lapsed
series whose source has no data since its expected date is suppressed. Privacy as expenses.py: merchant names only when
show_merchants is on; ids are the HMAC merchant/series ids and the hashed tx ids; never account or card digits.

expenses-insights r2 (איפכא r1 review N2/N6): coverage is SYMMETRIC. When the card detail (פירוט אשראי) is partial/missing for the
month while checking is synced, the month is compared on CHECKING rows only (basis "checking_only"), groups fed mostly by credit are
suppressed ("credit_not_synced", listed in blocked_groups), credit merchants are not ranked, credit lapses are suppressed, and a
"credit" coverage banner/card says so. Both sources missing -> basis "none": no comparison at all. Percent changes divide by
|average| so the sign always follows the direction (a negative average = refunds)."""
import statistics
from datetime import date

from . import expenses_taxonomy as T
from . import expenses_v2 as V
from .router import HTTPResult

SCHEMA = "expenses.insights/1"
BASELINE_MONTHS, LOOKBACK = 3, 6
MIN_BASELINE = 2
GROUP_MIN_ILS, GROUP_MIN_PCT = 150.0, 15.0     # FE r2 (הידור CONTRACT-NEEDS N-1): |diff| ≥ 150 ₪ and |pct| ≥ 15%
MOVER_MIN_ILS, MOVER_MIN_X = 150.0, 1.5       # a merchant card: +150 ₪ and ≥ 1.5× its own average
COMMS_ANNUAL_MIN_SERIES = 2                   # «subs_annual»: the comms series a year, from 2 series up
CHECKING_SHARE_SUPPRESS = 0.5
UNUSUAL_X_MEDIAN, UNUSUAL_MIN_ILS, UNUSUAL_MIN_HIST = 3.0, 100.0, 3
FIRST_TIME_MIN_ILS, FIRST_TIME_ARCHIVE_DAYS = 300.0, 60
P95_MIN_ROWS, P95_MIN_ILS = 20, 300.0
LAPSE_GRACE_DAYS = 10
NEW_SERIES_ARCHIVE_DAYS = 45      # a series that starts with its source's archive is not "new", it was just not fetched before
MAX_CARDS = {"group_up": 3, "group_down": 3, "merchant_mover": 3, "unusual_charge": 5, "new_recurring": 5, "price_change": 5, "lapsed": 5,
             "subs_annual": 1}
CREDIT_SHARE_SUPPRESS = 0.5                  # r2 (N2): the same 50 % rule as checking, mirrored
BASIS = {(True, True): "all", (False, True): "credit_only", (True, False): "checking_only", (False, False): "none"}
BASIS_SOURCES = {"all": ("checking", "credit", "system"), "credit_only": ("credit",), "checking_only": ("checking",), "none": ()}


def pct_change(delta, avg):
    """r2 (N6): 100·delta/|avg| (None when avg is 0/None): the sign is the direction even when the average is negative (refunds)."""
    if delta is None or not avg:
        return None
    return 100.0 * delta / abs(avg)


def X():
    from . import expenses
    return expenses


def fmt_ils(v):
    """1234.5 -> "1,235 ₪"; under 100 keeps agorot ("49.90 ₪")."""
    v = abs(float(v))
    return f"{v:,.2f} ₪" if v < 100 and round(v) != v else f"{round(v):,} ₪"


def fmt_signed(v):
    return ("+" if v >= 0 else "−") + fmt_ils(v)


def fmt_day(d):
    dd = date.fromisoformat(d)
    return f"{dd.day}.{dd.month}"


HE_MONTHS = ("ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני", "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר")


def fmt_ym(ym):
    return f"{HE_MONTHS[int(ym[5:7]) - 1]} {ym[:4]}"


def _gref(gid):
    return {"id": gid, "label": T.GROUP_LABEL.get(gid)}


def _group(r):
    return T.SUBS[r["cat"]][0]


def _counted(r):
    c = V.contrib(r)
    if c is None or r["source"] == "system" or (r.get("cat") or "") not in T.SUBS:
        return None
    return c


def _src_ok(basis, r):
    return basis == "all" or r["source"] in BASIS_SOURCES[basis]


def coverage(ds, ym):
    x = X()
    chk = x._checking_coverage(ym, ds)
    crd = x._card_coverage(ym, ds)
    ck_ok = V.checking_ok(ds, ym)
    cr_ok = (not ds["card_accounts"]) or V.credit_state_ok(crd, ym)     # r3: "open" only for the current month
    through = None
    if ds.get("has_checking"):
        through = x._synced_through([r for r in ds["rows"] if r["source"] == "checking"])
    basis = BASIS[(ck_ok, cr_ok)]    # r2 (N2): symmetric
    return {"checking": chk, "credit": crd, "checking_ok": ck_ok, "credit_ok": cr_ok, "checking_synced_through": through,
            "basis": basis, "complete": ck_ok and crd == "complete"}


def _banners(cov, ym):
    """r2: one banner per source that is not synced for ym (checking first). [] when both are fine."""
    out = []
    if not cov["checking_ok"]:
        t = cov["checking_synced_through"]
        title = f"עו״ש לא מעודכן מאז {fmt_day(t)}" if t else "אין נתוני עו״ש לחודש הזה"
        body = (f"{fmt_ym(ym)} חלקי: חיובים מהעו״ש (משכנתא, הלוואות, הוראות קבע, העברות) עוד לא נכנסו. " +
                ("ההשוואות כאן לפי כרטיסי האשראי בלבד, וקבוצות שמשולמות מהעו״ש מוצגות באפור." if cov["credit_ok"] else
                 "גם פירוט האשראי חלקי, אז אין השוואות לחודש הזה."))
        out.append({"code": "checking_not_synced", "source": "checking", "severity": "warn", "title_he": title, "body_he": body})
    if not cov["credit_ok"]:
        title = "אין פירוט אשראי לחודש הזה" if cov["credit"] == "none" else "פירוט האשראי לחודש הזה חלקי"
        body = (f"{fmt_ym(ym)} חלקי: חלק מחיובי כרטיסי האשראי עוד לא נכנסו. " +
                ("ההשוואות כאן לפי העו״ש בלבד, וקבוצות שמשולמות באשראי מוצגות באפור." if cov["checking_ok"] else
                 "גם העו״ש לא מעודכן, אז אין השוואות לחודש הזה."))
        out.append({"code": "credit_not_synced", "source": "credit", "severity": "warn", "title_he": title, "body_he": body})
    return out


def _banner(cov, ym):
    """r1 name: the first banner (checking before credit), or None."""
    b = _banners(cov, ym)
    return b[0] if b else None


def baseline_months(ds, ym, basis):
    x = X()
    have = {r["month"] for r in ds["rows"] if _counted(r) is not None}
    out = []
    for i in range(1, LOOKBACK + 1):
        m = x._add_months(ym, -i)
        if m not in have:
            continue
        crd = x._card_coverage(m, ds)
        cr_ok = (not ds["card_accounts"]) or V.credit_state_ok(crd, m, baseline=True)     # r3 (n2): "open" is never history
        ck_ok = V.checking_ok(ds, m)
        ok = {"credit_only": cr_ok, "checking_only": ck_ok, "none": False}.get(basis, cr_ok and ck_ok)   # r2: per basis
        if ok:
            out.append(m)
        if len(out) == BASELINE_MONTHS:
            break
    return out


def _sums(ds, months, basis, key):
    """{month: {key(r): ₪}} over counted rows of the basis."""
    out = {m: {} for m in months}
    for r in ds["rows"]:
        if r["month"] not in out:
            continue
        c = _counted(r)
        if c is None or not _src_ok(basis, r):
            continue
        k = key(r)
        out[r["month"]][k] = out[r["month"]].get(k, 0.0) + c
    return out


def _checking_share(ds, months, source="checking"):
    """{group: share of its spend paid from `source`} over months (r2: either source)."""
    tot, chk = {}, {}
    for r in ds["rows"]:
        if r["month"] not in months:
            continue
        c = _counted(r)
        if c is None:
            continue
        g = _group(r)
        tot[g] = tot.get(g, 0.0) + c
        if r["source"] == source:
            chk[g] = chk.get(g, 0.0) + c
    return {g: (chk.get(g, 0.0) / v if v > 0 else 0.0) for g, v in tot.items()}


def group_changes(ds, ym, cov, base, partial):
    basis = cov["basis"]
    cur = _sums(ds, [ym], basis, _group)[ym]
    hist = _sums(ds, base, basis, _group)
    lb = [X()._add_months(ym, -i) for i in range(1, LOOKBACK + 1)]
    share_months = [m for m in lb if V.checking_ok(ds, m)]
    share = _checking_share(ds, set(share_months))
    # r2 (N2): the credit share, over months whose CARD detail was complete (conservative, mirrors the checking share)
    cshare = _checking_share(ds, {m for m in lb if V.credit_ok(ds, m, baseline=True)}, "credit")
    full = baseline_months(ds, ym, "all")                     # months with BOTH sources synced: what the group usually costs
    usual = _sums(ds, full, "all", _group)
    seen = set(cur) | {g for m in base for g in hist[m]} | {g for g, s in share.items() if s > 0} | {g for g, s in cshare.items() if s > 0}
    out = []
    for gid, _gl, _subs in T.GROUPS:
        if gid not in seen or gid in T.NOT_A_GROUP:     # r3.4: «לא מסווג» is not a group that «rose» (was SYSTEM_GROUPS)
            continue
        total = cur.get(gid, 0.0)
        avg = sum(hist[m].get(gid, 0.0) for m in base) / len(base) if len(base) >= MIN_BASELINE else None
        delta = total - avg if avg is not None else None
        pct = pct_change(delta, avg)                                          # r2 (N6)
        sh = round(share.get(gid, 0.0), 4)
        csh = round(cshare.get(gid, 0.0), 4)
        sup, why = False, None
        if basis == "none":
            sup, why = True, "no_coverage"
        elif basis == "credit_only" and sh >= CHECKING_SHARE_SUPPRESS:
            sup, why = True, "checking_not_synced"
        elif basis == "checking_only" and csh >= CREDIT_SHARE_SUPPRESS:   # r2 (N2)
            sup, why = True, "credit_not_synced"
        elif avg is None:
            sup, why = True, "no_baseline"
        elif partial and delta is not None and delta < 0:
            sup, why = True, "month_in_progress"
        out.append({"group": _gref(gid), "total_ils": V._r2(total), "avg_ils": V._r2(avg) if avg is not None else None,
                    "delta_ils": V._r2(delta) if delta is not None else None, "delta_pct": V._r2(pct) if pct is not None else None,
                    "avg_months": len(base) if avg is not None else 0, "basis": basis, "checking_share": sh, "credit_share": csh,
                    "usual_ils": V._r2(sum(usual[m].get(gid, 0.0) for m in full) / len(full)) if full else None,
                    "direction": None if delta is None else ("up" if delta > 0 else "down" if delta < 0 else "flat"),
                    "suppressed": sup, "suppressed_reason": why})
    out.sort(key=lambda g: (g["suppressed"], -abs(g["delta_ils"] or 0.0), g["group"]["id"]))
    return out


def top_movers(ds, ym, cov, base, partial):
    x = X()
    basis = cov["basis"]
    mk = lambda r: r["merchant_id"]   # noqa: E731
    cur = _sums(ds, [ym], basis, mk)[ym]
    hist = _sums(ds, base, basis, mk)
    info = {}
    for r in ds["rows"]:
        if r.get("merchant_id") and _counted(r) is not None and (r["month"] == ym or r["month"] in hist):
            info.setdefault(r["merchant_id"], r)                    # a representative row (name, group, source)
            if r["month"] == ym:
                info[r["merchant_id"]] = r
    omitted = 0
    if basis in ("credit_only", "checking_only"):   # r2: the source that is not compared this month
        off = "checking" if basis == "credit_only" else "credit"
        omitted = len({r["merchant_id"] for r in ds["rows"] if r["source"] == off and r["month"] in hist
                       and _counted(r) is not None and r.get("merchant_id")})
    out = []
    if len(base) < MIN_BASELINE:
        return out, omitted
    for mid in set(cur) | {k for m in base for k in hist[m]}:
        total = cur.get(mid, 0.0)
        avg = sum(hist[m].get(mid, 0.0) for m in base) / len(base)
        delta = total - avg
        if abs(delta) < MOVER_MIN_ILS or (partial and delta < 0):
            continue
        r = info[mid]
        out.append({"merchant_id": mid, "merchant": x._show(ds, x.merchant_name(r["desc"])), "source": r["source"],
                    "group": _gref(_group(r)), "category_ref": V._ref(r["cat"]), "total_ils": V._r2(total), "avg_ils": V._r2(avg),
                    "avg_months": len(base), "delta_ils": V._r2(delta),
                    "delta_pct": V._r2(pct_change(delta, avg)) if avg else None,
                    "count": sum(1 for q in ds["rows"] if q.get("merchant_id") == mid and q["month"] == ym and _counted(q) is not None)})
    out.sort(key=lambda m: (-abs(m["delta_ils"]), m["merchant_id"]))
    return out[:10], omitted


def _p95(vals):
    v = sorted(vals)
    return v[min(len(v) - 1, int(round(0.95 * (len(v) - 1))))]


def unusual(ds, ym, cov):
    x = X()
    basis = cov["basis"]
    first_by_src = {}
    for r in ds["rows"]:
        if _counted(r) is not None:
            first_by_src[r["source"]] = min(first_by_src.get(r["source"], r["date"]), r["date"])
    prev = {x._add_months(ym, -i) for i in range(1, LOOKBACK + 1)}
    grp_hist = {}
    by_m = {}
    for r in ds["rows"]:
        c = _counted(r)
        if c is None or c <= 0:
            continue
        by_m.setdefault(r["merchant_id"], []).append(r)
        if r["month"] in prev and not r["installment"]:
            grp_hist.setdefault(_group(r), []).append(c)
    out = []
    for r in ds["rows"]:
        c = _counted(r)
        if r["month"] != ym or c is None or c <= 0 or r["installment"] or not _src_ok(basis, r):
            continue
        earlier = [V.contrib(q) for q in by_m.get(r["merchant_id"], []) if (q["date"], q["tx_id"]) < (r["date"], r["tx_id"])]
        reasons, ref = [], None
        if len(earlier) >= UNUSUAL_MIN_HIST:
            med = statistics.median(earlier)
            if c >= UNUSUAL_MIN_ILS and med > 0 and c > UNUSUAL_X_MEDIAN * med:
                reasons.append("merchant_3x_median")
                ref = med
        start = first_by_src.get(r["source"])
        if not earlier and c >= FIRST_TIME_MIN_ILS and start and \
                (date.fromisoformat(r["date"]) - date.fromisoformat(start)).days >= FIRST_TIME_ARCHIVE_DAYS:
            reasons.append("first_time_large")
        gh = grp_hist.get(_group(r), [])
        if len(gh) >= P95_MIN_ROWS and c >= P95_MIN_ILS and c > _p95(gh):
            reasons.append("group_p95")
            ref = ref if ref is not None else _p95(gh)
        if not reasons:
            continue
        out.append({"tx_id": r["tx_id"], "date": r["date"], "merchant_id": r["merchant_id"],
                    "merchant": x._show(ds, x.merchant_name(r["desc"])), "source": r["source"], "group": _gref(_group(r)),
                    "category_ref": V._ref(r["cat"]), "amount_ils": V._r2(c), "reasons": reasons,
                    "reference_ils": V._r2(ref) if ref is not None else None})
    out.sort(key=lambda u: (-u["amount_ils"], u["tx_id"]))
    return out[:10]


def recurring(ds, ym, cov):
    x = X()
    data = V._series_cache(ds)
    dis = V.RS.store().dismissed()
    last_by_src, first_by_src = {}, {}
    for r in ds["rows"]:
        if r["source"] in ("checking", "credit"):
            last_by_src[r["source"]] = max(last_by_src.get(r["source"], r["date"]), r["date"])
            first_by_src[r["source"]] = min(first_by_src.get(r["source"], r["date"]), r["date"])
    if cov["checking_synced_through"]:
        last_by_src["checking"] = max(last_by_src.get("checking", ""), cov["checking_synced_through"])
    lo2, lo3 = x._add_months(ym, -2), x._add_months(ym, -3)
    new, pc, lapsed = [], [], []
    comms = [0, 0.0]
    for sid, info in data.items():
        if sid in dis:
            continue
        rs = info["rows"]
        last = rs[-1]
        if not info["lapsed"] and T.SUBS.get(last["cat"], ("",))[0] == "comms":
            comms[0] += 1
            comms[1] += info["monthly_equiv_ag"] / 100.0
        months = {r["month"] for r in rs}
        brief = {"series_id": sid, "merchant_id": last["merchant_id"], "merchant": x._show(ds, x.merchant_name(last["desc"])),
                 "source": last["source"], "category_ref": V._ref(last["cat"]), "cadence": info["cadence"],
                 "amount_kind": info["amount_kind"], "monthly_equiv_ils": V._r2(info["monthly_equiv_ag"] / 100.0),
                 "first_month": rs[0]["month"], "last_date": last["date"], "next_expected": info["next_expected"]}
        start = first_by_src.get(last["source"], rs[0]["date"])
        fresh = (date.fromisoformat(rs[0]["date"]) - date.fromisoformat(start)).days >= NEW_SERIES_ARCHIVE_DAYS
        if rs[0]["month"] >= lo2 and ym in months and fresh:
            new.append({**brief, "annual_ils": V._r2(12 * info["monthly_equiv_ag"] / 100.0)})
        p = info["price_change"]
        if p and lo3 <= p["since"] <= ym:
            pc.append({**brief, "from_ils": V._r2(p["from_ils"]), "to_ils": V._r2(p["to_ils"]), "since": p["since"],
                       "delta_ils": V._r2(p["to_ils"] - p["from_ils"])})
        if info["lapsed"]:
            seen_to = last_by_src.get(last["source"])
            due = (date.fromisoformat(info["next_expected"]).toordinal() + LAPSE_GRACE_DAYS)
            sup = seen_to is None or date.fromisoformat(seen_to).toordinal() < due
            if last["source"] == "credit" and not cov["credit_ok"]:     # r2 (N2): a partial card month can hide the charge
                sup = True
            lapsed.append({**brief, "suppressed": sup,
                           "suppressed_reason": (("checking_not_synced" if last["source"] == "checking" else "source_not_synced")
                                                 if sup else None)})
    key = lambda b: (-b["monthly_equiv_ils"], b["series_id"])   # noqa: E731
    return {"new": sorted(new, key=key), "price_change": sorted(pc, key=key), "lapsed": sorted(lapsed, key=lambda b: (b["suppressed"], *key(b))),
            "comms_annual": {"series": comms[0], "monthly_ils": V._r2(comms[1]), "annual_ils": V._r2(12 * comms[1])}}


def _name(item):
    return item.get("merchant") or (item.get("category_ref") or {}).get("label") or (item.get("group") or {}).get("label") or "בית עסק"


def _card(ym, typ, key, severity, title, body, **kw):
    c = {"id": f"{typ}:{ym}:{key}", "type": typ, "severity": severity, "title_he": title, "body_he": body,
         "amount_ils": None, "delta_ils": None, "delta_pct": None, "group": None, "merchant": None, "merchant_id": None,
         "tx_id": None, "series_id": None, "suppressed": False, "suppressed_reason": None, "link": None,
         "label": None, "category": None, "avg_ils": None, "avg_months": None, "prev_amount_ils": None, "new_amount_ils": None,
         "since": None, "reasons": None}
    c.update(kw)
    return c


def _kind(c):
    if c["type"] == "group_change":
        return "group_up" if (c["delta_ils"] or 0) > 0 else "group_down"
    if c["type"] == "unusual_charge":
        return "merchant_new" if "first_time_large" in (c["reasons"] or ()) else "unusual"
    return {"merchant_mover": "merchant_up", "new_recurring": "series_new", "lapsed": "series_lapsed"}.get(c["type"], c["type"])


def _finish(items):
    """FE r2 (CONTRACT-NEEDS N-1) names on every card, next to the r1 ones: kind, group (id) + group_label, current_ils / diff_ils /
    pct (= amount_ils / delta_ils / delta_pct), priority (1 = first)."""
    for n, c in enumerate(items, 1):
        g = c["group"]
        c.update(kind=_kind(c), group=g["id"] if isinstance(g, dict) else g,
                 group_label=g["label"] if isinstance(g, dict) else T.GROUP_LABEL.get(g), current_ils=c["amount_ils"],
                 diff_ils=c["delta_ils"], pct=c["delta_pct"], priority=n)
        if not c["label"]:
            c["label"] = c["merchant"] or c["group_label"] or "בית עסק"
    return items


def cards(ym, cov, banner, gc, movers, un, rec, partial, include_lapsed=False):
    out = []
    banners = banner if isinstance(banner, list) else ([banner] if banner else [])
    for b in banners:   # r2: one "coverage" card per source not synced (FE: kind "coverage", source checking|credit)
        src = b.get("source", "checking")
        out.append(_card(ym, "coverage", src, "warn", b["title_he"], b["body_he"], label="עו״ש" if src == "checking" else "אשראי",
                         source=src, code=b.get("code", "checking_not_synced"), link={"tab": "status", "params": {}}))
    live = [g for g in gc if not g["suppressed"] and g["delta_ils"] is not None and abs(g["delta_ils"]) >= GROUP_MIN_ILS
            and (g["avg_ils"] == 0 or abs(g["delta_pct"] or 0) >= GROUP_MIN_PCT)]
    tail = {"credit_only": " · לפי האשראי בלבד", "checking_only": " · לפי העו״ש בלבד"}.get(cov["basis"], "")
    ups = sorted((g for g in live if g["delta_ils"] > 0), key=lambda g: -g["delta_ils"])[:MAX_CARDS["group_up"]]
    downs = [] if partial else sorted((g for g in live if g["delta_ils"] < 0), key=lambda g: g["delta_ils"])[:MAX_CARDS["group_down"]]
    for g in ups + downs:
        pct = f" ({g['delta_pct']:+.0f}%)" if g["delta_pct"] is not None else ""
        body = (f"{fmt_ils(g['total_ils'])} החודש, ממוצע {g['avg_months']} חודשים {fmt_ils(g['avg_ils'])}{pct}{tail}" if g["avg_ils"] else
                f"{fmt_ils(g['total_ils'])} החודש, בלי חיובים ב־{g['avg_months']} החודשים הקודמים{tail}")
        out.append(_card(ym, "group_change", g["group"]["id"], "notice" if g["delta_ils"] > 0 else "info",
                         f"{g['group']['label']}: {fmt_signed(g['delta_ils'])} מול הממוצע", body,
                         amount_ils=g["total_ils"], delta_ils=g["delta_ils"], delta_pct=g["delta_pct"], group=g["group"],
                         label=g["group"]["label"], avg_ils=g["avg_ils"], avg_months=g["avg_months"],
                         link={"tab": "insights", "params": {"group": g["group"]["id"], "month": ym}}))
    shown = {u["merchant_id"] for u in un[:MAX_CARDS["unusual_charge"]]}   # one card per merchant: the unusual charge says more
    # r2 (FE r3 #3): a merchant with no history (avg 0) is never merchant_up; a first-time merchant is merchant_new's job (unusual)
    mv_up = [m for m in movers if m["delta_ils"] > 0 and m["merchant_id"] not in shown and m["avg_ils"] > 0
             and m["total_ils"] >= MOVER_MIN_X * m["avg_ils"]][:MAX_CARDS["merchant_mover"]]
    for m in mv_up:
        body = (f"{fmt_ils(m['total_ils'])} החודש לעומת ממוצע {fmt_ils(m['avg_ils'])} ({m['group']['label']}){tail}" if m["avg_ils"] else
                f"{fmt_ils(m['total_ils'])} החודש, בלי חיובים ב־{m['avg_months']} החודשים הקודמים ({m['group']['label']}){tail}")
        out.append(_card(ym, "merchant_mover", m["merchant_id"], "notice", f"{_name(m)}: {fmt_signed(m['delta_ils'])}", body,
                         amount_ils=m["total_ils"], delta_ils=m["delta_ils"], delta_pct=m["delta_pct"], group=m["group"],
                         merchant=m["merchant"], merchant_id=m["merchant_id"], label=_name(m),
                         category=m["category_ref"]["id"] if m["category_ref"] else None, avg_ils=m["avg_ils"], avg_months=m["avg_months"],
                         count=m["count"],                                                     # r2 (FE r3 #4)
                         link={"tab": "transactions", "params": {"merchant_id": m["merchant_id"], "month": ym}}))
    for u in un[:MAX_CARDS["unusual_charge"]]:
        why = []
        if "merchant_3x_median" in u["reasons"]:
            why.append(f"פי {u['amount_ils'] / u['reference_ils']:.1f} מהחיוב הרגיל אצל בית העסק ({fmt_ils(u['reference_ils'])})")
        if "first_time_large" in u["reasons"]:
            why.append("בית עסק חדש, חיוב ראשון")
        if "group_p95" in u["reasons"]:
            why.append(f"מהחיובים הגבוהים ב{u['group']['label']}")
        out.append(_card(ym, "unusual_charge", u["tx_id"], "notice", f"חיוב חריג: {_name(u)} {fmt_ils(u['amount_ils'])}",
                         f"{fmt_day(u['date'])} · " + " · ".join(why), amount_ils=u["amount_ils"], group=u["group"],
                         merchant=u["merchant"], merchant_id=u["merchant_id"], tx_id=u["tx_id"], label=_name(u),
                         category=u["category_ref"]["id"] if u["category_ref"] else None, reasons=u["reasons"],
                         reference_ils=u["reference_ils"],                                     # r2 (FE r3 #5)
                         link={"tab": "transactions", "params": {"merchant_id": u["merchant_id"], "month": ym}}))
    for s in rec["new"][:MAX_CARDS["new_recurring"]]:
        out.append(_card(ym, "new_recurring", s["series_id"], "info", f"חיוב חוזר חדש: {_name(s)} {fmt_ils(s['monthly_equiv_ils'])} לחודש",
                         f"≈{fmt_ils(s['annual_ils'])} בשנה · מאז {fmt_ym(s['first_month'])}", amount_ils=s["monthly_equiv_ils"],
                         merchant=s["merchant"], merchant_id=s["merchant_id"], series_id=s["series_id"], since=s["first_month"], **_sref(s),
                         link={"tab": "recurring", "params": {"series_id": s["series_id"]}}))
    for s in rec["price_change"][:MAX_CARDS["price_change"]]:
        verb = "עלה" if s["to_ils"] > s["from_ils"] else "ירד"
        out.append(_card(ym, "price_change", s["series_id"], "notice" if verb == "עלה" else "info",
                         f"{_name(s)}: המחיר {verb} מ־{fmt_ils(s['from_ils'])} ל־{fmt_ils(s['to_ils'])}",
                         f"מאז {fmt_ym(s['since'])} · {fmt_signed(12 * s['delta_ils'])} בשנה", amount_ils=s["to_ils"],
                         delta_ils=s["delta_ils"], merchant=s["merchant"], merchant_id=s["merchant_id"], series_id=s["series_id"],
                         prev_amount_ils=s["from_ils"], new_amount_ils=s["to_ils"], since=s["since"], **_sref(s),
                         link={"tab": "recurring", "params": {"series_id": s["series_id"]}}))
    # r3.4 (Ben 08:23): «אולי בוטל» is out of the main view; only GET insights?include=lapsed still makes these cards
    for s in [s for s in rec["lapsed"] if not s["suppressed"] and include_lapsed][:MAX_CARDS["lapsed"]]:
        out.append(_card(ym, "lapsed", s["series_id"], "info", f"{_name(s)}: אולי בוטל",
                         f"החיוב האחרון ב־{fmt_day(s['last_date'])}, היה צפוי ב־{fmt_day(s['next_expected'])} ({fmt_ils(s['monthly_equiv_ils'])} לחודש)",
                         amount_ils=s["monthly_equiv_ils"], merchant=s["merchant"], merchant_id=s["merchant_id"], series_id=s["series_id"],
                         since=s["last_date"][:7], **_sref(s),
                         link={"tab": "recurring", "params": {"series_id": s["series_id"]}}))
    ca = rec["comms_annual"]
    if ca["series"] >= COMMS_ANNUAL_MIN_SERIES:
        out.append(_card(ym, "subs_annual", "comms", "info", f"{T.GROUP_LABEL['comms']}: {fmt_ils(ca['annual_ils'])} בשנה",
                         f"{ca['series']} חיובים חוזרים · {fmt_ils(ca['monthly_ils'])} לחודש", amount_ils=ca["annual_ils"],
                         group="comms", label=T.GROUP_LABEL["comms"], link={"tab": "recurring", "params": {"group": "comms"}}))
    return _finish(out)


def _sref(s):
    ref = s.get("category_ref") or {}
    return {"label": _name(s), "category": ref.get("id"), "group": ref.get("group")}


def build(ds, ym, include_lapsed=False):
    """The insights object for ym (ds already annotated)."""
    x = X()
    cov = coverage(ds, ym)
    partial = V.is_partial(ym)
    base = baseline_months(ds, ym, cov["basis"])
    banners = _banners(cov, ym)
    banner = banners[0] if banners else None
    gc = group_changes(ds, ym, cov, base, partial)
    movers, omitted = top_movers(ds, ym, cov, base, partial)
    un = unusual(ds, ym, cov)
    rec = recurring(ds, ym, cov)
    return {"schema": SCHEMA, "month": ym, "as_of": x._today(), "data_version": V.data_version(ds), "partial_month": partial,
            "coverage": cov, "banner": banner, "baseline_months": base, "group_changes": gc, "top_movers": movers,
            "omitted": {"checking_merchants": omitted if cov["basis"] == "credit_only" else 0,
                        "credit_merchants": omitted if cov["basis"] == "checking_only" else 0},
            "unusual": un, "recurring": rec, "banners": banners,
            "items": cards(ym, cov, banners, gc, movers, un, rec, partial, include_lapsed),
            # FE r2 names (הידור CONTRACT-NEEDS N-1)
            "lookback": BASELINE_MONTHS, "partial": partial,
            "blocked_groups": [g["group"]["id"] for g in gc if g["suppressed_reason"] in BLOCKED_REASONS],
            # r2 (N2 + contract delta): why each blocked group is blocked, so the UI never decides it itself
            "blocked": [{"group": g["group"]["id"], "reason": g["suppressed_reason"]} for g in gc if g["suppressed_reason"] in BLOCKED_REASONS]}


BLOCKED_REASONS = ("checking_not_synced", "credit_not_synced", "no_coverage")


def insights(_payload=None, query=None):
    ds = V.require()
    ym = V._q1(query, "month", "")
    if not X().YM.fullmatch(str(ym)):
        V._bad("month must be YYYY-MM")
    inc = V._q1(query, "include", None)
    if inc not in (None, "lapsed"):
        V._bad("include must be lapsed")
    return build(ds, ym, include_lapsed=inc == "lapsed")


ROUTES = (("GET", "/v1/expenses/insights", insights),)
