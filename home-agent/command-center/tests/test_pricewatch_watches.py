"""pw-hermes-tools: Command Center's read + approval-gated add on the NEW price tracker, against a fake pricewatch-api on
127.0.0.1 that enforces pricewatch r8.2's wire contract (Host allowlist, Bearer front token, Origin on writes, problem+json).
No store, no Bright Data, no network beyond loopback (asserted). Fake token / URLs only.
"""
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import shopping_helpers  # noqa: F401,E402  (fake database)
import importlib  # noqa: E402
from command_center import pricewatch_watches as pw  # noqa: E402
from command_center.database import connection  # noqa: E402


def _real_approvals():
    """Some older suites (test_calendar_series_api, test_tasks_store) put a FAKE command_center.approvals into sys.modules at
    import time; under full discovery this module would then bind the fake. Use the real module, and leave theirs in place."""
    m = sys.modules.get("command_center.approvals")
    if m is not None and hasattr(m, "decide"):
        return m
    saved = sys.modules.pop("command_center.approvals", None)
    try:
        return importlib.import_module("command_center.approvals")
    finally:
        if saved is not None:
            sys.modules["command_center.approvals"] = saved


approvals = _real_approvals()
_PW_APPROVALS = pw.approvals


def setUpModule():
    pw.approvals = approvals            # pricewatch_watches may have been imported while the fake was in sys.modules


def tearDownModule():
    pw.approvals = _PW_APPROVALS

TOKEN = "pwfront-" + "t" * 30
ORIGIN = "http://command-center.internal"
HA = Path(__file__).resolve().parents[2]
_real_connect = socket.socket.connect
NET = []


def _guard(self, address):
    host = address[0] if isinstance(address, tuple) else str(address)
    if host not in ("127.0.0.1", "::1"):
        NET.append(host)
        raise OSError("network disabled in tests")
    return _real_connect(self, address)


STORES = [{"id": "amazon", "name": "Amazon", "name_he": "אמזון", "hosts": ["amazon.com", "www.amazon.com"], "fetcher": "bd_dataset"},
          {"id": "aliexpress", "name": "AliExpress", "name_he": "עלי אקספרס", "hosts": ["www.aliexpress.com", "aliexpress.com"], "fetcher": "bd_dataset"},
          {"id": "lior", "name": "Lior Electric", "name_he": "ליאור חשמל", "hosts": ["www.lior-electric.co.il"], "fetcher": "bd_unlocker"}]


class FakePW:
    def __init__(self):
        self.items, self.calls, self.post_status = [], [], None

    def handler(self):
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, st, body):
                raw = json.dumps(body).encode()
                self.send_response(st); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)

            def prob(self, st, code):
                self.send(st, {"code": code, "error": code, "status": st, "label_he": "בעיה " + code})

            def go(self, m):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                fake.calls.append((m, self.path, dict(self.headers), body))
                if self.headers.get("Host") != "pricewatch-api:8091":
                    return self.prob(421, "bad_host")
                if self.headers.get("Authorization") != "Bearer " + TOKEN:
                    return self.prob(401, "unauthenticated")
                if m != "GET" and (self.headers.get("Origin") != ORIGIN or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin")):
                    return self.prob(403, "origin_forbidden")
                if self.path == "/api/v1/pricewatch/stores" and m == "GET":
                    return self.send(200, {"stores": STORES})
                if self.path == "/api/v1/pricewatch/items" and m == "GET":
                    return self.send(200, {"items": list(reversed(fake.items)), "unlocker": {"adds_remaining": 2},
                                           "next_check_at": "2026-11-02T06:00:00+02:00", "last_checked_at": None})
                if self.path == "/api/v1/pricewatch/items" and m == "POST":
                    if fake.post_status:
                        return self.prob(fake.post_status, "duplicate" if fake.post_status == 409 else "rate_limited")
                    if set(body) - {"url", "target_price"}:
                        return self.prob(400, "validation_failed")
                    store = "aliexpress" if "aliexpress" in body["url"] else "amazon"
                    it = {"id": len(fake.items) + 1, "store": store, "store_name_he": "x", "url": body["url"], "status": "pending",
                          "target_price": body["target_price"]}
                    fake.items.append(it)
                    return self.send(202, {"item": it, "job_id": "7", "poll_after_s": 10})
                return self.prob(404, "not_found")

            def do_GET(self): self.go("GET")
            def do_POST(self): self.go("POST")
        return H


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p_net = mock.patch.object(socket.socket, "connect", _guard); cls.p_net.start()
        pw.register_actions()

    @classmethod
    def tearDownClass(cls):
        cls.p_net.stop()
        assert not NET, NET

    def setUp(self):
        self.fake = FakePW()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), self.fake.handler())
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        tf = Path(self.tmp.name) / "front_token"; tf.write_text(TOKEN + "\n")
        self.env = mock.patch.dict(os.environ, {"PRICEWATCH_API_URL": f"http://127.0.0.1:{self.srv.server_address[1]}",
                                                "PRICEWATCH_API_TOKEN_FILE": str(tf), "PRICEWATCH_CC_ORIGIN": ORIGIN})
        self.env.start()
        connection.execute("DELETE FROM approvals"); connection.commit()

    def tearDown(self):
        self.env.stop(); self.srv.shutdown(); self.srv.server_close(); self.tmp.cleanup()

    def cards(self):
        return connection.execute("SELECT id,status,payload FROM approvals WHERE action='pricewatch_add'").fetchall()

    def ali(self, n):
        for i in range(n):
            self.fake.items.append({"id": i + 1, "store": "aliexpress", "url": f"https://www.aliexpress.com/item/{100000 + i}.html", "status": "ok"})

    def posts(self):
        return [c for c in self.fake.calls if c[0] == "POST"]

    def assertNoToken(self, out):
        self.assertNotIn(TOKEN, json.dumps(out, ensure_ascii=False))


