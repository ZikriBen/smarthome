"""0024 web compare + cart (/v1/shopping/compare, /compare-status, /cart) over the real CC HTTP handler.

Synthetic data only: offline grocery fixtures (tests/fixtures/grocery-live), a temp json list store, an in-memory DB.
No network (every non-loopback connect raises), no SMS (super_hist login entry points raise), no live prices."""
import http.client
import json
import os
import socket
import sys
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shopping_helpers import JsonStoreMixin, g, shopping  # noqa: F401  (sets up the fake database)
from command_center import api, grocery_db, shopping_web as sw, super_hist  # noqa: E402

CB = "cb-" + "y" * 30   # test-only value
FIX = str(Path(__file__).resolve().parent / "fixtures" / "grocery-live")
LIST = ("ביצים, פלפל אדום, 5 מלפפון, חלב, ממרח שוקולד, ממרח חלבה, אבקת מרק עוף, פיתות, חומץ, רדיד אלומיניום, "
        "שיבולת שועל, קולה זירו, סוכר לבן")
_real_connect = socket.socket.connect


def _loopback_only(self, addr):
    host = addr[0] if isinstance(addr, tuple) else addr
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise AssertionError(f"network call attempted: {host}")
    return _real_connect(self, addr)


def _no_sms(*_a, **_k):
    raise AssertionError("SMS login attempted")


class _Approvals:
    @staticmethod
    def get(ident):
        row = sw.connection.execute("SELECT status FROM approvals WHERE id=?", (ident,)).fetchone()
        return {"approval_id": ident, "status": row[0] if row else "unknown"}


class Base(JsonStoreMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.patches = [mock.patch.object(api, "CALLBACK_TOKEN", CB), mock.patch.object(api, "TOKEN", "full-test-token"),
                        mock.patch.object(g, "FIXTURES", FIX), mock.patch.object(g, "POLL_SECONDS", 0.05),
                        mock.patch.object(socket.socket, "connect", _loopback_only),
                        mock.patch.object(super_hist, "start_login", _no_sms),
                        mock.patch.object(super_hist, "_auto_login", _no_sms),
                        mock.patch.object(super_hist, "grocery_gate", _no_sms),
                        # other test modules stub command_center.approvals; read the shared table directly
                        mock.patch.object(sw, "_approvals", lambda: _Approvals)]
        for p in self.patches:
            p.start()
        c = sw.connection
        c.execute("DELETE FROM shopping_web_jobs")
        c.execute("DELETE FROM shopping_web_sh_attempts")
        c.execute("DELETE FROM grocery_runs")
        c.execute("DELETE FROM grocery_site_state")
        c.commit()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), api.API)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        deadline = time.time() + 10
        while g._run_lock.locked() and time.time() < deadline:   # never leave a job thread behind
            time.sleep(0.05)
        self.srv.shutdown()
        self.srv.server_close()
        for p in reversed(self.patches):
            p.stop()
        super().tearDown()

    def call(self, method, path, body=None, auth="cb", headers=False):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=20)
        h = {"Content-Type": "application/json"}
        if auth == "cb":
            h["X-Command-Center-Callback"] = CB
        elif auth == "full":
            h["Authorization"] = "Bearer full-test-token"
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        out = (r.status, json.loads(r.read() or b"null"))
        hdrs = dict(r.getheaders())
        c.close()
        return out + (hdrs,) if headers else out

    def fill(self, text=LIST):
        shopping.t_add(text)

    def start(self, body=None, expect=202):
        st, j = self.call("POST", "/v1/shopping/compare", body or {})
        self.assertEqual(st, expect, j)
        return j

    def wait(self, job_id):
        deadline = time.time() + 30
        while time.time() < deadline:
            st, j = self.call("GET", f"/v1/shopping/compare-status?job_id={job_id}")
            self.assertEqual(st, 200, j)
            if j["job"]["status"] != "running":
                return j["job"]
            self.assertGreaterEqual(j["job"]["retry_after"], 2)
            time.sleep(0.05)
        self.fail("job did not finish")

    def done_job(self, body=None):
        self.fill()
        j = self.start(body)
        job = self.wait(j["job"]["job_id"])
        self.assertEqual(job["status"], "done", job.get("error"))
        return job

    def later(self, seconds):
        """Move the module clock forward (rate-limit windows)."""
        base = time.time() + seconds
        return mock.patch.object(sw, "_now", lambda: base)


