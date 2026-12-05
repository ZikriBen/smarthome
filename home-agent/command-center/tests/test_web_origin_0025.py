"""0025: GET /v1/approvals/web-origin, the ids-only source the Hermes Telegram mirror polls for web-created Super-Hist cards.

Synthetic data only (the 0024 test base: in-memory DB, loopback only, SMS entry points patched to fail)."""
import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_shopping_web import Base  # noqa: E402  (no tests of its own here)
from command_center import api, shopping_web as sw, super_hist  # noqa: E402

PATH = "/v1/approvals/web-origin"


class WebOriginTests(Base):
    def setUp(self):
        super().setUp()
        sw.connection.execute("DELETE FROM approvals")
        sw.connection.commit()

    def approval(self, ident, action="super_hist_cart_batch", status="pending", age=0):
        sw.connection.execute("INSERT INTO approvals (id,action,payload,status,created) VALUES (?,?,?,?,?)",
                              (ident, action, json.dumps({"secret": "payload-not-leaked"}), status, int(time.time()) - age))
        sw.connection.commit()
        return ident

    def job(self, job_id, approval_id, age=0):
        sw.connection.execute("INSERT INTO shopping_web_jobs(job_id,sites,created,eta,snapshot_json,sh_cart_json) "
                              "VALUES (?,?,?,?,?,?)", (job_id, "super_hist", int(time.time()) - age, 60, "{}",
                                                      json.dumps({"status": "pending_approval", "approval_id": approval_id})))
        sw.connection.commit()

    def ids(self, **kw):
        st, j = self.call("GET", PATH, **kw)
        self.assertEqual(st, 200, j)
        self.assertEqual(set(j), {"ids", "ttl_seconds"})          # ids only: no payload, no summary
        return j["ids"]

    def test_only_pending_web_created_super_hist_cards(self):
        a = self.approval("a1" * 9, age=30)
        b = self.approval("b2" * 9, age=10)
        self.job("1" * 12, a)
        self.job("2" * 12, b)
        self.approval("c3" * 9)                                      # pending, but created by the chat (no web job)
        self.job("3" * 12, self.approval("d4" * 9, status="denied"))
        self.job("4" * 12, self.approval("e5" * 9, status="executing"))
        self.job("5" * 12, self.approval("f6" * 9, age=sw.APPROVAL_TTL + 5))   # past the TTL
        self.job("6" * 12, self.approval("a7" * 9, action="docker_restart"))   # not a Super-Hist card
        self.job("7" * 12, "not-an-id")
        self.assertEqual(self.ids(), [a, b])                         # oldest first
        self.assertEqual(self.ids(auth="full"), [a, b])

    def test_follows_the_card_state(self):
        a = self.approval("a1" * 9)
        self.job("1" * 12, a)
        self.assertEqual(self.ids(), [a])
        sw.connection.execute("UPDATE approvals SET status='denied' WHERE id=?", (a,))   # decided on the web
        sw.connection.commit()
        self.assertEqual(self.ids(), [])

    def test_cart_route_card_shows_up(self):
        job = self.done_job()
        made = []

        def propose(lines, run_id=None):
            made.append(self.approval(("%018x" % (len(made) + 0xabc)), age=0))
            return {"status": "pending_approval", "approval_id": made[-1], "changes": [{}], "skipped": []}
        with mock.patch.object(super_hist, "propose_batch", propose):
            self.assertEqual(self.ids(), [])
            st, j = self.call("POST", "/v1/shopping/cart", {"job_id": job["job_id"], "site": "super_hist"})
        self.assertEqual(st, 202, j)
        self.assertEqual(self.ids(), [j["approval_id"]])

    def test_cap(self):
        for k in range(sw.WEB_ORIGIN_MAX + 5):
            ident = "%018x" % (k + 1)
            self.approval(ident, age=100 - k)
            self.job("%012x" % (k + 1), ident)
        self.assertEqual(len(self.ids()), sw.WEB_ORIGIN_MAX)

    def test_auth_exact_path(self):
        self.assertEqual(self.call("GET", PATH, auth=None)[0], 401)
        for p in (PATH + "/", PATH + "?x=1", "/v1/approvals/web-origins", "/v1/approvals/WEB-ORIGIN", PATH + "/../x"):
            self.assertEqual(self.call("GET", p)[0], 401, p)
        self.assertEqual(self.call("POST", PATH, {})[0], 401)      # read only; never a decision route
        with mock.patch.object(api, "CALLBACK_TOKEN", "other"):
            self.assertEqual(self.call("GET", PATH)[0], 401)


if __name__ == "__main__":
    unittest.main()
