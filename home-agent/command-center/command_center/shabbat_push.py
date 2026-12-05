"""push-r1.5 (Shabbat part): the sink that shabbat_notify waits for. Registered at startup by api.run(); sends ONLY when
shabbat_notify already passed its own gate (SHABBAT_PUSH_ENABLED=1) AND push-r1 is on (PUSH_ENABLED=1 + VAPID key + sub).

What it sends: the two Shabbat events built by shabbat_notify.event() (friday_times at 09:00, shabbat_shalom once per Friday;
shabbat.py claims each one BEFORE handing it over, so a crash loses a message instead of doubling it). Audience = "household" =
every user with a push subscription (the same devices that turned «התראות» on for the shopping list), every device of each.

Payload compatibility (live service worker = push-r1.1): the SW renders ONLY {v:1, kind:'shopping'} with its own title/body, else
the generic «רשימת הקניות עודכנה». So the payload says kind 'shopping' with the Shabbat title/body (+ event, for a later SW); the
notification therefore shares the tag 'shopping-list' and a tap opens the קניות screen. A later kit/SW round may add kind 'shabbat'.

Safety: never on the request path (a daemon thread per event, returns 'queued' at once); at most one send per event id per process;
an event for another day is refused; nothing after candle lighting (a fallback time counts too) and the TTL ends at candle lighting;
own Web Push Topic 'shabbat' (never replaces a pending shopping push at the push service); push.py's shopping path is not touched.
Logs: "[shabbat-push] ..." with counts only: never an endpoint, key, user id, title or body.

push-r1.6 (pre_candles): ONE reminder 60 minutes before candle lighting on a Friday / erev chag, ONLY while that day's Friday task
list (shabbat.py's instance, the same store «שבת שלום» uses) still has open items: «עוד שעה הדלקת נרות, נשארו N מטלות: a, b…».
- Gate: SHABBAT_PUSH_ENABLED=1 (shabbat_notify.enabled) AND SHABBAT_PRE_CANDLES_ENABLED (unset/empty = on; 1/true/on/yes = on;
  ANY other value = off, logged; r2 N2) AND push-r1 on. Off = no store write at all.
- Window: candles - 60 min <= now < candles - 60 s (inclusive start; the last minute is skipped, r2 N1). Candle time =
  jewish_cal.candle_lighting from HA or its same-day cache ONLY: its 15:30/18:30 "fallback" guess is NOT a known time (r2 B1: in
  autumn the 18:30 guess is after the real candle lighting). Fallback / error / None / naive / other-day / implausible = fail closed
  (no push, no claim, logged once; retried next tick, so a recovering HA still sends).
- Ticks: hook_tick() (api.run) chains pre_candles_tick after shabbat.tick in the EXISTING 5 s scheduler loop (same thread, after the
  Friday instance is created); the window is 3600 s, so any tick period < 3600 s lands in it, and a late CC start inside it still sends.
- Once per day: sched.pre_candles_date in the shabbat store, claimed BEFORE the hand-over, exactly like times_date (at-most-once: a send
  that fails or a crash after the claim loses that day's reminder rather than doubling it). Open items are re-counted inside the claim.
- Never on a Yom Tov day (hebcal), never with no instance (a non-Friday erev chag has no Friday list) or a complete / empty list.
- Delivery = this module's deliver() (Topic 'shabbat'). r2 N1: the event carries the VERIFIED candle time; the sender's TTL = exactly the
  seconds left until it (no 60 s floor, no second HA lookup / fallback), and < 60 s left in the sender = skip.
"""

import datetime as dt
import json
import math
import os
import re
import sys
import threading
import time

from . import hebcal, jewish_cal, push, shabbat, shabbat_notify