class AuthTests(Base):
    def test_callback_reaches_exactly_the_three_routes(self):
        self.assertEqual(self.call("GET", "/v1/shopping/compare-status")[0], 404)       # reached; no job yet
        self.assertEqual(self.call("POST", "/v1/shopping/compare", {})[0], 422)         # reached; empty list
        self.assertEqual(self.call("POST", "/v1/shopping/cart", {"job_id": "0" * 12, "site": "shufersal"})[0], 404)
        for m, p in (("GET", "/v1/shopping/compare"), ("POST", "/v1/shopping/compare-status"),
                     ("GET", "/v1/shopping/cart"), ("POST", "/v1/shopping/compare/"), ("POST", "/v1/shopping/compares"),
                     ("POST", "/v1/shopping/cart/../../grocery/cart"), ("POST", "/v1/grocery/cart"),
                     ("POST", "/v1/grocery/cart-status"), ("POST", "/v1/super-hist/login/start"),
                     ("POST", "/v1/super-hist/login/code"), ("GET", "/v1/super-hist/cart"),
                     ("POST", "/v1/proposals/super-hist-cart/add"), ("POST", "/v1/grocery/learn"),
                     ("POST", "/v1/grocery/preferences")):
            self.assertEqual(self.call(m, p, {} if m == "POST" else None)[0], 401, (m, p))

    def test_no_or_wrong_token_is_401(self):
        self.assertEqual(self.call("POST", "/v1/shopping/compare", {}, auth=None)[0], 401)
        self.assertEqual(self.call("GET", "/v1/shopping/compare-status", auth=None)[0], 401)
        with mock.patch.object(api, "CALLBACK_TOKEN", ""):
            self.assertEqual(self.call("POST", "/v1/shopping/cart", {}, auth="cb")[0], 401)

    def test_routes_set_is_exact(self):
        self.assertEqual(sw.CALLBACK_ROUTES, frozenset({("POST", "/v1/shopping/compare"),
                                                        ("GET", "/v1/shopping/compare-status"),
                                                        ("POST", "/v1/shopping/cart")}))

    def test_503_unless_json_store(self):
        with mock.patch.object(shopping, "enabled", lambda: False):
            st, j = self.call("POST", "/v1/shopping/compare", {})
        self.assertEqual((st, j["error"]), (503, "shopping_unavailable"))


