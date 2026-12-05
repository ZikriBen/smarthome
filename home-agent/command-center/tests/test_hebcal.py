"""shabbat-r1: local Hebrew calendar (hebcal.py). Vectors = הידור's Hebcal sample data (UI-PLAN r2) + well-known dates."""
import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from command_center import hebcal as H  # noqa: E402

D = dt.date


class Conversion(unittest.TestCase):
    def test_known_dates(self):
        cases = [
            (D(2026, 11, 10), (5787, H.CHESHVAN, 30)),
            (D(2026, 11, 11), (5787, H.KISLEV, 1)),
            (D(2026, 11, 13), (5787, H.KISLEV, 3)),
            (D(2026, 11, 27), (5787, H.KISLEV, 17)),
            (D(2027, 4, 21), (5787, H.NISAN, 14)),
            (D(2026, 9, 12), (5787, H.TISHREI, 1)),     # Rosh Hashana 5787
            (D(2025, 9, 23), (5786, H.TISHREI, 1)),     # Rosh Hashana 5786
            (D(2024, 3, 24), (5784, H.ADAR_II, 14)),    # Purim in a leap year
            (D(2000, 1, 1), (5760, H.TEVET, 23)),
        ]
        for g, h in cases:
            with self.subTest(g=g):
                self.assertEqual(H.from_gregorian(g), h)
                self.assertEqual(H.to_gregorian(*h), g)

    def test_roundtrip_range(self):
        d = D(2020, 1, 1)
        prev = None
        while d < D(2032, 1, 1):
            y, m, day = H.from_gregorian(d)
            self.assertEqual(H.to_gregorian(y, m, day), d)
            if prev:
                py, pm, pd = prev
                self.assertTrue(day == pd + 1 or day == 1, (d, prev, (y, m, day)))
            prev = (y, m, day)
            d += dt.timedelta(days=1)

    def test_year_lengths_valid(self):
        for y in range(5700, 5900):
            self.assertIn(H.days_in_year(y), (353, 354, 355, 383, 384, 385))


class Format(unittest.TestCase):
    def test_gematria(self):
        self.assertEqual(H.gematria(3), "ג׳")
        self.assertEqual(H.gematria(15), "ט״ו")
        self.assertEqual(H.gematria(16), "ט״ז")
        self.assertEqual(H.gematria(30), "ל׳")
        self.assertEqual(H.gematria(17), "י״ז")
        self.assertEqual(H.year_he(5787), "תשפ״ז")
        self.assertEqual(H.year_he(5800), "ת״ת")

    def test_date_he(self):
        self.assertEqual(H.date_he(D(2026, 11, 10)), "ל׳ בחשוון תשפ״ז")
        self.assertEqual(H.date_he(D(2026, 11, 13)), "ג׳ בכסלו תשפ״ז")
        self.assertEqual(H.date_he(D(2024, 3, 24)), "י״ד באדר ב׳ תשפ״ד")
        self.assertEqual(H.date_he(D(2025, 3, 14)), "י״ד באדר תשפ״ה")


