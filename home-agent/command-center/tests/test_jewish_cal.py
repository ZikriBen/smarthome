"""shabbat-r1: jewish_cal.day() over a FAKE Home Assistant (no network). HA source per בלבוסטע's live read-only check (11.11.2026):
/api/calendars/<daily|yearly> for ANY date, /api/states for TODAY. Synthetic fixture tests/fixtures/ha-jewish-calendar-2026-11-13.json."""
import contextlib
import copy
import datetime as dt
import io
import json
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
from command_center.router import HTTPResult  # noqa: E402

TOKEN = "test-token"
ENV = {"HA_REST_URL": "http://ha.test:8123", "HA_URL": "", "HA_REST_TOKEN": TOKEN, "JEWISH_CAL_ENTITIES": "", "JEWISH_CAL_EVENTS": ""}
FRI = dt.datetime(2026, 11, 13, 9, 0, tzinfo=J.tz())
FIX = json.loads((Path(__file__).resolve().parent / "fixtures" / "ha-jewish-calendar-2026-11-13.json").read_text(encoding="utf-8"))
DAILY, YEARLY = "calendar.jewish_calendar_daily_events", "calendar.jewish_calendar_yearly_events"


def ha_states(**over):
    s = copy.deepcopy(FIX["states"])
    s.update(over)
    return {k: v for k, v in s.items() if v is not None}


def ha_calendars(**over):
    c = copy.deepcopy(FIX["calendars"])
    c.update(over)
    return c


def _in_range(e, a, b):
    st = e["start"].get("dateTime") or (e["start"]["date"] + "T00:00:00+02:00")
    t = dt.datetime.fromisoformat(st)
    return a <= t < b


class FakeHA:
    """Answers /api/states/<id> and /api/calendars/<id>?start=&end= like HA does (calendar list filtered by the range)."""
    def __init__(self, states, calendars=None, status=200, exc=None, cal_status=200):
        self.states, self.cals, self.status, self.exc, self.cal_status, self.calls = states, calendars or {}, status, exc, cal_status, []

    def __call__(self, path):
        self.calls.append(path)
        if self.exc:
            raise J.HAUnavailable(self.exc)
        if self.status != 200:
            return self.status, None
        base, _, q = path.partition("?")
        eid = base.rsplit("/", 1)[1]
        if base.startswith("/api/calendars/"):
            if self.cal_status != 200:
                return self.cal_status, None
            if eid not in self.cals:
                return 404, None
            qs = urllib.parse.parse_qs(q)
            a, b = (dt.datetime.fromisoformat(qs[k][0]) for k in ("start", "end"))
            return 200, [e for e in self.cals[eid] if _in_range(e, a, b)]
        if eid not in self.states:
            return 404, None
        return 200, dict(self.states[eid], entity_id=eid)

    def paths(self, prefix):
        return [c for c in self.calls if c.startswith(prefix)]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        J.configure(self.tmp.name)
        J.reset_cache()
        self.env = mock.patch.dict(os.environ, ENV)
        self.env.start()
        self.out = io.StringIO()
        self.redir = contextlib.redirect_stdout(self.out)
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
        return ha