class Read(Base):
    def test_status_lists_items_counts_and_cap(self):
        self.ali(3); self.fake.items.append({"id": 9, "store": "amazon", "url": "https://www.amazon.com/dp/B000000001", "status": "ok",
                                             "current_price": 10.5, "secret_internal": "x"})
        out = pw.status({})
        self.assertEqual(out["status"], "ok"); self.assertEqual(out["count"], 4)
        self.assertEqual(out["per_store"], {"aliexpress": 3, "amazon": 1})
        self.assertEqual(out["aliexpress"], {"count": 3, "max": 20, "can_add": True})
        self.assertEqual(out["israeli_store_adds_remaining_today"], 2)
        self.assertNotIn("secret_internal", out["items"][0])
        self.assertEqual(self.posts(), []); self.assertNoToken(out)
        self.assertEqual(self.fake.calls[0][2].get("Sec-Fetch-Site"), None)

    def test_truncates_to_50(self):
        self.ali(20)
        for i in range(40):
            self.fake.items.append({"id": 100 + i, "store": "amazon", "status": "ok"})
        out = pw.status({}); self.assertEqual(len(out["items"]), 50); self.assertTrue(out["truncated"])

    def test_not_configured_and_unavailable_fail_closed(self):
        with mock.patch.dict(os.environ, {"PRICEWATCH_API_TOKEN_FILE": "/nonexistent/x"}):
            self.assertEqual(pw.status({})["status"], "not_configured")
            self.assertEqual(pw.propose_add({"url": "https://www.amazon.com/dp/B000000001"})["status"], "not_configured")
        with mock.patch.dict(os.environ, {"PRICEWATCH_API_URL": "http://127.0.0.1:1"}):
            self.assertEqual(pw.status({})["status"], "unavailable")
        with mock.patch.dict(os.environ, {"PRICEWATCH_API_URL": "https://evil.example"}):
            self.assertEqual(pw.status({})["status"], "not_configured")
        self.assertEqual(self.cards(), [])

    def test_short_token_is_not_a_token(self):
        Path(os.environ["PRICEWATCH_API_TOKEN_FILE"]).write_text("short")
        self.assertEqual(pw.status({})["status"], "not_configured")


