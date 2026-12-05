"""pricewatch r8: Command Center price outbox -> Ben's Telegram DM (Hermes side). Stdlib only.

Copied next to the Telegram adapter as ``plugins/platforms/telegram/cc_price_alerts.py`` (like cc_approvals.py); the
adapter starts ``run_loop`` once Telegram is connected (see the hermes patch). Off unless the DM target resolves.

* Target: ONLY ``HERMES_PRICE_ALERT_DM_CHAT_ID`` from Hermes' own environment (hermes/.env). It must be a private-chat
  id (positive digits), listed in TELEGRAM_ALLOWED_USERS, not the home channel / any chat or user id in config.yaml,
  and not ending in a never-target suffix (the home group). There is no other way to name a chat: no parameter, no CC
  field. A reason is logged when it is off, never the id.
* Source: GET /v1/notify/price/pending, POST /v1/notify/price/ack {"id", "status"} on Command Center with the existing
  narrow callback token (``X-Command-Center-Callback``). CC fixes the recipient to "ben_dm"; anything else is skipped.
* r8 (איפכא r7 m-2): CC's state is the source of truth. A malformed item is closed on CC with status "dead" (CC then
  never lists it again), so dead items can't block the head of the outbox. Local memory of an id (sent / dead) is kept
  for as long as CC still lists it and pruned only 7 days after CC last listed it, so nothing is re-sent after the
  memory expires. A tick reads further pages (up to MAX_PAGES) while it is closing items of a full page.
* One Telegram message per outbox id: the id is persisted as SENT right after Telegram accepts it and before the ack;
  an already-sent id only gets its ack retried (idempotent on CC: a second ack, or a 404 for an id CC no longer has,
  both count as done). Only a crash in the instant between Telegram accepting and the state write can repeat it once.
* Ack failures back off per id (1, 2, 4 … min, max 60) and are retried for as long as CC lists the id (never re-sent);
  after MAX_ACK_FAILS a warning is logged once. The same applies to closing a dead item.
* A failed GET or send backs the whole loop off (POLL_S * 2^n, max POLL_MAX_S); the item stays pending in CC.
* Dedupe: the same message text is not sent twice within DEDUPE_WINDOW_S (it is acked without a second send).
* Rate limit: at most PER_MIN sends a minute and PER_DAY in 24 h (the same caps as CC's outbox); the rest waits.
* Text: a Hebrew header line + CC's text, plain text (no parse_mode), link previews off, control characters removed,
  at most MAX_TEXT characters.
"""
import asyncio
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Optional

DM_ENV = "HERMES_PRICE_ALERT_DM_CHAT_ID"
PENDING_PATH = "/v1/notify/price/pending"
ACK_PATH = "/v1/notify/price/ack"
RECIPIENT = "ben_dm"
ID_RE = re.compile(r"[0-9a-f]{18}")                  # CC's outbox ids (secrets.token_hex(9))
_DM_ID_RE = re.compile(r"[1-9][0-9]{4,15}")          # a private chat (user) id; groups/channels are negative
_CFG_ID_RE = re.compile(r"^\s*(?:chat_id|user_id)\s*:\s*['\"]?(-?\d{5,20})['\"]?\s*(?:#.*)?$", re.M)
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]")
KIND_HEADER = {
    "price_drop": "🔔 התראת מחיר",
    "target_hit": "🎯 התראת מחיר: הגיע ליעד",
    "back_in_stock": "📦 התראת מלאי",
    "credit_guard": "⚠️ מעקב המחירים",
    "vendor_inactive": "⚠️ מעקב המחירים",
    "unlocker_paused": "⚠️ מעקב המחירים",          # not yet emitted by CC (open item, DEPLOY A6); ready for it
}
MAX_TEXT = 1000
PER_MIN = 5
PER_DAY = 30
DEDUPE_WINDOW_S = 6 * 3600
MAX_ACK_FAILS = 5
POLL_S = 60.0
POLL_MAX_S = 900.0
MAX_PER_TICK = 20
MAX_PAGES = 5                     # r8: pages read per tick while full pages are being closed
MEMORY_S = 7 * 86400              # r8: forget an id only this long after CC last listed it


