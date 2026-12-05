"""/v1/shopping/* over the real CC HTTP handler (loopback, temp store): auth (full token vs callback token on EXACT
method+path only), added_by decided server-side, two stacked lists, 409/404/400/503, clear-checked + undo."""
import http.client
import json
import os
import threading
import sys
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shopping_helpers import JsonStoreMixin, g, shopping  # noqa: F401  (sets up the fake database)
from command_center import api  # noqa: E402

CB = "cb-" + "x" * 30   # test-only value; the real token is never in tests, logs or output


class Http(JsonStoreMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.p_cb = mock.patch.object(api, "CALLBACK_TOKEN", CB)
        self.p_tok = mock.patch.object(api, "TOKEN", "full-test-token")
        self.p_cb.start()
        self.p_tok.start()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), api.API)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.p_cb.stop()
        self.p_tok.stop()
        super().tearDown()

    def call(self, method, path, body=None, auth="cb"):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        h = {"Content-Type": "application/json"}
        if auth == "cb":
            h["X-Command-Center-Callback"] = CB
        elif auth == "full":
            h["Authorization"] = "Bearer full-test-token"
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        out = (r.status, json.loads(r.read() or b"null"))
        c.close()
        return out

    def add(self, text, **kw):
        st, j = self.call("POST", "/v1/shopping/add", {"text": text, **kw})
        self.assertEqual(st, 200, j)
        return j

    # ---- auth
    def test_callback_token_reaches_exactly_the_shopping_routes(self):
        self.assertEqual(self.call("GET", "/v1/shopping/list")[0], 200)
        self.assertEqual(self.call("GET", "/v1/shopping/list?x=1")[0], 200)
        for m, p in (("POST", "/v1/grocery/add"), ("POST", "/v1/grocery/clear"), ("GET", "/v1/shopping/listx"),
                     ("POST", "/v1/shopping/list"), ("GET", "/v1/shopping/add"), ("POST", "/v1/shopping/"),
                     ("POST", "/v1/shopping/add/../../grocery/clear"), ("GET", "/v1/host/status"),
                     ("POST", "/v1/super-hist/deals")):
            self.assertEqual(self.call(m, p, {} if m == "POST" else None)[0], 401, (m, p))

    def test_no_or_wrong_token_is_401(self):
        self.assertEqual(self.call("GET", "/v1/shopping/list", auth=None)[0], 401)
        self.assertEqual(self.call("POST", "/v1/shopping/add", {"text": "חלב"}, auth=None)[0], 401)
        with mock.patch.object(api, "CALLBACK_TOKEN", ""):     # callback token unset -> never matches
            self.assertEqual(self.call("GET", "/v1/shopping/list")[0], 401)

    def test_full_token_works_and_is_marked_api(self):
        st, j = self.call("POST", "/v1/shopping/add", {"text": "חלב"}, auth="full")
        self.assertEqual(st, 200)
        self.assertEqual(j["items"][0]["item"]["added_by"], "api")

    def test_added_by_is_server_side(self):
        j = self.add("חלב", _via="telegram", added_by="mallory")
        self.assertEqual(j["items"][0]["item"]["added_by"], "web:ben")

    # ---- list shape
    def test_empty_start_and_two_lists(self):
        st, j = self.call("GET", "/v1/shopping/list")
        self.assertEqual((st, j["rev"], j["unchecked"], j["checked"], j["undo"]), (200, 0, [], [], None))
        a = self.add("חלב, 2 מלפפון")
        mid = a["items"][0]["item"]["id"]
        st, j = self.call("POST", "/v1/shopping/check", {"id": mid, "base_rev": a["rev"]})
        self.assertEqual(st, 200)
        lst = j["list"]
        self.assertEqual([e["item"] for e in lst["unchecked"]], ["מלפפון"])
        self.assertEqual([e["id"] for e in lst["checked"]], [mid])
        self.assertTrue(lst["checked"][0]["checked"])
        self.assertEqual(lst["counts"], {"unchecked": 1, "checked": 1})
        self.assertEqual(lst["unchecked"][0]["qty"], 2)

    def test_structured_add_and_update(self):
        st, j = self.call("POST", "/v1/shopping/add", {"item": "עגבניות", "qty": 1.5, "unit": "kg",
                                                       "category": "ירקות"})
        self.assertEqual(st, 200)
        e = j["items"][0]["item"]
        self.assertEqual((e["qty"], e["unit"], e["category"]), (1.5, "kg", "ירקות"))
        st, j = self.call("POST", "/v1/shopping/update", {"id": e["id"], "qty": 3, "unit": "unit",
                                                          "note": "שרי", "base_rev": j["rev"]})
        self.assertEqual(st, 200, j)
        self.assertEqual((j["item"]["qty"], j["item"]["unit"], j["item"]["note"]), (3, "unit", "שרי"))
        self.assertIsNone(self.add("ביצים")["items"][0]["item"]["category"])     # never auto-filled

    def test_validation_400(self):
        for body in ({}, {"item": "x", "qty": "lots"}, {"item": "x", "qty": 2, "unit": "box"},
                     {"item": "x", "qty": -1}):
            self.assertEqual(self.call("POST", "/v1/shopping/add", body)[0], 400, body)
        self.assertEqual(self.call("POST", "/v1/shopping/check", {})[0], 400)
        self.assertEqual(self.call("POST", "/v1/shopping/check", {"id": "it_x", "base_rev": "abc"})[0], 400)
        self.assertEqual(self.call("POST", "/v1/shopping/update", {"id": "it_x"})[0], 400)

    # ---- conflicts, not found, idempotency
    def test_409_only_for_the_same_item(self):
        j = self.add("חלב, ביצים")
        milk, eggs = (x["item"]["id"] for x in j["items"])
        base = j["rev"]
        self.call("POST", "/v1/shopping/check", {"id": eggs})              # Telegram/other tab, no base_rev
        st, j2 = self.call("POST", "/v1/shopping/check", {"id": milk, "base_rev": base})
        self.assertEqual(st, 200)                                         # unrelated change: no conflict
        st, j3 = self.call("POST", "/v1/shopping/uncheck", {"id": eggs, "base_rev": base})
        self.assertEqual(st, 409)
        self.assertEqual(j3["error"], "conflict")
        self.assertEqual(j3["conflict"], {"kind": "changed", "id": eggs})
        self.assertIn("unchecked", j3["list"])                            # the screen re-renders from it

    def test_removed_meanwhile_is_409_and_repeat_remove_is_200(self):
        j = self.add("חלב")
        mid, base = j["items"][0]["item"]["id"], j["rev"]
        st, r = self.call("POST", "/v1/shopping/remove", {"id": mid, "base_rev": base})
        self.assertEqual((st, r["item"]["id"]), (200, mid))
        st, r = self.call("POST", "/v1/shopping/check", {"id": mid, "base_rev": base})
        self.assertEqual((st, r["conflict"]["kind"]), (409, "removed"))
        st, r = self.call("POST", "/v1/shopping/remove", {"id": mid})
        self.assertEqual((st, r.get("already_removed")), (200, True))
        st, r = self.call("POST", "/v1/shopping/check", {"id": "it_000000000000"})
        self.assertEqual((st, r["error"]), (404, "not_found"))

    def test_check_twice_is_harmless(self):
        j = self.add("חלב")
        mid = j["items"][0]["item"]["id"]
        _, a = self.call("POST", "/v1/shopping/check", {"id": mid})
        _, b = self.call("POST", "/v1/shopping/check", {"id": mid})
        self.assertEqual(a["rev"], b["rev"])

    def test_clear_checked_with_undo(self):
        j = self.add("חלב, ביצים, לחם")
        ids = [x["item"]["id"] for x in j["items"]]
        for i in ids[:2]:
            _, r = self.call("POST", "/v1/shopping/check", {"id": i})
        st, r = self.call("POST", "/v1/shopping/clear-checked", {"base_rev": r["rev"]})
        self.assertEqual((st, r["cleared"], r["list"]["undo"]), (200, 2, {"kind": "checked", "count": 2}))
        self.assertEqual([e["item"] for e in r["list"]["unchecked"]], ["לחם"])
        st, r = self.call("POST", "/v1/shopping/clear-checked", {"undo": True})
        self.assertEqual((st, r["restored"], len(r["list"]["checked"]), r["list"]["undo"]), (200, 2, 2, None))
        st, r = self.call("POST", "/v1/shopping/clear-checked", {"undo": True})
        self.assertEqual((st, r["error"]), (409, "nothing_to_undo"))

    def test_clear_checked_conflicts_when_something_was_checked_after_base(self):
        j = self.add("חלב, ביצים")
        base = j["rev"]
        self.call("POST", "/v1/shopping/check", {"id": j["items"][0]["item"]["id"]})
        st, r = self.call("POST", "/v1/shopping/clear-checked", {"base_rev": base})
        self.assertEqual(st, 409)
        self.assertEqual(len(r["list"]["checked"]), 1)       # nothing was cleared

    # ---- modes
    def test_legacy_mode_answers_503(self):
        shopping.configure(None, None)
        st, j = self.call("GET", "/v1/shopping/list")
        self.assertEqual((st, j["error"]), (503, "shopping_unavailable"))

    def test_corrupt_store_answers_503_and_keeps_the_file(self):
        self.store.path.write_text("garbage")
        st, j = self.call("POST", "/v1/shopping/add", {"text": "חלב"})
        self.assertEqual((st, j["error"]), (503, "store_corrupt"))
        self.assertEqual(self.store.path.read_text(), "garbage")

    def test_responses_never_echo_tokens(self):
        _, j = self.call("GET", "/v1/shopping/list")
        self.assertNotIn(CB, json.dumps(j))


if __name__ == "__main__":
    unittest.main()
