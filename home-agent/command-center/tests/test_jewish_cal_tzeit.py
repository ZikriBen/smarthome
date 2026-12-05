"""shabbat-r1f: everything tied to the Hebrew calendar turns at tzeit hakochavim (Ben 11.11.2026 21:34: «היום ראש חודש» stayed after
tzeit). jewish_cal.day() over a FAKE Home Assistant (no network): holidays / Rosh Chodesh / fasts / Hanukkah / upcoming / the Hebrew
date use the HEBREW day (civil day + 1 after tzeit, TODAY only); the civil date, the Gregorian weekday, zmanim and the Shabbat block
stay civil. tzeit: HA sensor (only if FOR today) -> daily calendar -> shkia + 20 min -> estimated sunset + 20 min."""
import contextlib
import datetime as dt
import io
import os
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

os.environ.setdefault("COMMAND_CENTER_TOKEN", "test")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from command_center import jewish_cal as J  # noqa: E402

FAKE_HA_CRED = "unit-test-placeholder"   # not a real credential; the fake HA below never checks it
ENV = {"HA_REST_URL": "http://ha.test:8123", "HA_URL": "", "HA_REST_TOKEN": FAKE_HA_CRED, "JEWISH_CAL_ENTITIES": "", "JEWISH_CAL_EVENTS": ""}
DAILY, YEARLY = "calendar.jewish_calendar_daily_events", "calendar.jewish_calendar_yearly_events"
TZEIT, SHKIA = "sensor.jewish_calendar_nightfall_t_set_hakochavim", "sensor.jewish_calendar_sunset_shkia"
CANDLES, HAVDALAH = "sensor.jewish_calendar_upcoming_candle_lighting", "sensor.jewish_calendar_upcoming_havdalah"
DATE = "sensor.jewish_calendar_date"


def at(y, mo, d, h, mi):
    return dt.datetime(y, mo, d, h, mi, tzinfo=J.tz())


def ts(t):
    return {"state": t.astimezone(dt.timezone.utc).isoformat(), "attributes": {"device_class": "timestamp"}}


def timed(t, summary):
    return {"start": {"dateTime": t.isoformat()}, "end": {"dateTime": t.isoformat()}, "summary": summary}


def allday(a, b, summary):
    return {"start": {"date": a.isoformat()}, "end": {"date": b.isoformat()}, "summary": summary}


def _in_range(e, a, b):
    st = e["start"].get("dateTime") or (e["start"]["date"] + "T00:00:00+02:00")
    return a <= dt.datetime.fromisoformat(st) < b


class FakeHA:
    def __init__(self, states, calendars, exc=None):
        self.states, self.cals, self.exc = states, calendars, exc

    def __call__(self, path):
        if self.exc:
            raise J.HAUnavailable(self.exc)
        base, _, q = path.partition("?")
        eid = base.rsplit("/", 1)[1]
        if base.startswith("/api/calendars/"):
            if eid not in self.cals:
                return 404, None
            qs = urllib.parse.parse_qs(q)
            a, b = (dt.datetime.fromisoformat(qs[k][0]) for k in ("start", "end"))
            return 200, [e for e in self.cals[eid] if _in_range(e, a, b)]
        if eid not in self.states:
            return 404, None
        return 200, dict(self.states[eid], entity_id=eid)


def day_cal(d, shkia, tzeit, hebdate=None, tzeit_event=True):
    out = [timed(shkia, "שקיעה")] + ([timed(tzeit, "צאת הכוכבים (18 דק)")] if tzeit_event else [])
    if hebdate:
        out.append(allday(d, d + dt.timedelta(days=1), hebdate))
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        J.configure(self.tmp.name)
        J.reset_cache()
        self.env = mock.patch.dict(os.environ, ENV)
        self.env.start()
        self.redir = contextlib.redirect_stdout(io.StringIO())
        self.redir.__enter__()

    def tearDown(self):
        self.redir.__exit__(None, None, None)
        self.env.stop()
        J.reset_cache()
        self.tmp.cleanup()

    def fake(self, ha):
        p = mock.patch.object(J, "_get", ha)
        p.start()
        self.addCleanup(p.stop)

    def run_at(self, now, ha, date=None):
        J.reset_cache()                    # each call = a fresh HA read (the 10-min cache is not under test here)
        self.fake(ha)
        return J.day(date, now=now)

    @staticmethod
    def kinds(d):
        return [(h["kind"], h["name"]) for h in d["holidays_today"]]


