"""shabbat-r1: a small, pure Hebrew calendar (stdlib only, no network, no HA).

Used where Home Assistant's jewish_calendar sensors cannot help: a date other than today, the "upcoming within 7 days" chip,
and the fallback Hebrew date when HA is unavailable. Arithmetic = the standard fixed-day algorithm (Dershowitz & Reingold,
"Calendrical Calculations"; R.D. day numbers = datetime.date.toordinal()). Israel rules only (one Yom Tov day, no 8th day of
Pesach / 2nd day of Shavuot). Civil days: the Hebrew date here changes at midnight, not at sunset (HA's sensor changes at sunset;
when HA is available its value is shown). Events: Rosh Chodesh, Yamim Tovim, chol hamoed, Hanukkah, Purim, fasts, Tu BiShvat,
Lag BaOmer. No national days (Ben 10.11: «בלי ימים לאומיים»).
Months: Nisan = 1 … Elul = 6, Tishrei = 7 … Adar = 12, Adar II = 13 (leap years only; then 12 = Adar I).
"""

import datetime as dt

NISAN, IYAR, SIVAN, TAMMUZ, AV, ELUL, TISHREI, CHESHVAN, KISLEV, TEVET, SHEVAT, ADAR, ADAR_II = range(1, 14)
EPOCH = -1373427   # R.D. of 1 Tishrei AM 1
KINDS = ("rosh_chodesh", "yom_tov", "erev", "chol_hamoed", "hanukkah", "purim", "fast", "minor")
UPCOMING_DAYS = 7

_MONTH_HE = {NISAN: "ניסן", IYAR: "אייר", SIVAN: "סיוון", TAMMUZ: "תמוז", AV: "אב", ELUL: "אלול", TISHREI: "תשרי",
             CHESHVAN: "חשוון", KISLEV: "כסלו", TEVET: "טבת", SHEVAT: "שבט", ADAR: "אדר", ADAR_II: "אדר ב׳"}
WEEKDAY_HE = ("יום שני", "יום שלישי", "יום רביעי", "יום חמישי", "יום שישי", "שבת", "יום ראשון")   # date.weekday() order
GREG_MONTH_HE = ("ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני", "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר")


# ---------------------------------------------------------------------- arithmetic
def is_leap(y):
    return (7 * y + 1) % 19 < 7


def last_month(y):
    return 13 if is_leap(y) else 12


def _elapsed(y):
    months = (235 * y - 234) // 19
    parts = 12084 + 13753 * months
    day = months * 29 + parts // 25920
    return day + 1 if (3 * (day + 1)) % 7 < 3 else day


def _correction(y):
    ny0, ny1, ny2 = _elapsed(y - 1), _elapsed(y), _elapsed(y + 1)
    if ny2 - ny1 == 356:
        return 2
    if ny1 - ny0 == 382:
        return 1
    return 0


def new_year(y):
    return EPOCH + _elapsed(y) + _correction(y)


def days_in_year(y):
    return new_year(y + 1) - new_year(y)


def month_days(y, m):
    if m in (IYAR, TAMMUZ, ELUL, TEVET, ADAR_II):
        return 29
    if m == ADAR and not is_leap(y):
        return 29
    if m == CHESHVAN and days_in_year(y) % 10 != 5:
        return 29
    if m == KISLEV and days_in_year(y) % 10 == 3:
        return 29
    return 30


def _fixed(y, m, d):
    n = new_year(y) + d - 1
    if m < TISHREI:
        n += sum(month_days(y, k) for k in range(TISHREI, last_month(y) + 1))
        n += sum(month_days(y, k) for k in range(NISAN, m))
    else:
        n += sum(month_days(y, k) for k in range(TISHREI, m))
    return n


def to_gregorian(y, m, d):
    return dt.date.fromordinal(_fixed(y, m, d))


def from_gregorian(g):
    n = g.toordinal()
    y = (n - EPOCH) * 98496 // 35975351   # approx (mean year), then step
    while new_year(y + 1) <= n:
        y += 1
    while new_year(y) > n:
        y -= 1
    m = TISHREI if n < _fixed(y, NISAN, 1) else NISAN
    while n > _fixed(y, m, month_days(y, m)):
        m = m + 1 if m < last_month(y) else NISAN
    return y, m, n - _fixed(y, m, 1) + 1