TOPIC = "shabbat"
TTL_MAX = 4 * 3600
TTL_MIN = 60
_ID_RX = re.compile(r"shabbat:(friday_times|shabbat_shalom):(\d{4}-\d{2}-\d{2})\Z")
PRE_EVENT = "pre_candles"
PRE_LEAD_S = 60 * 60          # Ben 14.11: one hour before candle lighting
PRE_EARLIEST = dt.time(12, 0)  # no HA lookups before noon (the earliest window start is ~14:30 with the winter fallback)
BODY_MAX = 200                 # payload() clips the body at 200 (the existing body limit)
PRE_MIN_TTL = TTL_MIN           # r2 N1: < 60 s left = skip (never a TTL that outlives candle lighting)
_ON_WORDS = ("1", "true", "on", "yes")   # r2 N2: strict; unset/empty = on, any other value = off
_lock = threading.Lock()
_once = set()          # (date, reason) skip lines already logged (one line per day per reason, not one per 5 s tick)
_seen = set()          # event ids handed to a sender in this process (N4 belt and braces; shabbat.py is the real once-only)
_threads = []          # tests join them


def log(*a):
    print("[shabbat-push]", *a, file=sys.stderr, flush=True)


def payload(ev):
    """Only the fixed fields; the SW clips title 80 / body 200 and drops control/bidi characters itself."""
    return json.dumps({"v": 1, "kind": "shopping", "event": ev["event"], "title": ev["title"][:80], "body": ev["body"][:200],
                       "tag": "shopping-list"}, ensure_ascii=False).encode()


def _valid(ev):
    if not isinstance(ev, dict) or ev.get("kind") != shabbat_notify.KIND or ev.get("event") not in shabbat_notify.EVENTS:
        return False
    m = _ID_RX.fullmatch(str(ev.get("id", "")))
    return bool(m and m.group(1) == ev["event"] and m.group(2) == ev.get("date")
                and isinstance(ev.get("title"), str) and ev["title"].strip() and isinstance(ev.get("body"), str) and ev["body"].strip())


def fallback_candles(day):
    """r2 N5: jewish_cal's fallback candle time for `day` (WINTER_FALLBACK / SUMMER_FALLBACK by that day's Israel offset)."""
    try:
        tz = jewish_cal.tz()
        noon = dt.datetime.combine(day, dt.time(12, 0), tzinfo=tz)
        hm = jewish_cal.SUMMER_FALLBACK if noon.utcoffset() >= dt.timedelta(hours=3) else jewish_cal.WINTER_FALLBACK
        h, m = (int(x) for x in hm.split(":"))
        return dt.datetime.combine(day, dt.time(h, m), tzinfo=tz)
    except Exception:   # noqa: BLE001
        return None


def ttl_for(day, now=None):
    """-> seconds the push service may hold it, or 0 = do not send (candle lighting already passed). Bounded HA time."""
    now = now or jewish_cal.now_il()
    try:
        with jewish_cal.deadline():
            c, _src = jewish_cal.candle_lighting(day)
    except Exception as exc:   # noqa: BLE001 (r2 N5: HA/deadline error -> jewish_cal's own 15:30 / 18:30 fallback, never "no limit")
        log("candles unknown", type(exc).__name__)
        c = fallback_candles(day)
    if c is None:
        return TTL_MAX
    left = int((c - now).total_seconds())
    if left <= 0:
        return 0
    return max(TTL_MIN, min(TTL_MAX, left))


def send_one(sub, data, cfg, ttl, sleep=time.sleep):
    """push.send_one's rules (endpoint gate, 404/410 delete, 400/401/403/413 fails+1, one retry on 429/5xx) with Topic 'shabbat'."""
    ep = sub["endpoint"]
    if not push.endpoint_ok(ep):
        push.delete(ep)
        return "gone"
    body = push.encrypt(data, push.unb64u(sub["p256dh"]), push.unb64u(sub["auth"]))
    h = {"TTL": str(int(ttl)), "Urgency": "normal", "Topic": TOPIC, "Content-Encoding": "aes128gcm",
         "Content-Type": "application/octet-stream", "Content-Length": str(len(body)), "Authorization": push.vapid_auth(ep, cfg)}
    for attempt in (0, 1):
        try:
            st, ra = push._post(ep, h, body)
        except Exception as exc:   # noqa: BLE001
            log("send error", type(exc).__name__)
            return "error"
        if 200 <= st < 300:
            return "ok"
        if st in (404, 410):
            push.delete(ep)
            return "gone"
        if (st == 429 or st >= 500) and attempt == 0:
            try:
                wait = min(5.0, max(0.0, float(ra))) if ra else 1.0
            except ValueError:
                wait = 1.0
            sleep(wait)
            continue
        if st in (400, 401, 403, 413):
            push.bump_fail(ep)
        log("send failed", st)
        return "failed"
    return "failed"