# ---------------------------------------------------------------------- Rosh Chodesh Kislev 5787 = Tue 10.11 + Wed 11.11.2026
D10, D11, D12 = dt.date(2026, 11, 10), dt.date(2026, 11, 11), dt.date(2026, 11, 12)
RC_KISLEV = allday(D10, D12, "ראש חודש כסלו")
HEB = {dt.date(2026, 11, 9): "כ\"ט חשון ה' תשפ\"ז", D10: "ל' חשון ה' תשפ\"ז", D11: "א' כסלו ה' תשפ\"ז", D12: "ב' כסלו ה' תשפ\"ז"}   # as HA writes them


def rc_ha(today, tzeit_state=True, tzeit_event=True, shkia_state=True, date_state=None):
    shk, tz_ = at(today.year, today.month, today.day, 16, 42), at(today.year, today.month, today.day, 17, 0)
    nxt = today + dt.timedelta(days=1)
    st = {}
    if tzeit_state:
        st[TZEIT] = ts(tz_)
    if shkia_state:
        st[SHKIA] = ts(shk)
    if date_state:
        st[DATE] = {"state": date_state}
    cals = {DAILY: day_cal(today, shk, tz_, HEB.get(today), tzeit_event)
            + day_cal(nxt, shk + dt.timedelta(days=1), tz_ + dt.timedelta(days=1), HEB.get(nxt), tzeit_event),
            YEARLY: [RC_KISLEV]}
    return FakeHA(st, cals)


class RoshChodesh(Base):
    def test_wed_afternoon_before_tzeit_is_rosh_chodesh_day_2(self):
        d = self.run_at(at(2026, 11, 11, 16, 0), rc_ha(D11))
        self.assertEqual(self.kinds(d), [("rosh_chodesh", "ראש חודש כסלו")])
        self.assertEqual((d["holiday_today"]["day"], d["holiday_today"]["of"]), (2, 2))
        self.assertEqual((d["after_tzeit"], d["hebrew_day"], d["tzeit_source"]), (False, "2026-11-11", "ha_state"))
        self.assertEqual(d["hebrew"], {"day": 1, "month": "כסלו", "year": 5787})

    def test_between_shkia_and_tzeit_still_rosh_chodesh(self):
        d = self.run_at(at(2026, 11, 11, 16, 50), rc_ha(D11))
        self.assertEqual(self.kinds(d), [("rosh_chodesh", "ראש חודש כסלו")])
        self.assertFalse(d["after_tzeit"])

    def test_wed_2134_after_tzeit_no_badge_weekday_stays_wednesday(self):
        """Ben's report: 21:34 Wed 11.11 -> Hebrew day = Thu ב' כסלו, Rosh Chodesh over; «יום רביעי» stays."""
        d = self.run_at(at(2026, 11, 11, 21, 34), rc_ha(D11, date_state="ב' כסלו ה' תשפ\"ז"))
        self.assertEqual(d["holidays_today"], [])
        self.assertIsNone(d["holiday_today"])
        self.assertEqual((d["date"], d["weekday_he"], d["is_today"]), ("2026-11-11", "יום רביעי", True))
        self.assertEqual((d["after_tzeit"], d["hebrew_day"]), (True, "2026-11-12"))
        self.assertEqual(d["hebrew"], {"day": 2, "month": "כסלו", "year": 5787})
        self.assertEqual((d["hebrew_date"], d["hebrew_date_source"]), ("ב' כסלו ה' תשפ\"ז", "ha"))
        self.assertEqual(d["zmanim"]["tzeit"], "17:00")          # zmanim stay on the civil day

    def test_hebrew_date_after_tzeit_from_the_daily_calendar_of_tomorrow(self):
        d = self.run_at(at(2026, 11, 11, 16, 0), rc_ha(D11))    # no date sensor -> the daily calendar's all-day Hebrew-date event
        self.assertEqual((d["hebrew_date"], d["hebrew_date_source"]), ("א' כסלו ה' תשפ\"ז", "ha"))
        d = self.run_at(at(2026, 11, 11, 21, 34), rc_ha(D11))   # after tzeit: TOMORROW's event
        self.assertEqual((d["hebrew_date"], d["hebrew_date_source"]), ("ב' כסלו ה' תשפ\"ז", "ha"))

    def test_hebrew_date_after_tzeit_local_when_ha_down(self):
        d = self.run_at(at(2026, 11, 11, 21, 34), FakeHA({}, {}, exc="down"))
        self.assertFalse(d["ha_available"])
        self.assertEqual((d["hebrew_date"], d["hebrew_date_source"]), ("ב׳ בכסלו תשפ״ז", "local"))
        self.assertEqual(d["holidays_today"], [])

    def test_tue_night_after_tzeit_is_day_2_of_2(self):
        d = self.run_at(at(2026, 11, 10, 20, 0), rc_ha(D10))
        self.assertEqual((d["holiday_today"]["day"], d["holiday_today"]["of"]), (2, 2))

    def test_mon_night_after_tzeit_rc_starts_and_before_tzeit_upcoming(self):
        mon = dt.date(2026, 11, 9)
        d = self.run_at(at(2026, 11, 9, 15, 0), rc_ha(mon))
        self.assertEqual(d["holidays_today"], [])
        self.assertEqual((d["upcoming"]["name"], d["upcoming"]["days"]), ("ראש חודש כסלו", 1))
        d = self.run_at(at(2026, 11, 9, 19, 0), rc_ha(mon))
        self.assertEqual((d["holiday_today"]["name"], d["holiday_today"]["day"], d["holiday_today"]["of"]), ("ראש חודש כסלו", 1, 2))
        self.assertIsNone(d["upcoming"])

    def test_explicit_other_date_never_rolls(self):
        d = self.run_at(at(2026, 11, 11, 21, 34), rc_ha(D11), date="2026-11-10")
        self.assertEqual((d["after_tzeit"], d["hebrew_day"], d["tzeit_source"]), (False, "2026-11-10", None))
        self.assertEqual((d["holiday_today"]["day"], d["holiday_today"]["of"]), (1, 2))

    def test_explicit_today_rolls_like_no_date(self):        # Hermes may pass today's date explicitly
        d = self.run_at(at(2026, 11, 11, 21, 34), rc_ha(D11), date="2026-11-11")
        self.assertEqual(d["holidays_today"], [])

    def test_web_route_and_mcp_path_see_the_same(self):
        """The MCP tool get_zmanim_and_hebrew_date = GET /jewish/day = w_day -> day(): one code path."""
        self.fake(rc_ha(D11))
        with mock.patch.object(J, "now_il", return_value=at(2026, 11, 11, 21, 34)):
            d = J.w_day(None, {})
        self.assertEqual((d["holidays_today"], d["after_tzeit"]), ([], True))


