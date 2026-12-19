# 0028: copy of expenses-plan-r1/proto/test_ledger_r6.py (0e4a2b97…) with the import line changed; r2 adds test_r7_carry_tie_break_pinned (איפכא N2, same text in work/proto-r6).
"""r6 ledger tests (copied from r5 and extended for איפכא r5 notes N1-N5, N7): scenarios, boundary tests and generator-vs-oracle property tests (synthetic only)."""
import random
from datetime import date, timedelta
from command_center.expenses_ledger import counted_cal, ledger   # 0028: the ported module (verbatim algorithm)


def D(y, m, d):
    return date(y, m, d).isoformat()


# ----------------------------------------------------------------------------------------- oracle generator
def scenario(rng, days=(2, 15), delays=range(0, 6), neg_p=0.0, neg_mode="carry_none", missing_b=0.0, fee_max=3000,
             fee_pct_max=None, months=(8, 9, 10), cutoff=None, nodetail=(), nodetail_refund_p=0.0,
             small_p=0.0, fixed_fee=None, big_fee_p=0.0):
    """Returns (itemized, checking, synced_through, truth). truth = what Ben really spent through Cal (agorot)."""
    it, ck, truth = [], [], 0
    accts = ["A", "B", "C"][:len(days)]
    b_missing = rng.random() < missing_b
    carry = {a: 0 for a in accts}
    for m in nodetail:                                         # pre-coverage months: lumps + occasional refund credit
        for a, dd in zip(accts, days):
            amt = rng.randint(300000, 1500000)
            dt = date(2026, m, dd) + timedelta(days=rng.choice(list(delays)))
            ck.append((dt.isoformat(), -amt)); truth += amt
        if rng.random() < nodetail_refund_p:
            r = rng.randint(1000, 60000)
            ck.append((D(2026, m, rng.randint(16, 25)), r)); truth -= r
    for m in months:
        for a, dd in zip(accts, days):
            cd = date(2026, m, min(dd, 28 if m == 2 else dd))
            s = rng.randint(-50000, 1500000) if rng.random() < neg_p else rng.randint(300000, 1500000)
            if s > 0 and rng.random() < small_p:
                s = rng.randint(2000, 30000)                   # small page (20-300 ₪)
            if fee_pct_max:
                fee = rng.choice([0, 0, rng.randint(1, max(1, int(s * fee_pct_max)))]) if s > 0 else 0
            elif fixed_fee:
                fee = rng.randint(*fixed_fee) if s > 0 else 0  # card fee not itemized (e.g. 10-25 ₪)
            else:
                fee = rng.choice([0, 0, 0, rng.randint(100, fee_max)])
            if s > 0 and rng.random() < big_fee_p:
                fee = int(s * rng.uniform(0.11, 0.30))         # fee/interest beyond the 10% fee edge
            present = not (b_missing and a == "B")
            if present:
                it.append((a, cd.isoformat(), s))
            dt = cd + timedelta(days=rng.choice(list(delays)))
            seen = cutoff is None or dt.isoformat() <= cutoff
            if s > 0:
                debit = s + fee + (carry[a] if neg_mode == "carry_netted" else 0)
                if neg_mode == "carry_netted":
                    carry[a] = 0
                if seen:
                    ck.append((dt.isoformat(), -debit))
                    truth += (s + fee + (debit - s - fee)) if not present else (s + fee)
                    if present and debit != s + fee:
                        pass                                   # carried credit already counted as last month's itemized
                elif present:
                    truth += s
            else:
                if present:
                    truth += s
                if neg_mode == "refund_bank":
                    if seen:
                        ck.append((dt.isoformat(), -s))        # credit +|s|
                        if not present:
                            truth += s
                elif neg_mode == "carry_netted":
                    carry[a] += s
    # truth fix for carry_netted with present itemized: debit includes the carried credit; itemized already holds it
    return it, ck, cutoff, truth


def run(n, seed, **kw):
    rng = random.Random(seed)
    bad, worst = 0, 0
    for _ in range(n):
        it, ck, cut, truth = scenario(rng, **kw)
        c = counted_cal(it, ck, cut)
        if c != truth:
            bad += 1
            worst = max(worst, abs(c - truth))
    return bad, worst


