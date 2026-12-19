"""0028 expenses ledger: a VERBATIM port of the B1-r6 prototype (expenses-plan-r1/proto/ledger_r6.py, sha 0a88a617…),
plus the adapter reconcile() that maps archive rows onto it. The algorithm part below the marker is unchanged;
the generator suite (tests/test_expenses_ledger_gen.py) and the mutant runner exercise exactly this code.

B1-r6 prototype (synthetic only): Cal statement ledger. Amounts are integer agorot.
r6 changes vs r5 (איפכא r5 review): orphan pass (N2), settled through the widest attach window (N4), month flags
needs_review / provisional (N3, N5), exact integer lexicographic costs + sorted input (N7).

itemized: [(account, charge_date 'YYYY-MM-DD', net_agorot)]   one entry per Cal statement group (net may be <= 0)
checking: [(date, signed_agorot)]   Cal-looking checking rows only (debit < 0, credit > 0)
synced_through: last date the checking archive covers (None = fully synced)

Algorithm
 0. Sort: groups by (cd, account, net, input idx), rows by (date, amount, input idx). All tie-breaks use this order.
 1. Carry: consecutive negative groups of one account accumulate; the sum is offered to that account's next group.
 2. Edges (g, r): same sign, r in [cd-3, cd+15], target t = net | net+carry, row not short (plain: <= 1 ₪ below;
    carry target: <= 1% below). PAIR edge: r <= cd+12 and EXACT |amt-t| <= 1%|t| or FEE 0 < amt-t <= 10%|t|.
    ORPHAN edge (N2, debits only): any other fee size and/or 13-15 days late.
 3. ONE assignment over both kinds: maximise the number of pairs, then lexicographic
    (early, orphan, fee, rel_ppm, carry_target, days). So an unpaired debit first explains a nearby unpaired statement
    and never inflates another window or another month while such a statement is unexplained.
 4. Leftovers: credits are signed refunds (never floored). Debits join an anchor with 0 <= d-cd <= 7, preferring a
    SETTLED anchor, then the latest, then account order; else solo in their calendar month.
 5. Pools: settled = synced_through >= cd + 15 (the widest attach window, N4). All settled windows of a charge month +
    that month's solo debits = one pool; each pending window is its own pool. I' = sum(max(net,0) + carry_in), a
    negative statement settled by a paired bank credit has I' = net. extra = max(0, D - I') (detail) | D (no detail).
 6. counted_cal = sum(nets) + sum(extras) + sum(unpaired credits).
 7. Month flags: needs_review (carry_ambiguous, orphan_match, cross_month_leftover, unexplained_statement = a settled
    statement with no debit, e.g. a debit > 15 days late), provisional (a pending window, N5).
"""
# ---- BEGIN verbatim ledger_r6 ----
from datetime import date, timedelta

WIN, PAIR_BEFORE, PAIR_AFTER, ORPHAN_AFTER, TOL = 7, 3, 12, 15, 0.01
SHORT_ABS = 100          # a plain pair may be at most 1 ₪ below its statement
LOOSE_TOL = 0.10         # pass-1 fee edge: up to 10% above the target
LATE_MAX = ORPHAN_AFTER  # settled once checking covers cd + LATE_MAX


def _d(s):
    return date.fromisoformat(s)


def _assign(n_rows, n_cols, E):
    """Min-cost max-cardinality assignment. E: {(i, j): cost_tuple}. Tuples are packed into exact integers with mixed
    radix so the sum order equals lexicographic order; 'unpaired' costs more than any full set of edges (N7)."""
    if not E or n_rows == 0 or n_cols == 0:
        return []
    k = min(n_rows, n_cols)
    width = len(next(iter(E.values())))
    mx = [max(c[x] for c in E.values()) for x in range(width)]
    packed = {}
    for key, c in E.items():
        v = 0
        for x in range(width):
            v = v * (k * mx[x] + 1) + c[x]
        packed[key] = v
    big = k * max(packed.values()) + 1
    n = max(n_rows, n_cols)
    a = [[packed.get((i, j), big) if (i < n_rows and j < n_cols) else big for j in range(n)] for i in range(n)]
    INF = None
    u, v_, p, way = [0] * (n + 1), [0] * (n + 1), [0] * (n + 1), [0] * (n + 1)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        minv, used = [INF] * (n + 1), [False] * (n + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], INF, 0
            for j in range(1, n + 1):
                if not used[j]:
                    cur = a[i0 - 1][j - 1] - u[i0] - v_[j]
                    if minv[j] is None or cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if delta is None or minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(n + 1):
                if used[j]:
                    u[p[j]] += delta; v_[j] -= delta
                elif minv[j] is not None:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]; p[j0] = p[j1]; j0 = j1
            if j0 == 0:
                break
    return [(p[j] - 1, j - 1) for j in range(1, n + 1) if (p[j] - 1, j - 1) in E]