class TzeitFallbacks(Base):
    def test_sensor_for_tomorrow_is_ignored_calendar_used(self):
        ha = rc_ha(D11)
        ha.states[TZEIT] = ts(at(2026, 11, 12, 17, 0))          # HA already moved the sensor to tomorrow
        d = self.run_at(at(2026, 11, 11, 21, 34), ha)
        self.assertEqual((d["after_tzeit"], d["tzeit_source"]), (True, "ha_calendar"))

    def test_no_tzeit_anywhere_shkia_plus_20(self):
        ha = rc_ha(D11, tzeit_state=False, tzeit_event=False)   # shkia 16:42 -> 17:02
        d = self.run_at(at(2026, 11, 11, 17, 1), ha)
        self.assertEqual((d["after_tzeit"], d["tzeit_source"], self.kinds(d)), (False, "shkia+20", [("rosh_chodesh", "ראש חודש כסלו")]))
        d = self.run_at(at(2026, 11, 11, 17, 3), ha)
        self.assertEqual((d["after_tzeit"], d["holidays_today"]), (True, []))

    def test_no_tzeit_shkia_only_in_calendar(self):
        ha = rc_ha(D11, tzeit_state=False, tzeit_event=False, shkia_state=False)
        d = self.run_at(at(2026, 11, 11, 17, 3), ha)
        self.assertEqual((d["after_tzeit"], d["tzeit_source"]), (True, "shkia+20"))

    def test_ha_down_estimated_sunset(self):
        down = FakeHA({}, {}, exc="down")
        d = self.run_at(at(2026, 11, 11, 16, 30), down)
        self.assertEqual((d["after_tzeit"], d["tzeit_source"], self.kinds(d)), (False, "estimate", [("rosh_chodesh", "ראש חודש כסלו")]))
        d = self.run_at(at(2026, 11, 11, 17, 30), down)
        self.assertEqual((d["after_tzeit"], d["holidays_today"]), (True, []))

    def test_sunset_estimate_close_to_ha(self):
        for day_, shkia in ((dt.date(2026, 11, 13), (16, 41)), (dt.date(2026, 6, 21), (19, 48)), (dt.date(2026, 3, 20), (17, 52))):
            est = J._sunset_estimate(day_)
            want = dt.datetime.combine(day_, dt.time(*shkia), tzinfo=J.tz())
            self.assertLess(abs((est - want).total_seconds()), 8 * 60, (day_, est))


