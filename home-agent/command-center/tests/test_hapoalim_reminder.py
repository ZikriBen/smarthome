"""HRR1: the monthly Hapoalim coverage check (CC side) over the real CC HTTP handler, the real approvals table (fake
in-memory database), the real hapoalim.propose_sync / execute_sync and the real hapoalim_archive.plan_gaps.

Offline: no bank, no network beyond 127.0.0.1 (asserted). Fake account suffix and fake rows only; the archive is a temp dir.
"""
import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import shopping_helpers  # noqa: F401,E402  (fake database for importing api)
import command_center  # noqa: E402
from command_center.database import connection  # noqa: E402

# Some suite modules leave stubs in sys.modules (e.g. a fake command_center.approvals). This module uses the REAL ones for
# its own tests and puts back whatever was there afterwards, so neither side disturbs the other in a full discover run.
REAL = ("approvals", "hapoalim_archive", "hapoalim", "hapoalim_reminder", "api")
api = approvals = hapoalim = hr = arch = None
_saved = {}


def _use_real_modules():
    global api, approvals, hapoalim, hr, arch
    import importlib
    for n in REAL:
        full = "command_center." + n
        _saved[n] = (sys.modules.pop(full, None), getattr(command_center, n, None))
    mods = {n: importlib.import_module("command_center." + n) for n in REAL}
    api, approvals, hapoalim, hr, arch = (mods["api"], mods["approvals"], mods["hapoalim"], mods["hapoalim_reminder"],
                                          mods["hapoalim_archive"])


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

CB = "cb-" + "h" * 30
ACCT = "7531"                       # fake suffix (never a real card / account)
SECRET_DESC = "ZZ-FAKE-MERCHANT-ROW"
SECRET_AMOUNT = "-4242.17"
_real_connect = socket.socket.connect
NET = []


def _guard_connect(self, address):
    host = address[0] if isinstance(address, tuple) else str(address)
    if host not in ("127.0.0.1", "::1", "localhost"):
        NET.append(host)
        raise OSError("network disabled in tests")
    return _real_connect(self, address)


def ym_add(ym, d):
    return hr._month_add(ym, d)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _use_real_modules()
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
        self.spool, self.out, self.archive = root / "spool", root / "out", root / "archive"
        for d in (self.spool, self.out, self.archive):
            d.mkdir()
        self.state = root / "data" / "hapoalim-reminder.json"
        self.patches = [mock.patch.object(hapoalim, "SPOOL_DIR", self.spool), mock.patch.object(hapoalim, "OUT_DIR", self.out),
                        mock.patch.object(hapoalim, "ARCHIVE_DIR", self.archive), mock.patch.object(hapoalim, "REPULL_DAYS", 3),
                        mock.patch.object(hr, "STATE_PATH", self.state)]
        for p in self.patches:
            p.start()
        connection.execute("DELETE FROM approvals")
        connection.commit()
        self.today = hapoalim._today()
        self.ym = self.today[:7]

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    # ---- fixtures
    def cover(self, ranges):
        months = {}
        for a, b in ranges:
            months.setdefault(a[:7], {"ranges": []})["ranges"].append([a, b])
        cov = {"version": 1, "accounts": {ACCT: {"months": months}}}
        (self.archive / "_coverage.json").write_text(json.dumps(cov), encoding="utf-8")
        for ym in months:   # a month file with a fake row: its content must never leave Command Center
            (self.archive / f"hapoalim-{ACCT}-{ym}.csv").write_text(
                ",".join(arch.CSV_FIELDS) + "\n" + f"{ym}-02,{SECRET_DESC},{SECRET_AMOUNT}" + "," * (len(arch.CSV_FIELDS) - 3) + "\n",
                encoding="utf-8")

    def full_months(self, n=None):
        n = hr.LOOKBACK_MONTHS if n is None else n
        return [(arch.month_start(ym_add(self.ym, -k)), arch.month_end(ym_add(self.ym, -k))) for k in range(n, 0, -1)]

    def call(self, body, cb=CB, auth=None, method="POST", path=None):
        path = hr.PATH if path is None else path
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        h = {"Content-Type": "application/json"}
        if cb:
            h["X-Command-Center-Callback"] = cb
        if auth:
            h["Authorization"] = "Bearer " + auth
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse(); raw = r.read(); c.close()
        text = raw.decode("utf-8")
        for bad in (ACCT, SECRET_DESC, SECRET_AMOUNT, CB):
            self.assertNotIn(bad, text)
        return r.status, json.loads(raw or b"null")

    def cards(self):
        return connection.execute("SELECT id,status,payload FROM approvals WHERE action='hapoalim_sync'").fetchall()


