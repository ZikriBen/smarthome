"""Synthetic archives for the 0021 expenses tests (invented accounts, cards, merchants, amounts). Written with the
real archive writers (hapoalim_archive / cal_archive key_rows + rows_to_csv), so keys and headers match the NUC format."""
import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from command_center import cal_archive, hapoalim_archive

TZ = ZoneInfo("Asia/Jerusalem")
NOW = datetime(2026, 10, 25, 23, 0, tzinfo=TZ).timestamp()
ACCOUNT = "12-345-678904321"          # synthetic checking account (last-4 4321)
CARDS = {"cal-main": ["8642", "9753"], "cal-2": ["6420"]}
BALANCE = "88123.45"
MEMO = "MEMO-SECRET-ZZ"
REF_BASE = 5551200
CHECK_MONTHS = ["2025-11", "2025-12", "2026-01", "2026-02", "2026-04", "2026-05", "2026-06", "2026-07", "2026-08",
                "2026-09", "2026-10"]          # 2026-03 missing on purpose
CAL_MONTHS = ["2026-08", "2026-09", "2026-10", "2026-11"]   # 2026-11 = upcoming billing month
SECRET_DIGITS = ["678904321", "12345", "8642", "9753", "6420", "4321", "88123", "5551"]


def _h(day, desc, amount, i, status="completed"):
    return {"date": day, "description": desc, "amount": amount, "account_balance_now": BALANCE,
            "reference": str(REF_BASE + i), "account": ACCOUNT, "processed_date": day, "memo": MEMO,
            "currency": "ILS", "status": status, "type": "normal"}


def cal_rows(account, card, bm, upcoming=False):
    cd = f"{bm}-10" if account == "cal-main" else f"{bm}-15"
    y, m = int(bm[:4]), int(bm[5:7])
    pm = f"{y - (m == 1):04d}-{12 if m == 1 else m - 1:02d}"
    rows = [
        {"purchase_date": f"{pm}-05", "description": "סופר הדמיה 123", "amount": -350.40, "category": "מזון וצריכה"},
        {"purchase_date": f"{pm}-12", "description": "מסעדת דמה בע\"מ", "amount": -180.00, "category": "מסעדות"},
        {"purchase_date": f"{pm}-14", "description": "סטרימינג בדוי", "amount": -39.90, "category": "מנויים"},
        {"purchase_date": f"{pm}-20", "description": "החזר חנות בדויה", "amount": 40.00, "category": "קניות"},
    ]
    if card == "9753":
        rows = [{"purchase_date": f"{pm}-02", "description": "דלק פיקטיבי 4", "amount": -250.00, "category": "רכב"}]
    if account == "cal-2":
        rows.append({"purchase_date": "2026-07-28", "description": "רהיטים לדוגמה", "amount": -200.00,
                     "category": "לבית", "installment_number": min(CAL_MONTHS.index(bm) + 1, 3),
                     "installment_total": 3})
    if upcoming:
        rows = rows[:2]
    out = []
    for i, r in enumerate(rows):
        base = {"billing_month": bm, "charge_date": cd, "currency": "ILS", "original_amount": abs(r["amount"]),
                "original_currency": "ILS", "type": "normal", "status": "completed", "identifier": f"77{i}{bm[5:]}",
                "memo": MEMO, "card": card}
        base.update(r)
        out.append(cal_archive.normalize_row(base))
    return out


def group_net(account, bm):
    return round(-sum(float(r["amount"]) for c in CARDS[account] for r in cal_rows(account, c, bm,
                                                                                   upcoming=bm == "2026-11")), 2)


