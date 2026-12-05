"""hrr3-cal: the monthly Cal coverage check (CC side) over the real CC HTTP handler, the real approvals table (fake
in-memory database), the real cal.propose_sync / execute_sync / guards and the real cal_archive.plan_gaps.

Offline: no Cal, no network beyond 127.0.0.1 (asserted). Fake card suffixes, fake rows and fake amounts only; the archive
and spool are temp dirs. Hapoalim's own reminder is covered by test_hapoalim_reminder.py (unchanged) and re-checked here
to be untouched by this module.
"""
import hashlib
import http.client
import json
import re
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import shopping_helpers  # noqa: F401,E402  (fake database for importing api)
import command_center  # noqa: E402
from command_center.database import connection  # noqa: E402

REAL = ("approvals", "card_accounts", "cal_archive", "cal", "hapoalim_archive", "hapoalim", "cal_reminder", "api")
api = approvals = cal = cr = arch = hapoalim = None
_saved = {}


def _use_real_modules():
    global api, approvals, cal, cr, arch, hapoalim
    import importlib
    for n in REAL:
        full = "command_center." + n
        _saved[n] = (sys.modules.pop(full, None), getattr(command_center, n, None))
    mods = {n: importlib.import_module("command_center." + n) for n in REAL}
    api, approvals, cal, cr, arch, hapoalim = (mods["api"], mods["approvals"], mods["cal"], mods["cal_reminder"],
                                               mods["cal_archive"], mods["hapoalim"])


def _restore_modules():
    for n in REAL:
        full = "command_center." + n
        mod, attr = _saved.pop(n, (None, None))
        sys.modules.pop(full, None)
        if mod is not None:
            sys.modules[full] = mod
        if attr is not None:
            setattr(command_center, n, attr)
        elif hasattr(command_center, n):
            delattr(command_center, n)


CB = "cb-" + "k" * 30
CARD_A, CARD_B = "1357", "2468"     # fake suffixes (never a real card)
SECRET_DESC = "ZZ-FAKE-CAL-MERCHANT"
SECRET_AMOUNT = "-777.31"
TZ = ZoneInfo("Asia/Jerusalem")
_real_connect = socket.socket.connect
NET = []


def _guard_connect(self, address):
    host = address[0] if isinstance(address, tuple) else str(address)
    if host not in ("127.0.0.1", "::1", "localhost"):
        NET.append(host)
        raise OSError("network disabled in tests")
    return _real_connect(self, address)