GENERATORS = {
    "02/15 delay0-5": dict(days=(2, 15), delays=range(0, 6)),
    "02/10 delay0-5": dict(days=(2, 10), delays=range(0, 6)),
    "02/10 delay0-7": dict(days=(2, 10), delays=range(0, 8)),
    "02/15 neg 10% (ifcha carry model)": dict(days=(2, 15), delays=[0], neg_p=0.1, neg_mode="carry_none"),
    "02/10 neg 15% carry netted": dict(days=(2, 10), delays=range(0, 6), neg_p=0.15, neg_mode="carry_netted"),
    "02/10 neg 15% refund to bank": dict(days=(2, 10), delays=range(0, 6), neg_p=0.15, neg_mode="refund_bank"),
    "late 8-12 days": dict(days=(2, 15), delays=range(8, 13)),
    "month boundary 28/30, delay 0-12": dict(days=(28, 30), delays=range(0, 13)),
    "3 cards 02/05/10 delay0-7": dict(days=(2, 5, 10), delays=range(0, 8)),
    "second account unsynced 50%": dict(days=(2, 10), delays=range(0, 8), missing_b=0.5),
    "big fees up to 5% (unpaired) 02/10": dict(days=(2, 10), delays=range(0, 8), fee_pct_max=0.05),
    "checking synced to 2026-10-12": dict(days=(2, 10), delays=range(0, 8), cutoff="2026-10-12"),
    "boundary 30/01 fees up to 5% delay 0-7": dict(days=(30, 1), delays=range(0, 8), fee_pct_max=0.05),
    "boundary 28/01 fees up to 3% delay 0-12": dict(days=(28, 1), delays=range(0, 13), fee_pct_max=0.03),
    # r6: איפכא r5 N2 adversarial families (re-implemented here, not imported)
    "N2 small pages 30% + card fee 10-25₪, 28/01 d0-5": dict(days=(28, 1), delays=range(0, 6), small_p=0.3, fixed_fee=(1000, 2500)),
    "N2 small pages 30% + card fee 10-25₪, 02/10 d0-5": dict(days=(2, 10), delays=range(0, 6), small_p=0.3, fixed_fee=(1000, 2500)),
    "N2 fee 11-30% on 20%, 28/01 d0-5": dict(days=(28, 1), delays=range(0, 6), big_fee_p=0.2),
    "N2 fee 11-30% on 20%, 02/10 d0-5": dict(days=(2, 10), delays=range(0, 6), big_fee_p=0.2),
    "N2 late 13-15 days 02/15": dict(days=(2, 15), delays=range(13, 16)),
    "N2 late 13-15 days 28/01": dict(days=(28, 1), delays=range(13, 16)),
    "N2 pending: cutoff 10-14, fee 11-30% on 20%, 02/10 d0-7": dict(days=(2, 10), delays=range(0, 8), big_fee_p=0.2, cutoff="2026-10-14"),
    "N4 cutoff 10-18, d0-12, 02/10": dict(days=(2, 10), delays=range(0, 13), cutoff="2026-10-18"),
    "no-detail months 5-7 + refunds": dict(days=(2, 15), delays=range(0, 6), nodetail=(5, 6, 7), nodetail_refund_p=0.5),
}


def test_generators(n=2000):
    res = {name: run(n, 7, **kw) for name, kw in GENERATORS.items()}
    for name, (bad, worst) in res.items():
        assert bad == 0, (name, bad, worst)
    return res


# ----------------------------------------------------------------------------------------- scenarios (r4 + ifcha probes)
def test_scenarios():
    assert counted_cal([("A", "2026-08-02", 700816), ("B", "2026-08-15", 780289)],
                       [("2026-08-02", -700816), ("2026-08-16", -780289)]) == 1481105
    assert counted_cal([("A", "2026-09-02", 700000)], [("2026-09-02", -712345)]) == 712345              # fee not itemized
    assert counted_cal([("A", "2026-10-02", 1024960)], [("2026-10-02", -1024960), ("2026-10-15", -1016044)]) == 2041004  # B unsynced
    assert counted_cal([], [("2026-03-02", -1994372), ("2026-03-04", 50000)]) == 1944372              # no detail + refund
    assert counted_cal([("A", "2026-12-10", 977393)], [], "2026-12-05") == 977393                      # not debited yet
    # ifcha probes
    assert counted_cal([("A", "2026-08-02", -30000), ("A", "2026-09-02", 100000)], [("2026-09-02", -70000)]) == 70000   # neg carried
    assert counted_cal([("A", "2026-08-02", -30000)], [("2026-08-03", 30000)]) == -30000                # neg refunded to bank
    assert counted_cal([("A", "2026-10-02", 500000)], [("2026-10-10", -500000)]) == 500000             # 8 days late
    assert counted_cal([], [("2026-03-20", 50000)]) == -50000                                          # N2 solo credit
    assert counted_cal([("A", "2026-10-30", 100000)], [("2026-11-08", -100000)]) == 100000             # N7 cross month 9 days
    assert counted_cal([("A", "2026-10-02", 100000), ("B", "2026-10-12", 200000)],
                       [("2026-10-02", -100000), ("2026-10-07", -200000)]) == 300000                   # B paid early-ish