def build(root, *, unmatched_oct=False, with_cal=True, with_checking=True):
    root = Path(root)
    ha, ca, hs, cs = root / "hap-archive", root / "cal-archive", root / "hap-spool", root / "cal-spool"
    for d in (hs, cs):
        d.mkdir(parents=True, exist_ok=True)
    i = 0
    if with_checking:
        ha.mkdir(parents=True)
        cov = {"version": 1, "accounts": {"4321": {"months": {}}}}
        for ym in CHECK_MONTHS:
            rows = []
            i += 1; rows.append(_h(f"{ym}-01", "משכורת חברה בדיונית", 15000.00, i))
            i += 1; rows.append(_h(f"{ym}-03", "חברת החשמל לישראל", -301.55, i))
            i += 1; rows.append(_h(f"{ym}-04", "שכר דירה", -4200.00, i))
            i += 1; rows.append(_h(f"{ym}-06", "הפקדה לפיקדון", -1000.00, i))
            i += 1; rows.append(_h(f"{ym}-08", "ישראכרט חיוב חודשי", -512.30, i))
            if ym in CAL_MONTHS:
                net_main = group_net("cal-main", ym)
                if unmatched_oct and ym == "2026-10":
                    net_main = round(net_main * 1.10, 2)
                i += 1; rows.append(_h(f"{ym}-11", "כאל-י חיוב כרטיס", -net_main, i))
                i += 1; rows.append(_h(f"{ym}-16", "ויזה כ.א.ל", -group_net("cal-2", ym), i))
            if ym == "2026-05":
                for _ in range(25):   # 25 genuinely identical bank fees: same date, amount AND reference
                    rows.append(dict(_h("2026-05-07", "עמלת פעולה", -2.50, 0), reference="5551999"))
            if ym == "2026-10":
                i += 1; rows.append(_h("2026-10-22", "קניה ממתינה", -99.99, i, status="pending"))
                i += 1; rows.append(_h("2026-10-21", "חיוב שהוחלף", -77.77, i, status="superseded"))
            keyed = hapoalim_archive.key_rows([hapoalim_archive.normalize_row(r) for r in rows])
            (ha / f"hapoalim-4321-{ym}.csv").write_text(hapoalim_archive.rows_to_csv(keyed), encoding="utf-8")
            end = "2026-10-24" if ym == "2026-10" else hapoalim_archive.month_end(ym)
            cov["accounts"]["4321"]["months"][ym] = {"ranges": [[f"{ym}-01", end]], "synced_from": f"{ym}-01",
                                                      "synced_to": end, "complete": ym != "2026-10", "rows": len(keyed)}
        (ha / "_coverage.json").write_text(json.dumps(cov), encoding="utf-8")
        (hs / "last-status.json").write_text(json.dumps({"status": "DONE", "finishedAt": NOW - 3600 * 30}))
    if with_cal:
        for acc, cards in CARDS.items():
            d = ca / "cards" / acc
            d.mkdir(parents=True)
            cov = {"version": 1, "site": "cal", "cards_seen": cards, "cards": {}}
            for c in cards:
                cov["cards"][c] = {"months": {}}
                for bm in CAL_MONTHS:
                    rows = cal_archive.key_rows(cal_rows(acc, c, bm, upcoming=bm == "2026-11"))
                    (d / f"cal-card-{c}-{bm}.csv").write_text(cal_archive.rows_to_csv(rows), encoding="utf-8")
                    final = bm in ("2026-08", "2026-09")
                    cov["cards"][c]["months"][bm] = {"complete": True, "final": final, "rows": len(rows)}
            if acc == "cal-main":
                p = cal_archive.key_rows([cal_archive.normalize_row({
                    "card": "8642", "status": "pending", "purchase_date": "2026-10-20", "description": "ממתין כאל",
                    "amount": -66.60, "currency": "ILS", "memo": MEMO})])
                (d / "cal-card-8642-pending.csv").write_text(cal_archive.rows_to_csv(p), encoding="utf-8")
            (d / "_coverage.json").write_text(json.dumps(cov), encoding="utf-8")
        (cs / "accounts.json").write_text(json.dumps({"accounts": [
            {"id": "cal-main", "provider": "cal", "label": "כאל ראשי", "enabled": True},
            {"id": "cal-2", "provider": "cal", "label": "כאל 2", "enabled": True}]}, ensure_ascii=False))
        (cs / "accounts" / "cal-main").mkdir(parents=True)
        (cs / "accounts" / "cal-main" / "last-status.json").write_text(
            json.dumps({"status": "OTP_REJECTED", "finishedAt": NOW - 3600 * 5}))
        (cs / "accounts" / "cal-2").mkdir(parents=True)
    return {"hap_archive": ha, "cal_archive": ca, "hap_spool": hs, "cal_spool": cs}


def all_fixture_text(root):
    out = []
    for dp, _, fn in os.walk(root):
        for f in fn:
            out.append(Path(dp, f).read_text(encoding="utf-8"))
    return "\n".join(out)


IDENT_COLUMNS = ("account", "reference", "account_balance_now", "card", "identifier", "dedupe_key", "memo")


def identifier_text(root):
    """Every identifying cell of every fixture CSV (never amounts or dates)."""
    import csv
    out = []
    for p in Path(root).rglob("*.csv"):
        for row in csv.DictReader(p.read_text(encoding="utf-8").splitlines()):
            out += [row.get(c) or "" for c in IDENT_COLUMNS]
    return "\n".join(out)
