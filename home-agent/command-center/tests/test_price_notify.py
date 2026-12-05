"""pricewatch r1: the price notification outbox over the real CC HTTP handler. The narrow notify token opens exactly
POST /v1/notify/price; Hermes reads/acks with the callback token; the recipient is always Ben's DM; no chat/group field."""
import http.client
import json
import os
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import shopping_helpers  # noqa: F401,E402  (fake database for importing api)
from command_center import api, price_notify  # noqa: E402

CB = "cb-" + "p" * 30
NT = "nt-" + "q" * 30


class OutboxHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p1 = mock.patch.object(api, "CALLBACK_TOKEN", CB)
        cls.p2 = mock.patch.object(api, "PRICE_NOTIFY_TOKEN", NT)
        cls.p1.start(); cls.p2.start()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), api.API)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown(); cls.srv.server_close()
        cls.p1.stop(); cls.p2.stop()

    def setUp(self):
        price_notify.connection.execute("DELETE FROM price_notifications")
        price_notify.connection.commit()
        price_notify._recent.clear()

    def call(self, method, path, body=None, auth=None, cb=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        h = {"Content-Type": "application/json"}
        if auth:
            h["Authorization"] = "Bearer " + auth
        if cb:
            h["X-Command-Center-Callback"] = cb
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse(); raw = r.read(); c.close()
        return r.status, json.loads(raw or b"null")

    def post(self, body, auth=NT):
        return self.call("POST", "/v1/notify/price", body, auth=auth)

    def test_enqueue_pending_ack_flow(self):
        st, b = self.post({"kind": "price_drop", "text": "📉 שעון ירד ל-$22.10", "item_id": 12, "dedupe_key": "12:price_drop:2026-10-28"})
        self.assertEqual((st, b["status"], b["recipient"]), (202, "pending", "ben_dm"))
        st, d = self.post({"kind": "price_drop", "text": "again", "item_id": 12, "dedupe_key": "12:price_drop:2026-10-28"})
        self.assertEqual((st, d["error"], d["id"]), (409, "duplicate", b["id"]))
        st, p = self.call("GET", "/v1/notify/price/pending", cb=CB)
        self.assertEqual((st, len(p["items"]), p["items"][0]["text"], p["recipient"]), (200, 1, "📉 שעון ירד ל-$22.10", "ben_dm"))
        st, a = self.call("POST", "/v1/notify/price/ack", {"id": b["id"]}, cb=CB)
        self.assertEqual((st, a["status"]), (200, "delivered"))
        self.assertEqual(self.call("POST", "/v1/notify/price/ack", {"id": b["id"]}, cb=CB)[0], 200)   # idempotent
        self.assertEqual(self.call("GET", "/v1/notify/price/pending", cb=CB)[1]["items"], [])

    def test_dead_status_is_terminal_and_frees_the_head(self):
        """pricewatch r8 (איפכא r7 m-2): Hermes closes items it will never send with status "dead"; pending never
        lists them again, so 20+ dead rows at the head can't hide a newer alert; the first terminal status wins."""
        ids = ["%018x" % (0xd000 + i) for i in range(26)]
        for i, ident in enumerate(ids):
            price_notify.connection.execute(
                "INSERT INTO price_notifications(id,kind,text,item_id,dedupe_key,recipient,created_at) VALUES(?,?,?,?,?,?,?)",
                (ident, "price_drop", "t%d" % i, i, "dead-test-%d" % i, "ben_dm", "2026-10-28T08:%02d:00+00:00" % i))
        price_notify.connection.commit()
        first = self.call("GET", "/v1/notify/price/pending", cb=CB)[1]["items"]
        self.assertEqual([x["id"] for x in first], ids[:20])
        for ident in ids[:25]:
            st, a = self.call("POST", "/v1/notify/price/ack", {"id": ident, "status": "dead"}, cb=CB)
            self.assertEqual((st, a["status"]), (200, "dead"))
        self.assertEqual([x["id"] for x in self.call("GET", "/v1/notify/price/pending", cb=CB)[1]["items"]], ids[25:])
        st, a = self.call("POST", "/v1/notify/price/ack", {"id": ids[0]}, cb=CB)          # first terminal status wins
        self.assertEqual((st, a["status"]), (200, "dead"))
        st, a = self.call("POST", "/v1/notify/price/ack", {"id": ids[25], "status": "delivered"}, cb=CB)
        self.assertEqual((st, a["status"]), (200, "delivered"))
        st, a = self.call("POST", "/v1/notify/price/ack", {"id": ids[25], "status": "dead"}, cb=CB)
        self.assertEqual((st, a["status"]), (200, "delivered"))
        for bad in ("pending", "DEAD", 1, None, ""):
            self.assertEqual(self.call("POST", "/v1/notify/price/ack", {"id": ids[1], "status": bad}, cb=CB)[0], 400, bad)
        row = price_notify.connection.execute("SELECT status, delivered_at FROM price_notifications WHERE id=?",
                                              (ids[1],)).fetchone()
        self.assertEqual(tuple(row), ("dead", None))
        self.assertEqual(self.call("POST", "/v1/notify/price/ack", {"id": ids[2], "status": "dead"}, auth=NT)[0], 401)

    def test_narrow_token_opens_only_the_outbox(self):
        self.assertEqual(self.call("GET", "/v1/notify/price/pending", auth=NT)[0], 401)
        self.assertEqual(self.call("POST", "/v1/notify/price/ack", {"id": "0" * 18}, auth=NT)[0], 401)
        self.assertEqual(self.call("GET", "/v1/expenses/status", auth=NT)[0], 401)
        self.assertEqual(self.call("POST", "/v1/approvals/" + "0" * 18 + "/approve", {}, auth=NT)[0], 401)
        self.assertEqual(self.post({"kind": "price_drop", "text": "x"}, auth="wrong")[0], 401)
        self.assertEqual(self.post({"kind": "price_drop", "text": "x"}, auth=None)[0], 401)
        # the callback token cannot enqueue
        self.assertEqual(self.call("POST", "/v1/notify/price", {"kind": "price_drop", "text": "x"}, cb=CB)[0], 401)
        # full token still works everywhere (admin)
        self.assertEqual(self.post({"kind": "price_drop", "text": "x", "dedupe_key": "a"}, auth="test")[0], 202)

    def test_no_recipient_fields_and_validation(self):
        for extra in ({"chat_id": 1}, {"recipient": "group"}, {"group_id": -100}, {"to": "x"}):
            st, b = self.post({"kind": "price_drop", "text": "x", **extra})
            self.assertEqual((st, b["error"]), (400, "bad_request"), extra)
        for bad in ({"kind": "broadcast", "text": "x"}, {"kind": "price_drop", "text": ""},
                    {"kind": "price_drop", "text": "x" * 1001}, {"kind": "price_drop", "text": "x", "item_id": "1"},
                    {"kind": "price_drop", "text": "x", "dedupe_key": "bad key!"}):
            self.assertEqual(self.post(bad)[0], 400, bad)

    def test_rate_limit_applies_to_every_kind(self):
        for i in range(price_notify.PER_MIN):
            self.assertEqual(self.post({"kind": "price_drop", "text": "x", "dedupe_key": f"k{i}"})[0], 202)
        st, b = self.post({"kind": "price_drop", "text": "x", "dedupe_key": "k-over"})
        self.assertEqual((st, b["error"]), (429, "rate_limited"))
        st, b = self.post({"kind": "credit_guard", "text": "⏸️", "dedupe_key": "credit_guard:2026-10"})
        self.assertEqual((st, b["error"]), (429, "rate_limited"))     # r2 m-1: system kinds are limited too

    def test_system_kinds_once_per_day_whatever_the_key(self):     # איפכא's 40/40 flood
        codes = [self.post({"kind": "credit_guard", "text": "⏸️", "dedupe_key": f"flood{i}"})[0] for i in range(4)]
        self.assertEqual(codes, [202, 409, 409, 409])
        price_notify._recent.clear()
        self.assertEqual(self.post({"kind": "vendor_inactive", "text": "⚠️"})[0], 202)
        self.assertEqual(self.post({"kind": "vendor_inactive", "text": "⚠️", "dedupe_key": "other"})[0], 409)
        rows = price_notify.connection.execute("SELECT dedupe_key FROM price_notifications ORDER BY dedupe_key").fetchall()
        self.assertTrue(all(r[0].startswith(("credit_guard:", "vendor_inactive:")) for r in rows))

    def test_daily_cap_counts_all_kinds(self):
        with mock.patch.object(price_notify, "PER_MIN", 1000):
            for i in range(price_notify.PER_DAY):
                self.assertEqual(self.post({"kind": "back_in_stock", "text": "x", "dedupe_key": f"d{i}"})[0], 202)
            self.assertEqual(self.post({"kind": "vendor_inactive", "text": "x"})[0], 429)

    def test_non_ascii_authorization_is_a_clean_401(self):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        c.putrequest("POST", "/v1/notify/price")
        c.putheader("Authorization", "Bearer \xe9\xe9".encode("latin-1"))
        c.putheader("Content-Length", "2"); c.endheaders(b"{}")
        r = c.getresponse(); r.read(); c.close()
        self.assertEqual(r.status, 401)


if __name__ == "__main__":
    unittest.main()