# ----------------------------------------------------------------------------------------- boundary tests (kill mutants)
def test_window_boundary_exact_7():
    # r6: A is already explained by its exact debit, so the extra row is a leftover: exactly 7 days after the anchor it
    # joins the window (<=), 8 days goes solo
    L = ledger([("A", "2026-10-02", 100000)], [("2026-10-02", -100000), ("2026-10-09", -50000)])
    assert L["rows"][1]["w"] == 0
    L = ledger([("A", "2026-10-02", 100000)], [("2026-10-02", -100000), ("2026-10-10", -50000)])
    assert L["rows"][1]["w"] == "solo:2026-10"


def test_latest_anchor_wins_and_tie_by_index():
    ex = [("2026-10-02", -100000), ("2026-10-05", -50000)]           # both statements explained exactly
    L = ledger([("A", "2026-10-02", 100000), ("B", "2026-10-05", 50000)], ex + [("2026-10-06", -300000)])
    assert L["rows"][2]["w"] == 1                                   # latest anchor at or before the debit, not the farthest
    L = ledger([("A", "2026-10-02", 100000), ("B", "2026-10-02", 50000)], [("2026-10-02", -100000), ("2026-10-02", -50000), ("2026-10-06", -300000)])
    assert L["rows"][2]["w"] == 0                                   # same date: account order (A before B)
    L = ledger([("B", "2026-10-02", 50000), ("A", "2026-10-02", 100000)], [("2026-10-02", -100000), ("2026-10-02", -50000), ("2026-10-06", -300000)])
    assert L["rows"][2]["w"] == 1                                   # ... independent of input order (A is index 1 here)


def test_cross_month_unpaired_attribution():
    # anchors 10-30 (Oct) and 11-02 (Nov); a 50% (unmatchable) debit on 11-01 belongs to Oct (latest anchor <= date)
    L = ledger([("A", "2026-10-30", 100000), ("B", "2026-11-02", 100000)], [("2026-11-01", -150000), ("2026-11-03", -100000)])
    assert L["rows"][0]["w"] == 0
    assert counted_cal([("A", "2026-10-30", 100000), ("B", "2026-11-02", 100000)],
                       [("2026-11-01", -150000), ("2026-11-03", -100000)]) == 250000
    # global pairing: the exact 11-03 row goes to B (1 day) not A (4 days), so Nov is not left with a phantom gap
    L = ledger([("A", "2026-10-30", 100000), ("B", "2026-11-02", 100000)], [("2026-11-01", -150000), ("2026-11-03", -100000)])
    assert L["rows"][1]["w"] == 1


def test_pending_window_floor_and_no_offset():
    # Oct-10 window pending (synced only to 10-12); its debit missing must not offset the Oct-02 fee
    c = counted_cal([("A", "2026-10-02", 100000), ("B", "2026-10-10", 200000)], [("2026-10-03", -150000)], "2026-10-12")
    assert c == 350000
    # once synced, the same month nets: the B debit drifted early into A's window is fine
    c = counted_cal([("A", "2026-10-02", 100000), ("B", "2026-10-10", 200000)],
                    [("2026-10-03", -150000), ("2026-10-11", -200000)])
    assert c == 350000


def test_excluded_floor_on_negative_group():
    # a negative group never reduces another window's pool below its own debits
    c = counted_cal([("A", "2026-10-02", -40000), ("B", "2026-10-10", 200000)], [("2026-10-11", -300000)])
    assert c == -40000 + 300000