# ---------------------------------------------------------------------- Erev Shabbat (candles vs tzeit)
def shabbat_ha(fri, candles, tzeit, yearly_extra=(), shkia=None):
    sat = fri + dt.timedelta(days=1)
    shkia = shkia or tzeit - dt.timedelta(minutes=18)
    hav = dt.datetime.combine(sat, (tzeit + dt.timedelta(minutes=22)).timetz())
    st = {TZEIT: ts(tzeit), SHKIA: ts(shkia), CANDLES: ts(candles), HAVDALAH: ts(hav)}
    cals = {DAILY: day_cal(fri, shkia, tzeit) + day_cal(sat, shkia + dt.timedelta(days=1), tzeit + dt.timedelta(days=1)),
            YEARLY: [timed(candles, "הדלקת נרות"), timed(hav, "הבדלה")] + list(yearly_extra)}
    return FakeHA(st, cals)


class ErevShabbat(Base):
    FRI_RC = dt.date(2027, 1, 8)          # Shabbat 9.1.2027 = Rosh Chodesh Shevat (one day)
    RC_SHEVAT = allday(dt.date(2027, 1, 9), dt.date(2027, 1, 10), "ראש חודש שבט")

    def ha(self):
        return shabbat_ha(self.FRI_RC, at(2027, 1, 8, 16, 22), at(2027, 1, 8, 17, 2), [self.RC_SHEVAT])

    def test_after_candles_before_tzeit_still_friday(self):
        d = self.run_at(at(2027, 1, 8, 16, 40), self.ha())
        self.assertEqual(d["holidays_today"], [])
        self.assertEqual((d["upcoming"]["name"], d["upcoming"]["days"]), ("ראש חודש שבט", 1))
        self.assertFalse(d["after_tzeit"])
        self.assertEqual((d["shabbat"]["kind"], d["shabbat"]["candle_lighting_hm"]), ("shabbat", "16:22"))

    def test_after_tzeit_shabbat_rosh_chodesh_today(self):
        d = self.run_at(at(2027, 1, 8, 18, 0), self.ha())
        self.assertEqual(self.kinds(d), [("rosh_chodesh", "ראש חודש שבט")])
        self.assertIsNone(d["upcoming"])
        self.assertEqual((d["date"], d["weekday_he"], d["is_friday"]), ("2027-01-08", "יום שישי", True))
        self.assertEqual(d["hebrew"], {"day": 1, "month": "שבט", "year": 5787})
        # the Shabbat block (candles / havdalah of THIS Shabbat) is unchanged
        self.assertEqual((d["shabbat"]["kind"], d["shabbat"]["candle_lighting_hm"]), ("shabbat", "16:22"))

    # Hanukkah 5787: first candle Fri 4.12.2026 evening; day 1 = Shabbat 5.12; day 8 = Shabbat 12.12 (RC Tevet 10–11.12)
    FRI_H = dt.date(2026, 12, 4)
    HAN = allday(dt.date(2026, 12, 5), dt.date(2026, 12, 13), "חנוכה")

    def ha_h(self, fri=None, candles=(16, 15), tzeit=(16, 55)):
        fri = fri or self.FRI_H
        c = at(fri.year, fri.month, fri.day, *candles)
        t = at(fri.year, fri.month, fri.day, *tzeit)
        rc = allday(dt.date(2026, 12, 10), dt.date(2026, 12, 12), "ראש חודש טבת")
        return shabbat_ha(fri, c, t, [self.HAN, rc])

    def test_erev_hanukkah_friday_before_and_after_candles(self):
        for hh, mm in ((14, 0), (16, 30)):                 # before candles / after candles, before tzeit
            d = self.run_at(at(2026, 12, 4, hh, mm), self.ha_h())
            self.assertEqual(d["holidays_today"], [], (hh, mm))
            self.assertEqual((d["upcoming"]["kind"], d["upcoming"]["days"], d["upcoming"].get("candle_tonight")), ("hanukkah", 0, 1))

    def test_erev_hanukkah_friday_after_tzeit(self):
        d = self.run_at(at(2026, 12, 4, 17, 30), self.ha_h())
        h = d["holiday_today"]
        self.assertEqual((h["kind"], h["day"], h["of"], h["candle_tonight"]), ("hanukkah", 1, 8, 1))   # tonight's (lit) candle = 1
        self.assertTrue(d["upcoming"] is None or d["upcoming"]["kind"] != "hanukkah")
        self.assertEqual(d["hebrew"]["day"], 25)

    def test_hanukkah_day_candle_tonight_before_tzeit_unchanged(self):
        d = self.run_at(at(2026, 12, 7, 12, 0), self.ha_h(fri=dt.date(2026, 12, 7)))   # Mon = day 3 -> candle 4 tonight
        h = d["holiday_today"]
        self.assertEqual((h["day"], h["candle_tonight"]), (3, 4))
        d = self.run_at(at(2026, 12, 7, 20, 0), self.ha_h(fri=dt.date(2026, 12, 7)))   # after tzeit: Hebrew day 4, candle 4 lit
        h = d["holiday_today"]
        self.assertEqual((h["day"], h["candle_tonight"]), (4, 4))

    def test_friday_rc_tevet_and_hanukkah_after_tzeit(self):
        fri = dt.date(2026, 12, 11)
        d = self.run_at(at(2026, 12, 11, 12, 0), self.ha_h(fri=fri))
        self.assertEqual(sorted(k for k, _ in self.kinds(d)), ["hanukkah", "rosh_chodesh"])
        d = self.run_at(at(2026, 12, 11, 17, 30), self.ha_h(fri=fri))
        self.assertEqual(self.kinds(d), [("hanukkah", "חנוכה")])               # RC Tevet over at tzeit
        h = d["holiday_today"]
        self.assertEqual((h["day"], h["candle_tonight"]), (8, 8))

    def test_hanukkah_upcoming_counts_the_civil_evening(self):
        wed, thu = dt.date(2026, 12, 2), dt.date(2026, 12, 3)
        d = self.run_at(at(2026, 12, 2, 20, 0), self.ha_h(fri=wed))   # first candle Fri evening = 2 civil days
        self.assertEqual((d["upcoming"]["kind"], d["upcoming"]["days"], d["upcoming"].get("candle_tonight")), ("hanukkah", 2, None))
        d = self.run_at(at(2026, 12, 3, 20, 0), self.ha_h(fri=thu))
        self.assertEqual((d["upcoming"]["days"], d["upcoming"].get("candle_tonight")), (1, None))