def deliver(ev, now=None, sleep=time.sleep):
    """The sender (runs in the thread). -> (outcome, devices_ok, devices)."""
    name, date = ev["event"], ev["date"]
    try:
        cfg = push.load_config()
        if not cfg["on"]:
            log(f"skip reason=push_off event={name} date={date}")
            return "push_off", 0, 0
        if name == PRE_EVENT:   # push-r1.6 r2 N1: the tick's verified candle time; TTL = seconds left, < 60 s = skip
            ttl, why = pre_ttl(ev, now)
        else:
            ttl, why = ttl_for(dt.date.fromisoformat(date), now), "after_candles"
        if ttl == 0:
            log(f"skip reason={why} event={name} date={date}")
            return why, 0, 0
        data = payload(ev)
        subs = [s for u in push.users() for s in push.subs_of(u)]
        if not subs:
            log(f"skip reason=no_subs event={name} date={date}")
            return "no_subs", 0, 0
        k = 0
        for s in subs:
            k += send_one(s, data, cfg, ttl, sleep=sleep) == "ok"
        log(f"sent event={name} date={date} devices_ok={k}/{len(subs)} ttl={ttl}")
        return ("sent" if k else "failed"), k, len(subs)
    except Exception as exc:   # noqa: BLE001 (never kills the thread loudly; nothing is retried)
        log("deliver error", type(exc).__name__, f"event={name}")
        return "error", 0, 0


def sink(ev, now=None):
    """shabbat_notify's sink: -> 'queued' | 'push_off' | 'invalid' | 'stale_date' | 'duplicate'. Never blocks, never raises."""
    try:
        if not _valid(ev):
            log("skip reason=invalid")
            return "invalid"
        today = jewish_cal.today_il(now).isoformat()
        if ev["date"] != today:
            log(f"skip reason=stale_date event={ev['event']} date={ev['date']}")
            return "stale_date"
        if not push.enabled():
            log(f"skip reason=push_off event={ev['event']} date={ev['date']}")
            return "push_off"
        return _queue(ev)
    except Exception as exc:   # noqa: BLE001
        log("sink error", type(exc).__name__)
        return "error"


def _queue(ev):
    """Once per event id per process, then deliver() in a daemon thread. -> 'queued' | 'duplicate'."""
    with _lock:
        if ev["id"] in _seen:
            log(f"skip reason=duplicate event={ev['event']} date={ev['date']}")
            return "duplicate"
        _seen.add(ev["id"])
        t = threading.Thread(target=deliver, args=(dict(ev),), name="shabbat-push", daemon=True)
        _threads.append(t)
    t.start()
    return "queued"


# ---------------------------------------------------------------------- push-r1.6: pre_candles (60 min before candle lighting)
def pre_candles_flag():
    """SHABBAT_PRE_CANDLES_ENABLED (r2 N2, strict): unset or empty = ON (default); 1 / true / on / yes (any case) = ON;
    ANY other value (0, false, disabled, a typo...) = OFF, logged once per process. It is an off-switch: unknown never means on."""
    v = os.environ.get("SHABBAT_PRE_CANDLES_ENABLED")
    if v is None or not v.strip():
        return True
    w = v.strip().lower()
    if w in _ON_WORDS:
        return True
    if w not in ("0", "false", "no", "off"):
        _skip_once("-", "flag_unrecognised")
    return False


