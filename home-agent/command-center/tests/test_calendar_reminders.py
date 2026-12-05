"""Phase A: read-only configured reminders in calendar_events (fake Google service, no network)."""
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("COMMAND_CENTER_TOKEN", "test")
import command_center  # noqa: E402
from command_center import config  # noqa: E402

gw = None
_MODULES = ("command_center.approvals", "command_center.google_workspace")
_saved = {}
ROOT = Path(__file__).resolve().parents[2]


def setUpModule():
    """Import google_workspace against a fake approvals module, then undo it all in
    tearDownModule so other test files (e.g. test_calendar_series_api, which binds its
    own fake approvals at import time) still get a fresh google_workspace."""
    global gw
    for name in _MODULES:
        attr = name.rsplit(".", 1)[1]
        _saved[name] = (sys.modules.get(name), getattr(command_center, attr, None))
        sys.modules.pop(name, None)
        if hasattr(command_center, attr):
            delattr(command_center, attr)
    fake_approvals = types.ModuleType("command_center.approvals")
    fake_approvals.create = lambda action, payload: "a" * 18
    fake_approvals.register_action = lambda *a: None
    sys.modules["command_center.approvals"] = fake_approvals
    command_center.approvals = fake_approvals
    from command_center import google_workspace
    gw = google_workspace


def tearDownModule():
    for name in _MODULES:
        attr = name.rsplit(".", 1)[1]
        module, attribute = _saved[name]
        sys.modules.pop(name, None)
        if hasattr(command_center, attr):
            delattr(command_center, attr)
        if module is not None:
            sys.modules[name] = module
        if attribute is not None:
            setattr(command_center, attr, attribute)


CAVEAT = "תזכורות של חשבון הבית בלבד, לא של החשבון הפרטי שלך"
# Byte-for-byte copy of config.GOOGLE_SCOPES at 300ec46 (Phase A must not change scopes).
SCOPES_300EC46 = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events.owned",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
]
OLD_EVENT_KEYS = {"event_id", "title", "start", "end", "location", "calendar", "calendar_id",
                  "primary", "series_id", "all_day"}
REMINDER_KEYS = {"source", "items", "for", "scope_note", "declined", "note"}


class Call:
    def __init__(self, value):
        self.value = value

    def execute(self):
        return self.value


class FakeCalendarList:
    def __init__(self, items):
        self.items = items

    def list(self, **kwargs):
        return Call({"items": self.items})

    def __getattr__(self, name):
        raise AssertionError(f"unexpected calendarList().{name} call")


class FakeEvents:
    def __init__(self, by_calendar):
        self.by_calendar, self.calls = by_calendar, []

    def list(self, calendarId, **kwargs):
        self.calls.append(calendarId)
        return Call(self.by_calendar.get(calendarId, {"items": []}))

    def __getattr__(self, name):  # any write would be a Phase B leak
        raise AssertionError(f"unexpected events().{name} call")


def ev(event_id, start="2026-11-01T08:00:00+02:00", **extra):
    key = "date" if len(start) == 10 else "dateTime"
    return dict({"id": event_id, "summary": event_id, "start": {key: start}, "end": {key: start}}, **extra)


HOME = "home@example.com"
HOME_PRIMARY = {"id": HOME, "summary": HOME, "primary": True, "accessRole": "owner",
                "defaultReminders": [{"method": "popup", "minutes": 30}, {"method": "email", "minutes": 1440}]}
HOME_SECONDARY = {"id": "abc@group.calendar.google.com", "summary": "בית", "accessRole": "owner",
                  "dataOwner": "HOME@example.com"}  # no defaultReminders; dataOwner case differs
BEN_GROUP = {"id": "xyz@group.calendar.google.com", "summary": "קבוצה של בן", "accessRole": "owner",
             "dataOwner": "ben.personal@example.com", "defaultReminders": [{"method": "popup", "minutes": 5}]}