def test_targeted_r5():
    # N2 in a DETAIL month: an unpaired bank credit is a refund, never swallowed by the month floor
    assert counted_cal([("A", "2026-10-02", 100000)], [("2026-10-02", -100000), ("2026-10-20", 30000)]) == 70000
    # carry netted AND a fee: the row is above the carry target, below the plain target -> carry target wins
    assert counted_cal([("A", "2026-08-02", -3906), ("A", "2026-09-02", 899111)], [("2026-09-05", -898157)]) == 898157
    # two consecutive negative statements accumulate into one carry; fee 20 ₪ on top
    assert counted_cal([("A", "2026-08-02", -30000), ("A", "2026-09-02", -20000), ("A", "2026-10-02", 300000)],
                       [("2026-10-02", -252000)]) == 252000
    # small statement: carry target + 2.6% fee pairs via the fee edge
    assert counted_cal([("A", "2026-09-02", -40201), ("A", "2026-10-02", 130544)], [("2026-10-04", -92663)]) == 92663
    # debit 2 days BEFORE the charge date (weekend shift) still pairs, so Sep is not a phantom no-detail month
    assert counted_cal([("A", "2026-10-02", 100000)], [("2026-09-30", -100000)]) == 100000
    # max pairs first: a row fitting A loosely (fee) and B exactly-but-far must not leave A's own fee row orphaned
    it = [("A", "2026-08-28", 858372), ("B", "2026-09-01", 842713)]
    ck = [("2026-08-28", -873833), ("2026-09-08", -862880)]
    assert counted_cal(it, ck) == 873833 + 862880
    L = ledger(it, ck)
    assert [r["w"] for r in L["rows"]] == [0, 1]
    # on/after-date beats early even when the early candidate is closer in amount
    L = ledger([("A", "2026-10-02", 100000), ("B", "2026-10-04", 100350)], [("2026-10-03", -100400), ("2026-10-05", -100300)])
    assert [r["w"] for r in L["rows"]] == [0, 1]
    # closer amount beats closer date among exact rows: the 11-04 row (+0.1%) is A's statement debit, 10-26 (+0.8%) is extra
    L = ledger([("A", "2026-10-25", 1000000)], [("2026-10-26", -1008000), ("2026-11-04", -1001000)])
    assert [r.get("paired") for r in L["rows"]] == [None, True]
    # exact beats fee: B's exact row is far (10 d) but exact; A's +4% fee row is near B's date
    it = [("A", "2026-10-30", 1000000), ("B", "2026-11-01", 1020000)]
    ck = [("2026-11-02", -1040000), ("2026-11-11", -1020000)]
    assert counted_cal(it, ck) == 2060000
    assert [r["w"] for r in ledger(it, ck)["rows"]] == [0, 1]
    # fee pair never matches a row BELOW the statement: a short row is not a fee pair
    assert ledger([("A", "2026-10-02", 100000)], [("2026-10-03", -95000)])["rows"][0].get("paired") is None
    # sign: a credit never pairs with a positive statement
    assert ledger([("A", "2026-10-02", 100000)], [("2026-10-03", 100000)])["rows"][0]["w"] == "refund"
    # ambiguity flag: carry-netted+fee vs plain+fee both fit
    L = ledger([("A", "2026-08-02", -24736), ("A", "2026-09-01", 881572)], [("2026-09-06", -899842)])
    assert L["groups"][1]["carry_ambiguous"] is True


def test_r6_n1_exact_tier_pinned():
    # איפכא r5 N1: the exact tier (1%) changes the assignment AND the total; 0.1% would give 298131
    it = [("X", "2026-10-30", 100000), ("Z", "2026-11-01", 98529), ("Y", "2026-11-02", 99552)]
    ck = [("2026-11-03", -100500), ("2026-11-04", -100050)]
    assert counted_cal(it, ck) == 298581
    assert [r["w"] for r in ledger(it, ck)["rows"]] == [0, 2]


def test_r6_n2_orphans():
    # pending: A's +15% debit 9 days late must explain A, not inflate B's pending window (r5: 415000)
    assert counted_cal([("A", "2026-10-02", 100000), ("B", "2026-10-10", 200000)],
                       [("2026-10-11", -115000), ("2026-10-10", -200000)], "2026-10-14") == 315000
    # early cross-month: a +15% debit 2 days before Oct's statement belongs to Oct, not to Sep's anchor
    assert counted_cal([("A", "2026-09-15", 300000), ("A", "2026-10-01", 100000)],
                       [("2026-09-15", -300000), ("2026-09-29", -115000)]) == 415000
    # small page + 20 ₪ card fee (>10%) at a 28/01 boundary: the fee stays with its own page
    it = [("A", "2026-09-28", 10000), ("B", "2026-10-01", 500000)]
    ck = [("2026-09-30", -12000), ("2026-10-01", -500000)]
    assert counted_cal(it, ck) == 512000
    L = ledger(it, ck)
    assert L["rows"][0]["w"] == 0 and L["months"]["2026-09"]["needs_review"]
    # 14 days late (beyond the 12-day pair edge): still its own statement
    assert counted_cal([("A", "2026-10-28", 400000), ("B", "2026-11-01", 300000)],
                       [("2026-11-11", -400000), ("2026-11-01", -300000)]) == 700000
    # fee 25%: orphan edge, counted once
    assert counted_cal([("A", "2026-10-28", 100000), ("B", "2026-11-01", 100000)],
                       [("2026-11-01", -100000), ("2026-11-02", -125000)]) == 225000


