"""HTTP transport for the allowlisted Command Center capabilities."""

import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import hmac

from . import (approvals, cal, docker, expenses, files, google_workspace, groceries, hapoalim, health, host,
               jellyfin, maps, price_notify, pricewatch_watches, push, searchgram, shopping, shopping_web, super_hist,
               super_hist_deals, uptime_kuma)
from . import jewish_cal, shabbat     # shabbat-r1: Hebrew date / zmanim (HA REST) + the Friday task list
from . import shabbat_push            # push-r1.5: the Shabbat Web Push sink (gated by SHABBAT_PUSH_ENABLED + push-r1)
from .config import CALLBACK_TOKEN, EXPENSES_WRITE_TOKEN, PRICE_NOTIFY_TOKEN, TOKEN
from . import expenses_v2               # 0028 expenses-classify: write routes (narrow write token only)
from .router import HTTPResult, Router


def build_router():
    router = Router()
    for module in (host, docker, uptime_kuma, searchgram, jellyfin, files,
                   google_workspace, maps, groceries, super_hist, super_hist_deals, hapoalim, cal,
                   expenses, shopping_web, price_notify, pricewatch_watches, push, jewish_cal, shabbat):
        module.register_routes(router)
    return router


def register_actions():
    from . import season                  # 0015: season_queue approval action (season imports searchgram)
    for module in (docker, google_workspace, super_hist, hapoalim, cal, season, pricewatch_watches):
        module.register_actions()


ROUTER = build_router()