class CompareTests(Base):
    def test_full_compare_web_shape(self):
        self.fill()
        st, j, h = self.call("POST", "/v1/shopping/compare", {"request_id": "web-0001aaaa"}, headers=True)
        self.assertEqual(st, 202, j)
        self.assertEqual(h.get("Cache-Control"), "no-store")
        self.assertTrue(j["created"])
        self.assertEqual(j["job"]["status"], "running")
        self.assertEqual(j["job"]["snapshot"]["count"], 13)
        job = self.wait(j["job"]["job_id"])
        self.assertEqual(job["status"], "done")
        r = job["result"]
        self.assertEqual(set(r["sites"]), {"super_hist", "rami_levy", "shufersal"})
        for s, v in r["sites"].items():
            self.assertEqual(v["status"], "ok", (s, v))
            self.assertIsInstance(v["total"], float)
            self.assertEqual(v["found"] + v["missing"], 13)
        self.assertGreater(r["common_items"], 0)
        lo = r["cheapest"]["site"]
        self.assertEqual(r["sites"][lo]["delta_vs_cheapest"], 0.0)
        self.assertTrue(all(v["delta_vs_cheapest"] >= 0 for v in r["sites"].values()))
        self.assertEqual(r["savings"]["vs_most_expensive"],
                         round(r["sites"][r["savings"]["most_expensive"]]["common_total"] - r["cheapest"]["common_total"], 2))
        self.assertEqual(len(r["items"]), 13)
        self.assertTrue(r["differs"])                      # egg packs 30/12/18 in the fixtures
        self.assertTrue(any(x["site"] == "rami_levy" and x["item"] == "ביצים" for x in r["substituted"]))
        self.assertTrue(r["sites"]["rami_levy"]["cart"]["replaces_cart"])    # r6: Ben's report 2026-10-27
        self.assertFalse(r["sites"]["shufersal"]["cart"]["replaces_cart"])
        self.assertNotIn("web_carts", json.dumps(job))   # private cart data never leaves CC
        # common_total really is the same item set at every site
        cells = [it["per_site"] for it in r["items"]]
        for s in r["sites"]:
            self.assertAlmostEqual(r["sites"][s]["common_total"],
                                   round(sum(c[s]["cost"] for c in cells if all(c[x]["state"] in ("ok", "substituted")
                                                                                for x in c)), 2), places=2)

    def test_latest_job_without_id(self):
        job = self.done_job()
        st, j = self.call("GET", "/v1/shopping/compare-status")
        self.assertEqual((st, j["job"]["job_id"]), (200, job["job_id"]))
        self.assertEqual(self.call("GET", "/v1/shopping/compare-status?job_id=XYZ")[0], 400)
        self.assertEqual(self.call("GET", "/v1/shopping/compare-status?job_id=" + "a" * 12)[0], 404)

    def test_idempotent_request_id(self):
        self.fill()
        a = self.start({"request_id": "web-0001aaaa"})
        st, b = self.call("POST", "/v1/shopping/compare", {"request_id": "web-0001aaaa"})
        self.assertEqual((st, b["reused"], b["job"]["job_id"]), (200, "request_id", a["job"]["job_id"]))
        self.wait(a["job"]["job_id"])
        # r1 (s7): the same request_id with another body is a conflict, never the old job
        st, c = self.call("POST", "/v1/shopping/compare", {"request_id": "web-0001aaaa", "sites": ["shufersal"]})
        self.assertEqual((st, c["error"], c["job_id"]), (409, "request_id_mismatch", a["job"]["job_id"]))
        st, c = self.call("POST", "/v1/shopping/compare", {"request_id": "web-0001aaaa", "fresh": True})
        self.assertEqual((st, c["error"]), (409, "request_id_mismatch"))
        st, c = self.call("POST", "/v1/shopping/compare", {"request_id": "web-0001aaaa", "sites": list(sw.SITES)})
        self.assertEqual((st, c["reused"]), (200, "request_id"))                 # same body (default = all) -> reuse
        self.assertEqual(sw.connection.execute("SELECT COUNT(*) FROM shopping_web_jobs").fetchone()[0], 1)

    def test_job_row_written_before_the_runner(self):
        # r1 (s8): the web row exists before grocery_runs and before the thread; status never misses it
        self.fill()
        seen = {}
        real_start = grocery_db.start_run

        def start_run(conn, ident, sites):
            seen["row"] = sw._row(ident) is not None
            seen["queued"] = sw.job_view(ident)["status"]
            seen["thread"] = g._run_lock.locked()
            return real_start(conn, ident, sites)
        with mock.patch.object(grocery_db, "start_run", start_run):
            j = self.start()
        self.assertEqual((seen["row"], seen["queued"]), (True, "queued"))
        self.wait(j["job"]["job_id"])

    def test_register_failure_starts_nothing(self):
        self.fill()
        runs = sw.connection.execute("SELECT COUNT(*) FROM grocery_runs").fetchone()[0]

        def boom(*_a):
            raise RuntimeError("database is locked")
        with self.assertRaises(RuntimeError):
            g.start_web_compare(["shufersal"], lambda: ([{"text": "חלב", "item": "חלב", "qty": None, "qty_unit": None,
                                                         "known": False}], {}), None, lambda r, s: {}, register=boom)
        self.assertFalse(g._run_lock.locked())
        self.assertEqual(sw.connection.execute("SELECT COUNT(*) FROM grocery_runs").fetchone()[0], runs)

    def test_queued_then_failed_when_runner_row_never_came(self):
        sw.connection.execute("INSERT INTO shopping_web_jobs(job_id,sites,created,eta,snapshot_json) VALUES (?,?,?,?,?)",
                              ("ab" * 6, "shufersal", int(time.time()), 60, "{}"))
        sw.connection.commit()
        self.assertEqual(self.call("GET", "/v1/shopping/compare-status?job_id=" + "ab" * 6)[1]["job"]["status"], "queued")
        with self.later(sw.QUEUED_GRACE + 1):
            job = self.call("GET", "/v1/shopping/compare-status?job_id=" + "ab" * 6)[1]["job"]
        self.assertEqual((job["status"], job["error"]), ("failed", "run record missing"))

    def test_same_snapshot_reuses_running_then_recent(self):
        self.fill()
        gate = threading.Event()
        real = g._api().weekly

        def slow(*a, **k):
            gate.wait(10)
            return real(*a, **k)
        with mock.patch.object(g._api(), "weekly", slow):
            a = self.start()
            st, b = self.call("POST", "/v1/shopping/compare", {})
            self.assertEqual((st, b["reused"], b["job"]["job_id"]), (200, "running", a["job"]["job_id"]))
            st, c = self.call("POST", "/v1/shopping/compare", {"sites": ["rami_levy"]})   # other inputs, runner busy
            self.assertEqual((st, c["error"], c["job_id"]), (409, "job_running", a["job"]["job_id"]))
            gate.set()
            self.wait(a["job"]["job_id"])
        st, d = self.call("POST", "/v1/shopping/compare", {})
        self.assertEqual((st, d["reused"]), (200, "recent"))
        st, e = self.call("POST", "/v1/shopping/compare", {"fresh": True})
        self.assertEqual((st, e["error"]), (429, "rate_limited"))
        self.assertTrue(1 <= e["retry_after"] <= 60)
        with self.later(61):
            self.start({"fresh": True})

    def test_busy_runner_from_chat_job(self):
        self.fill()
        self.assertTrue(g._run_lock.acquire(blocking=False))
        try:
            st, j = self.call("POST", "/v1/shopping/compare", {})
        finally:
            g._run_lock.release()
        self.assertEqual((st, j["error"], j["job_id"], j["retry_after"]), (409, "job_running", None, 5))

    def test_hourly_cap(self):
        self.fill()
        now = int(time.time())
        for k in range(6):
            sw.connection.execute("INSERT INTO shopping_web_jobs(job_id,rev,sites,created) VALUES (?,?,?,?)",
                                  (f"{k:012x}", -1, "x", now - 3000 + k * 120))
        sw.connection.commit()
        st, j = self.call("POST", "/v1/shopping/compare", {})
        self.assertEqual((st, j["error"]), (429, "rate_limited"))
        self.assertGreater(j["retry_after"], 60)        # waits for the oldest of the hour, not the 60 s gap

    def test_validation(self):
        self.fill()
        for body in ({"sites": ["amazon"]}, {"sites": []}, {"sites": ["shufersal", "shufersal"]}, {"sites": "weekly"},
                     {"choices": {}}, {"build_super_hist_cart": True}, {"request_id": "short"},
                     {"request_id": "a" * 65}, {"base_rev": "3"}, {"base_rev": -1}, {"base_rev": True},
                     {"fresh": "yes"}, {"mode": "cart"}):
            st, j = self.call("POST", "/v1/shopping/compare", body)
            self.assertEqual((st, j["error"]), (400, "bad_request"), body)
        st, j = self.call("POST", "/v1/shopping/compare", [1, 2])
        self.assertEqual(st, 400)
        self.assertFalse(g._run_lock.locked())

    def test_base_rev_and_empty(self):
        self.assertEqual(self.call("POST", "/v1/shopping/compare", {})[1]["error"], "list_empty")
        self.fill()
        rev = self.call("GET", "/v1/shopping/list")[1]["rev"]
        st, j = self.call("POST", "/v1/shopping/compare", {"base_rev": rev - 1})
        self.assertEqual((st, j), (409, {"error": "list_changed", "rev": rev}))
        self.assertEqual(self.start({"base_rev": rev})["job"]["snapshot"]["rev"], rev)

    def test_snapshot_is_frozen(self):
        self.fill()
        gate = threading.Event()
        real = g._api().weekly

        def slow(*a, **k):
            gate.wait(10)
            return real(*a, **k)
        with mock.patch.object(g._api(), "weekly", slow):
            a = self.start()
            shopping.t_add("קמח")
            gate.set()
            job = self.wait(a["job"]["job_id"])
        self.assertEqual(job["snapshot"]["count"], 13)
        self.assertEqual(len(job["result"]["items"]), 13)
        self.assertEqual([x["text"] for x in job["snapshot"]["items"]][:2], ["ביצים", "פלפל אדום"])
        self.assertTrue(all(x["id"].startswith("it_") for x in job["snapshot"]["items"]))

    def test_site_subset(self):
        job = self.done_job({"sites": ["rami_levy", "shufersal"]})
        s = job["result"]["sites"]
        self.assertEqual(s["super_hist"]["status"], "skipped")
        self.assertIsNone(s["super_hist"]["total"])
        self.assertEqual((s["rami_levy"]["status"], s["shufersal"]["status"]), ("ok", "ok"))
        self.assertEqual(job["sites_requested"], ["rami_levy", "shufersal"])
        self.assertTrue(all(set(it["per_site"]) == {"rami_levy", "shufersal"} for it in job["result"]["items"]))

    def test_single_site_has_no_cheapest(self):
        job = self.done_job({"sites": ["shufersal"]})
        self.assertIsNone(job["result"]["cheapest"])
        self.assertIsNone(job["result"]["sites"]["shufersal"]["delta_vs_cheapest"])

    def test_blocked_site_is_reported_not_searched(self):
        grocery_db.set_blocked(sw.connection, "shufersal", "HTTP 403")
        job = self.done_job()
        sh = job["result"]["sites"]["shufersal"]
        self.assertEqual(sh["status"], "blocked")
        self.assertIn("נחסם", sh["reason"])

    def test_super_hist_logged_out_is_skipped_without_sms(self):
        calls = []

        def gate():
            calls.append(1)
            return {"status": "not_logged_in", "text": "לא מחובר", "login": "none", "requests": 1}
        with mock.patch.object(sw, "_sh_gate", lambda: gate):
            job = self.done_job()
        self.assertEqual(calls, [1])
        s = job["result"]["sites"]
        self.assertEqual(s["super_hist"]["status"], "login_required")
        self.assertEqual((s["rami_levy"]["status"], s["shufersal"]["status"]), ("ok", "ok"))
        self.assertIsNone(job["result"]["recommended"]["super_hist"])

    def test_web_job_never_builds_or_writes_history(self):
        seen = {}
        real = g._api().weekly

        def spy(*a, **k):
            seen.update(k)
            return real(*a, **k)
        with mock.patch.object(g._api(), "weekly", spy):
            self.done_job()
        self.assertEqual(seen["mode"], "price")
        self.assertIsNone(seen["cart_builder"])
        self.assertIsNone(seen["history_path"])
        self.assertIsNone(seen["choices"])
        self.assertIsNotNone(seen["items_override"])

    def test_restart_marks_job_failed(self):
        self.fill()
        gate = threading.Event()
        real = g._api().weekly

        def slow(*a, **k):
            gate.wait(10)
            return real(*a, **k)
        with mock.patch.object(g._api(), "weekly", slow):
            a = self.start()
            grocery_db.init(sw.connection)          # what a CC restart does
            st, j = self.call("GET", f"/v1/shopping/compare-status?job_id={a['job']['job_id']}")
            gate.set()
        self.assertEqual((j["job"]["status"], j["job"]["error"]), ("failed", "interrupted by restart"))
        self.assertIsNone(j["job"]["retry_after"])

    def test_stale_job_is_failed(self):
        jid = "ab" * 6
        grocery_db.start_run(sw.connection, jid, ["shufersal"])
        sw.connection.execute("UPDATE grocery_runs SET started=? WHERE id=?", (int(time.time()) - 31 * 60, jid))
        sw.connection.execute("INSERT INTO shopping_web_jobs(job_id,rev,sites,created) VALUES (?,?,?,?)",
                              (jid, 1, "shufersal", int(time.time()) - 31 * 60))
        sw.connection.commit()
        job = self.call("GET", f"/v1/shopping/compare-status?job_id={jid}")[1]["job"]
        self.assertEqual((job["status"], job["error"]), ("failed", "run exceeded 30 minutes"))