def il_ts(ym, day, hour=10):
    return datetime(int(ym[:4]), int(ym[5:7]), day, hour, 0, tzinfo=TZ).timestamp()


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _use_real_modules()
        cal.register_actions()
        hapoalim.register_actions()
        cls.p_net = mock.patch.object(socket.socket, "connect", _guard_connect)
        cls.p_net.start()
        cls.p_cb = mock.patch.object(api, "CALLBACK_TOKEN", CB)
        cls.p_cb.start()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), api.API)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown(); cls.srv.server_close()
        cls.p_cb.stop(); cls.p_net.stop()
        _restore_modules()
        assert not NET, NET

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.spool, self.archive = root / "cal-spool", root / "cal-archive"
        self.hspool, self.hout, self.harchive = root / "h-spool", root / "h-out", root / "h-archive"
        for d in (self.spool, self.archive, self.hspool, self.hout, self.harchive):
            d.mkdir()
        self.state = root / "data" / "cal-reminder.json"
        self.ym = cal._today()[:7]                      # the real Israel month (approvals / spool use real time)
        self.now = il_ts(self.ym, 12)                   # the calendar clock: the 12th of this month, 10:00 IL
        self.patches = [mock.patch.object(cal, "SPOOL_DIR", self.spool), mock.patch.object(cal, "ARCHIVE_DIR", self.archive),
                        mock.patch.object(hapoalim, "SPOOL_DIR", self.hspool), mock.patch.object(hapoalim, "OUT_DIR", self.hout),
                        mock.patch.object(hapoalim, "ARCHIVE_DIR", self.harchive),
                        mock.patch.object(cr, "STATE_PATH", self.state), mock.patch.object(cr, "_clock", lambda: self.now)]
        for p in self.patches:
            p.start()
        connection.execute("DELETE FROM approvals")
        connection.commit()
        self.registry(["cal-main", "cal-2"])

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    # ---- fixtures
    def registry(self, ids, **over):
        accts = []
        for i in ids:
            e = {"id": i, "provider": "cal", "label": "כאל 2" if i == "cal-2" else "Cal", "enabled": True,
                 "max_runs_per_day": 2}
            e.update(over.get(i, {}))
            accts.append(e)
            (self.spool / "accounts" / i).mkdir(parents=True, exist_ok=True)
        (self.spool / "accounts.json").write_text(json.dumps({"version": 1, "default": "cal-main", "accounts": accts}))

    def cover(self, account, months, cards=(CARD_A,), final=True, complete=True):
        d = self.archive / "cards" / account
        d.mkdir(parents=True, exist_ok=True)
        cov = {"version": 1, "site": "cal", "cards_seen": list(cards), "cards": {}}
        for c in cards:
            cov["cards"][c] = {"months": {m: {"complete": complete, "final": final, "rows": 1, "last_sync": self.now}
                                          for m in months}}
            for m in months:   # a month file with a fake row: its content must never leave Command Center
                (d / f"cal-card-{c}-{m}.csv").write_text(
                    ",".join(arch.CSV_FIELDS) + "\n" + f"{m},{m}-03,{m}-10,{SECRET_DESC},{SECRET_AMOUNT}"
                    + "," * (len(arch.CSV_FIELDS) - 5) + "\n", encoding="utf-8")
        (d / "_coverage.json").write_text(json.dumps(cov), encoding="utf-8")
        return d

    def closed(self):
        return cr.closed_months(self.ym, arch, self.now)

    def call(self, body, cb=CB, auth=None, path=None):
        path = cr.PATH if path is None else path
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        h = {"Content-Type": "application/json"}
        if cb:
            h["X-Command-Center-Callback"] = cb
        if auth:
            h["Authorization"] = "Bearer " + auth
        c.request("POST", path, body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse(); raw = r.read(); c.close()
        # the random hex approval_id may contain any 4 digits by chance (~1 in 50): blank it before the leak checks
        seen = re.sub(rb'"approval_id": "[0-9a-f]*"', b'"approval_id": ""', raw)
        self.assertNotIn(SECRET_DESC.encode(), seen)
        self.assertNotIn(SECRET_AMOUNT.encode(), seen)
        for card in (CARD_A, CARD_B):
            self.assertNotIn(card.encode(), seen)
        return r.status, json.loads(raw or b"{}")

    def check(self):
        code, out = self.call({"month": self.ym})
        self.assertEqual(code, 200)
        return out

    def cards(self):
        rows = connection.execute("SELECT id,status,payload FROM approvals WHERE action='card_sync' ORDER BY created").fetchall()
        return [(r[0], r[1], json.loads(r[2])) for r in rows]

    def approve(self, ident):
        out = approvals.decide(ident, "approve", via="button", actor="Ben")
        self.assertEqual(out["status"], "executed")
        return json.loads((self.spool / "request.json").read_text())

    def finish_run(self, account, status="OK", stop=False):
        """The host runner's part, faked: request.json is gone, last-status.json written (as cal-runner does)."""
        req = self.spool / "request.json"
        if req.exists():
            req.unlink()
        body = {"status": status, "account": account, "finishedAt": time.time(), "stopForToday": stop}
        (self.spool / "accounts" / account / "last-status.json").write_text(json.dumps(body))

    def provider_stop(self, who="cal-2"):
        p = self.spool / "providers" / "cal"
        p.mkdir(parents=True, exist_ok=True)
        (p / "stop-today.json").write_text(json.dumps({"date": cal._today(), "reason": "CAL_BLOCKED", "triggered_by": who,
                                                        "at": time.time()}))


class Windows(Base):
    def test_by_purchase_window_and_closed_statements(self):
        pf, pt, bf, bt = cr.windows("2026-11")
        self.assertEqual((pf, pt), ("2026-08", "2026-10"))          # 3 full purchase months
        self.assertEqual((bf, bt), ("2026-08", "2026-12"))          # billed P .. P+2, capped at the next statement
        # on the 11th 10:00 the statement of 2026-10 can be final (Oct 31 + 10 days < Nov 11); open ones never
        self.assertEqual(cr.closed_months("2026-11", arch, il_ts("2026-11", 11)), ["2026-08", "2026-09", "2026-10"])
        self.assertEqual(cr.closed_months("2026-11", arch, il_ts("2026-11", 10, 23)), ["2026-08", "2026-09"])
        self.assertEqual(cr.windows("2027-01")[3], "2027-02")
        self.assertEqual(cr.windows("2027-01")[:2], ("2026-10", "2026-12"))

    def test_bad_month_and_mismatch_and_not_due(self):
        self.assertEqual(self.call({"month": "0000-00"})[1]["status"], "bad_request")
        self.assertEqual(self.call({"month": cr._month_add(self.ym, -1)})[1]["status"], "month_mismatch")
        self.now = il_ts(self.ym, 10, 23)
        self.cover("cal-main", [])
        out = self.check()
        self.assertEqual(out["status"], "not_due")
        self.assertEqual(self.cards(), [])
        self.assertFalse(self.state.exists())

    def test_auth(self):
        self.assertEqual(self.call({"month": self.ym}, cb="")[0], 401)
        self.assertEqual(self.call({"month": self.ym}, cb="cb-wrong")[0], 401)
        self.assertEqual(self.call({"month": "0000-00"}, cb="")[0], 401)


class Sequencing(Base):
    def test_all_covered_no_card(self):
        self.cover("cal-main", self.closed())
        self.cover("cal-2", self.closed(), cards=(CARD_B,))
        out = self.check()
        self.assertEqual(out["status"], "done")
        self.assertEqual(out["accounts"], {"cal-main": "covered", "cal-2": "covered"})
        self.assertEqual(self.cards(), [])
        self.assertEqual(self.check()["status"], "already_done")
        self.assertEqual(oct(self.state.stat().st_mode & 0o777), "0o600")

    def test_open_statements_alone_never_trigger(self):
        closed = self.closed()
        self.cover("cal-main", closed)       # the open statements (cur, cur+1) are not final and have no files
        self.cover("cal-2", closed, cards=(CARD_B,))
        self.assertEqual(self.check()["status"], "done")
        self.assertEqual(self.cards(), [])

    def test_not_final_closed_month_is_a_gap(self):
        closed = self.closed()
        d = self.cover("cal-main", closed)
        cov = json.loads((d / "_coverage.json").read_text())
        cov["cards"][CARD_A]["months"][closed[-1]]["final"] = False      # fetched before end + REPULL_DAYS
        (d / "_coverage.json").write_text(json.dumps(cov))
        out = self.check()
        self.assertEqual((out["status"], out["account"], out["missing"]), ("card", "cal-main", [closed[-1]]))

    def test_cal_main_first_then_cal_2_only_after_the_run_finished(self):
        closed = self.closed()
        self.cover("cal-main", closed[:-1])
        self.cover("cal-2", closed[:1], cards=(CARD_B,))
        out = self.check()
        self.assertEqual((out["status"], out["account"]), ("card", "cal-main"))
        self.assertEqual(out["missing"], [closed[-1]])
        self.assertEqual(out["next_accounts"], ["cal-2"])
        self.assertEqual((out["fetch_from"], out["fetch_to"]), (closed[-1], cr._month_add(self.ym, 1)))
        cards = self.cards()
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0][2]["account"], "cal-main")
        # the card is the EXISTING card_sync card (same action/payload as Ben's own request)
        self.assertEqual(cards[0][2]["actions"], [{"name": "card_transactions", "from_month": closed[-1],
                                                    "to_month": cr._month_add(self.ym, 1)}])
        # a re-check while it is pending: the same card, nothing new
        again = self.check()
        self.assertEqual((again["status"], again["approval_id"]), ("card", out["approval_id"]))
        self.assertEqual(len(self.cards()), 1)
        # approved: request.json for cal-main; while it is queued / running, cal-2 must NOT get a card
        req = self.approve(out["approval_id"])
        self.assertEqual(req["account"], "cal-main")
        for _ in range(2):
            w = self.check()
            self.assertEqual((w["status"], w["reason"]), ("deferred", "run_in_progress"))
        (self.spool / "request.json").rename(self.spool / "running.json")       # the runner claimed it
        self.assertEqual(self.check()["reason"], "run_in_progress")
        self.assertEqual(len(self.cards()), 1)
        (self.spool / "running.json").unlink()
        self.finish_run("cal-main")
        nxt = self.check()
        self.assertEqual((nxt["status"], nxt["account"]), ("card", "cal-2"))
        self.assertEqual(nxt["next_accounts"], [])
        self.assertEqual(nxt["missing"], closed[1:])
        self.assertEqual(len(self.cards()), 2)
        self.assertEqual(self.cards()[1][2]["account"], "cal-2")
        approvals.decide(nxt["approval_id"], "deny", via="button", actor="Ben")
        done = self.check()
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["accounts"], {"cal-main": "ran", "cal-2": "denied"})
        self.assertEqual(self.check()["status"], "already_done")
        self.assertEqual(len(self.cards()), 2)

    def test_denied_or_expired_first_card_lets_second_go(self):
        self.cover("cal-main", [])
        self.cover("cal-2", [], cards=(CARD_B,))
        first = self.check()
        connection.execute("UPDATE approvals SET created=created-? WHERE id=?", (approvals.TTL_SECONDS + 5, first["approval_id"]))
        connection.commit()
        second = self.check()
        self.assertEqual((second["status"], second["account"]), ("card", "cal-2"))
        st = json.loads(self.state.read_text())[self.ym]["accounts"]
        self.assertEqual(st["cal-main"]["result"], "expired")

    def test_never_two_cards_or_runs_at_once(self):
        self.cover("cal-main", [])
        self.cover("cal-2", [], cards=(CARD_B,))
        # Ben's own pending card (any account) defers the reminder
        own = cal.propose_sync({"account": "cal-2"})
        self.assertEqual(own["status"], "pending_approval")
        out = self.check()
        self.assertEqual((out["status"], out["reason"]), ("deferred", "pending_card"))
        approvals.decide(own["approval_id"], "approve", via="button", actor="Ben")   # Ben's cal-2 run queued
        out = self.check()
        self.assertEqual((out["status"], out["reason"]), ("deferred", "run_in_progress"))
        self.finish_run("cal-2")
        # a Hapoalim card pending / a Hapoalim run active also defers (one bank login at a time)
        (self.harchive / "_coverage.json").write_text(json.dumps({"version": 1, "accounts": {}}))
        hp = hapoalim.propose_sync({})
        self.assertEqual(hp.get("status"), "pending_approval")
        self.assertEqual(self.check()["reason"], "pending_card")
        approvals.decide(hp["approval_id"], "deny", via="button", actor="Ben")
        (self.hspool / "running.json").write_text(json.dumps({"run_id": "ab" * 8, "requested_at": time.time()}))
        self.assertEqual(self.check()["reason"], "run_in_progress")
        (self.hspool / "running.json").unlink()
        out = self.check()
        self.assertEqual((out["status"], out["account"]), ("card", "cal-main"))
        self.assertEqual(len([c for c in self.cards() if c[1] == "pending"]), 1)

    def test_provider_stopped_today_blocks_all_accounts_no_retry_today(self):
        self.cover("cal-main", [])
        self.cover("cal-2", [], cards=(CARD_B,))
        self.provider_stop("cal-2")
        out = self.check()
        self.assertEqual((out["status"], out["reason"], out["retry_today"]), ("deferred", "PROVIDER_STOPPED_TODAY", False))
        self.assertEqual(out["account"], "cal-main")
        self.assertIn("resets_at", out)
        self.assertEqual(self.cards(), [])
        # the same day, even after the stop file is gone: the recorded day block holds, no card
        (self.spool / "providers" / "cal" / "stop-today.json").unlink()
        again = self.check()
        self.assertEqual((again["reason"], again["retry_today"]), ("PROVIDER_STOPPED_TODAY", False))
        self.assertEqual(self.cards(), [])
        # the next day (calendar clock + 1 day): a card again
        self.now += 86400
        nxt = self.check()
        self.assertEqual((nxt["status"], nxt["account"]), ("card", "cal-main"))

    def test_provider_stop_after_first_run_blocks_the_second_account(self):
        self.cover("cal-main", [])
        self.cover("cal-2", [], cards=(CARD_B,))
        first = self.check()
        self.approve(first["approval_id"])
        self.finish_run("cal-main", status="CAL_BLOCKED", stop=True)
        self.provider_stop("cal-main")
        out = self.check()
        self.assertEqual((out["status"], out["reason"], out["account"]), ("deferred", "PROVIDER_STOPPED_TODAY", "cal-2"))
        self.assertEqual(len(self.cards()), 1)
        st = json.loads(self.state.read_text())[self.ym]["accounts"]
        self.assertEqual(st["cal-main"]["result"], "ran")

    def test_daily_limit_per_account_blocks_today(self):
        self.cover("cal-main", [])
        (self.spool / "accounts" / "cal-main" / "runs-today.json").write_text(
            json.dumps({"date": cal._today(), "runs": 2, "max_runs": 2}))
        out = self.check()
        self.assertEqual((out["status"], out["reason"], out["retry_today"]), ("deferred", "DAILY_LIMIT", False))
        self.assertEqual(self.cards(), [])
        self.assertEqual(self.check()["reason"], "DAILY_LIMIT")
        (self.spool / "accounts" / "cal-main" / "runs-today.json").write_text(
            json.dumps({"date": cal._today(), "runs": 1, "max_runs": 2}))
        self.assertEqual(self.check()["reason"], "DAILY_LIMIT")        # still the same day: no retry
        self.now += 86400
        self.assertEqual(self.check()["status"], "card")

    def test_stopped_today_account(self):
        self.cover("cal-main", [])
        self.finish_run("cal-main", status="INVALID_PASSWORD", stop=True)
        out = self.check()
        self.assertEqual((out["reason"], out["retry_today"]), ("stopped_today", False))
        self.assertEqual(self.cards(), [])

    def test_no_archive_disabled_unknown(self):
        self.registry(["cal-main", "cal-2", "cal-3"], **{"cal-3": {"enabled": False}})
        self.cover("cal-main", self.closed())
        out = self.check()          # cal-2 has no archive dir, cal-3 disabled
        self.assertEqual(out["status"], "done")
        self.assertEqual(out["accounts"], {"cal-main": "covered", "cal-2": "no_archive", "cal-3": "skipped"})
        self.assertEqual(self.cards(), [])

    def test_registry_mirror_missing_means_cal_main_only(self):
        (self.spool / "accounts.json").unlink()
        self.cover("cal-main", [])
        out = self.check()
        self.assertEqual((out["status"], out["account"], out["next_accounts"]), ("card", "cal-main", []))

    def test_order_cal_main_first_whatever_the_registry_order(self):
        self.registry(["cal-2", "cal-main"])
        self.cover("cal-main", [])
        self.cover("cal-2", [], cards=(CARD_B,))
        self.assertEqual(self.check()["account"], "cal-main")

    def test_crash_between_record_and_card_never_doubles(self):
        self.cover("cal-main", [])
        self.cover("cal-2", [], cards=(CARD_B,))
        with mock.patch.object(cal, "propose_sync", side_effect=RuntimeError("boom")):
            code, _out = self.call({"month": self.ym})
            self.assertIn(code, (400, 500))     # the handler turns the exception into an error reply
        self.assertEqual(json.loads(self.state.read_text())[self.ym]["accounts"]["cal-main"]["result"], "proposing")
        out = self.check()
        self.assertEqual((out["status"], out["account"]), ("card", "cal-2"))     # cal-main's card is lost, not doubled
        self.assertEqual(len(self.cards()), 1)

    def test_unreadable_state_or_coverage_defers(self):
        self.cover("cal-main", [])
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text("{not json")
        self.assertEqual(self.check()["reason"], "state_unreadable")
        self.state.unlink()
        with mock.patch.object(arch, "plan_gaps", side_effect=OSError("x")):
            self.assertEqual(self.check()["reason"], "coverage_unreadable")
        self.assertEqual(self.cards(), [])

    def test_concurrent_calls_one_card(self):
        self.cover("cal-main", [])
        outs = []
        ts = [threading.Thread(target=lambda: outs.append(self.check())) for _ in range(6)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(len(self.cards()), 1)
        self.assertEqual({o["approval_id"] for o in outs if o["status"] == "card"}, {self.cards()[0][0]})

    def test_next_month_is_a_new_round(self):
        self.cover("cal-main", [])
        self.registry(["cal-main"])
        first = self.check()
        approvals.decide(first["approval_id"], "deny", via="button", actor="Ben")
        self.assertEqual(self.check()["status"], "done")
        st = json.loads(self.state.read_text())
        st[cr._month_add(self.ym, -1)] = st.pop(self.ym)          # last month's record does not cover this month
        self.state.write_text(json.dumps(st))
        self.assertEqual(self.check()["status"], "card")


class Hygiene(Base):
    def test_hapoalim_reminder_untouched(self):
        import importlib
        hr = importlib.import_module("command_center.hapoalim_reminder")
        src = Path(hr.__file__).read_bytes()
        self.assertEqual(hashlib.sha256(src).hexdigest(),
                         "f635e743b5a8bea96bb66550d9ef019367f78077da103e6bb9a3c4a93517740b")
        self.assertEqual(hr.PATH, "/v1/hapoalim/monthly-check")
        self.assertNotIn("cal", [m for m in dir(hr) if m == "cal"])

    def test_module_never_reaches_cal_or_otp(self):
        src = Path(cr.__file__).read_text(encoding="utf-8")
        for bad in ("urllib", "socket", "requests", "otp_inbox", "subprocess", "execute_sync(", "approve("):
            self.assertNotIn(bad, src)