def _digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def config_home_ids(config_text: str):
    """Every chat_id:/user_id: value in Hermes' config.yaml (home_channel & co): never a target."""
    return _CFG_ID_RE.findall(config_text or "")


@dataclass
class Target:
    chat_id: Optional[str]
    reason: str
    never_suffixes: tuple = ()

    def allows(self, chat_id) -> bool:
        """The last gate before every send: exactly the resolved DM, never a home-chat id."""
        return (bool(self.chat_id) and str(chat_id) == self.chat_id
                and not (self.never_suffixes and self.chat_id.endswith(tuple(self.never_suffixes))))


def resolve_target(env, home_ids=(), never_suffixes=()) -> Target:
    """Ben's DM from HERMES_PRICE_ALERT_DM_CHAT_ID, or chat_id=None + a reason WITHOUT any id in it."""
    sfx = tuple(s for s in never_suffixes if s)
    raw = str(env.get(DM_ENV) or "").strip()
    if not raw:
        return Target(None, f"{DM_ENV} is not set", sfx)
    if not _DM_ID_RE.fullmatch(raw):
        return Target(None, f"{DM_ENV} is not a private-chat id", sfx)
    if sfx and raw.endswith(sfx):
        return Target(None, f"{DM_ENV} is the home chat", sfx)
    homes = {_digits(h) for h in list(home_ids) + [env.get("TELEGRAM_HOME_CHANNEL")] if _digits(h)}
    if raw in homes:
        return Target(None, f"{DM_ENV} is a home-channel/config chat id", sfx)
    allowed = {x for x in re.split(r"[,;\s]+", str(env.get("TELEGRAM_ALLOWED_USERS") or "")) if x}
    if raw not in allowed:
        return Target(None, f"{DM_ENV} is not in TELEGRAM_ALLOWED_USERS", sfx)
    return Target(raw, "ok", sfx)


def format_message(item) -> Optional[str]:
    """Hebrew header + CC's text, plain text, or None for anything malformed."""
    if not isinstance(item, dict):
        return None
    kind, text = item.get("kind"), item.get("text")
    if kind not in KIND_HEADER or not isinstance(text, str):
        return None
    body = _CTRL_RE.sub("", text).strip()
    if not body:
        return None
    return (KIND_HEADER[kind] + "\n" + body)[:MAX_TEXT]