class CartTests(Base):
    def test_links_for_rami_and_shufersal(self):
        job = self.done_job()
        st, j = self.call("POST", "/v1/shopping/cart", {"job_id": job["job_id"], "site": "rami_levy"})
        self.assertEqual(st, 200, j)
        self.assertEqual((j["kind"], j["replaces_cart"], j["parts"]), ("link", True, len(j["urls"])))    # r6
        self.assertEqual(j["warning_code"], "replaces_existing_cart")
        ids = {e["id"] for e in shopping.store().read()["items"]}
        self.assertTrue(j["picked"] and all(x["line_id"] in ids for x in j["picked"] + j["skipped"]))
        self.assertEqual(len(j["picked"]), j["items_in_link"])
        self.assertTrue(all(isinstance(x["price_agorot"], int) for x in j["picked"]))
        self.assertTrue(j["urls"][0].startswith("https://www.rami-levy.co.il/he/basket?items="))
        st, j = self.call("POST", "/v1/shopping/cart", {"job_id": job["job_id"], "site": "shufersal"})
        self.assertTrue(j["urls"][0].startswith("https://www.shufersal.co.il/online/he/affiliate?items="))
        self.assertFalse(j["replaces_cart"])
        self.assertGreater(j["items_in_link"], 0)
        other = job["result"]["recommended"]["other"]["site"]
        st, j = self.call("POST", "/v1/shopping/cart", {"job_id": job["job_id"], "site": other, "scope": "remainder"})
        self.assertEqual((st, j["scope"]), (200, "remainder"))
        self.assertEqual(j["items_in_link"], job["result"]["recommended"]["other"]["lines"])

    def test_cart_errors(self):
        job = self.done_job({"sites": ["shufersal"]})
        for body, code, err in (({"job_id": job["job_id"], "site": "rami_levy"}, 409, "site_unavailable"),
                                ({"job_id": job["job_id"], "site": "super_hist"}, 409, "site_unavailable"),
                                ({"job_id": job["job_id"], "site": "amazon"}, 400, "bad_request"),
                                ({"job_id": job["job_id"], "site": "shufersal", "fill": True}, 400, "bad_request"),
                                ({"job_id": job["job_id"], "site": "super_hist", "scope": "remainder"}, 400, "bad_request"),
                                ({"job_id": "zz", "site": "shufersal"}, 400, "bad_request"),
                                ({"job_id": "c" * 12, "site": "shufersal"}, 404, "unknown_job")):
            st, j = self.call("POST", "/v1/shopping/cart", body)
            self.assertEqual((st, j["error"]), (code, err), body)

    def test_cart_before_done(self):
        self.fill()
        gate = threading.Event()
        real = g._api().weekly

        def slow(*a, **k):
            gate.wait(10)
            return real(*a, **k)
        with mock.patch.object(g._api(), "weekly", slow):
            a = self.start()
            st, j = self.call("POST", "/v1/shopping/cart", {"job_id": a["job"]["job_id"], "site": "rami_levy"})
            gate.set()
        self.assertEqual((st, j["error"]), (409, "job_not_done"))

    def _approval(self, status="pending"):
        ident = os.urandom(9).hex()
        sw.connection.execute("INSERT INTO approvals (id,action,payload,status,created) VALUES (?,?,?,?,?)",
                              (ident, "super_hist_cart_batch", "{}", status, int(time.time())))
        sw.connection.commit()
        return ident

    def test_super_hist_only_creates_an_approval(self):
        job = self.done_job()
        made = []

        def propose(lines, run_id=None):
            made.append((lines, run_id))
            return {"status": "pending_approval", "approval_id": self._approval(), "headline": "הסופר החברתי: 3 שינויים",
                    "changes": [{"op": "add"}] * 3, "skipped": [{"name": "פלפל", "reason": "במשקל", "product_id": "1"}],
                    "expected_total": 99.5, "cart_url": super_hist.CART_URL, "text": "…"}
        forbidden = mock.patch.multiple(super_hist, apply_batch=_no_sms, cart_add=_no_sms, cart_set=_no_sms,
                                        create=True)
        with mock.patch.object(super_hist, "propose_batch", propose), forbidden:
            st, j = self.call("POST", "/v1/shopping/cart", {"job_id": job["job_id"], "site": "super_hist"})
            self.assertEqual(st, 202, j)
            self.assertEqual((j["kind"], j["status"], j["created"], j["changes"]), ("approval", "pending_approval", True, 3))
            self.assertEqual(j["skipped"], [{"name": "פלפל", "reason": "במשקל"}])
            st, j2 = self.call("POST", "/v1/shopping/cart", {"job_id": job["job_id"], "site": "super_hist"})
            self.assertEqual((st, j2["created"], j2["approval_id"]), (200, False, j["approval_id"]))
        self.assertEqual(len(made), 1)
        lines, run_id = made[0]
        self.assertEqual(run_id, job["job_id"])
        self.assertEqual(len(lines), job["result"]["recommended"]["super_hist"]["lines"])
        self.assertEqual(set(lines[0]), {"product_id", "quantity", "name", "price", "weighted", "item"})
        view = self.wait(job["job_id"])["super_hist_cart"]
        self.assertEqual(view["status"], "pending_approval")
        # Ben approves in the approvals UI -> executing -> the background write reports through _batch_done
        sw.connection.execute("UPDATE approvals SET status='executing' WHERE id=?", (j["approval_id"],))
        sw.connection.commit()
        self.assertEqual(self.wait(job["job_id"])["super_hist_cart"]["status"], "approved")
        sw.connection.execute("UPDATE approvals SET status='executed' WHERE id=?", (j["approval_id"],))
        sw.connection.commit()
        g._batch_done(job["job_id"], {"status": "done", "written": [1, 2, 3], "failed": []})
        view = self.wait(job["job_id"])["super_hist_cart"]
        self.assertEqual((view["status"], view["written"], view["failed"]), ("done", 3, 0))

    def test_super_hist_denied_then_new_card_after_gap(self):
        job = self.done_job()
        ids = []

        def propose(lines, run_id=None):
            ids.append(self._approval())
            return {"status": "pending_approval", "approval_id": ids[-1], "changes": [{}], "skipped": []}
        with mock.patch.object(super_hist, "propose_batch", propose):
            self.call("POST", "/v1/shopping/cart", {"job_id": job["job_id"], "site": "super_hist"})
            sw.connection.execute("UPDATE approvals SET status='denied' WHERE id=?", (ids[0],))
            sw.connection.commit()
            self.assertEqual(self.wait(job["job_id"])["super_hist_cart"]["status"], "denied")
            st, j = self.call("POST", "/v1/shopping/cart", {"job_id": job["job_id"], "site": "super_hist"})
            self.assertEqual((st, j["error"]), (429, "rate_limited"))
            with self.later(31):
                st, j = self.call("POST", "/v1/shopping/cart", {"job_id": job["job_id"], "site": "super_hist"})
        self.assertEqual((st, j["approval_id"]), (202, ids[1]))

    def test_super_hist_proposal_caps(self):
        # r1 (s5): one open card per job; at most SH_PER_JOB attempts per job, SH_HOURLY_CAP per hour overall
        job = self.done_job()
        ids = []

        def propose(lines, run_id=None):
            ids.append(self._approval())
            return {"status": "pending_approval", "approval_id": ids[-1], "changes": [{}], "skipped": []}
        jid = job["job_id"]
        with mock.patch.object(super_hist, "propose_batch", propose):
            for k in range(sw.SH_PER_JOB):
                with self.later(k * 31):
                    st, j = self.call("POST", "/v1/shopping/cart", {"job_id": jid, "site": "super_hist"})
                    self.assertEqual(st, 202, j)
                    st2, j2 = self.call("POST", "/v1/shopping/cart", {"job_id": jid, "site": "super_hist"})
                    self.assertEqual((st2, j2["created"]), (200, False))           # open card: the same one
                sw.connection.execute("UPDATE approvals SET status='denied' WHERE id=?", (ids[-1],))
                sw.connection.commit()
            with self.later(sw.SH_PER_JOB * 31):
                st, j = self.call("POST", "/v1/shopping/cart", {"job_id": jid, "site": "super_hist"})
        self.assertEqual((st, j["error"]), (429, "proposal_cap"))
        self.assertEqual(len(ids), sw.SH_PER_JOB)
        # hourly cap across jobs: a second job right away is refused too (attempts in the last hour = cap)
        sw.connection.execute("INSERT INTO shopping_web_jobs(job_id,sites,created,eta,snapshot_json) "
                              "SELECT 'cd'||substr(job_id,3),sites,created,eta,snapshot_json FROM shopping_web_jobs "
                              "WHERE job_id=?", (jid,))
        sw.connection.commit()
        other = "cd" + jid[2:]
        done_run = sw._run(jid)
        with mock.patch.object(sw, "_run", lambda _j: done_run), \
                mock.patch.object(super_hist, "propose_batch", propose), self.later(200):
            st, j = self.call("POST", "/v1/shopping/cart", {"job_id": other, "site": "super_hist"})
        self.assertEqual((st, j["error"]), (429, "rate_limited"))
        self.assertGreater(j["retry_after"], 3000)
        self.assertEqual(len(ids), sw.SH_PER_JOB)

    def test_super_hist_login_required_no_sms(self):
        job = self.done_job()
        with mock.patch.object(super_hist, "propose_batch",
                               lambda lines, run_id=None: {"status": "login_required", "text": "x"}):
            st, j = self.call("POST", "/v1/shopping/cart", {"job_id": job["job_id"], "site": "super_hist"})
        self.assertEqual((st, j["error"]), (409, "login_required"))
        self.assertIsNone(self.wait(job["job_id"])["super_hist_cart"])

    def test_super_hist_no_changes_and_blocked(self):
        job = self.done_job()
        with mock.patch.object(super_hist, "propose_batch",
                               lambda lines, run_id=None: {"status": "no_changes", "skipped": [], "text": "x"}):
            st, j = self.call("POST", "/v1/shopping/cart", {"job_id": job["job_id"], "site": "super_hist"})
        self.assertEqual((st, j["status"], j["created"]), (200, "no_changes", False))
        with self.later(31), mock.patch.object(super_hist, "propose_batch",
                                               lambda lines, run_id=None: {"status": "site_blocked", "text": "x"}):
            st, j = self.call("POST", "/v1/shopping/cart", {"job_id": job["job_id"], "site": "super_hist"})
        self.assertEqual((st, j["error"]), (503, "site_blocked"))
        with self.later(62), mock.patch.object(super_hist, "propose_batch",
                                               lambda lines, run_id=None: {"status": "site_changed", "text": "x"}):
            st, j = self.call("POST", "/v1/shopping/cart", {"job_id": job["job_id"], "site": "super_hist"})
        self.assertEqual((st, j["error"], j["status"]), (503, "site_error", "site_changed"))