def test_r6_n3_needs_review():
    # carry ambiguous away from a month boundary (02/10 style) is surfaced on the month
    L = ledger([("A", "2026-08-02", -24736), ("A", "2026-09-02", 881572)], [("2026-09-06", -899842)])
    assert L["groups"][1]["carry_ambiguous"] is True
    assert L["months"]["2026-09"]["needs_review"] and "carry_ambiguous" in L["months"]["2026-09"]["review_reasons"]
    # a settled statement with no debit at all (e.g. > 15 days late) is surfaced
    L = ledger([("A", "2026-10-02", 100000)], [], None)
    assert L["months"]["2026-10"]["review_reasons"] == ["unexplained_statement"]
    # a clean month carries no flag
    assert ledger([("A", "2026-10-02", 100000)], [("2026-10-02", -100000)])["months"] == {}


def test_r6_n4_settled_through_15():
    # settled only once checking covers cd + 15 (the widest attach window); before that the window is pending
    it = [("A", "2026-10-02", 100000), ("B", "2026-10-10", 200000)]
    assert ledger(it, [("2026-10-02", -100000)], "2026-10-16")["months"]["2026-10"]["provisional"] is True
    L = ledger(it, [("2026-10-02", -100000), ("2026-10-10", -200000)], "2026-10-25")
    assert "2026-10" not in L["months"]
    # A pending (synced 10-16 < 10-17): its fee is not swallowed by B's missing debit (r5 +7 rule: swallowed)
    # B (10-05) is paid 10 days late; on 10-13 its debit is not visible yet. r5 (+7) settled both and B's gap swallowed
    # A's 70 ₪ fee (300000); r6 keeps both pending until cd+15, so A's fee is counted (307000)
    assert counted_cal([("A", "2026-10-02", 100000), ("B", "2026-10-05", 200000)],
                       [("2026-10-03", -107000)], "2026-10-13") == 307000


def test_r6_n5_provisional():
    L = ledger([("A", "2026-11-28", 300000)], [], "2026-12-05")
    assert L["months"]["2026-11"] == {"provisional": True, "needs_review": False, "review_reasons": []}


def test_r6_n7_cardinality_and_order():
    # max pairs beats any cost: two early (penalised) pairs beat one cheap pair
    it = [("A", "2026-10-02", 100000), ("B", "2026-10-03", 100500)]
    ck = [("2026-10-01", -100500), ("2026-09-30", -100000)]
    L = ledger(it, ck)
    assert sorted(r["w"] for r in L["rows"]) == [0, 1]
    # input order never changes totals or row labels
    rng = random.Random(5)
    for _ in range(200):
        it, ck, cut, _t = scenario(rng, days=(10, 10, 10), delays=range(0, 6), fee_pct_max=0.05)
        base = ledger(it, ck, cut); bc = counted_cal(it, ck, cut)
        lab = {(r["d"], r["amt"]): (it[r["w"]][0], it[r["w"]][1]) if isinstance(r["w"], int) else r["w"] for r in base["rows"]}
        a, b = it[:], ck[:]; rng.shuffle(a); rng.shuffle(b)
        L = ledger(a, b, cut)
        assert counted_cal(a, b, cut) == bc
        lab2 = {(r["d"], r["amt"]): (a[r["w"]][0], a[r["w"]][1]) if isinstance(r["w"], int) else r["w"] for r in L["rows"]}
        assert lab == lab2