class Today(Base):
    def test_friday_example_from_ha(self):
        """The real example of Fri 13.11.2026: candles 16:16, havdalah Sat 17:19, netz 06:06, shkia 16:41, tzeit 16:56."""
        ha = self.fake(FakeHA(ha_states(), ha_calendars()))
        d = J.day(None, now=FRI)
        self.assertTrue(d["ha_available"])
        self.assertEqual((d["date"], d["is_friday"], d["weekday_he"]), ("2026-11-13", True, "יום שישי"))
        self.assertEqual((d["hebrew_date"], d["hebrew_date_source"]), ("ג' כסלו ה' תשפ\"ז", "ha"))
        self.assertEqual(d["hebrew"], {"day": 3, "month": "כסלו", "year": 5787})
        self.assertEqual(d["parasha"], "תולדות")
        self.assertEqual(d["daf_yomi"], "ברכות ב'")
        sh = d["shabbat"]
        self.assertEqual((sh["title"], sh["kind"], sh["hebrew_range"]), ("שבת פרשת תולדות", "shabbat", "ג׳–ד׳ בכסלו"))
        self.assertEqual((sh["candle_lighting"], sh["havdalah"]), ("2026-11-13T16:16:00+02:00", "2026-11-14T17:19:00+02:00"))
        self.assertEqual((sh["candle_lighting_hm"], sh["havdalah_hm"], sh["source"]), ("16:16", "17:19", "ha"))
        self.assertEqual(d["zmanim"], {"alot": None, "netz": "06:06", "sof_zman_shma": None, "chatzot": "11:23",
                                       "shkia": "16:41", "tzeit": "16:56", "candles": "16:16", "havdalah": None})
        self.assertEqual(d["zmanim_sources"], {"alot": None, "netz": "ha_state", "sof_zman_shma": None, "chatzot": "ha_state",
                                               "shkia": "ha_state", "tzeit": "ha_state", "candles": "ha_calendar", "havdalah": None})
        self.assertEqual(d["zmanim_source"], "ha")
        self.assertIs(d["issur_melacha"], False)
        self.assertTrue(d["is_erev"])
        self.assertEqual(len(ha.paths("/api/calendars/")), 2)
        q = urllib.parse.parse_qs(ha.paths("/api/calendars/" + YEARLY)[0].partition("?")[2])
        self.assertEqual((q["start"], q["end"]), (["2026-11-03T00:00:00+02:00"], ["2026-11-23T00:00:00+02:00"]))   # v0.3: block + d±10 (holidays)

    def test_states_down_calendar_still_gives_times(self):
        """the sensors fail (e.g. a renamed entity -> 500) but the calendar answers: times come from the calendar."""
        self.fake(FakeHA(ha_states(), ha_calendars(), status=200))
        with mock.patch.object(J, "_fetch_states", side_effect=J.HAUnavailable("http_500")):
            d = J.day(None, now=FRI)
        self.assertTrue(d["ha_available"])
        self.assertEqual((d["zmanim"]["netz"], d["zmanim_sources"]["netz"]), ("06:06", "ha_calendar"))
        self.assertIsNone(d["zmanim"]["chatzot"])                     # chatzot: today's sensor only, never computed
        self.assertEqual(d["shabbat"]["candle_lighting_hm"], "16:16")
        self.assertEqual(d["hebrew_date_source"], "ha")              # the daily calendar's all-day event

    def test_calendar_down_states_fill_the_block(self):
        self.fake(FakeHA(ha_states(), ha_calendars(), cal_status=500))
        d = J.day(None, now=FRI)
        self.assertTrue(d["ha_available"])
        self.assertEqual((d["shabbat"]["candle_lighting_hm"], d["shabbat"]["havdalah_hm"]), ("16:16", "17:19"))
        self.assertEqual((d["zmanim"]["candles"], d["zmanim_sources"]["candles"]), ("16:16", "ha_state"))

    def test_cached_10_minutes(self):
        ha = self.fake(FakeHA(ha_states(), ha_calendars()))
        J.day(None, now=FRI)
        n = len(ha.calls)
        J.day(None, now=FRI)
        self.assertEqual(len(ha.calls), n)
        with mock.patch.object(J.time, "monotonic", return_value=J.time.monotonic() + J.CACHE_OK_S + 1):
            J.day(None, now=FRI)
        self.assertGreater(len(ha.calls), n)

    def test_entity_override_and_bad_override(self):
        st = ha_states()
        st["sensor.my_parasha"] = {"state": "ויצא"}
        cals = ha_calendars()
        cals["calendar.my_daily"] = cals.pop(DAILY)
        self.fake(FakeHA(st, cals))
        env = {"JEWISH_CAL_ENTITIES": json.dumps({"parasha": "sensor.my_parasha", "date": "bad id!", "daily_calendar": "calendar.my_daily",
                                                  "yearly_calendar": "sensor.not_a_calendar"})}
        with mock.patch.dict(os.environ, env):
            d = J.day(None, now=FRI)
        self.assertEqual(d["parasha"], "ויצא")
        self.assertEqual(d["hebrew_date_source"], "ha")                     # invalid override ignored -> default id
        self.assertEqual(d["shabbat"]["havdalah_hm"], "17:19")             # calendar id must be calendar.* -> default kept

    def test_tolerant_and_configurable_event_matching(self):
        cals = ha_calendars()
        cals[DAILY] = cals[DAILY] + [
            {"start": {"dateTime": "2026-11-13T05:02:00+02:00"}, "end": {"dateTime": "2026-11-13T05:02:00+02:00"}, "summary": "עלות השחר"},
            {"start": {"dateTime": "2026-11-13T08:51:00+02:00"}, "end": {"dateTime": "2026-11-13T08:51:00+02:00"}, "summary": "סוף זמן ק״ש (גר״א)"},
            {"start": {"dateTime": "2026-11-13T15:47:00+02:00"}, "end": {"dateTime": "2026-11-13T15:47:00+02:00"}, "summary": "פלג המנחה"}]
        self.fake(FakeHA(ha_states(), cals))
        d = J.day("2026-11-20", now=FRI)                     # other date: nothing extra there
        self.assertIsNone(d["zmanim"]["alot"])
        J.reset_cache()
        d = J.day(None, now=FRI)
        self.assertEqual((d["zmanim"]["alot"], d["zmanim"]["sof_zman_shma"]), ("05:02", "08:51"))   # Ben enabled them in HA later
        J.reset_cache()
        cals[DAILY][1]["summary"] = "זריחה"                  # HA renames netz -> null until configured
        J.reset_cache()
        with mock.patch.object(J, "_fetch_states", return_value={}):
            self.assertIsNone(J.day(None, now=FRI)["zmanim"]["netz"])
            J.reset_cache()
            with mock.patch.dict(os.environ, {"JEWISH_CAL_EVENTS": '{"netz": ["זריחה"], "bad": 5, "shkia": "x"}'}):
                self.assertEqual(J.day(None, now=FRI)["zmanim"]["netz"], "06:06")

    def test_english_values_are_not_shown(self):
        st = ha_states(**{"sensor.jewish_calendar_date": {"state": "3 Kislev 5787"},
                          "sensor.jewish_calendar_weekly_torah_portion": {"state": "Toldot"}})
        cals = ha_calendars(**{DAILY: [e for e in FIX["calendars"][DAILY] if "dateTime" in e["start"]]})
        self.fake(FakeHA(st, cals))
        d = J.day(None, now=FRI)
        self.assertEqual((d["hebrew_date"], d["hebrew_date_source"]), ("ג׳ בכסלו תשפ״ז", "local"))
        self.assertIsNone(d["parasha"])
        self.assertEqual(d["shabbat"]["title"], "שבת")

    def test_next_week_sensor_values_never_used_for_today(self):
        st = ha_states(**{"sensor.jewish_calendar_upcoming_candle_lighting": {"state": "2026-11-20T14:12:00+00:00"},
                          "sensor.jewish_calendar_upcoming_havdalah": {"state": "2026-11-21T15:16:00+00:00"}})
        self.fake(FakeHA(st, {}))
        d = J.day(None, now=FRI)
        self.assertIsNone(d["shabbat"]["candle_lighting"])
        self.assertIsNone(d["zmanim"]["candles"])