class GateCheckTests(unittest.TestCase):
    """super_hist.grocery_gate_check never logs in: logged out -> not_logged_in, and no SMS entry point is touched."""
    def test_logged_out(self):
        with mock.patch.object(super_hist, "_require_login", side_effect=super_hist.LoginRequired("login")), \
                mock.patch.object(super_hist, "start_login", _no_sms), mock.patch.object(super_hist, "_auto_login", _no_sms):
            out = super_hist.grocery_gate_check()
        self.assertEqual((out["status"], out["login"]), ("not_logged_in", "none"))

    def test_logged_in_blocked_error(self):
        with mock.patch.object(super_hist, "_require_login", return_value=None):
            self.assertEqual(super_hist.grocery_gate_check()["status"], "logged_in")
        with mock.patch.object(super_hist, "_require_login", side_effect=super_hist.SiteBlocked("x")):
            self.assertEqual(super_hist.grocery_gate_check()["status"], "site_blocked")
        with mock.patch.object(super_hist, "_require_login", side_effect=super_hist.SiteError("x")):
            self.assertEqual(super_hist.grocery_gate_check()["status"], "site_error")

    def test_production_gate_is_check_only(self):
        with mock.patch.object(g, "FIXTURES", None):
            self.assertIs(sw._sh_gate(), super_hist.grocery_gate_check)