class DeliveryState:
    """Persisted JSON (0600, tmp + rename): ids SENT (awaiting ack), dead-lettered ids, send times, recent text hashes."""

    def __init__(self, path, clock=time.time):
        self.path, self.clock = path, clock
        self.data = {"sent": {}, "dead": {}, "sends": [], "texts": {}}
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict):
                    for k, typ in (("sent", dict), ("dead", dict), ("sends", list), ("texts", dict)):
                        if isinstance(d.get(k), typ):
                            self.data[k] = d[k]
                    for k in ("sent", "dead"):           # garbage entries are dropped, never trusted
                        self.data[k] = {i: e for i, e in self.data[k].items() if isinstance(e, dict)}
            except (OSError, ValueError):
                pass

    def save(self):
        now = self.clock()
        self.data["sends"] = [t for t in self.data["sends"] if isinstance(t, (int, float)) and now - t < 86400]
        self.data["texts"] = {h: t for h, t in self.data["texts"].items()
                              if isinstance(t, (int, float)) and now - t < DEDUPE_WINDOW_S}
        # r8 (m-2): an id is forgotten only MEMORY_S after CC last listed it (CC keeps listing whatever it still has
        # pending, so an id CC still holds is never forgotten and never re-sent)
        for k in ("sent", "dead"):
            self.data[k] = {i: e for i, e in self.data[k].items() if isinstance(e, dict) and now - self._seen(e) < MEMORY_S}
        if not self.path:
            return
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.data, f)
        os.replace(tmp, self.path)

    @staticmethod
    def _seen(e):
        v = [x for x in (e.get("at"), e.get("listed_at")) if isinstance(x, (int, float))]
        return max(v) if v else 0

    def listed(self, ids):
        """r8: CC listed these ids just now: refresh their memory."""
        now = self.clock()
        for k in ("sent", "dead"):
            for i in ids:
                if i in self.data[k]:
                    self.data[k][i]["listed_at"] = now

    def sent(self, ident):
        return ident in self.data["sent"]

    def dead(self, ident):
        return ident in self.data["dead"]

    def recent_text(self, h):
        t = self.data["texts"].get(h)
        return isinstance(t, (int, float)) and self.clock() - t < DEDUPE_WINDOW_S

    def rate_ok(self):
        now = self.clock()
        s = [t for t in self.data["sends"] if isinstance(t, (int, float))]
        return sum(1 for t in s if now - t < 60) < PER_MIN and sum(1 for t in s if now - t < 86400) < PER_DAY

    def mark_sent(self, ident, h, counted=True):
        now = self.clock()
        self.data["sent"][ident] = {"at": now, "ack_fails": 0, "next_ack": 0}
        if counted:
            self.data["sends"].append(now)
            self.data["texts"][h] = now
        self.save()

    def mark_dead(self, ident, reason):
        """r8: never sent; CC still has to be told (close_dead) so it stops listing the id."""
        now = self.clock()
        self.data["dead"][ident] = {"at": now, "listed_at": now, "reason": reason, "closed": False,
                                    "ack_fails": 0, "next_ack": 0}
        self.data["sent"].pop(ident, None)
        self.save()

    def _entry(self, ident):
        return self.data["sent"].get(ident) or self.data["dead"].get(ident)

    def ack_due(self, ident):
        e = self._entry(ident)
        return e is not None and not e.get("closed") and self.clock() >= e.get("next_ack", 0)

    def ack_failed(self, ident):
        """Back off (1, 2, 4 … 60 min) and keep the id. True exactly once, when it reaches MAX_ACK_FAILS (warn)."""
        e = self._entry(ident)
        e["ack_fails"] = e.get("ack_fails", 0) + 1
        e["next_ack"] = self.clock() + 60 * min(60, 2 ** (e["ack_fails"] - 1))
        self.save()
        return e["ack_fails"] == MAX_ACK_FAILS

    def acked(self, ident):
        """CC accepted the ack (delivered) or the dead status. r8: the id stays in memory, closed (never re-sent, never
        re-acked), until MEMORY_S after CC last listed it."""
        e = self._entry(ident)
        if e is not None:
            e["closed"] = True
        self.save()


class CCPriceClient:
    """Command Center outbox client: the existing narrow callback token, two exact routes, nothing else."""

    def __init__(self, base_url, env=None, timeout=15.0):
        self.base_url, self.env, self.timeout = base_url.rstrip("/"), env, timeout

    def _call(self, method, path, body=None):
        token = (self.env if self.env is not None else os.environ).get("COMMAND_CENTER_CALLBACK_TOKEN", "")
        if not token:
            raise RuntimeError("callback token not set")
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base_url + path, method=method, data=data,
                                     headers={"X-Command-Center-Callback": token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read(1_000_000).decode("utf-8"))

    async def pending(self):
        return await asyncio.to_thread(self._call, "GET", PENDING_PATH)

    async def ack(self, ident, status="delivered"):
        """r8: status "delivered" (sent to Ben) or "dead" (never sent; CC stops listing it). Both are terminal on CC."""
        try:
            return await asyncio.to_thread(self._call, "POST", ACK_PATH, {"id": ident, "status": status})
        except urllib.error.HTTPError as e:
            if e.code == 404:                 # CC no longer has it: nothing left to acknowledge
                return {"id": ident, "status": "gone"}
            raise