class API(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send_json(self, status, data):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if self.path.startswith("/v1/expenses/") or self.shopping_web_route() or self.push_route() or self.shabbat_any():
            self.send_header("Cache-Control", "no-store")   # 0021: bank/card aggregates are never cached; 0024 jobs
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def body(self):
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")

    def authorized(self):
        return self.headers.get("Authorization") == f"Bearer {TOKEN}"

    def callback_authorized(self):
        return (bool(CALLBACK_TOKEN)
                and self.headers.get("X-Command-Center-Callback") == CALLBACK_TOKEN)

    def do_GET(self):
        # These endpoints are intentionally unauthenticated and reveal no
        # operational details. They are reachable only on the private Compose
        # network and let Uptime Kuma monitor the control plane itself.
        if self.path == "/health":
            _, result = health.status()
            return self.send_json(200, result)
        if self.path == "/health/hermes":
            try:
                available, result = health.hermes_status()
                return self.send_json(200 if available else 503, result)
            except Exception:
                return self.send_json(503, {"status": "unavailable"})
        approval_view = re.fullmatch(r"/v1/approvals/([0-9a-f]{18})", self.path)
        if approval_view and (self.authorized() or self.callback_authorized()):
            # Payload-free status/summary for the Telegram prompt (the callback token can read it).
            return self.send_json(200, approvals.get(approval_view.group(1)))
        if self.path == shopping_web.WEB_ORIGIN_PATH and (self.authorized() or self.callback_authorized()):
            # 0025: payload-free ids of PENDING web-created Super-Hist cards, for the Hermes Telegram mirror (exact path).
            return self.send_json(200, shopping_web.web_origin_ids())
        shop_route = (self.shopping_route("GET") or self.expenses_route("GET") or self.shopping_web_route("GET")
                      or self.price_notify_callback_route("GET") or self.shabbat_route("GET"))
        if not self.authorized() and not (shop_route and self.callback_authorized()):
            return self.send_json(401, {"error": "unauthorized"})
        try:
            result = ROUTER.dispatch("GET", self.path)
            if result is None:
                return self.send_json(404, {"error": "not found"})
            status, data = result
            return self.send_json(status, data)
        except HTTPResult as res:
            return self.send_json(res.status, res.data)
        except Exception as exc:
            return self.send_json(502, {"error": str(exc)})

    def price_notify_authorized(self):
        """pricewatch r1: the worker's narrow token, for POST /v1/notify/price ONLY (checked by the caller)."""
        # bytes, so a non-ASCII header is a clean 401 instead of a TypeError (r2, n-2)
        return (bool(PRICE_NOTIFY_TOKEN)
                and hmac.compare_digest((self.headers.get("Authorization") or "").encode("utf-8", "surrogateescape"),
                                        f"Bearer {PRICE_NOTIFY_TOKEN}".encode("utf-8")))

    def price_notify_callback_route(self, method):
        """pricewatch r1: Hermes reads/acks the outbox with the existing callback token (EXACT method + path)."""
        return (method, self.path.split("?", 1)[0]) in price_notify.CALLBACK_ROUTES

    def shopping_route(self, method):
        """Shopping list web routes: EXACT method + path (no prefix match), see shopping.CALLBACK_ROUTES (+ push-r1 push.CALLBACK_ROUTES)."""
        key = (method, self.path.split("?", 1)[0])
        return key in shopping.CALLBACK_ROUTES or key in push.CALLBACK_ROUTES

    def push_route(self):
        """push-r1: the 3 /v1/shopping/push/* routes (any method; for the no-store header)."""
        return any(p == self.path.split("?", 1)[0] for _m, p in push.CALLBACK_ROUTES)

    def shopping_web_route(self, method=None):
        """0024 compare/cart routes: EXACT method + path, see shopping_web.CALLBACK_ROUTES (method None = any)."""
        path = self.path.split("?", 1)[0]
        if method is None:
            return any(p == path for _m, p in shopping_web.CALLBACK_ROUTES)
        return (method, path) in shopping_web.CALLBACK_ROUTES

    def shabbat_route(self, method):
        """shabbat-r1: the kit's rows (EXACT method + path): GET /v1/jewish/day, GET /v1/shabbat/tasks, POST tasks/check|uncheck,
        template/save. /v1/shabbat/hermes/* are NOT here (full token only)."""
        key = (method, self.path.split("?", 1)[0])
        return key in shabbat.CALLBACK_ROUTES or key in jewish_cal.CALLBACK_ROUTES

    def shabbat_any(self):
        """shabbat-r1: every /v1/shabbat/* and /v1/jewish/* answer is no-store."""
        return self.path.startswith(("/v1/shabbat/", "/v1/jewish/"))

    def expenses_route(self, method):
        """0021 expenses page (read-only GETs): EXACT method + path, see expenses.CALLBACK_ROUTES."""
        return (method, self.path.split("?", 1)[0]) in expenses.CALLBACK_ROUTES

    def expenses_write_state(self):
        """0028: 'ok' | 'disabled' (503) | 'forbidden' (403: the full/callback token on a write route) | 'unauthorized' (401).
        Compared as bytes with hmac.compare_digest; a non-ASCII header is a clean 401. Never logs or echoes a header value."""
        tok = EXPENSES_WRITE_TOKEN.strip(" \t\r\n\x0b\x0c").encode("utf-8")   # same strip as config.py and the kit
        if len(tok) < 32 or tok in (TOKEN.encode("utf-8"), (CALLBACK_TOKEN or "").encode("utf-8")):
            return "disabled"
        got = self.headers.get("X-Expenses-Write")
        if got is not None and hmac.compare_digest(got.encode("utf-8", "surrogateescape"), tok):
            return "ok"
        auth = (self.headers.get("Authorization") or "").encode("utf-8", "surrogateescape")
        cb = (self.headers.get("X-Command-Center-Callback") or "").encode("utf-8", "surrogateescape")
        if hmac.compare_digest(auth, f"Bearer {TOKEN}".encode("utf-8")) or (CALLBACK_TOKEN and hmac.compare_digest(cb, CALLBACK_TOKEN.encode("utf-8"))):
            return "forbidden"
        return "unauthorized"

    def expenses_write(self):
        state = self.expenses_write_state()
        if state == "disabled":
            return self.send_json(503, {"error": "writes_disabled"})
        if state == "forbidden":
            return self.send_json(403, {"error": "forbidden"})
        if state != "ok":
            return self.send_json(401, {"error": "unauthorized"})
        try:
            n = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            return self.send_json(400, {"error": "bad_request"})
        if n < 0 or n > expenses_v2.MAX_BODY:
            return self.send_json(413, {"error": "too_large"})
        try:
            payload = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, UnicodeDecodeError):
            return self.send_json(400, {"error": "bad_request", "detail": "JSON object expected"})
        if not isinstance(payload, dict):
            return self.send_json(400, {"error": "bad_request", "detail": "JSON object expected"})
        try:
            status, data = expenses_v2.handle_write(self.path, payload, self.headers.get("X-Kit-Session"))
            return self.send_json(status, data)
        except HTTPResult as res:
            return self.send_json(res.status, res.data)
        except Exception as exc:
            return self.send_json(500, {"error": "internal", "detail": type(exc).__name__})

    def do_POST(self):
        # 0028: expenses writes take ONLY the kit's narrow write token (checked before any other credential path)
        if expenses_v2.write_route(self.path) is not None:
            return self.expenses_write()
        approval_match = re.fullmatch(
            r"/v1/approvals/([0-9a-f]{18})/(approve|deny)", self.path)
        # 0015: the season card's own buttons (sq:…) reach ONLY this route with the narrow callback token. No op
        # queues (queueing = the season_queue approval's ⬇️ button); "K" cancels not-started deliveries (a tap).
        season_card_route = self.path == "/v1/media/season-card"
        # Shopping list v2: the kit (web screen) reaches exactly the /v1/shopping/* routes with the same callback token.
        shop_route = self.shopping_route("POST") or self.shopping_web_route("POST")   # + 0024 compare/cart
        callback_route = (approval_match is not None or season_card_route or shop_route
                          or self.price_notify_callback_route("POST") or self.shabbat_route("POST"))
        # HRR1: Hermes' monthly Hapoalim coverage check reaches exactly this route with the same callback token.
        hr_route = self.path == "/v1/hapoalim/monthly-check"
        callback_route = callback_route or hr_route
        # hrr3-cal: Hermes' monthly Cal coverage check reaches exactly this route with the same callback token.
        cr_route = self.path == "/v1/cal/monthly-check"
        callback_route = callback_route or cr_route
        # pricewatch r1: the worker's notify token opens exactly one route (the outbox), nothing else.
        notify_route = self.path == "/v1/notify/price" and self.price_notify_authorized()
        if not self.authorized() and not (callback_route and self.callback_authorized()) and not notify_route:
            return self.send_json(401, {"error": "unauthorized"})
        try:
            payload = self.body()
            if shop_route:
                if not isinstance(payload, dict):
                    return self.send_json(400, {"error": "bad_request", "detail": "JSON object expected"})
                # added_by is decided here, never by the client: callback token = the web screen (Ben).
                payload["_via"] = "api" if self.authorized() else "web"
                # push-r1: the signed-in web user (u_<12 hex>, set by pubauth, every client copy stripped by the kit). Only on the
                # narrow callback path; the full token (Hermes / api) never carries a user. Invalid or missing = None.
                # Not on the 0024 compare/cart rows (shopping_web refuses unknown keys).
                if self.shopping_route("POST"):
                    payload["_user"] = None if self.authorized() else push.user_of(self.headers.get("X-Kit-User"))
            if self.path.split("?", 1)[0].startswith("/v1/shabbat/"):
                # shabbat-r1: who checked is decided here (callback token = the web via the kit; full token = Hermes), never by the body
                if not isinstance(payload, dict):
                    return self.send_json(400, {"error": "bad_request", "detail": "JSON object expected"})
                payload["_via"] = "api" if self.authorized() else "web"
                payload["_user"] = None if self.authorized() else push.user_of(self.headers.get("X-Kit-User"))
            if approval_match:
                # Idempotent: a second tap/reply gets the recorded outcome (200), not an error, so the
                # caller can show "already decided" and remove the stale buttons.
                ident, decision = approval_match.groups()
                result = approvals.decide(ident, decision, via=str(payload.get("via") or "button"),
                                          actor=str(payload.get("actor") or ""))
                return self.send_json(200, result)
            if hr_route:
                from . import hapoalim_reminder   # HRR1 (lazy: api.py's import list stays as it is)
                return self.send_json(200, hapoalim_reminder.monthly_check(payload))
            if cr_route:
                from . import cal_reminder        # hrr3-cal (lazy: api.py's import list stays as it is)
                return self.send_json(200, cal_reminder.monthly_check(payload))
            result = ROUTER.dispatch("POST", self.path, payload)
            if result is None:
                return self.send_json(404, {"error": "not found"})
            status, data = result
            return self.send_json(status, data)
        except HTTPResult as res:
            return self.send_json(res.status, res.data)
        except Exception as exc:
            return self.send_json(400, {"error": str(exc)})


def run():
    register_actions()
    super_hist.use_persistent_block()     # the Super-Hist 24 h stop survives restarts (grocery_site_state)
    groceries.setup()
    # pricewatch a7-r1 (Ben 28.10): the old price-watch loop is retired (phase 1: code path off, data kept)
    google_workspace.start_oauth_server()
    push.start()                          # push-r1: off unless PUSH_ENABLED=1 + key + sub (logs push=on|off, never the key)
    shabbat.setup()                       # shabbat-r1: /data/shabbat/shabbat.json (+ candles.json); never imports anything
    shabbat_push.install()                # push-r1.5: register the sink BEFORE the scheduler can emit (logs enabled/disabled)
    shabbat_push.hook_tick()              # push-r1.6: pre_candles rides the scheduler's own tick (logs on/off)
    shabbat.start()                       # shabbat-r1: 09:00 Friday + «שבת שלום» scheduler; pushes gated (SHABBAT_PUSH_ENABLED + r1.5 sink)
    ThreadingHTTPServer(("0.0.0.0", 8080), API).serve_forever()