class ShapeTests(unittest.TestCase):
    def line(self, **kw):
        base = {"item": "חלב", "input": "חלב", "product_id": "1", "product_name": "חלב 3%", "price": 7.0, "qty": 2,
                "confidence": "high", "flags": [], "to_check": False, "needs_choice": False, "pack": "1 ל'",
                "unit_price": 7.0, "link_code": "1", "link_qty": 2}
        base.update(kw)
        return base

    def test_states_and_totals(self):
        r = {"items": 3, "site_errors": {}, "blocked": {}, "urls": {}, "result": {},
             "lines": {"rami_levy": [self.line(), self.line(item="ביצים", flags=["אין מארז 30, נבחר 12"], pack="12"),
                                     self.line(item="קולה", price=None, product_id=None)],
                       "shufersal": [self.line(price=6.0), self.line(item="ביצים", pack="18"),
                                     self.line(item="קולה", needs_choice=True)]}}
        res, carts = sw.build_result(r, ["rami_levy", "shufersal"], {}, {})
        s = res["sites"]
        self.assertEqual((s["rami_levy"]["found"], s["shufersal"]["found"]), (2, 2))
        self.assertEqual(res["common_items"], 2)
        self.assertEqual((s["rami_levy"]["common_total"], s["shufersal"]["common_total"]), (28.0, 26.0))
        self.assertEqual(res["cheapest"], {"site": "shufersal", "common_total": 26.0})
        self.assertEqual(s["rami_levy"]["delta_vs_cheapest"], 2.0)
        self.assertEqual(res["missing"], [{"item": "קולה", "sites": ["rami_levy"]}])
        self.assertEqual([x["item"] for x in res["substituted"]], ["ביצים"])
        self.assertEqual(res["review"][0]["site"], "shufersal")
        self.assertEqual(res["differs"], [{"item": "ביצים", "packs": {"rami_levy": "12", "shufersal": "18"}}])
        self.assertEqual(s["super_hist"]["status"], "skipped")
        self.assertIn("all", carts["rami_levy"])

    def test_low_confidence_and_kosher_are_review(self):
        for kw in ({"confidence": "low"}, {"to_check": True}, {"flags": ["לא נמצא בד״ץ"]}):
            self.assertEqual(sw._cell(self.line(**kw))["state"], "review", kw)