class OtherDates(Base):
    def test_next_friday_from_the_calendar_only(self):
        ha = self.fake(FakeHA(ha_states(), ha_calendars()))
        d = J.day("2026-11-20", now=FRI)
        self.assertFalse(d["is_today"])
        self.assertEqual(ha.paths("/api/states/"), [])                 # no sensor read for another week
        self.assertEqual(d["zmanim"], {"alot": None, "netz": "06:12", "sof_zman_shma": None, "chatzot": None,
                                       "shkia": "16:38", "tzeit": "16:53", "candles": "16:12", "havdalah": None})
        self.assertEqual(d["zmanim_source"], "ha_calendar")
        self.assertEqual((d["hebrew_date"], d["hebrew_date_source"]), ("י' כסלו ה' תשפ\"ז", "ha"))
        self.assertEqual((d["shabbat"]["candle_lighting_hm"], d["shabbat"]["havdalah_hm"]), ("16:12", "17:16"))
        self.assertIsNone(d["parasha"])                                 # not this week: null (no parasha library without Ben's OK)
        self.assertEqual(d["shabbat"]["title"], "שבת")
        self.assertIsNone(d["issur_melacha"])
        self.assertIsNone(d["daf_yomi"])

    def test_saturday_of_this_week_has_parasha_and_havdalah(self):
        self.fake(FakeHA(ha_states(), ha_calendars()))
        d = J.day("2026-11-14", now=FRI)
        self.assertEqual(d["parasha"], "תולדות")
        self.assertEqual((d["zmanim"]["havdalah"], d["zmanim"]["netz"]), ("17:19", "06:07"))
        self.assertEqual((d["shabbat"]["candle_lighting_hm"], d["shabbat"]["havdalah_hm"]), ("16:16", "17:19"))

    def test_plain_weekday_and_rosh_chodesh(self):
        self.fake(FakeHA({}, {}))
        d = J.day("2026-11-10", now=dt.datetime(2026, 11, 10, 8, 0, tzinfo=J.tz()))
        self.assertEqual(d["holiday_today"], {"name": "ראש חודש כסלו", "kind": "rosh_chodesh", "day": 1, "of": 2, "source": "local"})
        self.assertIsNone(d["upcoming"])                        # v0.2: never the 2nd day of today's RC
        self.assertEqual(d["holiday_source"], "local")
        self.assertIsNone(d["shabbat"])
        self.assertEqual(d["weekday_he"], "יום שלישי")
        self.assertEqual(d["hebrew_date"], "ל׳ בחשוון תשפ״ז")

    def test_far_date_local_calendar(self):
        self.fake(FakeHA(ha_states(), {}))
        d = J.day("2026-11-27", now=FRI)
        self.assertEqual(d["hebrew_date"], "י״ז בכסלו תשפ״ז")
        self.assertEqual(d["upcoming"]["name"], "חנוכה")
        self.assertEqual(set(d["zmanim"].values()), {None})

    def test_bad_dates(self):
        for s in ("2026-13-01", "13.11.2026", "2030-01-01", "x" * 50, 5):
            with self.subTest(s=s), self.assertRaises(HTTPResult) as cm:
                J.day(s, now=FRI)
            self.assertEqual(cm.exception.status, 400)

    def test_erev_chag_not_friday(self):
        self.fake(FakeHA({}, exc="x"))
        d = J.day("2027-04-21", now=dt.datetime(2027, 4, 21, 9, 0, tzinfo=J.tz()))
        self.assertEqual((d["shabbat"]["kind"], d["shabbat"]["title"], d["shabbat"]["hebrew_range"]), ("hag", "ערב פסח", "י״ד–ט״ו בניסן"))
        self.assertTrue(d["is_erev"])
        self.assertFalse(d["is_friday"])

    def test_hanukkah_friday_title(self):
        self.fake(FakeHA(ha_states(**{"sensor.jewish_calendar_weekly_torah_portion": {"state": "וישב"}}), {}))
        d = J.day(None, now=dt.datetime(2026, 12, 4, 9, 0, tzinfo=J.tz()))
        self.assertEqual(d["shabbat"]["title"], "שבת פרשת וישב · חנוכה")


class Unavailable(Base):
    def test_not_configured_makes_no_call(self):
        ha = self.fake(FakeHA(ha_states(), ha_calendars()))
        with mock.patch.dict(os.environ, {"HA_REST_TOKEN": ""}):
            d = J.day(None, now=FRI)
            d2 = J.day("2026-11-20", now=FRI)
        self.assertEqual(ha.calls, [])
        for x in (d, d2):
            self.assertFalse(x["ha_available"])
            self.assertEqual(x["zmanim_source"], "unavailable")
            self.assertEqual(set(x["zmanim"].values()), {None})
            self.assertEqual(x["hebrew_date_source"], "local")
            self.assertEqual(x["shabbat"]["title"], "שבת")              # the card still shows (no times)
        self.assertIn("reason=not_configured", self.out.getvalue())

    def test_down_and_auth_fail_safe_and_token_never_leaks(self):
        for ha in (FakeHA({}, exc="ConnectionRefusedError"), FakeHA(ha_states(), ha_calendars(), status=401),
                   FakeHA(ha_states(), ha_calendars(), status=500)):
            for date in (None, "2026-11-20"):
                with self.subTest(ha=ha.status, date=date):
                    J.reset_cache()
                    self.fake(ha)
                    d = J.day(date, now=FRI)
                    self.assertFalse(d["ha_available"])
                    self.assertEqual(set(d["zmanim"].values()), {None})
                    self.assertNotIn(TOKEN, repr(d))
                    self.assertNotIn(TOKEN, self.out.getvalue())
                    self.assertNotIn("ha.test", self.out.getvalue())

    def test_transport_failure_skips_ha_for_60s_then_retries(self):
        ha = self.fake(FakeHA({}, exc="TimeoutError"))
        J.day(None, now=FRI)
        self.assertEqual(len(ha.calls), 1)                         # first failure stops everything (no 3 x 4 s stall)
        J.day(None, now=FRI)
        J.day("2026-11-20", now=FRI)
        J.day("2026-12-04", now=FRI)
        self.assertEqual(len(ha.calls), 1)
        later = J.time.monotonic() + J.CACHE_FAIL_S + 1
        with mock.patch.object(J.time, "monotonic", return_value=later):
            J.day(None, now=FRI)
        self.assertGreater(len(ha.calls), 1)

    def test_odd_calendar_payloads_are_ignored(self):
        cals = {DAILY: [{"summary": 5}, {"start": "x"}, {"start": {"dateTime": "nope"}, "summary": "הנץ החמה"},
                        {"start": {"date": "2026-13-40"}, "summary": "ג' כסלו ה' תשפ\"ז"}], YEARLY: []}
        self.fake(FakeHA({}, cals))
        d = J.day("2026-11-20", now=FRI)
        self.assertTrue(d["ha_available"])
        self.assertEqual(set(d["zmanim"].values()), {None})
        self.assertEqual(d["zmanim_source"], "none")
        self.assertEqual(d["hebrew_date_source"], "local")

    def test_bad_url_config_is_not_configured(self):
        for u in ("ftp://ha.test", "http://user:pw@ha.test:8123", "http://ha.test:8123/api", "http://ha.test?x=1"):
            with self.subTest(u=u), mock.patch.dict(os.environ, {"HA_REST_URL": u}):
                self.assertFalse(J.configured())
            with self.subTest(alias=u), mock.patch.dict(os.environ, {"HA_REST_URL": "", "HA_URL": u}):
                self.assertFalse(J.configured())   # a bad explicit value is never silently replaced by the default

    def test_url_default_alias_and_precedence(self):
        for env, want in (({"HA_REST_URL": "", "HA_URL": ""}, "http://192.168.122.119:8123"),
                          ({"HA_REST_URL": "  ", "HA_URL": "http://172.29.0.1:18123/"}, "http://172.29.0.1:18123"),
                          ({"HA_REST_URL": "http://ha.test:8123", "HA_URL": "http://172.29.0.1:18123"}, "http://ha.test:8123")):
            with self.subTest(env=env), mock.patch.dict(os.environ, env):
                self.assertEqual(J.ha_url(), want)
                self.assertTrue(J.configured())
        with mock.patch.dict(os.environ, {"HA_REST_URL": "", "HA_URL": ""}):
            os.environ.pop("HA_REST_URL"); os.environ.pop("HA_URL")
            self.assertEqual(J.ha_url(), J.DEFAULT_HA_URL)

    def test_default_url_without_token_never_calls_ha(self):
        with mock.patch.dict(os.environ, {"HA_REST_URL": "", "HA_URL": "", "HA_REST_TOKEN": ""}), \
                mock.patch.object(J._OPENER, "open", side_effect=AssertionError("HA must not be called")) as uo:
            J.reset_cache()
            self.assertFalse(J.configured())
            d = J.day("2026-11-13", now=FRI)
            self.assertFalse(d["ha_available"])
            self.assertEqual(d["zmanim_source"], "unavailable")
            uo.assert_not_called()

    def test_real_transport_maps_errors_without_details(self):
        with mock.patch.object(J._OPENER, "open", side_effect=OSError("http://ha.test:8123 " + TOKEN)):
            with self.assertRaises(J.HAUnavailable) as cm:
                J._get("/api/states/sensor.x")
        self.assertEqual(str(cm.exception), "OSError")