class Propose(Base):
    def test_valid_proposal_creates_one_card_and_adds_nothing(self):
        out = pw.propose_add({"url": "https://www.amazon.com/dp/B000000001?tag=x", "target_price": "99.9"})
        self.assertEqual(out["status"], "pending_approval")
        c = self.cards(); self.assertEqual(len(c), 1); self.assertEqual(c[0][1], "pending")
        p = json.loads(c[0][2]); self.assertEqual(p["store"], "amazon"); self.assertEqual(p["target_price"], 99.9)
        self.assertIn("אמזון", p["summary"]); self.assertNotIn("tag=x", p["summary"])
        self.assertEqual(approvals.summarize("pricewatch_add", p), p["summary"])
        self.assertEqual(self.posts(), [])
        self.assertEqual(self.fake.items, [])

    def test_card_shows_the_host(self):
        out = pw.propose_add({"url": "https://www.aliexpress.com/item/1005001234.html"})
        self.assertEqual(out["status"], "pending_approval")
        p = json.loads(self.cards()[0][2])
        self.assertIn("www.aliexpress.com", p["summary"]); self.assertIn("1005001234.html", p["summary"])
        self.assertIn("www.aliexpress.com", out["text"])

    def test_card_strips_each_of_alm_ls_ps_bom(self):        # r2 (איפכא r1 review): U+061C, U+2028, U+2029, U+FEFF
        from urllib.parse import quote
        for c in (0x061C, 0x2028, 0x2029, 0xFEFF):
            with self.subTest(ch=hex(c)):
                ch = chr(c); url = "https://www.amazon.com/dp/" + quote("B0" + ch + "x" + ch, safe="")
                out = pw.propose_add({"url": url, "target_price": "10"})
                self.assertEqual(out["status"], "pending_approval", out)
                p = [json.loads(r[2]) for r in self.cards() if json.loads(r[2])["url"] == url][0]
                self.assertNotIn(ch, p["summary"]); self.assertNotIn(ch, out["text"]); self.assertIn("B0x", p["summary"])
                self.assertEqual(pw._clean("a" + ch + "b", 10), "ab")

    def test_card_strips_bidi_and_control_characters(self):
        bad = "".join(chr(c) for c in [0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067, 0x2068, 0x2069, 0x200E, 0x200F,
                                       0x01, 0x09, 0x0A, 0x1B, 0x7F, 0x85, 0x9B, 0x9F])
        from urllib.parse import quote
        url = "https://www.amazon.com/dp/" + quote("B0" + bad + "evil" + chr(0x202E) + "gpj.exe", safe="")
        out = pw.propose_add({"url": url, "target_price": "10"})
        self.assertEqual(out["status"], "pending_approval", out)
        p = json.loads(self.cards()[0][2])
        for ch in bad + chr(0x202E):
            self.assertNotIn(ch, p["summary"], hex(ord(ch))); self.assertNotIn(ch, out["text"], hex(ord(ch)))
        self.assertIn("B0evilgpj.exe", p["summary"]); self.assertIn("www.amazon.com", p["summary"])
        self.assertLessEqual(len(p["summary"]), 160)
        self.assertEqual(approvals.summarize("pricewatch_add", p), p["summary"])
        self.assertEqual(p["url"], url)                       # the stored URL itself is untouched (pricewatch-api validates it)

    def test_clean_helper(self):
        self.assertEqual(pw._clean("a\u202eb\u2066c\u200fd\x00e\x9bf", 99), "abcdef")
        self.assertEqual(pw._clean("x" * 50, 10), "x" * 10)

    def test_bad_inputs_no_card(self):
        for body, want in (({"url": "http://www.amazon.com/dp/B000000001"}, "invalid_url"),
                           ({"url": "https://www.amazon.com/dp/B0 00"}, "invalid_url"),
                           ({"url": "https://user:pw@www.amazon.com/dp/B000000001"}, "invalid_url"),
                           ({"url": "https://www.ebay.com/itm/1"}, "unsupported_store"),
                           ({"url": "https://www.amazon.com/dp/B000000001", "target_price": "-1"}, "invalid_target"),
                           ({"url": "https://www.amazon.com/dp/B000000001", "target_price": "abc"}, "invalid_target"),
                           ({}, "invalid_url")):
            self.assertEqual(pw.propose_add(body)["status"], want, body)
        self.assertEqual(self.cards(), [])
        self.assertIn("ליאור חשמל", pw.propose_add({"url": "https://www.ebay.com/itm/1"})["allowed"])

    def test_aliexpress_cap_20_at_proposal(self):
        self.ali(19)
        self.assertEqual(pw.propose_add({"url": "https://www.aliexpress.com/item/200001.html"})["status"], "pending_approval")
        self.ali(1)
        out = pw.propose_add({"url": "https://www.aliexpress.com/item/200002.html"})
        self.assertEqual((out["status"], out["count"], out["max"]), ("ALIEXPRESS_CAP", 20, 20))
        self.assertEqual(len(self.cards()), 1)
        # Amazon is not capped by the AliExpress limit
        self.assertEqual(pw.propose_add({"url": "https://www.amazon.com/dp/B000000002"})["status"], "pending_approval")