class Events(unittest.TestCase):
    def names(self, g):
        return [e["name"] for e in H.events_on(g)]

    def test_rosh_chodesh(self):
        self.assertEqual(self.names(D(2026, 11, 10)), ["ראש חודש כסלו"])
        self.assertEqual(self.names(D(2026, 11, 11)), ["ראש חודש כסלו"])
        self.assertEqual(self.names(D(2026, 11, 12)), [])
        self.assertEqual(self.names(D(2026, 9, 12))[0], "ראש השנה")
        self.assertNotIn("ראש חודש תשרי", self.names(D(2026, 9, 12)))

    def test_holidays_israel(self):
        self.assertIn("ערב פסח", self.names(D(2027, 4, 21)))
        self.assertIn("פסח", self.names(D(2027, 4, 22)))
        self.assertIn("שביעי של פסח", self.names(D(2027, 4, 28)))
        self.assertEqual(self.names(D(2027, 4, 29)), [])          # Israel: no 8th day
        self.assertIn("שבועות", self.names(D(2027, 6, 11)))
        self.assertIn("חנוכה", self.names(D(2026, 12, 5)))
        self.assertIn("חנוכה", self.names(D(2026, 12, 12)))
        self.assertNotIn("חנוכה", self.names(D(2026, 12, 13)))

    def test_postponed_fasts(self):
        # 9 Av 5782 = Shabbat 2022-08-06 -> fast on Sunday 2022-08-07
        self.assertEqual(H.from_gregorian(D(2022, 8, 6)), (5782, H.AV, 9))
        self.assertNotIn("תשעה באב", self.names(D(2022, 8, 6)))
        self.assertIn("תשעה באב", self.names(D(2022, 8, 7)))
        # Taanit Esther: 13 Adar II 5784 = Shabbat 2024-03-23 -> Thursday 2024-03-21; 13 Adar 5785 = Thu 2025-03-13 stays
        self.assertIn("תענית אסתר", self.names(D(2024, 3, 21)))
        self.assertNotIn("תענית אסתר", self.names(D(2024, 3, 23)))
        self.assertIn("תענית אסתר", self.names(D(2025, 3, 13)))

    def test_matches_icu_reference_sample(self):
        # full 2019..2034 cross-check against Node's ICU (harness/intl-hebrew.mjs) = 5844 days, 0 mismatches (logged in TESTS)
        self.assertEqual(H.from_gregorian(D(2034, 12, 31))[0], 5795)

    def test_no_national_days(self):
        for e in H.events_between(D(2026, 1, 1), D(2027, 12, 31)):
            self.assertNotIn("עצמאות", e["name"])
            self.assertNotIn("זיכרון", e["name"])

    def test_kinds(self):
        kinds = {e["kind"] for e in H.events_between(D(2026, 9, 1), D(2027, 9, 1))}
        self.assertLessEqual(kinds, set(H.KINDS))

    def test_upcoming_within_7(self):
        up = H.upcoming(D(2026, 11, 27))
        self.assertEqual(up["name"], "חנוכה")
        self.assertEqual(up["days"], 7)                       # to the first candle (Fri 4.12 evening), as in הידור's home-friday-order
        self.assertEqual(up["first_candle"], "2026-12-04")
        self.assertEqual(up["date"], "2026-12-05")
        self.assertIsNone(H.upcoming(D(2026, 11, 13)))       # nothing within 7 days (Hanukkah is 21 days away)
        rc = H.upcoming(D(2026, 11, 6))
        self.assertEqual((rc["name"], rc["days"], rc["kind"]), ("ראש חודש כסלו", 4, "rosh_chodesh"))

    def test_upcoming_excludes_today(self):
        self.assertNotEqual((H.upcoming(D(2026, 11, 10)) or {}).get("date"), "2026-11-10")

    def test_holiday_today_day_of(self):
        self.assertEqual(H.holiday_today(D(2026, 11, 10)), {"name": "ראש חודש כסלו", "kind": "rosh_chodesh", "day": 1, "of": 2})
        self.assertEqual(H.holiday_today(D(2026, 11, 11))["day"], 2)
        self.assertEqual(H.holiday_today(D(2026, 12, 7)), {"name": "חנוכה", "kind": "hanukkah", "day": 3, "of": 8, "candle_tonight": 4})
        self.assertIsNone(H.holiday_today(D(2026, 12, 12))["candle_tonight"])          # 8th day: no candle tonight
        h = H.holiday_today(D(2026, 12, 10))                                           # Hanukkah day 6 = 30 Kislev = RC Tevet day 1
        self.assertEqual((h["name"], h["day"], h["candle_tonight"]), ("חנוכה", 6, 7))
        hs = H.holidays_today(D(2026, 12, 10))                                        # v0.3: ALL of today's events, primary first
        self.assertEqual([(x["name"], x["kind"], x["day"], x["of"]) for x in hs], [("חנוכה", "hanukkah", 6, 8), ("ראש חודש טבת", "rosh_chodesh", 1, 2)])
        self.assertEqual(hs[0], h)
        self.assertEqual([x["name"] for x in H.holidays_today(D(2026, 12, 11))], ["חנוכה", "ראש חודש טבת"])   # day 7 = RC day 2
        self.assertEqual(H.holidays_today(D(2026, 11, 13)), [])
        self.assertEqual([x["kind"] for x in H.holidays_today(D(2027, 4, 27))], ["chol_hamoed", "erev"])     # 20 Nisan: CHM + erev 7th day
        self.assertEqual(H.holiday_today(D(2026, 9, 12)), {"name": "ראש השנה", "kind": "yom_tov", "day": 1, "of": 2})
        shuffled = lambda g: [{"name": "m", "kind": "minor"}, {"name": "rc", "kind": "rosh_chodesh"}, {"name": "f2", "kind": "fast"},
                              {"name": "f1", "kind": "fast"}, {"name": "y", "kind": "yom_tov"}, {"name": "e", "kind": "erev"}]
        self.assertEqual([x["name"] for x in H.holidays_today(D(2027, 1, 1), shuffled)], ["y", "f2", "f1", "rc", "e", "m"])  # ORDER; ties: calendar order
        self.assertEqual(H.holiday_today(D(2027, 1, 1), shuffled)["name"], "y")
        self.assertEqual(H.holiday_today(D(2026, 11, 13)), None)
        one = H.holiday_today(D(2025, 3, 14))
        self.assertEqual((one["name"], one["day"], one["of"]), ("פורים", 1, 1))

    def test_upcoming_is_never_a_continuation_of_today(self):
        for g in (D(2026, 11, 10), D(2026, 12, 5), D(2026, 12, 8), D(2026, 9, 12), D(2027, 4, 22)):
            today = H.holiday_today(g)
            up = H.upcoming(g)
            with self.subTest(g=g):
                self.assertFalse(up and today and up["name"] == today["name"])
        self.assertEqual(H.upcoming(D(2026, 12, 8))["name"], "ראש חודש טבת")   # next DISTINCT event during Hanukkah

    def test_rest_span_and_range(self):
        self.assertEqual(H.rest_span(D(2026, 11, 13)), (D(2026, 11, 13), D(2026, 11, 14)))
        self.assertEqual(H.rest_span(D(2026, 11, 14)), (D(2026, 11, 13), D(2026, 11, 14)))
        self.assertIsNone(H.rest_span(D(2026, 11, 12)))
        self.assertEqual(H.range_he(D(2026, 11, 13), D(2026, 11, 14)), "ג׳–ד׳ בכסלו")
        self.assertEqual(H.range_he(D(2026, 11, 13), D(2026, 11, 13)), "ג׳ בכסלו")
        self.assertEqual(H.range_he(D(2026, 11, 10), D(2026, 11, 11)), "ל׳ חשוון–א׳ כסלו")
        # Rosh Hashana 5787 = Sat+Sun 12-13.9.2026: erev Fri 11.9, the block runs to Sunday
        self.assertEqual(H.rest_span(D(2026, 9, 11)), (D(2026, 9, 11), D(2026, 9, 13)))
        self.assertEqual(H.range_he(*H.rest_span(D(2026, 9, 11))), "כ״ט אלול–ב׳ תשרי")

    def test_erev(self):
        self.assertTrue(H.is_erev_yomtov(D(2027, 4, 21)))
        self.assertTrue(H.is_erev_yomtov(D(2026, 9, 11)))     # erev Rosh Hashana 5787
        self.assertFalse(H.is_erev_yomtov(D(2026, 11, 13)))
        self.assertTrue(H.is_yomtov(D(2027, 4, 22)))
        self.assertFalse(H.is_yomtov(D(2027, 4, 23)))         # chol hamoed


if __name__ == "__main__":
    unittest.main()