def test_r6_mutant_pins():
    # a leftover debit prefers a SETTLED anchor over a later pending one (synced 10-18: A settled, B pending)
    L = ledger([("A", "2026-10-02", 100000), ("B", "2026-10-06", 200000)],
               [("2026-10-02", -100000), ("2026-10-06", -200000), ("2026-10-08", -50000)], "2026-10-18")
    assert L["rows"][2]["w"] == 0
    # a negative statement settled by its bank credit does not hide another statement's fee in the same month
    assert counted_cal([("A", "2026-10-02", 100000), ("B", "2026-10-10", -30000)],
                       [("2026-10-03", -105000), ("2026-10-11", 30000)]) == 75000
    # a 5% fee is an ordinary fee pair, not an orphan match: no review flag
    assert ledger([("A", "2026-10-02", 100000)], [("2026-10-03", -105000)])["months"] == {}
    # equal amounts: the nearer row is the statement's own debit
    L = ledger([("A", "2026-10-25", 100000)], [("2026-10-26", -100000), ("2026-11-04", -100000)])
    assert [r.get("paired") for r in L["rows"]] == [True, None]
    # equal amounts, one row, two statements: the nearer statement (B, 2 days) gets it, not the earlier one (A, 6 days)
    assert ledger([("A", "2026-10-20", 100000), ("B", "2026-10-24", 100000)], [("2026-10-26", -100000)])["rows"][0]["w"] == 1


def test_r7_carry_tie_break_pinned():
    # 0028 r2 (איפכא N2): "prefer carry target" is NOT equivalent. A 10,000 ₪ statement after a -2 ₪ statement (carry -200 agorot)
    # and one 9,999 ₪ debit: plain target 1,000,000 (100 ppm, 1 ₪ below) and carry target 999,800 (100 ppm, 1 ₪ above) tie on
    # rel_ppm. Decided tie-break: the PLAIN target wins (lower carry_target cost) -> counted 999800 (the mutant gives 999900).
    # The gap is bounded by |carry| (inside TOL) and the month is flagged needs_review [carry_ambiguous].
    it = [("A", "2026-09-02", -200), ("A", "2026-10-02", 1000000)]
    ck = [("2026-10-03", -999900)]
    assert counted_cal(it, ck) == 999800
    L = ledger(it, ck)
    assert L["rows"][0]["paired"] is True and L["rows"][0]["w"] == 1
    assert L["months"]["2026-10"]["needs_review"] and L["months"]["2026-10"]["review_reasons"] == ["carry_ambiguous"]

def test_ifcha_gen_replica(n=2000):
    """Re-implementation (not an import) of איפכא's gen_fix.py model: 3 months, statement may be negative (no debit),
    fee 0 w.p. 3/4 else 1..30 ₪, debit delayed by the given set. Accounts by day."""
    import random
    from datetime import date as _date, timedelta as _td
    res = {}
    for name, days, delays, neg_p in (("ifcha 02/15 d0-5", (2, 15), range(0, 6), 0),
                                       ("ifcha 02/10 d0-5", (2, 10), range(0, 6), 0),
                                       ("ifcha 02/15 neg 10%", (2, 15), [0], 0.1)):
        rnd = random.Random(1); bad = 0
        for _ in range(n):
            it, db, truth = [], [], 0
            for m in (8, 9, 10):
                for k, dd in enumerate(days):
                    cd = _date(2026, m, dd)
                    s_ = rnd.randint(-50000, 1500000) if rnd.random() < neg_p else rnd.randint(300000, 1500000)
                    fee = rnd.choice([0, 0, 0, rnd.randint(100, 3000)])
                    it.append(("AB"[k], cd.isoformat(), s_)); truth += s_
                    if s_ > 0:
                        db.append(((cd + _td(days=rnd.choice(list(delays)))).isoformat(), -(s_ + fee))); truth += fee
            bad += counted_cal(it, db) != truth
        res[name] = bad
        assert bad == 0, (name, bad)
    return res


if __name__ == "__main__":
    test_targeted_r5(); test_r6_n1_exact_tier_pinned(); test_r6_n2_orphans(); test_r6_n3_needs_review()
    test_r6_n4_settled_through_15(); test_r6_n5_provisional(); test_r6_n7_cardinality_and_order(); test_r6_mutant_pins()
    print(test_ifcha_gen_replica())
    test_scenarios(); test_window_boundary_exact_7(); test_latest_anchor_wins_and_tie_by_index()
    test_cross_month_unpaired_attribution(); test_pending_window_floor_and_no_offset(); test_excluded_floor_on_negative_group()
    for k, v in test_generators().items():
        print(f"{k:40s} errors={v[0]}/2000 worst={v[1] / 100:.2f}₪")
    print("all ok")