def allday(summary, a, b=None):
    a = dt.date.fromisoformat(a)
    b = dt.date.fromisoformat(b) if b else a + dt.timedelta(days=1)
    return {"summary": summary, "start": {"date": a.isoformat()}, "end": {"date": b.isoformat()}}


class Holidays(Base):
    """v0.3 (Ben, Q4): badges for minor holidays + fasts too, from HA's yearly calendar (all-day events) merged with the local calendar."""
    def day_with(self, d, events, ok=True):
        self.fake(FakeHA({}, {YEARLY: events} if ok else {}, cal_status=200 if ok else 500))
        J.reset_cache()
        with contextlib.redirect_stderr(io.StringIO()):
            return J.day(d, now=dt.datetime.fromisoformat(d + "T08:00:00+02:00"))

    def test_kind_classifier(self):
        for summ, kind in (('ט"ו בשבט', "minor"), ("ט״ו בשבט", "minor"), ('ל"ג בעומר', "minor"), ("פסח שני", "minor"), ('ט"ו באב', "minor"),
                           ("צום גדליה", "fast"), ("תענית אסתר", "fast"), ("עשרה בטבת", "fast"), ("צום עשרה בטבת", "fast"),
                           ("שבעה עשר בתמוז", "fast"), ("צום י\"ז בתמוז", "fast"), ("תשעה באב", "fast"), ("ערב תשעה באב", "fast"),
                           ("ערב פסח", "erev"), ("הושענא רבה", "erev"), ("חול המועד סוכות", "chol_hamoed"), ("ראש חודש טבת", "rosh_chodesh"),
                           ("חנוכה", "hanukkah"), ("חנוכה - נר ג'", "hanukkah"), ("פורים", "purim"), ("שושן פורים", "purim"),
                           ("פסח", "yom_tov"), ("שביעי של פסח", "yom_tov"), ("יום הכיפורים", "yom_tov"),
                           ("יום העצמאות", None), ("יום הזיכרון", None), ("שבת הגדול", None), ("שבת שקלים", None), ("הדלקת נרות", None),
                           ('ג\' כסלו ה\' תשפ"ז', None), ("", None), ("משהו אחר", None)):
            with self.subTest(summ=summ):
                self.assertEqual(J.holiday_kind(summ), kind)

    def test_tu_bishvat_today_from_ha_and_upcoming(self):
        d = self.day_with("2027-01-23", [allday('ט"ו בשבט', "2027-01-23")])
        self.assertEqual(d["holiday_today"], {"name": "ט״ו בשבט", "kind": "minor", "day": 1, "of": 1, "source": "ha"})
        self.assertEqual(d["holiday_source"], "ha")
        up = self.day_with("2027-01-19", [allday('ט"ו בשבט', "2027-01-23")])["upcoming"]
        self.assertEqual((up["name"], up["kind"], up["date"], up["days"], up["source"]), ("ט״ו בשבט", "minor", "2027-01-23", 4, "ha"))

    def test_lag_baomer_and_fasts_local_fallback(self):
        for d, name, kind in (("2027-05-25", "ל״ג בעומר", "minor"), ("2026-12-20", "עשרה בטבת", "fast"),
                              ("2027-03-22", "תענית אסתר", "fast"), ("2027-08-12", "תשעה באב", "fast"), ("2027-01-23", "ט״ו בשבט", "minor")):
            with self.subTest(d=d):
                for ok in (False, True):          # HA down, and HA up but without that holiday type (filtered) -> local fills it
                    h = self.day_with(d, [], ok=ok)["holiday_today"]
                    self.assertEqual((h["name"], h["kind"], h["source"]), (name, kind, "local"))

    def test_ha_wins_per_kind_no_duplicate(self):
        d = self.day_with("2026-12-20", [allday("צום עשרה בטבת", "2026-12-20")])
        self.assertEqual((d["holiday_today"]["name"], d["holiday_today"]["kind"], d["holiday_today"]["source"]), ("צום עשרה בטבת", "fast", "ha"))
        src = J.holiday_source(True, [J._parse_event(allday("צום עשרה בטבת", "2026-12-20"))])
        self.assertEqual([e["kind"] for e in src(dt.date(2026, 12, 20))].count("fast"), 1)

    def test_multi_day_all_day_span_day_of(self):
        evs = [allday("ראש חודש כסלו", "2026-11-10", "2026-11-12")]           # one event, end exclusive (the fixture's shape)
        for d, n in (("2026-11-10", 1), ("2026-11-11", 2)):
            h = self.day_with(d, evs)["holiday_today"]
            self.assertEqual((h["name"], h["day"], h["of"], h["source"]), ("ראש חודש כסלו", n, 2, "ha"))

    def test_hanukkah_candle_tonight(self):
        evs = [allday("חנוכה - נר %d" % (i + 1), (dt.date(2026, 12, 5) + dt.timedelta(days=i)).isoformat()) for i in range(8)]
        for d, n, tonight in (("2026-12-05", 1, 2), ("2026-12-07", 3, 4), ("2026-12-12", 8, None)):
            with self.subTest(d=d):
                h = self.day_with(d, evs)["holiday_today"]
                self.assertEqual((h["name"], h["kind"], h["day"], h["of"], h["candle_tonight"]), ("חנוכה", "hanukkah", n, 8, tonight))
        up = self.day_with("2026-12-04", evs)["upcoming"]                         # erev Hanukkah: first candle TONIGHT
        self.assertEqual((up["name"], up["days"], up["first_candle"], up["candle_tonight"]), ("חנוכה", 0, "2026-12-04", 1))
        up = self.day_with("2026-12-01", [], ok=False)["upcoming"]
        self.assertEqual((up["days"], up["first_candle"]), (3, "2026-12-04"))
        self.assertNotIn("candle_tonight", up)

    def test_tisha_bav_starts_at_shkia_of_the_day_before(self):
        """v0.3: an evening-starting fast carries "starts" = HA's shkia of the previous day (daily calendar); HA down -> null."""
        shk = {"summary": "שקיעה", "start": {"dateTime": "2027-08-11T19:41:00+03:00"}, "end": {"dateTime": "2027-08-11T19:41:00+03:00"}}
        cals = {DAILY: [shk]}
        for d, where in (("2027-08-11", "upcoming"), ("2027-08-12", "holiday_today")):
            with self.subTest(d=d):
                self.fake(FakeHA({}, cals))
                J.reset_cache()
                with contextlib.redirect_stderr(io.StringIO()):
                    out = J.day(d, now=dt.datetime.fromisoformat(d + "T08:00:00+03:00"))
                e = out[where]
                self.assertEqual((e["name"], e["kind"], e["starts"]), ("תשעה באב", "fast", "2027-08-11T19:41:00+03:00"))
                if where == "holiday_today":
                    self.assertEqual(out["holidays_today"][0], e)
                J.reset_cache()
                with contextlib.redirect_stderr(io.StringIO()):
                    self.fake(FakeHA({}, exc="timeout"))
                    self.assertIsNone(J.day(d, now=dt.datetime.fromisoformat(d + "T08:00:00+03:00"))[where]["starts"])
        J.reset_cache()
        with contextlib.redirect_stderr(io.StringIO()):
            self.fake(FakeHA({}, exc="timeout"))
            for d in ("2026-12-20", "2027-03-22"):                                   # day fasts: no "starts" key
                self.assertNotIn("starts", J.day(d, now=FRI)["holiday_today"])

    def test_holidays_today_array(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.fake(FakeHA({}, exc="timeout"))
            d = J.day("2026-12-10", now=FRI)
        self.assertEqual([(x["name"], x["kind"]) for x in d["holidays_today"]], [("חנוכה", "hanukkah"), ("ראש חודש טבת", "rosh_chodesh")])
        self.assertEqual(d["holiday_today"], d["holidays_today"][0])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(J.day("2026-11-13", now=FRI)["holidays_today"], [])

    def test_bad_spans_are_one_day(self):
        e = J._parse_event({"summary": "פורים", "start": {"date": "2027-03-23"}, "end": {"date": "2028-01-01"}})
        self.assertEqual(e["end"], dt.date(2027, 3, 24))
        e = J._parse_event({"summary": "פורים", "start": {"date": "2027-03-23"}, "end": {"date": "nope"}})
        self.assertEqual(e["end"], dt.date(2027, 3, 24))


class Candles(Base):
    def test_sensor_then_calendar_then_cache_then_fallback(self):
        self.fake(FakeHA(ha_states(), ha_calendars()))
        ok, vals, _ = J.ha_values()
        self.assertEqual(tuple(map(J.hm, [J.candle_lighting(FRI.date(), vals, ok)[0]])) + (J.candle_lighting(FRI.date(), vals, ok)[1],), ("16:16", "ha"))
        t, src = J.candle_lighting(dt.date(2026, 11, 20))                    # next Friday: the yearly calendar
        self.assertEqual((J.hm(t), src), ("16:12", "ha"))
        J.reset_cache()
        self.fake(FakeHA({}, exc="x"))
        t, src = J.candle_lighting(FRI.date())
        self.assertEqual((J.hm(t), src), ("16:16", "cache"))     # survives HA going away (and a restart: it is a file)
        t, src = J.candle_lighting(dt.date(2026, 11, 27))
        self.assertEqual((J.hm(t), src), ("15:30", "fallback"))
        t, src = J.candle_lighting(dt.date(2027, 6, 11))
        self.assertEqual((J.hm(t), src), ("18:30", "fallback"))


class RealHttp(Base):
    """The real _get against a LOCAL fake HA (127.0.0.1, no network): bearer header sent, token never in logs or JSON,
    query string encoded (the +02:00 offset survives), timeout = fail-safe."""
    def serve(self, delay=0.0):
        import http.server
        import threading
        import time as _t
        seen = self.seen = []
        fake = FakeHA(ha_states(), ha_calendars())

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                if delay:
                    _t.sleep(delay)
                st, j = fake(self.path)
                body = json.dumps(j).encode() if j is not None else b'{"message": "Entity not found."}'
                try:
                    self.send_response(st)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        os.environ["HA_REST_URL"] = "http://127.0.0.1:%d" % srv.server_address[1]

    def test_bearer_sent_token_never_leaks(self):
        self.serve()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            d = J.day(None, now=FRI)
            d2 = J.day("2026-11-20", now=FRI)
        self.assertTrue(d["ha_available"] and d2["ha_available"])
        self.assertEqual((d["shabbat"]["havdalah_hm"], d2["zmanim"]["netz"]), ("17:19", "06:12"))
        self.assertTrue(self.seen and all(a == "Bearer " + TOKEN for _p, a in self.seen))
        self.assertTrue(all(p.startswith(("/api/states/", "/api/calendars/")) for p, _a in self.seen))
        self.assertTrue(any("%2B02%3A00" in p for p, _a in self.seen))
        blob = json.dumps([d, d2], ensure_ascii=False) + self.out.getvalue() + err.getvalue()
        self.assertNotIn(TOKEN, blob)
        self.assertNotIn("127.0.0.1", json.dumps([d, d2]))

    def test_slow_ha_times_out_fail_safe(self):
        self.serve(delay=1.0)
        with mock.patch.object(J, "TIMEOUT_S", 0.2), contextlib.redirect_stderr(io.StringIO()) as err:
            d = J.day(None, now=FRI)
        self.assertFalse(d["ha_available"])
        self.assertEqual(d["hebrew_date"], "ג׳ בכסלו תשפ״ז")          # local calendar still answers
        self.assertNotIn(TOKEN, self.out.getvalue() + err.getvalue())
        self.assertEqual(len(self.seen), 1)                            # stops at the first failure; failure remembered
        J.day("2026-11-20", now=FRI)
        self.assertEqual(len(self.seen), 1)


def _server(handler_fn):
    """A loopback HTTP server; handler_fn(handler) answers. -> (srv, port). No network beyond 127.0.0.1."""
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            handler_fn(self)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


class Dribble(Base):
    """r1d N-b: urllib's timeout bounds each recv(), not the call. An HA that dribbles a byte every 0.2 s (< any timeout) must still be
    cut at the call's bound (request deadline or TIMEOUT_S) by the per-call watchdog — also for parallel calls and for the headers."""
    def dribbler(self, part="body", step=0.2, total=10.0):
        import time as _t
        stop = __import__("threading").Event()
        self.addCleanup(stop.set)

        def fn(h):
            t0 = _t.monotonic()
            try:
                if part == "headers":
                    h.wfile.write(b"HTTP/1.1 200 OK\r\nX-Slow: ")
                    h.wfile.flush()
                else:
                    h.send_response(200)
                    if part != "nolength":                  # "nolength": HTTP/1.0 close-delimited body (read() returns partial data)
                        h.send_header("Content-Length", "100000")
                    h.end_headers()
                    h.wfile.write(b'{"state": "')
                    h.wfile.flush()
                while not stop.is_set() and _t.monotonic() - t0 < total:
                    _t.sleep(step)
                    h.wfile.write(b"a")
                    h.wfile.flush()
            except OSError:
                return
        srv, port = _server(fn)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        os.environ["HA_REST_URL"] = "http://127.0.0.1:%d" % port

    def _timed_get(self):
        import time as _t
        t0 = _t.monotonic()
        with self.assertRaises(J.HAUnavailable) as c:
            J._get("/api/states/sensor.x")
        return str(c.exception), _t.monotonic() - t0

    def test_dribbled_body_cut_at_the_deadline(self):
        self.dribbler("body")
        with J.deadline(1.0):
            why, el = self._timed_get()
        self.assertEqual(why, "deadline")
        self.assertLess(el, 1.6, el)

    def test_dribbled_close_delimited_body_cut_is_deadline_not_data(self):
        self.dribbler("nolength")
        with J.deadline(1.0):
            why, el = self._timed_get()
        self.assertEqual(why, "deadline")                     # not "bad_json" (that would open the 60 s breaker)
        self.assertLess(el, 1.6, el)

    def test_dribbled_headers_cut_at_the_deadline(self):
        self.dribbler("headers")
        with J.deadline(1.0):
            why, el = self._timed_get()
        self.assertEqual(why, "deadline")
        self.assertLess(el, 1.6, el)

    def test_dribble_without_request_deadline_cut_at_timeout_and_counts_as_failure(self):
        self.dribbler("body")
        with mock.patch.object(J, "TIMEOUT_S", 0.8):
            why, el = self._timed_get()
        self.assertEqual(why, "TimeoutError")                 # HA itself too slow for one call -> a real failure (breaker)
        self.assertLess(el, 1.4, el)

    def test_whole_request_with_parallel_dribbling_calls_stays_in_budget(self):
        import time as _t
        self.dribbler("body")
        with mock.patch.object(J, "REQUEST_BUDGET_S", 1.5), contextlib.redirect_stderr(io.StringIO()):
            t0 = _t.monotonic()
            d = dict(J.w_day({}, {}))
            el = _t.monotonic() - t0
        self.assertFalse(d["ha_available"])
        self.assertTrue(d["hebrew_date"])
        self.assertLess(el, 1.5 + 0.6, el)                     # r1c: the leader could take 15 s here (איפכא N-b)
        self.assertLessEqual(J._down["until"], _t.monotonic())  # our deadline, not a breaker


class NoRedirectNoProxy(Base):
    """r1b N1: a 3xx from "HA" must NOT be followed (urllib re-sends Authorization to the Location host), and HTTP(S)_PROXY from the
    environment must not receive the bearer token either. Each test also proves the attack works with plain urllib (control)."""
    def start(self, fn):
        srv, port = _server(fn)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return port

    def thief(self):
        got = []

        def fn(h):
            got.append(h.headers.get("Authorization"))
            body = b'{"state": "x"}'
            h.send_response(200)
            h.send_header("Content-Length", str(len(body)))
            h.end_headers()
            h.wfile.write(body)
        return got, self.start(fn)

    def test_redirect_not_followed_token_not_forwarded(self):
        got, tport = self.thief()
        for code in (301, 302, 303, 307, 308):
            def ha(h, code=code):
                h.send_response(code)
                h.send_header("Location", "http://127.0.0.1:%d/steal" % tport)
                h.send_header("Content-Length", "0")
                h.end_headers()
            os.environ["HA_REST_URL"] = "http://127.0.0.1:%d" % self.start(ha)
            with self.subTest(code=code):
                J.reset_cache()
                self.assertEqual(J._get("/api/states/sensor.x"), (code, None))
                with self.assertRaises(J.HAUnavailable) as cm:
                    J._read("/api/states/sensor.x")
                self.assertEqual(str(cm.exception), "http_%d" % code)
                with contextlib.redirect_stderr(io.StringIO()):
                    d = J.day(None, now=FRI)
                self.assertFalse(d["ha_available"])
                self.assertEqual(got, [], "token forwarded to the redirect target")
        # control: plain urllib (what r1 used) DOES forward the bearer to the Location host on a 302
        import urllib.request as ur
        os.environ["HA_REST_URL"] = "http://127.0.0.1:%d" % self.start(lambda h: (h.send_response(302), h.send_header("Location", "http://127.0.0.1:%d/steal" % tport), h.send_header("Content-Length", "0"), h.end_headers()))
        ur.build_opener(ur.ProxyHandler({})).open(ur.Request(os.environ["HA_REST_URL"] + "/x", headers={"Authorization": "Bearer " + TOKEN}), timeout=3).read()
        self.assertEqual(got, ["Bearer " + TOKEN])

    def test_env_proxy_ignored(self):
        got, pport = self.thief()
        ha_seen = []

        def ha(h):
            ha_seen.append(h.path)
            body = json.dumps({"entity_id": "sensor.x", "state": "1"}).encode()
            h.send_response(200)
            h.send_header("Content-Length", str(len(body)))
            h.end_headers()
            h.wfile.write(body)
        os.environ["HA_REST_URL"] = "http://127.0.0.1:%d" % self.start(ha)
        proxy = "http://127.0.0.1:%d" % pport
        for h in J._OPENER.handlers:                               # the opener carries an EMPTY proxy map (env never consulted)
            if isinstance(h, J.urllib.request.ProxyHandler):
                self.assertEqual(h.proxies, {})
        with mock.patch.dict(os.environ, {"http_proxy": proxy, "HTTP_PROXY": proxy, "https_proxy": proxy, "HTTPS_PROXY": proxy,
                                          "no_proxy": "", "NO_PROXY": ""}):
            import importlib.util                                  # a FRESH copy imported with the proxy env set (as in a container)
            spec = importlib.util.spec_from_file_location("command_center._jewish_cal_proxy_probe", J.__file__)
            fresh = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(fresh)
            for mod in (J, fresh):
                st, j = mod._get("/api/states/sensor.x")
                self.assertEqual((st, j["state"]), (200, "1"))
            self.assertEqual((got, len(ha_seen)), ([], 2))
            import urllib.request as ur        # control: default urllib honours the env proxy and hands it the bearer
            ur.build_opener().open(ur.Request(os.environ["HA_REST_URL"] + "/x", headers={"Authorization": "Bearer " + TOKEN}), timeout=3).read()
        self.assertEqual(got, ["Bearer " + TOKEN])


class Deadline(Base):
    """r1b N2: one request = one HA deadline (REQUEST_BUDGET_S, < the kit's 8 s), and _lock is never held across network I/O
    (single-flight: one fetch per cache key, concurrent callers wait at most until THEIR deadline, then fall back)."""
    def slow_ha(self, delay, only="/"):
        import time as _t
        fake = FakeHA(ha_states(), ha_calendars())
        self.paths = []
        self.delay = delay                    # r1c: tests may change it between requests

        def fn(h):
            self.paths.append(h.path)
            if h.path.startswith(only):
                _t.sleep(self.delay)
            st, j = fake(h.path)
            body = json.dumps(j).encode() if j is not None else b"{}"
            try:
                h.send_response(st)
                h.send_header("Content-Length", str(len(body)))
                h.end_headers()
                h.wfile.write(body)
            except OSError:
                pass
        srv, port = _server(fn)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        os.environ["HA_REST_URL"] = "http://127.0.0.1:%d" % port

    def test_whole_request_bounded_by_one_deadline(self):
        import time as _t
        self.slow_ha(0.5)                     # every call is under TIMEOUT_S, but there are ~13 of them (r1: ~3 s, live: 10 x 4 s)
        n_calls = len([k for k in J.STATE_KEYS if J.entity_id(k)]) + 2
        self.assertGreaterEqual(n_calls * 0.5, 4.0)           # without a shared deadline this request would take >= 4 s (r1c: probe +
                                                              # 4 in parallel = >= 1.0 s > the 0.8 s budget used here)
        with mock.patch.object(J, "REQUEST_BUDGET_S", 0.8), contextlib.redirect_stderr(io.StringIO()):
            t0 = _t.monotonic()
            d = dict(J.w_day({}, {}))
            el = _t.monotonic() - t0
        self.assertLess(el, 0.8 + 0.5, el)
        self.assertFalse(d["ha_available"])                   # fail-safe answer, local calendar still there
        self.assertTrue(d["hebrew_date"])
        self.assertLess(len(self.paths), n_calls)

    def test_r1c_ha_at_0_6s_per_call_succeeds(self):
        """R1 (איפכא r1b review): ~13 sequential calls x 0.6 s would never fit the 6 s budget (ha_available false forever). r1c: probe +
        parallel states under the same deadline -> the request succeeds, within the budget, and the breaker stays closed."""
        import time as _t
        self.slow_ha(0.6)
        with contextlib.redirect_stderr(io.StringIO()):
            t0 = _t.monotonic()
            d = dict(J.w_day({}, {}))
            el = _t.monotonic() - t0
        self.assertTrue(d["ha_available"], d.get("zmanim_source"))
        self.assertLess(el, J.REQUEST_BUDGET_S, el)
        self.assertLessEqual(J._down["until"], _t.monotonic())
        self.assertEqual(len([p for p in self.paths if p.startswith("/api/states/")]),
                         len([k for k in J.STATE_KEYS if J.entity_id(k)]))   # every entity fetched exactly once

    def test_r1d_deadline_short_negative_cache_never_the_breaker(self):
        """R1 + r1d N-a: a request that runs out of ITS budget (slow-but-alive HA) does NOT open the 60 s breaker, but its result is
        remembered for DEADLINE_CACHE_S (short) so the next requests do not pay 6 s + ~11 HA calls each; after that HA is retried."""
        import time as _t
        self.assertLessEqual(J.DEADLINE_CACHE_S, 15)
        self.assertLess(J.DEADLINE_CACHE_S, J.CACHE_FAIL_S)
        self.slow_ha(1.0)
        with mock.patch.object(J, "REQUEST_BUDGET_S", 0.8), mock.patch.object(J, "DEADLINE_CACHE_S", 0.6), \
                contextlib.redirect_stderr(io.StringIO()):
            d1 = dict(J.w_day({}, {}))
        self.assertFalse(d1["ha_available"])
        self.assertLessEqual(J._down["until"], _t.monotonic(), "a deadline opened the breaker")
        self.assertEqual(J._cache["ttl"], 0.6, "states: deadline not short-cached")
        self.assertTrue(J._cal_cache and all(v[3] == 0.6 for v in J._cal_cache.values() if not v[1]), "calendars: deadline not short-cached")
        self.delay = 0.0                                     # HA is fast again
        n = len(self.paths)
        with contextlib.redirect_stderr(io.StringIO()):
            d2 = dict(J.w_day({}, {}))                        # within the short cache: no HA call at all
        self.assertEqual(len(self.paths), n, "deadline result not cached: every request pays again")
        self.assertFalse(d2["ha_available"])
        _t.sleep(0.7)                                        # past DEADLINE_CACHE_S (far below the 60 s of a real failure)
        with contextlib.redirect_stderr(io.StringIO()):
            d3 = dict(J.w_day({}, {}))
            self.assertTrue(J.ha_values()[0], "states not retried after the short cache")
        self.assertTrue(d3["ha_available"], "deadline treated like the 60 s failure cache / breaker")

    def test_r1c_clipped_socket_timeout_is_deadline_full_timeout_is_not(self):
        self.slow_ha(1.0)
        with J.deadline(0.3):
            with self.assertRaises(J.HAUnavailable) as c:
                J._get("/api/states/x")
        self.assertEqual(str(c.exception), "deadline")
        with mock.patch.object(J, "TIMEOUT_S", 0.3):             # no deadline: HA itself too slow for the per-call timeout
            with self.assertRaises(J.HAUnavailable) as c:
                J._get("/api/states/x")
        self.assertNotEqual(str(c.exception), "deadline")

    def test_r1d_hanging_connect_clipped_is_deadline_unclipped_is_failure(self):
        """The N-b watchdog is armed only AFTER connect; a connect that hangs is classified by the clipped-socket-timeout rule alone."""
        import socket as _s
        import time as _t

        def hang(addr, timeout=None, *a, **k):
            _t.sleep(timeout or 0)
            raise TimeoutError("timed out")
        with mock.patch.object(_s, "create_connection", hang):
            with J.deadline(0.3):
                with self.assertRaises(J.HAUnavailable) as c:
                    J._get("/api/states/x")
            self.assertEqual(str(c.exception), "deadline")
            with mock.patch.object(J, "TIMEOUT_S", 0.3):
                with self.assertRaises(J.HAUnavailable) as c:
                    J._get("/api/states/x")
            self.assertNotEqual(str(c.exception), "deadline")         # a real transport failure (URLError) -> breaker

    def test_slow_calendars_after_ok_states_share_the_deadline(self):
        """States answer fast; each calendar call is slow but under TIMEOUT_S. Only the REQUEST deadline (w_day) bounds the sum:
        per-call deadlines alone would give n_calendars x delay."""
        import time as _t
        self.slow_ha(0.9, only="/api/calendars/")
        with mock.patch.object(J, "REQUEST_BUDGET_S", 1.0), contextlib.redirect_stderr(io.StringIO()):
            t0 = _t.monotonic()
            d = dict(J.w_day({}, {}))
            el = _t.monotonic() - t0
        self.assertGreaterEqual(len(self.paths), 1)
        self.assertLess(el, 1.4, el)
        self.assertTrue(d["hebrew_date"])

    def test_get_timeout_clipped_to_deadline(self):
        import time as _t
        self.slow_ha(3.0)
        with J.deadline(0.4):
            t0 = _t.monotonic()
            with self.assertRaises(J.HAUnavailable):
                J._get("/api/states/sensor.x")
            self.assertLess(_t.monotonic() - t0, 1.0)
            _t.sleep(0.45)
            with self.assertRaises(J.HAUnavailable) as cm:     # deadline already spent: no I/O at all
                J._get("/api/states/sensor.y")
            self.assertEqual(str(cm.exception), "deadline")
        self.assertNotIn("/api/states/sensor.y", self.paths)
        with J.deadline(5), J.deadline(0.2):                  # nesting can only shorten
            self.assertLess(J.remaining(), 0.25)
        self.assertIsNone(J.remaining())

    def test_lock_free_io_and_single_flight(self):
        import threading
        import time as _t
        self.slow_ha(0.3)
        res = {}
        lead = threading.Thread(target=lambda: res.setdefault("lead", J.ha_values()))
        lead.start()
        _t.sleep(0.15)                                        # the leader is now inside a slow HA call
        self.assertTrue(J._lock.acquire(timeout=0.1), "_lock held during network I/O")
        J._lock.release()
        with J.deadline(0.3):                                 # a follower with a short deadline: falls back, does not block
            t0 = _t.monotonic()
            ok, vals, _fa = J.ha_values()
            self.assertLess(_t.monotonic() - t0, 0.6)
        self.assertEqual((ok, vals), (False, {}))
        follow = threading.Thread(target=lambda: res.setdefault("follow", J.ha_values()))   # a patient follower gets the result
        follow.start()
        lead.join(10)
        follow.join(10)
        self.assertTrue(res["lead"][0])
        self.assertEqual(res["follow"][:2], res["lead"][:2])
        per_entity = [p for p in self.paths if p.startswith("/api/states/")]
        self.assertEqual(len(per_entity), len(set(per_entity)), "duplicate fetch: single-flight broken")
        self.assertEqual(J._inflight, {})

    def test_leader_failure_releases_followers(self):
        import threading
        boom = threading.Event()

        def bad():
            boom.wait(2)
            raise RuntimeError("bug")
        with mock.patch.object(J, "_fetch_states", side_effect=bad), mock.patch.object(J, "configured", return_value=True), \
                contextlib.redirect_stderr(io.StringIO()):
            res = []
            ts = [threading.Thread(target=lambda: res.append(J.ha_values())) for _ in range(4)]
            for t in ts:
                t.start()
            boom.set()
            for t in ts:
                t.join(5)
            self.assertFalse(any(t.is_alive() for t in ts))
        self.assertEqual([r[0] for r in res], [False] * 4)
        self.assertEqual(J._inflight, {})


if __name__ == "__main__":
    unittest.main()