class Approve(Base):
    def test_approve_adds_once_through_the_api(self):
        out = pw.propose_add({"url": "https://www.amazon.com/dp/B000000001", "target_price": 50})
        res = approvals.decide(out["approval_id"], "approve", via="button", actor="Ben")
        self.assertEqual(res["status"], "executed", res)
        posts = self.posts(); self.assertEqual(len(posts), 1)
        m, path, h, body = posts[0]
        self.assertEqual((path, body), ("/api/v1/pricewatch/items", {"url": "https://www.amazon.com/dp/B000000001", "target_price": 50.0}))
        self.assertEqual(h.get("Origin"), ORIGIN); self.assertIsNone(h.get("Sec-Fetch-Site")); self.assertEqual(h.get("Host"), "pricewatch-api:8091")
        self.assertTrue(res["result"]["added"]); self.assertNoToken(res)
        again = approvals.decide(out["approval_id"], "approve", via="button", actor="Ben")
        self.assertEqual(len(self.posts()), 1, again)                 # one approval = one add

    def test_deny_adds_nothing(self):
        out = pw.propose_add({"url": "https://www.amazon.com/dp/B000000001"})
        approvals.decide(out["approval_id"], "deny", via="button", actor="Ben")
        self.assertEqual(self.posts(), [])

    def test_aliexpress_cap_rechecked_on_approve(self):
        self.ali(19)
        out = pw.propose_add({"url": "https://www.aliexpress.com/item/300001.html"})
        self.ali(1)                                   # another add (the web tab) reached 20 meanwhile
        res = approvals.decide(out["approval_id"], "approve", via="button", actor="Ben")
        self.assertEqual(res["status"], "failed"); self.assertIn("ALIEXPRESS_CAP", res["error"])
        self.assertEqual(self.posts(), [])

    def test_api_refusal_is_a_failed_card_with_its_label(self):
        out = pw.propose_add({"url": "https://www.amazon.com/dp/B000000001"})
        self.fake.post_status = 409
        res = approvals.decide(out["approval_id"], "approve", via="button", actor="Ben")
        self.assertEqual(res["status"], "failed"); self.assertTrue(res["error"].startswith("duplicate: "))
        self.assertNoToken(res)

    def test_missing_origin_never_writes(self):
        out = pw.propose_add({"url": "https://www.amazon.com/dp/B000000001"})
        with mock.patch.dict(os.environ, {"PRICEWATCH_CC_ORIGIN": ""}):
            res = approvals.decide(out["approval_id"], "approve", via="button", actor="Ben")
        self.assertEqual(res["status"], "failed"); self.assertIn("not_configured", res["error"]); self.assertEqual(self.posts(), [])


class Wiring(unittest.TestCase):
    def test_mcp_tools_and_hermes_allowlist(self):
        names = []

        class FakeMCP:
            def tool(self, *a, **k):
                def deco(fn):
                    names.append(fn.__name__); return fn
                return deco
        from command_center import mcp_tools
        mcp_tools.register_all(FakeMCP(), object())
        self.assertIn("pricewatch_status", names); self.assertIn("propose_pricewatch_add", names)
        text = (HA / "hermes" / "config.yaml").read_text(encoding="utf-8")
        for t in ("pricewatch_status", "propose_pricewatch_add"):
            self.assertEqual(text.count("        - " + t + "\n"), 1)

    def test_module_never_fetches_a_store(self):
        src = Path(pw.__file__).read_text(encoding="utf-8")
        for bad in ("brightdata", "BRIGHTDATA", "amazon.com/", "aliexpress.com/", "subprocess", "socket."):
            self.assertNotIn(bad, src)


if __name__ == "__main__":
    unittest.main()
