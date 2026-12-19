"""expenses-insights r1: synthetic archives for a PARTIAL-COVERAGE November (invented account, card, merchants, amounts).

Checking (עו״ש) is synced 2026-07-01 .. 2026-11-01 only (the real NUC situation, REPORT §5: "העו״ש לא סונכרן מאז 1.11"); Cal is
itemized for billing months 2026-07 .. 2026-11 (final) plus 2026-12 (open). NOW = 2026-12-06 12:00 Asia/Jerusalem.
Written with the real archive writers (hapoalim_archive / cal_archive), like expenses_fixtures.py. No real data."""
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from command_center import cal_archive, hapoalim_archive

TZ = ZoneInfo("Asia/Jerusalem")
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=TZ).timestamp()
ACCOUNT = "11-222-333000777"          # synthetic checking account
CARD = "2468"                         # synthetic card
CHECK_MONTHS = ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
CHECK_LAST_DAY = "2026-11-01"         # checking synced through Nov 1 only
CAL_MONTHS = ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]   # billing (charge) months; 12 = open


FUEL = {"2026-07": 380.0, "2026-08": 455.0, "2026-09": 410.0, "2026-10": 350.0, "2026-11": 430.0, "2026-12": 400.0}


def _pm(bm):
    y, m = int(bm[:4]), int(bm[5:7])
    return f"{y - (m == 1):04d}-{12 if m == 1 else m - 1:02d}"


def cal_purchases(bm):
    """Purchases charged on {bm}-10 (made in the previous month)."""
    pm = _pm(bm)
    rows = [
        (f"{pm}-05", "סופר הדמיה", -1200.00, "מזון ומשקאות"),
        (f"{pm}-12", "מסעדת דמה", -180.00, "מסעדות"),
        (f"{pm}-14", "NETFLIX.COM", -49.90, "תקשורת ומחשבים"),
        (f"{pm}-03", "ספק אינטרנט בדוי", -99.00 if bm <= "2026-09" else -129.00, "תקשורת ומחשבים"),   # price change from 10
        (f"{pm}-08", "דלק פיקטיבי", -FUEL[bm], "רכב ותחבורה"),                       # variable amounts
    ]
    if bm <= "2026-09":
        rows.append((f"{pm}-25", "אפליקציה בדויה", -25.00, "שונות"))                 # stops after 09 -> lapsed
    if bm >= "2026-09":
        rows.append((f"{pm}-20", "חדר כושר בדוי", -199.00, "פנאי בילוי"))            # new series from 09
    if bm == "2026-08":
        rows.append((f"{pm}-17", "ALIEXPRESS T", -85.00, "שונות"))
    if bm == "2026-10":
        rows.append((f"{pm}-09", "ALIEXPRESS T", -140.00, "תקשורת ומחשבים"))
    if bm == "2026-11":
        rows += [(f"{pm}-02", "ALIEXPRESS T", -620.00, "שונות"),
                 (f"{pm}-15", "TEMU.COM", -210.00, "תעשיה ומכירות"),
                 (f"{pm}-22", "מוצרי חשמל בדויים", -1890.00, "ריהוט ובית"),          # first-time merchant, large
                 (f"{pm}-27", "סופר הדמיה", -4000.00, "מזון ומשקאות")]               # > 3x the merchant's median
    return rows


def cal_rows(bm):
    out = []
    for i, (pd, desc, amt, sector) in enumerate(cal_purchases(bm)):
        out.append(cal_archive.normalize_row({
            "billing_month": bm, "charge_date": f"{bm}-10", "currency": "ILS", "original_amount": abs(amt),
            "original_currency": "ILS", "type": "normal", "status": "completed", "identifier": f"9{i:02d}{bm[5:]}",
            "card": CARD, "purchase_date": pd, "description": desc, "amount": amt, "category": sector}))
    return out


def cal_net(bm):
    return round(-sum(float(r["amount"]) for r in cal_rows(bm)), 2)


def _h(day, desc, amount, i):
    return {"date": day, "description": desc, "amount": amount, "account_balance_now": "1000.00",
            "reference": str(7000000 + i), "account": ACCOUNT, "processed_date": day, "memo": "",
            "currency": "ILS", "status": "completed", "type": "normal"}


def checking_rows(ym):
    rows = [(f"{ym}-01", "משכורת חברה בדיונית", 15000.00)]
    if ym == "2026-11":
        return rows                       # synced through Nov 1: nothing after the salary
    rows += [(f"{ym}-02", "משכנתא בנק בדוי", -5200.00),
             (f"{ym}-05", "הלוואה בנק בדוי", -1500.00),
             (f"{ym}-07", "מעשרות קהילה בדויה", -800.00),
             (f"{ym}-12", "גן ילדים בדוי", -1200.00),
             (f"{ym}-15", "ביטוח בריאות בדוי", -230.00)]
    if ym in CAL_MONTHS:
        rows.append((f"{ym}-11", "כאל-י חיוב כרטיס", -cal_net(ym)))
    return rows


def build(root):
    root = Path(root)
    ha, ca, hs, cs = root / "hap-archive", root / "cal-archive", root / "hap-spool", root / "cal-spool"
    for d in (ha, hs, cs):
        d.mkdir(parents=True, exist_ok=True)
    cov = {"version": 1, "accounts": {"0777": {"months": {}}}}
    i = 0
    for ym in CHECK_MONTHS:
        raw = []
        for day, desc, amt in checking_rows(ym):
            i += 1
            raw.append(_h(day, desc, amt, i))
        keyed = hapoalim_archive.key_rows([hapoalim_archive.normalize_row(r) for r in raw])
        (ha / f"hapoalim-0777-{ym}.csv").write_text(hapoalim_archive.rows_to_csv(keyed), encoding="utf-8")
        end = CHECK_LAST_DAY if ym == "2026-11" else hapoalim_archive.month_end(ym)
        cov["accounts"]["0777"]["months"][ym] = {"ranges": [[f"{ym}-01", end]], "synced_from": f"{ym}-01", "synced_to": end,
                                                 "complete": ym != "2026-11", "rows": len(keyed)}
    (ha / "_coverage.json").write_text(json.dumps(cov), encoding="utf-8")
    (hs / "last-status.json").write_text(json.dumps({"status": "DONE",
                                                     "finishedAt": datetime(2026, 11, 1, 10, 2, tzinfo=TZ).timestamp()}))
    d = ca / "cards" / "cal-main"
    d.mkdir(parents=True)
    ccov = {"version": 1, "site": "cal", "cards_seen": [CARD], "cards": {CARD: {"months": {}}}}
    for bm in CAL_MONTHS:
        rows = cal_archive.key_rows(cal_rows(bm))
        (d / f"cal-card-{CARD}-{bm}.csv").write_text(cal_archive.rows_to_csv(rows), encoding="utf-8")
        ccov["cards"][CARD]["months"][bm] = {"complete": bm != "2026-12", "final": bm != "2026-12", "rows": len(rows)}
    (d / "_coverage.json").write_text(json.dumps(ccov), encoding="utf-8")
    (cs / "accounts.json").write_text(json.dumps({"accounts": [{"id": "cal-main", "provider": "cal", "label": "כאל",
                                                                 "enabled": True}]}, ensure_ascii=False))
    (cs / "accounts" / "cal-main").mkdir(parents=True)
    (cs / "accounts" / "cal-main" / "last-status.json").write_text(json.dumps({"status": "DONE", "finishedAt": NOW - 3600}))
    return {"hap_archive": ha, "cal_archive": ca, "hap_spool": hs, "cal_spool": cs}


SECRET_DIGITS = ["333000777", "2468", "7000001"]