NO_DATA_OWNER = {"id": "nod@group.calendar.google.com", "summary": "ללא בעלים", "accessRole": "owner"}
BEN_SHARED = {"id": "ben.personal@example.com", "summary": "בן", "accessRole": "owner",  # "manage sharing" grant
              "defaultReminders": [{"method": "popup", "minutes": 10}]}
READER = {"id": "holidays@group.v.calendar.google.com", "summary": "חגים", "accessRole": "reader"}
FREEBUSY = {"id": "fb@example.com", "summary": "פנוי/תפוס", "accessRole": "freeBusyReader"}


def fake_service(calendars, by_calendar):
    service = mock.Mock(spec=["calendarList", "events"])  # settings()/calendars() etc. don't exist
    service.calendarList.return_value = FakeCalendarList(calendars)
    service.events.return_value = FakeEvents(by_calendar)
    return service


class RemindersTests(unittest.TestCase):
    def patched(self, service):
        build = types.ModuleType("googleapiclient.discovery")
        build.build = lambda *a, **k: service
        return [mock.patch.dict(sys.modules, {"googleapiclient": types.ModuleType("googleapiclient"),
                                              "googleapiclient.discovery": build}),
                mock.patch.object(gw, "google_credentials", lambda: None)]

    def run_events(self, calendars, by_calendar, **kwargs):
        patches = self.patched(fake_service(calendars, by_calendar))
        for p in patches:
            p.start()
        try:
            return {e["event_id"]: e for e in gw.google_calendar_events(**kwargs)["events"]}
        finally:
            for p in reversed(patches):
                p.stop()

    def test_use_default_takes_calendar_defaults_sorted(self):
        out = self.run_events([HOME_PRIMARY], {HOME: {"items": [ev("a", reminders={"useDefault": True})]}})
        self.assertEqual(out["a"]["reminders"], {
            "source": "default", "for": "connected_account", "scope_note": None, "declined": False,
            "note": None,
            "items": [{"method": "popup", "minutes": 30}, {"method": "email", "minutes": 1440}]})

    def test_events_list_default_reminders_preferred(self):
        out = self.run_events([HOME_PRIMARY], {HOME: {
            "defaultReminders": [{"method": "popup", "minutes": 5}],
            "items": [ev("a", reminders={"useDefault": True})]}})
        self.assertEqual(out["a"]["reminders"]["items"], [{"method": "popup", "minutes": 5}])

    def test_events_list_empty_defaults_beat_calendar_list(self):
        out = self.run_events([HOME_PRIMARY], {HOME: {"defaultReminders": [],
                                                     "items": [ev("a", reminders={"useDefault": True})]}})
        self.assertEqual(out["a"]["reminders"]["source"], "none")
        self.assertEqual(out["a"]["reminders"]["items"], [])

    def test_custom_overrides(self):
        out = self.run_events([HOME_PRIMARY], {HOME: {"items": [ev("a", reminders={
            "useDefault": False, "overrides": [{"method": "email", "minutes": 60},
                                               {"method": "popup", "minutes": 0}]})]}})
        r = out["a"]["reminders"]
        self.assertEqual(r["source"], "custom")
        self.assertEqual(r["items"], [{"method": "popup", "minutes": 0}, {"method": "email", "minutes": 60}])
        self.assertIsNone(r["note"])

    def test_none_when_use_default_false_without_overrides(self):
        out = self.run_events([HOME_PRIMARY], {HOME: {"items": [
            ev("a", reminders={"useDefault": False}),
            ev("b", reminders={"useDefault": False, "overrides": []})]}})
        for key in ("a", "b"):
            self.assertEqual(out[key]["reminders"]["source"], "none")
            self.assertEqual(out[key]["reminders"]["items"], [])

    def test_missing_reminders_key_on_visible_event_means_default(self):
        out = self.run_events([HOME_PRIMARY], {HOME: {"items": [ev("a")]}})
        self.assertEqual(out["a"]["reminders"]["source"], "default")
        self.assertEqual(len(out["a"]["reminders"]["items"]), 2)

    def test_calendar_without_default_reminders(self):
        out = self.run_events([HOME_PRIMARY, HOME_SECONDARY], {HOME_SECONDARY["id"]: {"items": [
            ev("a", reminders={"useDefault": True}), ev("b")]}})
        for key in ("a", "b"):
            self.assertEqual(out[key]["reminders"]["source"], "none")
            self.assertEqual(out[key]["reminders"]["items"], [])

    def test_data_owner_match_is_owned_no_caveat(self):
        out = self.run_events([HOME_PRIMARY, HOME_SECONDARY], {HOME_SECONDARY["id"]: {"items": [ev("a")]}})
        self.assertIsNone(out["a"]["reminders"]["scope_note"])

    def test_data_owner_mismatch_gets_caveat_despite_owner_role(self):
        out = self.run_events([HOME_PRIMARY, BEN_GROUP], {BEN_GROUP["id"]: {"items": [ev("a")]}})
        self.assertEqual(out["a"]["reminders"]["scope_note"], CAVEAT)
        self.assertEqual(out["a"]["reminders"]["items"], [{"method": "popup", "minutes": 5}])

    def test_data_owner_missing_gets_caveat(self):
        out = self.run_events([HOME_PRIMARY, NO_DATA_OWNER], {NO_DATA_OWNER["id"]: {"items": [ev("a")]}})
        self.assertEqual(out["a"]["reminders"]["scope_note"], CAVEAT)

    def test_no_primary_in_list_means_nothing_owned_by_data_owner(self):
        out = self.run_events([HOME_SECONDARY], {HOME_SECONDARY["id"]: {"items": [ev("a")]}})
        self.assertEqual(out["a"]["reminders"]["scope_note"], CAVEAT)

    def test_shared_calendar_gets_caveat_even_with_owner_role(self):
        out = self.run_events([HOME_PRIMARY, BEN_SHARED, READER], {
            BEN_SHARED["id"]: {"items": [ev("סיבוס", reminders={"useDefault": True})]},
            READER["id"]: {"items": [ev("חג", reminders={"useDefault": False, "overrides": [
                {"method": "popup", "minutes": 15}]})]}})
        for key in ("סיבוס", "חג"):
            r = out[key]["reminders"]
            self.assertEqual(r["for"], "connected_account")
            self.assertEqual(r["scope_note"], CAVEAT)
            self.assertFalse(out[key]["primary"])
        self.assertEqual(out["סיבוס"]["reminders"]["items"], [{"method": "popup", "minutes": 10}])

    def test_primary_owned_has_no_caveat(self):
        out = self.run_events([HOME_PRIMARY], {HOME: {"items": [ev("a")]}})
        self.assertTrue(out["a"]["primary"])
        self.assertIsNone(out["a"]["reminders"]["scope_note"])

    def test_private_event_without_reminders_is_unknown(self):
        hidden = {"id": "p1", "start": {"dateTime": "2026-11-01T08:00:00+02:00"},
                  "end": {"dateTime": "2026-11-01T09:00:00+02:00"}, "visibility": "private"}
        out = self.run_events([HOME_PRIMARY, READER], {READER["id"]: {"items": [hidden]}})
        r = out["p1"]["reminders"]
        self.assertEqual((r["source"], r["items"]), ("unknown", []))
        self.assertEqual(r["note"], gw.REMINDER_UNKNOWN_NOTE)

    # n1: each _details_hidden condition alone (the other two absent) must yield "unknown".
    def test_private_event_with_title_is_unknown(self):
        private = ev("שם גלוי", visibility="private")  # has a summary; reader access; only visibility trips
        out = self.run_events([HOME_PRIMARY, READER], {READER["id"]: {"items": [private]}})
        self.assertEqual(out["שם גלוי"]["reminders"]["source"], "unknown")
        self.assertEqual(out["שם גלוי"]["reminders"]["items"], [])

    def test_untitled_event_on_owned_calendar_without_reminders_is_unknown(self):
        untitled = {"id": "u1", "start": {"dateTime": "2026-11-01T08:00:00+02:00"},
                    "end": {"dateTime": "2026-11-01T09:00:00+02:00"}}  # no summary, no visibility, owner access
        out = self.run_events([HOME_PRIMARY], {HOME: {"items": [untitled]}})
        self.assertEqual(out["u1"]["title"], "(untitled)")
        self.assertEqual(out["u1"]["reminders"]["source"], "unknown")
        self.assertIsNone(out["u1"]["reminders"]["scope_note"])

    def test_untitled_event_with_reminders_is_not_unknown(self):
        untitled = {"id": "u2", "start": {"dateTime": "2026-11-01T08:00:00+02:00"},
                    "end": {"dateTime": "2026-11-01T09:00:00+02:00"}, "reminders": {"useDefault": True}}
        out = self.run_events([HOME_PRIMARY], {HOME: {"items": [untitled]}})
        self.assertEqual(out["u2"]["reminders"]["source"], "default")

    def test_free_busy_calendar_is_unknown(self):
        out = self.run_events([HOME_PRIMARY, FREEBUSY], {FREEBUSY["id"]: {"items": [ev("busy")]}})
        self.assertEqual(out["busy"]["reminders"]["source"], "unknown")
        self.assertEqual(out["busy"]["reminders"]["items"], [])

    def test_events_list_access_role_wins(self):
        out = self.run_events([HOME_PRIMARY, READER], {READER["id"]: {"accessRole": "freeBusyReader",
                                                                       "items": [ev("x")]}})
        self.assertEqual(out["x"]["reminders"]["source"], "unknown")

    def test_all_day_default_end_to_end_never_timed_defaults(self):
        out = self.run_events([HOME_PRIMARY], {HOME: {"items": [
            ev("d", start="2026-11-02", reminders={"useDefault": True}), ev("d2", start="2026-11-03")]}})
        for key in ("d", "d2"):
            r = out[key]["reminders"]
            self.assertTrue(out[key]["all_day"])
            self.assertEqual((r["source"], r["items"]), ("default_all_day_unknown", []))
            self.assertEqual(r["note"], gw.REMINDER_ALL_DAY_NOTE)

    def test_all_day_custom_kept_with_midnight_note(self):
        out = self.run_events([HOME_PRIMARY], {HOME: {"items": [ev("d", start="2026-11-02", reminders={
            "useDefault": False, "overrides": [{"method": "popup", "minutes": 900}]})]}})
        r = out["d"]["reminders"]
        self.assertEqual(r["source"], "custom")
        self.assertEqual(r["items"], [{"method": "popup", "minutes": 900}])
        self.assertEqual(r["note"], gw.REMINDER_ALL_DAY_CUSTOM_NOTE)

    def test_declined_flagged(self):
        attendees = [{"email": "x@example.com", "responseStatus": "accepted"},
                     {"email": HOME, "self": True, "responseStatus": "declined"}]
        out = self.run_events([HOME_PRIMARY], {HOME: {"items": [
            ev("no", attendees=attendees),
            ev("yes", attendees=[{"email": HOME, "self": True, "responseStatus": "accepted"}]),
            # n2: ANOTHER attendee declined while the home account (self) accepted -> not declined
            ev("other", attendees=[{"email": "x@example.com", "responseStatus": "declined"},
                                   {"email": HOME, "self": True, "responseStatus": "accepted"}])]}})
        self.assertTrue(out["no"]["reminders"]["declined"])
        self.assertEqual(out["no"]["reminders"]["note"], gw.REMINDER_DECLINED_NOTE)
        self.assertFalse(out["yes"]["reminders"]["declined"])
        self.assertIsNone(out["yes"]["reminders"]["note"])
        self.assertFalse(out["other"]["reminders"]["declined"])
        self.assertIsNone(out["other"]["reminders"]["note"])

    def test_recurring_instance_with_own_override(self):
        out = self.run_events([HOME_PRIMARY], {HOME: {"items": [
            ev("s_1", recurringEventId="s", reminders={"useDefault": True}),
            ev("s_2", start="2026-11-08T08:00:00+02:00", recurringEventId="s",
               reminders={"useDefault": False, "overrides": [{"method": "popup", "minutes": 120}]})]}})
        self.assertEqual(out["s_1"]["reminders"]["source"], "default")
        self.assertEqual(out["s_2"]["reminders"]["items"], [{"method": "popup", "minutes": 120}])

    def test_invalid_items_dropped_and_capped_at_five(self):
        overrides = [{"method": "sms", "minutes": 5}, {"method": "popup", "minutes": -1},
                     {"method": "popup", "minutes": 40321}, {"method": "popup", "minutes": "10"},
                     {"method": "popup", "minutes": True}] + [
                    {"method": "popup", "minutes": m} for m in (1, 2, 3, 4, 5, 6)]
        r = gw._effective_reminders({"summary": "x", "reminders": {"useDefault": False, "overrides": overrides}}, [])
        self.assertEqual([i["minutes"] for i in r["items"]], [1, 2, 3, 4, 5])

    def test_existing_event_fields_unchanged(self):
        out = self.run_events([HOME_PRIMARY], {HOME: {"items": [ev("a", location="בית", recurringEventId="s1")]}})
        self.assertEqual(set(out["a"]) - {"reminders"}, OLD_EVENT_KEYS)
        self.assertEqual(set(out["a"]["reminders"]), REMINDER_KEYS)
        self.assertEqual(out["a"]["series_id"], "s1")
        self.assertEqual(out["a"]["calendar"], HOME)

    def test_public_calendar_list_shape_unchanged(self):
        patches = self.patched(fake_service([HOME_PRIMARY, BEN_SHARED], {}))
        for p in patches:
            p.start()
        try:
            cals = gw.google_calendars()["calendars"]
        finally:
            for p in reversed(patches):
                p.stop()
        self.assertEqual([set(c) for c in cals], [{"id", "name", "primary", "access_role"}] * 2)

    def test_caveat_is_one_constant(self):
        self.assertEqual(gw.REMINDER_SCOPE_NOTE, CAVEAT)
        source = (ROOT / "command-center" / "command_center" / "google_workspace.py").read_text(encoding="utf-8")
        self.assertEqual(source.count(CAVEAT), 1)

    def test_scopes_identical_to_300ec46(self):
        self.assertEqual(config.GOOGLE_SCOPES, SCOPES_300EC46)
        self.assertEqual(gw.AUTH_PROFILES["workspace"][0], SCOPES_300EC46)
        self.assertEqual(config.GOOGLE_TASKS_SCOPES, ["https://www.googleapis.com/auth/tasks"])