class PriceAlertPoller:
    def __init__(self, cc, send, target, state, log=lambda *a: None, poll_s=POLL_S):
        self.cc, self.send, self.target, self.state, self.log, self.poll_s = cc, send, target, state, log, poll_s
        self.send_failed = False
        self._rate_logged = False

    def delay(self, failures):
        return min(POLL_MAX_S, self.poll_s * (2 ** min(failures, 10))) if failures else self.poll_s

    async def tick(self):
        """One round. Returns the number of messages sent. Raises on a CC read failure (the loop backs off).
        r8: reads up to MAX_PAGES pages while a full page is being closed (dead or acked), so a head of dead items
        never hides a newer alert."""
        self.send_failed = False
        if not self.target.chat_id:
            return 0
        sent = 0
        for _page in range(MAX_PAGES):
            data = await self.cc.pending()
            if not isinstance(data, dict) or data.get("recipient") != RECIPIENT or not isinstance(data.get("items"), list):
                self.log("price alerts: unexpected outbox response, skipped")
                return sent
            items = data["items"][:MAX_PER_TICK]
            self.state.listed([i.get("id") for i in items if isinstance(i, dict)])
            n, closed, stop = await self._page(items)
            sent += n
            if stop or len(items) < MAX_PER_TICK or not closed:
                break
        self.state.save()
        return sent

    async def _page(self, items):
        sent = closed = 0
        for item in items:
            ident = item.get("id") if isinstance(item, dict) else None
            if not isinstance(ident, str) or not ID_RE.fullmatch(ident) or item.get("recipient") != RECIPIENT:
                continue
            status = "delivered"
            if self.state.dead(ident):
                status = "dead"                                   # only CC's close is still owed (or nothing)
            elif not self.state.sent(ident):
                msg = format_message(item)
                if msg is None:
                    self.state.mark_dead(ident, "malformed")
                    self.log("price alerts: malformed outbox item, closing it on CC as dead", ident[:6])
                    status = "dead"
                else:
                    h = hashlib.sha256(msg.encode("utf-8")).hexdigest()
                    if self.state.recent_text(h):
                        self.state.mark_sent(ident, h, counted=False)        # duplicate text: ack without a 2nd send
                        self.log("price alerts: duplicate text, acked without sending", ident[:6])
                    elif not self.state.rate_ok():
                        if not self._rate_logged:
                            self.log("price alerts: rate limit reached, the rest waits in the outbox")
                            self._rate_logged = True
                        return sent, closed, True
                    else:
                        # the real gates are resolve_target (start) and the adapter's send-side check (n-5: this is
                        # the same object, a consistency check only)
                        if not self.target.allows(self.target.chat_id):
                            return sent, closed, True
                        try:
                            await self.send(self.target.chat_id, msg)
                        except Exception as e:  # stays pending in CC; the loop backs off
                            self.send_failed = True
                            self.log("price alerts: send failed", type(e).__name__)
                            return sent, closed, True
                        self._rate_logged = False
                        self.state.mark_sent(ident, h)
                        sent += 1
            if not self.state.ack_due(ident):
                continue
            try:
                await self.cc.ack(ident, status)
                self.state.acked(ident)
                closed += 1
            except Exception as e:
                if self.state.ack_failed(ident):
                    self.log("price alerts: CC keeps refusing the ack; still retrying, never re-sent", ident[:6])
                else:
                    self.log("price alerts: ack failed, will retry with backoff", type(e).__name__)
        return sent, closed, False


async def run_loop(poller, sleep=asyncio.sleep, log=lambda *a: None, rounds=None):
    """Forever (or `rounds` times in tests): tick, then sleep; failures back off up to POLL_MAX_S."""
    failures = 0
    n = 0
    while rounds is None or n < rounds:
        n += 1
        try:
            await poller.tick()
            failures = failures + 1 if poller.send_failed else 0
        except asyncio.CancelledError:
            raise
        except Exception as e:  # CC briefly unreachable / 401 after a token rotation: keep going, quietly
            failures += 1
            if failures in (1, 10) or failures % 100 == 0:
                log("price alerts: outbox read failed (%d): %s" % (failures, type(e).__name__))
        await sleep(poller.delay(failures))