def ledger(itemized, checking, synced_through=None):
    groups = [{"i": i, "acct": a, "cd": cd, "net": n, "month": cd[:7], "carry_in": 0} for i, (a, cd, n) in enumerate(itemized)]
    rows = [{"j": j, "d": d, "amt": -x, "w": None} for j, (d, x) in enumerate(checking)]   # amt > 0 = money out
    G = sorted(groups, key=lambda g: (g["cd"], g["acct"], g["net"], g["i"]))
    R = sorted(rows, key=lambda r: (r["d"], r["amt"], r["j"]))
    for rank, g in enumerate(G):
        g["rank"] = rank
    flags = {}

    def flag(month, why):
        flags.setdefault(month, set()).add(why)

    # 1. carry
    carry, by_acct = {}, {}
    for g in G:
        by_acct.setdefault(g["acct"], []).append(g)
    for gs in by_acct.values():
        acc = 0
        for prev, nxt in zip(gs, gs[1:]):
            acc = acc + prev["net"] if prev["net"] < 0 else 0
            if acc < 0 and nxt["month"] > prev["month"]:
                carry[nxt["i"]] = acc

    def targets(g):
        return [(g["net"], 0)] + ([(g["net"] + carry[g["i"]], carry[g["i"]])] if g["i"] in carry else [])

    def edge(g, r):
        dd = (_d(r["d"]) - _d(g["cd"])).days
        if not (-PAIR_BEFORE <= dd <= ORPHAN_AFTER):
            return None
        best, fits = None, 0
        for k, (t, c) in enumerate(targets(g)):
            if t == 0 or (t > 0) != (r["amt"] > 0):
                continue
            diff = abs(r["amt"]) - abs(t)
            if diff < 0 and -diff > (TOL * abs(t) if k == 1 else SHORT_ABS):
                continue                                  # fees add, never subtract
            exact = abs(diff) <= TOL * abs(t)
            orphan = not (dd <= PAIR_AFTER and (exact or diff <= LOOSE_TOL * abs(t)))
            if orphan and r["amt"] < 0:
                continue                                  # orphan edges are for debits only
            rel_ppm = min(abs(diff) * 1_000_000 // abs(t), 10 ** 9)
            fits += 1
            cost = (1 if dd < 0 else 0, 1 if orphan else 0, 0 if exact else 1, rel_ppm, k, abs(dd))
            if best is None or cost < best[0]:
                best = (cost, c)
        return None if best is None else (best[0], best[1], fits > 1)

    # 2+3. ONE assignment over pair edges and orphan edges (N2): max pairs first, then
    #      (early, orphan, fee, rel_ppm, carry_target, days) lexicographically
    E, meta = {}, {}
    for a, g in enumerate(G):
        for b, r in enumerate(R):
            e = edge(g, r)
            if e is not None:
                E[(a, b)] = e[0]; meta[(a, b)] = e
    for a, b in _assign(len(G), len(R), E):
        g, r = G[a], R[b]
        cost, c, amb = meta[(a, b)]
        r["w"], r["paired"], g["paired"] = g["i"], True, r["j"]
        g["carry_in"], g["paired_credit"], g["carry_ambiguous"] = c, r["amt"] < 0, amb
        g["orphan_match"] = bool(cost[1])
        if amb:
            flag(g["month"], "carry_ambiguous")
        if cost[1]:
            flag(g["month"], "orphan_match")

    def settled(g):
        return synced_through is None or synced_through >= (_d(g["cd"]) + timedelta(days=LATE_MAX)).isoformat()

    # 4. leftovers
    refunds = 0
    for r in R:
        if r["w"] is not None:
            continue
        if r["amt"] < 0:
            refunds += r["amt"]
            r["w"] = "refund"
            continue
        cands = [g for g in G if 0 <= (_d(r["d"]) - _d(g["cd"])).days <= WIN]
        if cands:
            g = max(cands, key=lambda g: (settled(g), g["cd"], -g["rank"]))
            r["w"] = g["i"]
            if g["month"] != r["d"][:7]:
                flag(g["month"], "cross_month_leftover")
        else:
            r["w"] = "solo:" + r["d"][:7]

    for g in G:                                           # a settled positive statement with no debit at all
        if g["net"] > 0 and "paired" not in g and settled(g):
            flag(g["month"], "unexplained_statement")
    # 5. pools
    pools = {}
    gi = {g["i"]: g for g in groups}
    detail_months = {g["month"] for g in groups}
    for g in G:
        key = ("m", g["month"]) if settled(g) else ("p", g["i"])
        if key[0] == "p":
            flag(g["month"], "provisional")
        p = pools.setdefault(key, {"D": 0, "I": 0, "detail": True, "groups": [], "month": g["month"]})
        p["I"] += (g["net"] if g.get("paired_credit") else max(g["net"], 0)) + g["carry_in"]
        p["groups"].append(g["i"])
    for r in R:
        if r["w"] == "refund":
            continue
        if isinstance(r["w"], int):
            g = gi[r["w"]]
            key = ("m", g["month"]) if settled(g) else ("p", g["i"])
        else:
            m = r["w"][5:]
            key = ("m", m)
            pools.setdefault(key, {"D": 0, "I": 0, "detail": m in detail_months, "groups": [], "month": m})
        pools[key]["D"] += r["amt"]
    for p in pools.values():
        p["extra"] = (p["D"] - p["I"]) if not p["detail"] else max(0, p["D"] - p["I"])
        p["label"] = "cal_no_detail" if not p["detail"] else ("cal_delta" if p["extra"] > 0 else None)
    months = {m: {"provisional": "provisional" in w, "needs_review": bool(w - {"provisional"}),
                  "review_reasons": sorted(w - {"provisional"})} for m, w in flags.items()}
    return {"pools": pools, "refunds": refunds, "rows": rows, "groups": groups, "months": months}


def counted_cal(itemized, checking, synced_through=None):
    L = ledger(itemized, checking, synced_through)
    return sum(n for _, _, n in itemized) + sum(p["extra"] for p in L["pools"].values()) + L["refunds"]
# ---- END verbatim ledger_r6 ----


# ------------------------------------------------------------------------------------------------- adapter (0028)
import hashlib as _hashlib


def agorot(x):
    """₪ float -> integer agorot (round half away from zero on the 2-decimal value)."""
    v = round(abs(float(x)) * 100 + 1e-9)
    return v if float(x) >= 0 else -v


def _pool_id(key):
    return "tx_cal_" + _hashlib.sha256(("cal-pool|" + "|".join(map(str, key))).encode()).hexdigest()[:16]


def reconcile(groups, cand, synced_through=None, partial_months=frozenset(), missing_months=frozenset(), pending_reason=True):
    """groups: [(account_id, charge_date, net_agorot)] ; cand: [(date, signed_agorot)] Cal-looking checking rows.
    Returns {"rows": [per-cand dict], "synthetic": [...], "months": {ym: flags}, "recon": [...], "counted_cal": int}.
      rows[j] = {"state": "paired"|"leftover"|"refund", "group": i|None, "month": charge month the row is pooled in}
      synthetic = [{"tx_id", "month", "code": cal_delta|cal_no_detail, "reason", "amount_agorot" (> 0 = spend), "date"}]
    partial_months / missing_months: charge months whose Cal detail is partial / misses a known Cal account (reason codes)."""
    L = ledger(groups, cand, synced_through)
    G = {g["i"]: g for g in L["groups"]}

    def settled(g):
        return synced_through is None or synced_through >= (_d(g["cd"]) + timedelta(days=LATE_MAX)).isoformat()

    rows = []
    for r in sorted(L["rows"], key=lambda r: r["j"]):
        w = r["w"]
        if w == "refund":
            rows.append({"state": "refund", "group": None, "month": r["d"][:7]})
        elif isinstance(w, int):
            rows.append({"state": "paired" if r.get("paired") else "leftover", "group": w, "month": G[w]["month"]})
        else:
            rows.append({"state": "leftover", "group": None, "month": w[5:]})
    synthetic = []
    for key, p in sorted(L["pools"].items(), key=lambda kv: (kv[1]["month"], str(kv[0]))):
        if not p["extra"]:
            continue
        if not p["detail"]:
            code, reason = "cal_no_detail", "no_detail"
        elif key[0] == "p":
            code, reason = "cal_delta", "pending"
        elif p["month"] in missing_months:
            code, reason = "cal_delta", "account_missing"
        elif p["month"] in partial_months:
            code, reason = "cal_delta", "partial"
        else:
            code, reason = "cal_delta", "fees_or_unknown"
        cds = sorted(G[i]["cd"] for i in p["groups"])
        synthetic.append({"tx_id": _pool_id(key), "month": p["month"], "code": code, "reason": reason,
                          "amount_agorot": p["extra"], "date": cds[-1] if cds else p["month"] + "-01"})
    recon = []
    by_g = {}
    for j, rr in enumerate(rows):
        if rr["group"] is not None:
            by_g.setdefault(rr["group"], []).append(j)
    for g in sorted(L["groups"], key=lambda g: (g["cd"], g["acct"], g["net"], g["i"])):
        js = by_g.get(g["i"], [])
        debits = sum(-cand[j][1] for j in js)
        paired = [j for j in js if rows[j]["state"] == "paired"]
        if paired:
            amt = -cand[paired[0]][1]
            t = g["net"] + g["carry_in"]
            match = "orphan" if g.get("orphan_match") else ("exact" if abs(abs(amt) - abs(t)) <= TOL * abs(t) else "fee")
        else:
            match = "leftover" if js else "none"
        status = ("pending" if not settled(g) else "matched" if paired and debits == g["net"] + g["carry_in"]
                  else "delta" if js else "no_debit")
        recon.append({"charge_date": g["cd"], "month": g["month"], "account_id": g["acct"], "itemized_agorot": g["net"],
                      "cal_debits_agorot": debits, "match": match, "carry_ambiguous": bool(g.get("carry_ambiguous")),
                      "status": status})
    counted = sum(n for _, _, n in groups) + sum(p["extra"] for p in L["pools"].values()) + L["refunds"]
    return {"rows": rows, "synthetic": synthetic, "months": L["months"], "recon": recon, "counted_cal": counted,
            "refunds_agorot": L["refunds"]}