def pre_ttl(ev, now=None):
    """r2 N1: -> (ttl, reason). TTL = exactly the seconds left until the candle time the tick verified (ev['candles']); 0 = skip:
    'after_candles' (none left) or 'too_close' (< 60 s left: a 60 s floor would let the push service deliver after candle lighting)."""
    now = now or jewish_cal.now_il()
    try:
        c = dt.datetime.fromisoformat(ev["candles"])
        if c.tzinfo is None:
            return 0, "candles_unknown"
    except Exception:   # noqa: BLE001
        return 0, "candles_unknown"
    left = int((c - now).total_seconds())
    if left <= 0:
        return 0, "after_candles"
    if left < PRE_MIN_TTL:
        return 0, "too_close"
    return min(TTL_MAX, left), ""


def pre_candles_enabled():
    return shabbat_notify.enabled() and pre_candles_flag()


def _skip_once(d, reason):
    with _lock:
        if (d, reason) in _once:
            return
        _once.add((d, reason))
    log(f"skip reason={reason} event={PRE_EVENT} date={d}")


def pre_candles_time(d):
    """-> aware datetime of candle lighting on civil day d (jewish_cal: HA or its same-day cache), or None = unknown/invalid (fail closed).
    r2 B1: jewish_cal's 'fallback' (15:30 / 18:30 when HA is down and nothing is cached) is a guess, not a known time -> None."""
    try:
        with jewish_cal.deadline():
            c, src = jewish_cal.candle_lighting(d)
    except Exception as exc:   # noqa: BLE001
        log("pre_candles candles error", type(exc).__name__)
        return None
    if src == "fallback":   # r2 B1: e.g. 23.10 (DST): the 18:30 guess vs real candles ~17:10 -> would send after candle lighting
        return None
    if not isinstance(c, dt.datetime) or c.tzinfo is None or c.utcoffset() is None:
        return None
    c = c.astimezone(jewish_cal.tz())
    if c.date() != d or not dt.time(12, 0) <= c.time() < dt.time(21, 0):
        return None
    return c


def _clip(prefix, items):
    """prefix + "a, b, c" clipped to BODY_MAX with «…» (whole items first; a single over-long item is cut)."""
    full = prefix + ", ".join(items)
    if len(full) <= BODY_MAX:
        return full
    out = prefix
    for i, it in enumerate(items):
        cand = out + (", " if i else "") + it
        if len(cand) + 1 > BODY_MAX:
            break
        out = cand
    if out == prefix:
        out = (prefix + items[0])[:BODY_MAX - 1]
    return out + "…"


def pre_candles_message(left, c, now):
    """-> (title, body). left = the open items' texts (in list order)."""
    mins = max(1, math.ceil((c - now).total_seconds() / 60))
    lead = "עוד שעה" if mins >= 55 else ("עוד דקה" if mins == 1 else f"עוד {mins} דקות")
    if len(left) == 1:
        prefix = f"{lead} הדלקת נרות, נשארה מטלה אחת: "
    else:
        prefix = f"{lead} הדלקת נרות, נשארו {len(left)} מטלות: "
    return "תזכורת לפני הדלקת נרות", _clip(prefix, list(left))


def _pre_event(d, title, body, c):
    ds = d.isoformat()
    return {"v": 1, "kind": shabbat_notify.KIND, "event": PRE_EVENT, "date": ds, "title": str(title)[:80], "body": str(body)[:BODY_MAX],
            "tag": f"shabbat-{ds}", "url": "/#home", "lang": "he", "dir": "rtl", "renotify": True, "audience": "household",
            "id": f"shabbat:{PRE_EVENT}:{ds}", "candles": c.isoformat()}   # r2 N1: for deliver's TTL only; payload() never sends it


def _open_texts(inst):
    return [str(e.get("text") or "") for e in (inst.get("items") or []) if not e.get("done")]