class SoulSnippet(unittest.TestCase):
    def test_snippet_and_soul_in_either_state(self):
        text = (ROOT / "docs" / "SOUL_CALENDAR_REMINDERS_SNIPPET.md").read_text(encoding="utf-8")
        body = "\n".join(l for l in text.splitlines() if not l.startswith("#")).strip("\n")
        self.assertTrue(body.startswith("- Reminders: answer from each event's `reminders`"))
        for needle in ("`scope_note`", "`note`", "never invent", "default_all_day_unknown", "read-only",
                       "Never claim they are Ben's personal or phone reminders"):
            self.assertIn(needle, body)
        # hermes/SOUL.md is pasted by hand at deploy time and stays dirty on the NUC, so it may be in either
        # state: before the paste (no reminders bullet at all) or after it (the snippet body). Exactly one.
        soul = (ROOT / "hermes" / "SOUL.md").read_text(encoding="utf-8")
        pre = "- Reminders:" not in soul and "`scope_note`" not in soul
        post = body in soul
        self.assertNotEqual(pre, post, "SOUL.md must be either pre-paste or contain the snippet body exactly")
        if post:
            self.assertLess(soul.index("Never write to a shared calendar"), soul.index(body))
            self.assertLess(soul.index(body), soul.index("- Repeating events are ONE"))


if __name__ == "__main__":
    unittest.main()