class MonthlyCheck(Base):
    def test_full_coverage_no_card_and_idempotent(self):
        self.cover(self.full_months())
        st, b = self.call({"month": self.ym})
        self.assertEqual((st, b["status"]), (200, "covered"))
        self.assertEqual(self.cards(), [])
        st, b = self.call({"month": self.ym})
        self.assertEqual((b["status"], b["result"]), ("already_done", "covered"))
        self.assertEqual(self.cards(), [])
        self.assertEqual(json.loads(self.state.read_text())[self.ym]["result"], "covered")
        self.assertEqual(oct(self.state.stat().st_mode & 0o777), "0o600")

    def test_missing_month_exactly_one_card_then_no_duplicate(self):
        months = self.full_months()
        self.cover(months[:-1])                      # last full month missing entirely
        st, b = self.call({"month": self.ym})
        self.assertEqual((st, b["status"], b["gaps"]), (200, "card", 1))
        self.assertEqual(b["missing"][0], {"from": months[-1][0], "to": months[-1][1]})
        # hapoalim-fix-r1: the fetch starts SYNC_OVERLAP_DAYS (3) before the last archived day (re-read, deduped)
        self.assertEqual(b["fetch_from"], arch.add_days(months[-2][1], -2))   # re-read the last 3 archived days
        self.assertEqual(b["fetch_to"], self.today)          # always through today (server clock)
        rows = self.cards()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0][0], rows[0][1]), (b["approval_id"], "pending"))
        # the EXISTING card: same summary as Ben's on-demand request
        view = approvals.get(b["approval_id"])
        self.assertEqual(view["summary"], approvals.summarize("hapoalim_sync", json.loads(rows[0][2])))
        self.assertIn("SMS", view["summary"])
        for _ in range(3):
            st, b2 = self.call({"month": self.ym})
            self.assertEqual((b2["status"], b2["result"], b2["approval_id"], b2["approval_status"]),
                             ("already_done", "card", b["approval_id"], "pending"))
        self.assertEqual(len(self.cards()), 1)
        self.assertFalse((self.spool / "request.json").exists())      # nothing runs without Ben's tap

    def test_half_month_card(self):
        months = self.full_months()
        last_a, last_b = months[-1]
        half = last_a[:8] + "15"
        self.cover(months[:-1] + [(last_a, half)])
        st, b = self.call({"month": self.ym})
        self.assertEqual(b["status"], "card")
        self.assertEqual(b["missing"], [{"from": arch.add_days(half, 1), "to": last_b}])
        self.assertEqual(b["fetch_from"], arch.add_days(half, -2))   # hapoalim-fix-r1: re-read the last 3 archived days
        self.assertEqual(b["fetch_to"], self.today)
        self.assertEqual(len(self.cards()), 1)

    def test_approve_uses_existing_on_demand_path(self):
        self.cover(self.full_months()[1:])
        st, b = self.call({"month": self.ym})
        self.assertEqual(b["status"], "card")
        with mock.patch.object(hapoalim, "WATCH_POLL_S", 0.02):
            res = approvals.decide(b["approval_id"], "approve", via="button", actor="Ben")
            # hapoalim-fix-r2 (bug C): "running" until the host run reported; executed only for DONE/COVERED
            self.assertEqual(res.get("status"), "running")
            req = json.loads((self.spool / "request.json").read_text())
            self.assertEqual(req["actions"][0]["name"], "checking_transactions")
            self.assertEqual(req["actions"][0]["from"], b["fetch_from"])
            st, b2 = self.call({"month": self.ym})
            self.assertEqual((b2["status"], b2["approval_status"]), ("already_done", "running"))
            (self.spool / f"status-{req['run_id']}.json").write_text(json.dumps(
                {"status": "DONE", "runId": req["run_id"], "transactionCount": 3,
                 "archive": {"ok": True, "new": 3, "updated": 0, "rowsIn": 3, "rowsKept": 3}}))
            for _ in range(200):
                if approvals.get(b["approval_id"])["status"] != "running":
                    break
                time.sleep(0.02)
        st, b2 = self.call({"month": self.ym})
        self.assertEqual((b2["status"], b2["approval_status"]), ("already_done", "executed"))
        self.assertEqual(len(self.cards()), 1)

    def test_denied_or_expired_card_is_not_raised_again_that_month(self):
        self.cover([])
        st, b = self.call({"month": self.ym})
        approvals.decide(b["approval_id"], "deny", via="button", actor="Ben")
        st, b2 = self.call({"month": self.ym})
        self.assertEqual((b2["status"], b2["approval_status"]), ("already_done", "denied"))
        self.assertEqual(len(self.cards()), 1)

    def test_pending_card_from_elsewhere_defers(self):
        self.cover(self.full_months()[:1])
        other = approvals.create("hapoalim_sync", {"actions": [{"name": "checking_transactions"}], "from": None, "to": None})
        st, b = self.call({"month": self.ym})
        self.assertEqual((b["status"], b["reason"]), ("deferred", "pending_card"))
        self.assertEqual([r[0] for r in self.cards()], [other])
        self.assertNotIn(self.ym, json.loads(self.state.read_text()) if self.state.exists() else {})

    def test_stopped_today_defers_without_recording_then_card(self):
        self.cover(self.full_months()[:2])
        (self.spool / "last-status.json").write_text(json.dumps({"stopForToday": True, "status": "OTP_TIMEOUT",
                                                                 "finishedAt": time.time()}))
        st, b = self.call({"month": self.ym})
        self.assertEqual((b["status"], b["reason"]), ("deferred", "stopped_today"))
        self.assertEqual(self.cards(), [])
        self.assertNotIn(self.ym, json.loads(self.state.read_text()))
        (self.spool / "last-status.json").write_text(json.dumps({"status": "DONE", "finishedAt": time.time()}))
        st, b = self.call({"month": self.ym})
        self.assertEqual(b["status"], "card")
        self.assertEqual(len(self.cards()), 1)

    def test_crash_after_marker_never_doubles(self):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps({self.ym: {"result": "proposing", "at": 1}}))
        self.cover([])
        st, b = self.call({"month": self.ym})
        self.assertEqual((b["status"], b["result"]), ("already_done", "proposing"))
        self.assertEqual(self.cards(), [])

    def test_unreadable_state_fails_closed(self):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text("{not json")
        self.cover([])
        st, b = self.call({"month": self.ym})
        self.assertEqual((b["status"], b["reason"]), ("deferred", "state_unreadable"))
        self.assertEqual(self.cards(), [])

    def test_no_archive_dir(self):
        self.archive.rmdir()
        st, b = self.call({"month": self.ym})
        self.assertEqual(b["status"], "no_archive")
        self.assertEqual(self.cards(), [])

    def test_bad_month_and_mismatch(self):
        self.assertEqual(self.call({"month": "2026-13"})[1]["status"], "bad_request")
        self.assertEqual(self.call({})[1]["status"], "bad_request")
        st, b = self.call({"month": ym_add(self.ym, -1)})
        self.assertEqual((b["status"], b["month"]), ("month_mismatch", self.ym))
        self.assertEqual(self.cards(), [])

    def test_auth_exact_route(self):
        self.cover([])
        self.assertEqual(self.call({"month": self.ym}, cb=None)[0], 401)
        self.assertEqual(self.call({"month": self.ym}, cb="cb-wrong")[0], 401)
        self.assertEqual(self.call({"month": self.ym}, cb=CB, path=hr.PATH + "/x")[0], 401)
        self.assertEqual(self.call({"month": self.ym}, cb=CB, path=hr.PATH + "?a=1")[0], 401)
        self.assertEqual(self.call(None, cb=CB, method="GET")[0], 401)
        self.assertEqual(self.cards(), [])
        st, b = self.call({"month": self.ym}, cb=None, auth="test")      # the full token works too
        self.assertEqual((st, b["status"]), (200, "card"))

    def test_window_is_lookback_full_months(self):
        frm, to = hr.window(self.ym, hapoalim)
        self.assertEqual(to, arch.month_end(ym_add(self.ym, -1)))
        self.assertEqual(frm, arch.month_start(ym_add(self.ym, -hr.LOOKBACK_MONTHS)))
        self.assertEqual(hr._month_add("2026-01", -1), "2025-12")
        self.assertEqual(hr._month_add("2025-12", 1), "2026-01")
        self.assertEqual(hr._month_add("2026-11", -3), "2026-08")


if __name__ == "__main__":
    unittest.main()