class StartCartUnchanged(unittest.TestCase):
    def test_busy_is_still_a_value_error(self):
        self.assertTrue(issubclass(g.RunnerBusy, ValueError))


if __name__ == "__main__":
    unittest.main()


class CallbackApproveTests(Base):
    """s6 (Ben kept the callback approve): approving a super_hist_cart_batch with the callback token still needs the
    unguessable 18-hex approval id, a pending row inside the 900 s TTL and a single atomic claim; nothing in 0024
    creates AND approves in one call. Runs the REAL approvals module (loaded privately: other test modules stub it)."""

    def setUp(self):
        super().setUp()
        import importlib.util
        path = Path(sw.__file__).with_name("approvals.py")
        spec = importlib.util.spec_from_file_location("command_center._approvals_real_0024", path)
        self.ap = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.ap)
        self.ran = []
        self.ap.register_action("super_hist_cart_batch", lambda payload: self.ran.append(payload) or {"ok": True})
        self.p2 = mock.patch.object(api, "approvals", self.ap)
        self.p2.start()

    def tearDown(self):
        self.p2.stop()
        super().tearDown()

    def test_needs_id_ttl_and_one_claim(self):
        ident = self.ap.create("super_hist_cart_batch", {"lines": []})
        self.assertRegex(ident, r"^[0-9a-f]{18}$")
        for path in ("/v1/approvals/approve", "/v1/approvals/" + ident[:-1] + "/approve",
                     "/v1/approvals/" + ident.upper() + "/approve", "/v1/approvals/" + ident + "/approve/"):
            self.assertEqual(self.call("POST", path, {})[0], 401, path)        # no id / malformed id: not even routed
        st, j = self.call("POST", "/v1/approvals/" + "0" * 18 + "/approve", {"via": "web"})
        self.assertEqual((st, j["status"]), (200, "unknown"))                  # a guessed id executes nothing
        self.assertEqual(self.ran, [])
        old = self.ap.create("super_hist_cart_batch", {"lines": []})
        sw.connection.execute("UPDATE approvals SET created=created-? WHERE id=?", (self.ap.TTL_SECONDS + 1, old))
        sw.connection.commit()
        st, j = self.call("POST", f"/v1/approvals/{old}/approve", {"via": "web"})
        self.assertEqual(j["status"], "expired")                                # past the TTL: never executes
        self.assertEqual(self.ran, [])
        st, j = self.call("POST", f"/v1/approvals/{ident}/approve", {"via": "web", "actor": "ben@web"})
        self.assertEqual((st, j["status"], j["already_decided"]), (200, "executed", False))
        st, j = self.call("POST", f"/v1/approvals/{ident}/approve", {"via": "web"})
        self.assertEqual((j["already_decided"], len(self.ran)), (True, 1))     # one claim; a replay is a no-op
        self.assertEqual(self.call("POST", f"/v1/approvals/{ident}/approve", {}, auth=None)[0], 401)

    def test_0024_never_decides(self):
        def no_decide(*_a, **_k):
            raise AssertionError("0024 route decided an approval")
        job = self.done_job()
        made = []

        def propose(lines, run_id=None):
            made.append(self.ap.create("super_hist_cart_batch", {"lines": lines}))
            return {"status": "pending_approval", "approval_id": made[-1], "changes": [{}], "skipped": []}
        with mock.patch.object(self.ap, "decide", no_decide), mock.patch.object(self.ap, "approve", no_decide), \
                mock.patch.object(super_hist, "propose_batch", propose):
            st, j = self.call("POST", "/v1/shopping/cart", {"job_id": job["job_id"], "site": "super_hist",})
            self.assertEqual((st, j["status"]), (202, "pending_approval"))
            self.call("POST", "/v1/shopping/cart", {"job_id": job["job_id"], "site": "super_hist"})
        row = sw.connection.execute("SELECT status FROM approvals WHERE id=?", (made[0],)).fetchone()
        self.assertEqual((row[0], self.ran, len(made)), ("pending", [], 1))     # created, never approved
        src = Path(sw.__file__).read_text()
        self.assertNotIn(".decide(", src)
        self.assertNotIn(".approve(", src)