def _mark_pre(st, d, out):
    s = st.setdefault("sched", {})
    if s.get("pre_candles_date") != d.isoformat():
        return False, None
    s["pre_candles_outcome"] = out
    return True, None


def pre_candles_tick(now=None):
    """One step (chained after shabbat.tick). -> None (nothing to do) or the outcome: 'queued' | 'duplicate' | 'error'. Never raises."""
    try:
        if not pre_candles_enabled():
            return None
        now = now or jewish_cal.now_il()
        d = jewish_cal.today_il(now)
        if not shabbat._times_day(d) or now.time() < PRE_EARLIEST:
            return None
        ds = d.isoformat()
        try:
            st = shabbat.store().read()
        except Exception:   # noqa: BLE001 (store not configured / unreadable: the feature is off with it)
            return None
        inst = shabbat.current(st, d)
        if not inst:
            _skip_once(ds, "no_instance")
            return None
        if (st.get("sched") or {}).get("pre_candles_date") == ds:
            return None
        if not _open_texts(inst):
            return None          # complete or empty list: nothing to remind (re-checked every tick until candle lighting)
        if hebcal.is_yomtov(d):
            _skip_once(ds, "yom_tov")
            return None
        if not push.enabled():
            _skip_once(ds, "push_off")
            return None
        c = pre_candles_time(d)
        if c is None:
            _skip_once(ds, "candles_unknown")
            return None
        if now >= c:
            _skip_once(ds, "after_candles")
            return None
        if now < c - dt.timedelta(seconds=PRE_LEAD_S):
            return None
        if (c - now).total_seconds() < PRE_MIN_TTL:   # r2 N1: the last minute: skipped, not claimed
            _skip_once(ds, "too_close")
            return None

        def claim(st, rev):
            s = st.setdefault("sched", {})
            i = shabbat.current(st, d)
            if not i or s.get("pre_candles_date") == ds:
                return False, None
            left = _open_texts(i)
            if not left:
                return False, None
            s["pre_candles_date"], s["pre_candles_outcome"] = ds, "claimed"
            return True, left
        _st, left = shabbat.store().mutate(claim)
        if not left:
            return None
        title, body = pre_candles_message(left, c, now)
        ev = _pre_event(d, title, body, c)
        out = _queue(ev)
        shabbat.store().mutate(lambda st, rev: _mark_pre(st, d, out))
        log(f"pre_candles {out} date={ds} open={len(left)}")
        return out
    except Exception as exc:   # noqa: BLE001 (never breaks the Shabbat scheduler)
        log("pre_candles error", type(exc).__name__)
        return "error"


def hook_tick():
    """api.run(), before shabbat.start(): chain pre_candles_tick after shabbat.tick in the existing scheduler loop (shabbat._loop calls
    the module-level name `tick` each round). Idempotent. Logs one status line."""
    cur = shabbat.tick
    if getattr(cur, "_pre_candles", None) is not True:
        orig = cur

        def tick(now=None, ts=None):
            err, done = None, []
            try:
                done = orig(now, ts)
            except Exception as exc:   # noqa: BLE001 (re-raised after pre_candles had its turn, so _loop still logs it)
                err = exc
            out = pre_candles_tick(now)
            if err is not None:
                raise err
            if out:
                done = list(done or []) + [(PRE_EVENT, out)]
            return done
        tick._pre_candles = True
        tick._orig = orig
        shabbat.tick = tick
    log("pre_candles hooked; " + ("on" if pre_candles_enabled() else "off (SHABBAT_PUSH_ENABLED!=1 or SHABBAT_PRE_CANDLES_ENABLED off)")
        + " lead=60m")
    return True


def install():
    """api.run(): register the sink (always; shabbat_notify still gates on SHABBAT_PUSH_ENABLED). One status line."""
    shabbat_notify.set_sink(sink)
    log("sink on; shabbat push " + ("enabled" if shabbat_notify.enabled() else "disabled (SHABBAT_PUSH_ENABLED!=1)")
        + "; push " + ("on" if push.enabled() else "off"))
    return True