class Window7(Base):
    """The upcoming window (7 days) is counted from the Hebrew day."""
    def ha(self, d):
        t = at(d.year, d.month, d.day, 16, 58)
        return FakeHA({TZEIT: ts(t)}, {DAILY: day_cal(d, t - dt.timedelta(minutes=18), t), YEARLY: []})

    def test_fast_8_civil_days_away_appears_after_tzeit(self):
        sat = dt.date(2026, 12, 12)                    # Hanukkah day 8; 10 Tevet = Sun 20.12
        d = self.run_at(at(2026, 12, 12, 12, 0), self.ha(sat))
        self.assertEqual(self.kinds(d), [("hanukkah", "חנוכה")])
        self.assertIsNone(d["upcoming"])               # 8 days away: outside 1..7
        d = self.run_at(at(2026, 12, 12, 18, 0), self.ha(sat))
        self.assertEqual(d["holidays_today"], [])      # Hanukkah over at tzeit
        self.assertEqual((d["upcoming"]["name"], d["upcoming"]["date"], d["upcoming"]["days"]), ("עשרה בטבת", "2026-12-20", 7))

    def test_window_edge_day_7_before_tzeit(self):
        sun = dt.date(2026, 12, 13)
        d = self.run_at(at(2026, 12, 13, 12, 0), self.ha(sun))
        self.assertEqual((d["upcoming"]["name"], d["upcoming"]["days"]), ("עשרה בטבת", 7))
        d = self.run_at(at(2026, 12, 13, 18, 0), self.ha(sun))
        self.assertEqual(d["upcoming"]["days"], 6)


if __name__ == "__main__":
    unittest.main()