def month_name(y, m):
    if m == ADAR and is_leap(y):
        return "אדר א׳"
    return _MONTH_HE[m]


# ---------------------------------------------------------------------- formatting
_ONES = "אבגדהוזחט"
_TENS = "יכלמנסעפצ"
_HUNDREDS = "קרשת"


def _letters(n):
    out = ""
    while n >= 400:
        out += "ת"
        n -= 400
    if n >= 100:
        out += _HUNDREDS[n // 100 - 1]
        n %= 100
    if n == 15:
        return out + "טו"
    if n == 16:
        return out + "טז"
    if n >= 10:
        out += _TENS[n // 10 - 1]
        n %= 10
    if n:
        out += _ONES[n - 1]
    return out


def _punct(s):
    return s + "׳" if len(s) == 1 else s[:-1] + "״" + s[-1]


def gematria(n):
    return _punct(_letters(n))


def year_he(y):
    return _punct(_letters(y % 1000))


def date_he(g):
    """«ג׳ בכסלו תשפ״ז» (day, ב + month, year without the thousands)."""
    y, m, d = from_gregorian(g)
    return f"{gematria(d)} ב{month_name(y, m)} {year_he(y)}"


def gregorian_he(g):
    return f"{g.day} ב{GREG_MONTH_HE[g.month - 1]} {g.year}"


# ---------------------------------------------------------------------- events
def _ev(name, kind, **extra):
    return {"name": name, "kind": kind, **extra}


def _postpone_from_shabbat(g, back=False):
    """A fast that falls on Shabbat moves to Sunday (17 Tammuz, 9 Av, Tzom Gedalia), or back to Thursday (Taanit Esther)."""
    if g.weekday() != 5:
        return g
    return g - dt.timedelta(days=2) if back else g + dt.timedelta(days=1)


def _year_events(y):
    """-> {date: [event]} for Hebrew year y."""
    out = {}

    def add(g, e):
        out.setdefault(g, []).append(e)

    def at(m, d):
        return to_gregorian(y, m, d)

    add(at(TISHREI, 1), _ev("ראש השנה", "yom_tov"))
    add(at(TISHREI, 2), _ev("ראש השנה", "yom_tov"))
    add(_postpone_from_shabbat(at(TISHREI, 3)), _ev("צום גדליה", "fast"))
    add(at(TISHREI, 9), _ev("ערב יום כיפור", "erev"))
    add(at(TISHREI, 10), _ev("יום כיפור", "yom_tov"))
    add(at(TISHREI, 14), _ev("ערב סוכות", "erev"))
    add(at(TISHREI, 15), _ev("סוכות", "yom_tov"))
    for d in range(16, 21):
        add(at(TISHREI, d), _ev("חול המועד סוכות", "chol_hamoed"))
    add(at(TISHREI, 21), _ev("הושענא רבה", "erev"))
    add(at(TISHREI, 22), _ev("שמיני עצרת · שמחת תורה", "yom_tov"))
    h0 = at(KISLEV, 25)
    for i in range(8):
        add(h0 + dt.timedelta(days=i), _ev("חנוכה", "hanukkah", day=i + 1, first_candle=(h0 - dt.timedelta(days=1)).isoformat()))
    add(at(TEVET, 10), _ev("עשרה בטבת", "fast"))
    add(at(SHEVAT, 15), _ev("ט״ו בשבט", "minor"))
    adar = ADAR_II if is_leap(y) else ADAR
    add(_postpone_from_shabbat(at(adar, 13), back=True), _ev("תענית אסתר", "fast"))
    add(at(adar, 14), _ev("פורים", "purim"))
    add(at(adar, 15), _ev("שושן פורים", "purim"))
    add(at(NISAN, 14), _ev("ערב פסח", "erev"))
    add(at(NISAN, 15), _ev("פסח", "yom_tov"))
    for d in range(16, 21):
        add(at(NISAN, d), _ev("חול המועד פסח", "chol_hamoed"))
    add(at(NISAN, 20), _ev("ערב שביעי של פסח", "erev"))
    add(at(NISAN, 21), _ev("שביעי של פסח", "yom_tov"))
    add(at(IYAR, 18), _ev("ל״ג בעומר", "minor"))
    add(at(SIVAN, 5), _ev("ערב שבועות", "erev"))
    add(at(SIVAN, 6), _ev("שבועות", "yom_tov"))
    add(_postpone_from_shabbat(at(TAMMUZ, 17)), _ev("שבעה עשר בתמוז", "fast"))
    add(_postpone_from_shabbat(at(AV, 9)), _ev("תשעה באב", "fast"))
    add(at(ELUL, 29), _ev("ערב ראש השנה", "erev"))
    # Rosh Chodesh: day 30 of the previous month (if it has one) + day 1; never for Tishrei (= Rosh Hashana)
    for m in list(range(NISAN, last_month(y) + 1)):
        if m == TISHREI:
            continue
        name = "ראש חודש " + month_name(y, m)
        prev = last_month(y) if m == NISAN else m - 1
        py = y if m != TISHREI else y - 1
        if month_days(py, prev) == 30:
            add(to_gregorian(py, prev, 30), _ev(name, "rosh_chodesh"))
        add(at(m, 1), _ev(name, "rosh_chodesh"))
    return out


_CACHE = {}


def _events_for(y):
    if y not in _CACHE:
        _CACHE[y] = _year_events(y)
        if len(_CACHE) > 8:
            _CACHE.pop(next(iter(_CACHE)))
    return _CACHE[y]


def events_on(g):
    """Events of the civil day g (a Hebrew year's events can sit on either side of 1 Tishrei: look at both years)."""
    y = from_gregorian(g)[0]
    out = []
    for yy in (y - 1, y, y + 1):
        out.extend(_events_for(yy).get(g, []))
    seen, uniq = set(), []
    for e in out:
        if e["name"] not in seen:
            seen.add(e["name"])
            uniq.append(e)
    return uniq


def events_between(a, b):
    out, d = [], a
    while d <= b:
        out.extend(dict(e, date=d.isoformat()) for e in events_on(d))
        d += dt.timedelta(days=1)
    return out


SHOWN = ("rosh_chodesh", "yom_tov", "hanukkah", "purim", "fast", "minor")   # chip candidates (erev / chol hamoed are part of a holiday)


def _run(g, name, src=None):
    """-> (day n, of m) of the consecutive run of days carrying the event `name` around g (2-day RC = 1/2, 2/2; Hanukkah n/8).
    src: g -> [event] (default: the local calendar; jewish_cal passes HA's yearly calendar merged with it). Bounded to 10 days."""
    src = src or events_on
    a = g
    while (g - a).days < 10 and any(e["name"] == name for e in src(a - dt.timedelta(days=1))):
        a -= dt.timedelta(days=1)
    b = g
    while (b - g).days < 10 and any(e["name"] == name for e in src(b + dt.timedelta(days=1))):
        b += dt.timedelta(days=1)
    return (g - a).days + 1, (b - a).days + 1


ORDER = {"yom_tov": 0, "hanukkah": 1, "purim": 2, "fast": 3, "rosh_chodesh": 4, "chol_hamoed": 5, "erev": 6, "minor": 7}


EVENING_FASTS = ("תשעה באב", "ט' באב", "ט׳ באב")   # fasts that start at shkia of the previous day (Yom Kippur = yom_tov: the shabbat block)


def starts_evening_before(e):
    return e["kind"] == "fast" and any(x in e["name"] for x in EVENING_FASTS)


def _entry(g, e, src):
    n, m = _run(g, e["name"], src)
    out = {"name": e["name"], "kind": e["kind"], "day": n, "of": m}
    if e["kind"] == "hanukkah":
        n = e.get("day") or n
        out["candle_tonight"] = n + 1 if n < 8 else None
    if e.get("source"):
        out["source"] = e["source"]
    return out


def holidays_today(g, src=None):
    """v0.3: ALL of the day's events, primary first (ORDER: yom_tov, hanukkah, purim, fast, rosh_chodesh, chol_hamoed, erev, minor;
    ties keep calendar order). Each entry like holiday_today ({name, kind, day, of} + Hanukkah "candle_tonight")."""
    ev = list((src or events_on)(g))
    ev.sort(key=lambda e: ORDER.get(e["kind"], 9))
    seen, out = set(), []
    for e in ev:
        if e["name"] not in seen:
            seen.add(e["name"])
            out.append(_entry(g, e, src))
    return out


def holiday_today(g, src=None):
    """The day's PRIMARY event (= holidays_today[0]) + its position in a multi-day run ("day": n, "of": m; single-day: 1 of 1).
    v0.3: Hanukkah also carries "candle_tonight" (the candle lit this evening: day n -> n + 1; null on the 8th day)."""
    h = holidays_today(g, src)
    return h[0] if h else None


def _is_rest(g):
    return g.weekday() == 5 or is_yomtov(g)


def rest_span(g):
    """The Shabbat / Yom Tov block that g belongs to as erev or as a rest day -> (erev date, last rest day) or None."""
    if _is_rest(g):
        a = g
        while _is_rest(a - dt.timedelta(days=1)):
            a -= dt.timedelta(days=1)
        a -= dt.timedelta(days=1)
    elif _is_rest(g + dt.timedelta(days=1)):
        a = g
    else:
        return None
    b = a + dt.timedelta(days=1)
    while _is_rest(b + dt.timedelta(days=1)):
        b += dt.timedelta(days=1)
    return a, b


def range_he(a, b):
    """«ג׳–ד׳ בכסלו» (same month) · «כ״ט חשוון–א׳ כסלו» (across months) · «ג׳ בכסלו» (one day). No year."""
    ya, ma, da = from_gregorian(a)
    yb, mb, db = from_gregorian(b)
    if a == b:
        return f"{gematria(da)} ב{month_name(ya, ma)}"
    if (ya, ma) == (yb, mb):
        return f"{gematria(da)}–{gematria(db)} ב{month_name(ya, ma)}"
    return f"{gematria(da)} {month_name(ya, ma)}–{gematria(db)} {month_name(yb, mb)}"


def upcoming(g, within=UPCOMING_DAYS, src=None, civil=None):
    """The nearest event that STARTS in 1..within days (one only, הידור §1). Hanukkah counts to the first candle (the evening before);
    v0.3: on erev Hanukkah (first candle TONIGHT) it is returned with days 0 + "candle_tonight": 1. src: as in holiday_today.
    r1f: g = the HEBREW day (after tzeit = the civil day + 1); civil = the civil day (default g). The first candle is a civil evening,
    so Hanukkah's days count from civil; every other event counts from g."""
    src = src or events_on
    civil = civil or g
    today = {e["name"] for e in src(g)}
    for i in range(1, within + 2):          # +1: Hanukkah's first candle is the evening before its first day
        d = g + dt.timedelta(days=i)
        for e in src(d):
            if e["kind"] not in SHOWN or e["name"] in today:
                continue
            prev = {x["name"] for x in src(d - dt.timedelta(days=1))}
            if e["name"] in prev:
                continue   # not the first day of this event
            out = {"name": e["name"], "kind": e["kind"], "date": d.isoformat(), "days": i}
            if e["kind"] == "hanukkah":
                fc = e.get("first_candle") or (d - dt.timedelta(days=1)).isoformat()
                out["first_candle"] = fc
                out["days"] = (dt.date.fromisoformat(fc) - civil).days
                if out["days"] == 0:
                    out["candle_tonight"] = 1
            if not (0 if e["kind"] == "hanukkah" else 1) <= out["days"] <= within:
                continue
            if e.get("source"):
                out["source"] = e["source"]
            return out
    return None


def is_yomtov(g):
    return any(e["kind"] == "yom_tov" for e in events_on(g))


def is_erev_yomtov(g):
    return is_yomtov(g + dt.timedelta(days=1)) and not is_yomtov(g)
