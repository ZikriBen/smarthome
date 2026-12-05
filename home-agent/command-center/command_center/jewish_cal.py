"""shabbat-r1: Hebrew date, zmanim and Shabbat/Yom Tov times for the home screen and Hermes (ONE function: day()).

Source: Home Assistant's jewish_calendar integration over the HA REST API at HA_REST_URL (alias HA_URL; default
http://192.168.122.119:8123), `Authorization: Bearer $HA_REST_TOKEN` (Ben / deploy sets the value; the same token Hermes' HA MCP uses;
it lives only in CC's env, is read at call time, never logged / returned / put in an exception text). No token = HA is never called.
Data source per בלבוסטע's live read-only check (11.11.2026 08:05 IL):
- ANY date: GET /api/calendars/<entity>?start=ISO&end=ISO
  calendar.jewish_calendar_daily_events  = an all-day Hebrew-date event («ג' כסלו ה' תשפ"ז») + timed הנץ החמה / שקיעה / צאת הכוכבים
  calendar.jewish_calendar_yearly_events = timed הדלקת נרות / הבדלה + all-day holidays (incl. ראש חודש)
- TODAY only: GET /api/states/<entity> (date, weekly_torah_portion, holiday, daf_yomi, netz, chatzot, shkia, tzeit,
  upcoming_candle_lighting, upcoming_havdalah: UTC timestamps -> Asia/Jerusalem; binary_sensor issur_melacha_in_effect).
- NOT in HA today: alot, sof zman K"Sh, plag, the parasha of another week -> null (never a failure). Event summaries are matched
  tolerantly (substring after ׳/״ -> '/" normalisation); JEWISH_CAL_EVENTS='{"alot": ["עלות השחר"], ...}' adds/overrides patterns so
  zmanim Ben enables later in HA show up without a code change. JEWISH_CAL_ENTITIES='{"key": "sensor.x" | "calendar.x"}' overrides ids.
Fail-safe: HA off / slow / 401 / odd values -> ha_available=false, nulls and local fallbacks (hebcal.py), never a 5xx, never a crash.
Cache: a good read 10 min, a failed one 60 s; after a transport failure every HA read is skipped for 60 s (no 4 s stalls per date).
Holiday chip / day-of / upcoming stay local (hebcal.py, Israel rules, cross-checked vs ICU) so they never depend on HA.
r1f: TODAY after tzeit hakochavim the Hebrew day has turned: hebrew date / holidays / upcoming use hebrew_day = date + 1
(after_tzeit=true); date, weekday, zmanim and the Shabbat block stay on the civil date (Ben 11.11.2026).
The last good candle-lighting time of a day is kept in /data/shabbat/candles.json, so the list's hide time survives HA dropping out.
"""

import datetime as dt
import http.client
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from . import hebcal
from .router import HTTPResult

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Asia/Jerusalem")
except Exception:   # noqa: BLE001 (no tzdata: the container's local zone; the NUC image has tzdata)
    TZ = None

TIMEOUT_S = 4
STATES_PARALLEL = 4   # r1c R1: today's /api/states/<id> calls run up to 4 at a time, under the SAME request deadline
REQUEST_BUDGET_S = 6.0   # r1b N2: ALL HA calls of one request share this deadline (kit -> CC timeout is 8 s)
CACHE_OK_S = 600
CACHE_FAIL_S = 60
DEADLINE_CACHE_S = 12   # r1d N-a: a request that ran out of its deadline is remembered this long (short; NOT the 60 s breaker)
MAX_BODY = 64 * 1024
MAX_DAYS_AWAY = 400
ENTITY_RX = re.compile(r"(sensor|binary_sensor|calendar)\.[a-z0-9_]{1,100}")
HEB_RX = re.compile(r"[\u05d0-\u05ea]")
WINTER_FALLBACK, SUMMER_FALLBACK = "15:30", "18:30"   # הידור §5: when no candle time is known at all

ENTITIES = {   # key -> entity id (verified live 11.11.2026 08:05 by בלבוסטע); None = not in HA today, only via JEWISH_CAL_ENTITIES
    "date": "sensor.jewish_calendar_date",
    "parasha": "sensor.jewish_calendar_weekly_torah_portion",
    "holiday": "sensor.jewish_calendar_holiday",
    "daf_yomi": "sensor.jewish_calendar_daf_yomi",
    "netz": "sensor.jewish_calendar_halachic_sunrise_netz_hachama",
    "chatzot": "sensor.jewish_calendar_halachic_midday_chatzot_hayom",
    "shkia": "sensor.jewish_calendar_sunset_shkia",
    "tzeit": "sensor.jewish_calendar_nightfall_t_set_hakochavim",
    "candles": "sensor.jewish_calendar_upcoming_candle_lighting",
    "havdalah": "sensor.jewish_calendar_upcoming_havdalah",
    "issur_melacha": "binary_sensor.jewish_calendar_issur_melacha_in_effect",
    "alot": None, "sof_zman_shma": None, "erev": None,
    "daily_calendar": "calendar.jewish_calendar_daily_events",
    "yearly_calendar": "calendar.jewish_calendar_yearly_events",
}
CALENDAR_KEYS = ("daily_calendar", "yearly_calendar")
STATE_KEYS = tuple(k for k in ENTITIES if k not in CALENDAR_KEYS)
ZMANIM_KEYS = ("alot", "netz", "sof_zman_shma", "chatzot", "shkia", "tzeit")
TIME_KEYS = ZMANIM_KEYS + ("candles", "havdalah")
EVENTS = {   # key -> summary substrings (normalised), first match on that civil day wins. Extend with JEWISH_CAL_EVENTS.
    "alot": ("עלות השחר",), "netz": ("הנץ",), "sof_zman_shma": ("סוף זמן קריאת שמע", "סוף זמן ק\"ש"),
    "chatzot": ("חצות",), "shkia": ("שקיעה",), "tzeit": ("צאת הכוכבים",),
    "candles": ("הדלקת נרות",), "havdalah": ("הבדלה",),
}
DAILY_EVENT_KEYS = ZMANIM_KEYS          # looked up in the daily calendar
YEARLY_EVENT_KEYS = ("candles", "havdalah")
HEBDATE_RX = re.compile(r"[\u05d0-\u05ea](\"[\u05d0-\u05ea]|')? [\u05d0-\u05ea' ]{2,12} (ה' ?)?[\u05d0-\u05ea]{1,4}\"[\u05d0-\u05ea]")   # «ג' כסלו ה' תשפ"ז» (normalised)
CAL_CACHE_MAX = 64
UPCOMING_FETCH_DAYS = 10   # yearly calendar fetched [d-10, d+10): covers an 8-day run around d and upcoming 1..7 (+ the Hanukkah eve)
TZEIT_FALLBACK_MIN = 20    # r1f: no tzeit from HA -> shkia + 20 min; no shkia either -> an estimated sunset + 20 min
HOME_LATLON = (31.78, 35.22)   # r1f: only for the last-resort sunset estimate (HA fully down); a few minutes off anywhere in Israel

_lock = threading.Lock()
_cache = {"at": 0.0, "ok": False, "values": {}, "fetched_at": None, "ttl": None}
_cal_cache = {}                 # (entity, start, end) -> (monotonic at, ok, events, ttl | None)
_down = {"until": 0.0}          # after a transport failure: skip HA for CACHE_FAIL_S
_inflight = {}                  # r1b N2 single-flight: cache key -> threading.Event of the fetch in progress (lock NOT held during I/O)
_dl = threading.local()         # r1b N2: per-thread request deadline (time.monotonic())
_cfg = {"data_dir": Path("/data/shabbat")}


def log(*a):
    print("[jewish_cal]", *a, flush=True)


# ---------------------------------------------------------------------- time helpers
def tz():
    return TZ or dt.datetime.now().astimezone().tzinfo


def now_il():
    return dt.datetime.now(tz())


def today_il(now=None):
    return (now or now_il()).astimezone(tz()).date()


def hm(t):
    return t.astimezone(tz()).strftime("%H:%M") if t else None


def iso(t):
    return t.astimezone(tz()).isoformat(timespec="seconds") if t else None


def is_summer(d):
    noon = dt.datetime.combine(d, dt.time(12, 0), tzinfo=tz())
    return noon.utcoffset() >= dt.timedelta(hours=3)


# ---------------------------------------------------------------------- config (names only; values never printed)
DEFAULT_HA_URL = "http://192.168.122.119:8123"   # HA VM; verified reachable from inside the CC container (בלבוסטע, 11.11.2026)
URL_ENV, URL_ALIAS_ENV = "HA_REST_URL", "HA_URL"   # HA_REST_URL is the name; HA_URL is accepted as an alias (used only if HA_REST_URL is unset/empty)


def ha_url():
    """Base URL: HA_REST_URL, else the alias HA_URL, else DEFAULT_HA_URL (unset or empty = not set). A value that IS set but is not a plain
    http(s)://host[:port] (path / query / credentials / other scheme) -> "" = HA off (fail closed, never silently the default)."""
    u = os.environ.get(URL_ENV, "").strip() or os.environ.get(URL_ALIAS_ENV, "").strip() or DEFAULT_HA_URL
    u = u.rstrip("/")
    try:
        p = urllib.parse.urlsplit(u)
    except ValueError:
        return ""
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in ("",):
        return ""
    return u


def _token():
    t = os.environ.get("HA_REST_TOKEN", "")
    return t if t and len(t) < 4096 and not any(c.isspace() for c in t) else ""


def configured():
    return bool(ha_url() and _token())


def _json_env(name):
    raw = os.environ.get(name, "")
    try:
        v = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def entity_id(key):
    """The configured entity id for key (JEWISH_CAL_ENTITIES override, else the verified default) or None."""
    v = _json_env("JEWISH_CAL_ENTITIES").get(key)
    if key in ENTITIES and isinstance(v, str) and ENTITY_RX.fullmatch(v) and (key in CALENDAR_KEYS) == v.startswith("calendar."):
        return v
    return ENTITIES[key]


def _norm(t):
    return " ".join(str(t).replace("\u05f3", "'").replace("\u05f4", '"').replace("\u2019", "'").replace("\u201d", '"').split())


def event_patterns(key):
    extra = _json_env("JEWISH_CAL_EVENTS").get(key)
    pats = [p for p in extra if isinstance(p, str) and 0 < len(p) <= 40] if isinstance(extra, list) else []
    return tuple(_norm(p) for p in pats) + tuple(_norm(p) for p in EVENTS.get(key, ()))


def configure(data_dir):
    _cfg["data_dir"] = Path(data_dir)


def reset_cache():
    with _lock:
        _cache.update(at=0.0, ok=False, values={}, fetched_at=None, ttl=None)
        _cal_cache.clear()
        _down["until"] = 0.0


# ---------------------------------------------------------------------- HA REST (tests replace _get)
class HAUnavailable(Exception):
    """str() is a short reason code only (never a URL, token or body)."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """r1b N1: never follow a 3xx — urllib would re-send the Authorization header to whatever host Location names.
    Returning None makes urllib raise HTTPError(3xx) -> _get returns (3xx, None) -> HAUnavailable("http_3xx")."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# r1d N-b: a per-call WATCHDOG. urllib's timeout bounds each recv(), not the whole call, so an HA that dribbles one byte every
# < timeout seconds (headers or body) could hold a call for minutes. Every connection is armed at connect() with a timer that shuts the
# socket down when the call's own bound (the clipped timeout of _get) is reached; a blocked recv() then returns at once.
_wd = threading.local()


def _arm(sock):
    until = getattr(_wd, "until", None)
    if until is None or sock is None:
        return
    def fire():
        _wd_state["fired"] = True
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    _wd_state = {"fired": False}
    tm = threading.Timer(max(0.0, until - time.monotonic()), fire)
    tm.daemon = True
    _wd.timer, _wd.state = tm, _wd_state
    tm.start()


class _WatchedHTTP(http.client.HTTPConnection):
    def connect(self):
        super().connect()
        _arm(self.sock)


class _WatchedHTTPS(http.client.HTTPSConnection):
    def connect(self):
        super().connect()
        _arm(self.sock)


class _WatchedHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_WatchedHTTP, req)


class _WatchedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_WatchedHTTPS, req, context=self._context)


# no redirects, and no proxies from the environment (an HTTP(S)_PROXY would otherwise receive the bearer token too); watched sockets
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect, _WatchedHTTPHandler, _WatchedHTTPSHandler)


@contextmanager
def deadline(seconds=None):
    """r1b N2: every HA call inside shares one deadline (default REQUEST_BUDGET_S, read at call time); nested blocks can only
    shorten it (the earliest wins)."""
    prev = getattr(_dl, "at", None)
    at = time.monotonic() + (REQUEST_BUDGET_S if seconds is None else seconds)
    _dl.at = at if prev is None else min(prev, at)
    try:
        yield
    finally:
        _dl.at = prev


def remaining():
    at = getattr(_dl, "at", None)
    return None if at is None else at - time.monotonic()


def _get(path):
    """-> (status, parsed JSON | None). Raises HAUnavailable on transport problems. The WHOLE call (connect, headers, body) is bounded by
    t = min(TIMEOUT_S, the request deadline's remaining time): socket timeouts per recv + the watchdog for the total (r1d N-b)."""
    rem = remaining()
    t = TIMEOUT_S if rem is None else min(TIMEOUT_S, rem)
    if t <= 0.05:
        raise HAUnavailable("deadline")
    req = urllib.request.Request(ha_url() + path, headers={"Authorization": "Bearer " + _token(), "Accept": "application/json"})
    clipped = rem is not None and t < TIMEOUT_S
    _wd.until, _wd.timer, _wd.state = time.monotonic() + t, None, None
    try:
        try:
            with _OPENER.open(req, timeout=t) as r:   # noqa: S310 (fixed configured base, http/https only; no redirects, no env proxy)
                raw = r.read(MAX_BODY + 1)
                status = r.status
        except urllib.error.HTTPError as exc:
            if _fired():
                raise HAUnavailable("deadline" if clipped else "TimeoutError") from None
            return exc.code, None
        except (OSError, ValueError, http.client.HTTPException) as exc:
            if _fired() or (clipped and _is_timeout(exc)):
                raise HAUnavailable("deadline" if clipped else "TimeoutError") from None   # r1c R1: OUR budget ran out -> no breaker
            raise HAUnavailable(type(exc).__name__) from None
        if _fired():
            raise HAUnavailable("deadline" if clipped else "TimeoutError")   # cut mid-body: whatever was read is incomplete
    finally:
        tm = getattr(_wd, "timer", None)
        if tm is not None:
            tm.cancel()
        _wd.until = _wd.timer = None
    if len(raw) > MAX_BODY:
        raise HAUnavailable("too_large")
    try:
        return status, json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise HAUnavailable("bad_json") from None


def _fired():
    st = getattr(_wd, "state", None)
    return bool(st and st["fired"])


def _is_timeout(exc):
    return isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError)


def _guard():
    if not configured():
        raise HAUnavailable("not_configured")
    if time.monotonic() < _down["until"]:
        raise HAUnavailable("recently_down")


def _transport_failed(exc):
    """Opens the 60 s breaker on a real transport failure. r1c R1: NOT on "deadline" (a slow-but-alive HA must not be shut out for
    60 s; the next request tries again)."""
    if str(exc) not in ("not_configured", "recently_down", "auth", "deadline") and not str(exc).startswith("http_"):
        _down["until"] = time.monotonic() + CACHE_FAIL_S


def _read(path):
    """-> parsed JSON or None (404). Raises HAUnavailable."""
    st, j = _get(path)
    if st == 404:
        return None
    if st in (401, 403):
        raise HAUnavailable("auth")
    if st != 200 or j is None:
        raise HAUnavailable(f"http_{st}")
    return j


def _parse_time(state):
    if not isinstance(state, str) or state in ("unknown", "unavailable", ""):
        return None
    try:
        t = dt.datetime.fromisoformat(state.replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        return None
    return t.astimezone(tz())


def _heb(s, n=80):
    return s if isinstance(s, str) and HEB_RX.search(s) and len(s) <= n else None


def _fetch_states():
    """TODAY's per-entity states. r1c R1: the first call alone (a dead HA = one call, then the breaker), the rest up to STATES_PARALLEL
    at a time, every worker under the caller's deadline; the first error stops the rest. ~11 calls at ~0.6 s each -> ~2.4 s instead of
    running out of the 6 s budget."""
    _guard()
    items = [(k, entity_id(k)) for k in STATE_KEYS if entity_id(k) is not None]
    at = getattr(_dl, "at", None)

    stop, errs = threading.Event(), []

    def one(item):
        if stop.is_set():
            return None
        _dl.at = at                       # the worker thread shares the request's absolute deadline
        try:
            rem = remaining()
            if rem is not None and rem <= 0.05:
                raise HAUnavailable("deadline")
            return _read("/api/states/" + item[1])
        except Exception as exc:          # noqa: BLE001 (re-raised in the caller's thread below)
            stop.set()
            errs.append(exc)
            return None
        finally:
            _dl.at = None
    if not items:
        return {}
    got = {items[0][0]: _read("/api/states/" + items[0][1])}       # probe alone: a dead HA costs ONE call (the breaker opens)
    with ThreadPoolExecutor(max_workers=max(1, min(STATES_PARALLEL, len(items) - 1))) as ex:
        got.update(zip((k for k, _ in items[1:]), ex.map(one, items[1:])))
    if errs:
        raise errs[0]
    vals = {}
    for key, _eid in items:
        j = got.get(key)
        if not isinstance(j, dict):
            continue
        s = j.get("state")
        if key in TIME_KEYS:
            vals[key] = _parse_time(s)
        elif key in ("issur_melacha", "erev"):
            vals[key] = True if s == "on" else False if s == "off" else None
        else:
            vals[key] = _heb(s)
            if key == "date" and isinstance(j.get("attributes"), dict):
                loc = j["attributes"].get("location") or j["attributes"].get("location_name")
                if isinstance(loc, str) and 0 < len(loc) <= 60:
                    vals["location"] = loc
    return vals


def _flight(key, fresh):
    """r1b N2 single-flight. Under _lock: fresh() -> cached result or None. -> (result, None) on a hit, (None, Event) when THIS thread
    must fetch (it owns the Event and must call _land), or waits (lock released) for the fetch in progress, at most until its own
    deadline -> (fresh() or None, None)."""
    while True:
        with _lock:
            hit = fresh()
            if hit is not None:
                return hit, None
            ev = _inflight.get(key)
            if ev is None:
                ev = _inflight[key] = threading.Event()
                return None, ev
        rem = remaining()
        if not ev.wait(max(0.0, TIMEOUT_S if rem is None else rem)):
            return None, None          # still in flight past our deadline: caller falls back (never blocks the request)


def _land(key, ev, update):
    with _lock:
        update()
        _inflight.pop(key, None)
    ev.set()


def ha_values(now_mono=None):
    """TODAY's /api/states -> (ok, values, fetched_at). Cached (10 min ok / 60 s fail). Never raises. The network I/O runs WITHOUT
    _lock (single-flight: one fetch, concurrent callers wait up to their deadline, then fall back)."""
    t = time.monotonic() if now_mono is None else now_mono

    def fresh():
        age = t - _cache["at"]
        if _cache["at"] and age < (_cache.get("ttl") or (CACHE_OK_S if _cache["ok"] else CACHE_FAIL_S)):
            return _cache["ok"], dict(_cache["values"]), _cache["fetched_at"]
        return None
    with deadline():
        hit, ev = _flight("states", fresh)
        if ev is None:
            return hit if hit is not None else (False, {}, iso(now_il()))
        vals, ok, ttl = {}, False, None
        try:
            vals, ok = _fetch_states(), True
        except HAUnavailable as exc:
            ttl = DEADLINE_CACHE_S if str(exc) == "deadline" else None   # r1d N-a: short negative cache, never the 60 s breaker
            _transport_failed(exc)
            log("ha unavailable reason=%s" % str(exc)[:40])
        except Exception as exc:   # noqa: BLE001 (never break the home screen)
            log("ha error", type(exc).__name__)
        finally:
            fa = iso(now_il())
            # a deadline result is stamped when it LANDS (it used up the whole budget; from the start it would already be stale)
            _land("states", ev, lambda: _cache.update(at=time.monotonic() if ttl else t, ok=ok, values=vals, fetched_at=fa, ttl=ttl))
        return ok, dict(vals), fa


def _day_start(d):
    return dt.datetime.combine(d, dt.time(0, 0), tzinfo=tz())


def _parse_event(e):
    """HA calendar event -> {"summary", "start": datetime|None, "date": date (civil, Jerusalem), "all_day"} or None."""
    if not isinstance(e, dict) or not isinstance(e.get("summary"), str) or not isinstance(e.get("start"), dict):
        return None
    st = e["start"]
    if isinstance(st.get("dateTime"), str):
        t = _parse_time(st["dateTime"])
        return {"summary": _norm(e["summary"])[:120], "start": t, "date": t.date(), "all_day": False} if t else None
    if isinstance(st.get("date"), str):
        try:
            a = dt.date.fromisoformat(st["date"])
        except ValueError:
            return None
        en = e.get("end") if isinstance(e.get("end"), dict) else {}
        try:
            b = dt.date.fromisoformat(en.get("date")) if isinstance(en.get("date"), str) else a + dt.timedelta(days=1)
        except ValueError:
            b = a + dt.timedelta(days=1)
        if not a < b <= a + dt.timedelta(days=10):        # end is exclusive (iCal); a bad / huge span = one day
            b = a + dt.timedelta(days=1)
        return {"summary": _norm(e["summary"])[:120], "start": None, "date": a, "end": b, "all_day": True}
    return None


def calendar_events(key, a, b):
    """Events of calendar `key` in [a, b) (civil days, Jerusalem) -> (ok, [event]). Cached. Never raises."""
    eid = entity_id(key)
    if eid is None:
        return False, []
    ck = (eid, a.isoformat(), b.isoformat())
    t = time.monotonic()

    def fresh():
        hit = _cal_cache.get(ck)
        if hit and t - hit[0] < ((hit[3] if len(hit) > 3 else None) or (CACHE_OK_S if hit[1] else CACHE_FAIL_S)):
            return hit[1], list(hit[2])
        return None
    with deadline():
        hit, ev = _flight(("cal",) + ck, fresh)
        if ev is None:
            return hit if hit is not None else (False, [])
        ok, evs, ttl = False, [], None
        try:
            _guard()
            q = urllib.parse.urlencode({"start": _day_start(a).isoformat(), "end": _day_start(b).isoformat()})
            j = _read("/api/calendars/" + eid + "?" + q)
            evs = [x for x in (_parse_event(e) for e in (j if isinstance(j, list) else [])[:500]) if x]
            ok = isinstance(j, list)
            if not ok:
                log("calendar unexpected shape key=%s" % key)
        except HAUnavailable as exc:
            ok, evs, ttl = False, [], (DEADLINE_CACHE_S if str(exc) == "deadline" else None)   # r1d N-a: short, no breaker
            _transport_failed(exc)
            log("ha calendar unavailable key=%s reason=%s" % (key, str(exc)[:40]))
        except Exception as exc:   # noqa: BLE001
            ok, evs = False, []
            log("ha calendar error", type(exc).__name__)
        finally:
            def put():
                if len(_cal_cache) >= CAL_CACHE_MAX and ck not in _cal_cache:
                    _cal_cache.pop(min(_cal_cache, key=lambda k: _cal_cache[k][0]))
                _cal_cache[ck] = (time.monotonic() if ttl else t, ok, evs, ttl)
            _land(("cal",) + ck, ev, put)
        return ok, list(evs)


# v0.3 (Ben, Q4): holiday badges from HA's yearly calendar (all-day events), merged with the local calendar. First match wins, on the
# normalised summary (׳/״ -> '/"). Only these kinds; anything else (national days, special Shabbatot, unknown) is NOT a badge.
HOLIDAY_RULES = (
    ("minor", ('ט"ו בשבט', "ט\"ו בשבט", 'ל"ג בעומר', "פסח שני", 'ט"ו באב')),   # before yom_tov ("פסח שני" contains "פסח")
    ("fast", ("צום", "תענית", "תשעה באב", "ט' באב", "עשרה בטבת", "י' בטבת", "שבעה עשר בתמוז", 'י"ז בתמוז')),   # before erev
    ("erev", ("ערב ", "הושענא רבה")),
    ("chol_hamoed", ("חול המועד",)),
    ("rosh_chodesh", ("ראש חודש",)),
    ("hanukkah", ("חנוכה",)),
    ("yom_tov", ("ראש השנה", "יום כיפור", "יום הכיפורים", "סוכות", "שמיני עצרת", "שמחת תורה", "פסח", "שבועות")),
    ("purim", ("פורים",)),            # after yom_tov: «יום הכיפורים» contains «פורים»
)
NOT_HOLIDAY = ("הדלקת נרות", "הבדלה", "שבת ")


def holiday_kind(summary):
    t = _norm(summary)
    if not t or t.startswith(NOT_HOLIDAY) or HEBDATE_RX.search(t):
        return None
    for kind, subs in HOLIDAY_RULES:
        if any(x in t for x in subs):
            return kind
    return None


def _display(t):
    return t.replace('"', "\u05f4").replace("'", "\u05f3")


def holiday_source(ok, evs):
    """-> g -> [event]: HA yearly-calendar all-day holidays (source "ha"; multi-day spans expanded) + the local calendar's events of a
    kind HA did not report that day (source "local"; HA may filter holiday types). HA down -> local only. Hanukkah keeps the local
    day number / first candle (HA names may carry a candle suffix: the name is normalised to «חנוכה»)."""
    by_day = {}
    if ok:
        for e in evs:
            if not e.get("all_day"):
                continue
            kind = holiday_kind(e["summary"])
            if kind is None:
                continue
            name = "חנוכה" if kind == "hanukkah" else _display(e["summary"])[:60]
            g = e["date"]
            while g < e.get("end", e["date"] + dt.timedelta(days=1)):
                lst = by_day.setdefault(g, [])
                if not any(x["name"] == name for x in lst):
                    lst.append({"name": name, "kind": kind, "source": "ha"})
                g += dt.timedelta(days=1)

    def src(g):
        local = hebcal.events_on(g)
        ha = [dict(x) for x in by_day.get(g, [])]
        for x in ha:
            if x["kind"] == "hanukkah":
                le = next((y for y in local if y["kind"] == "hanukkah"), None)
                if le:
                    x.update(day=le["day"], first_candle=le["first_candle"])
        kinds = {x["kind"] for x in ha}
        return ha + [dict(y, source="local") for y in local if y["kind"] not in kinds]
    return src


def find_event(evs, key, d):
    """First timed event on civil day d whose summary matches key's patterns -> datetime | None."""
    pats = event_patterns(key)
    for e in sorted((e for e in evs if not e["all_day"] and e["date"] == d), key=lambda e: e["start"]):
        if any(p in e["summary"] for p in pats):
            return e["start"]
    return None


def hebrew_date_event(evs, d):
    pats = event_patterns("date")
    for e in evs:
        if e["all_day"] and e["date"] == d and HEB_RX.search(e["summary"]) and len(e["summary"]) <= 40 and (
                (pats and any(p in e["summary"] for p in pats)) or HEBDATE_RX.fullmatch(e["summary"])):
            return e["summary"]
    return None


# ---------------------------------------------------------------------- the candle-lighting memory (per civil day)
def _candles_path():
    return _cfg["data_dir"] / "candles.json"


def _candles_map():
    try:
        j = json.loads(_candles_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if isinstance(j, dict) and "date" in j and "candle_lighting" in j:       # v1 file: one day
        j = {"days": {j["date"]: j["candle_lighting"]}}
    days = j.get("days") if isinstance(j, dict) else None
    return {k: v for k, v in days.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(days, dict) else {}


def remember_candles(day, t):
    """Keep the last good candle time per civil day (8 days), so a later HA outage still has it."""
    try:
        m = _candles_map()
        if m.get(day.isoformat()) == iso(t):
            return
        m[day.isoformat()] = iso(t)
        m = dict(sorted(m.items())[-8:])
        p = _candles_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps({"days": m}), encoding="utf-8")
        os.replace(tmp, p)
    except OSError as exc:
        log("candles cache not written", type(exc).__name__)


def remembered_candles(day):
    t = _parse_time(_candles_map().get(day.isoformat()))
    return t if t and t.date() == day else None


def candle_lighting(day, vals=None, ok=None):
    """-> (datetime | None, source 'ha' | 'cache' | 'fallback'). Only a candle time ON that civil day counts:
    today's upcoming_candle_lighting sensor, else the yearly calendar's הדלקת נרות on that day, else the remembered one, else 15:30/18:30."""
    if vals is None:
        ok, vals, _ = ha_values()
    t = vals.get("candles")
    if not (t and t.date() == day):
        cok, evs = calendar_events("yearly_calendar", day, day + dt.timedelta(days=1))
        t = find_event(evs, "candles", day) if cok else None
    if t and t.date() == day:
        remember_candles(day, t)
        return t, "ha"
    t = remembered_candles(day)
    if t:
        return t, "cache"
    h, m = map(int, (SUMMER_FALLBACK if is_summer(day) else WINTER_FALLBACK).split(":"))
    return dt.datetime.combine(day, dt.time(h, m), tzinfo=tz()), "fallback"


# ---------------------------------------------------------------------- r1f: the Hebrew day turns at tzeit hakochavim
def _sunset_estimate(d, latlon=HOME_LATLON):
    """Approximate sunset of civil day d (NOAA formula, ~1-2 min) as an aware datetime; only used when HA gives no tzeit and no shkia."""
    import math
    lat, lon = latlon
    n = d.timetuple().tm_yday
    g = 2 * math.pi / 365 * (n - 1)
    eqt = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g) - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g) + 0.000907 * math.sin(2 * g)
            - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    la = math.radians(lat)
    ha = math.degrees(math.acos(math.cos(math.radians(90.833)) / (math.cos(la) * math.cos(decl)) - math.tan(la) * math.tan(decl)))
    utc_min = 720 - 4 * (lon - ha) - eqt
    t = dt.datetime.combine(d, dt.time(0, 0), tzinfo=dt.timezone.utc) + dt.timedelta(minutes=utc_min)
    return t.astimezone(tz())


def tzeit_for(d, tv, devs):
    """-> (datetime, source) of tzeit hakochavim on civil day d: today's HA sensor (only if it is FOR d), else the daily calendar's
    «צאת הכוכבים» on d, else shkia (sensor / calendar) + TZEIT_FALLBACK_MIN, else an estimated sunset + TZEIT_FALLBACK_MIN. Never None."""
    sv = tv.get("tzeit")
    if sv and sv.date() == d:
        return sv, "ha_state"
    t = find_event(devs, "tzeit", d) if devs else None
    if t:
        return t, "ha_calendar"
    sh = tv.get("shkia")
    sh = sh if sh and sh.date() == d else (find_event(devs, "shkia", d) if devs else None)
    if sh:
        return sh + dt.timedelta(minutes=TZEIT_FALLBACK_MIN), "shkia+%d" % TZEIT_FALLBACK_MIN
    return _sunset_estimate(d) + dt.timedelta(minutes=TZEIT_FALLBACK_MIN), "estimate"


def hebrew_day(d, now, is_today, tv, devs):
    """-> (hday, after_tzeit, tzeit_source). TODAY after tzeit = d + 1 (the Hebrew day has turned); any other date = d (a date
    asked for is its daytime). Everything tied to the Hebrew calendar (date, holidays, Rosh Chodesh, fasts, upcoming) uses hday;
    the civil date / Gregorian weekday / zmanim / the Shabbat block stay on d."""
    if not is_today:
        return d, False, None
    t, src = tzeit_for(d, tv, devs)
    after = now >= t
    return (d + dt.timedelta(days=1) if after else d), after, src


# ---------------------------------------------------------------------- the ONE call (web + Hermes)
def parse_date(s, today):
    if s in (None, ""):
        return today
    if not isinstance(s, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        raise HTTPResult(400, {"error": "bad_request", "detail": "date"})
    try:
        d = dt.date.fromisoformat(s)
    except ValueError:
        raise HTTPResult(400, {"error": "bad_request", "detail": "date"}) from None
    if abs((d - today).days) > MAX_DAYS_AWAY:
        raise HTTPResult(400, {"error": "bad_request", "detail": "date"})
    return d


def _shabbat_of(x):
    return x + dt.timedelta(days=(5 - x.weekday()) % 7)


def _shabbat_block(d, is_today, vals, ok, parasha, ycal):
    fri, sat = d.weekday() == 4, d.weekday() == 5
    yt, erev_yt = hebcal.is_yomtov(d), hebcal.is_erev_yomtov(d)
    if not (fri or sat or yt or erev_yt or (is_today and (vals.get("erev") or vals.get("issur_melacha")))):
        return None
    shab = fri or sat
    hag_name = None
    if yt:
        hag_name = next((e["name"] for e in hebcal.events_on(d) if e["kind"] == "yom_tov"), None)
    elif erev_yt:
        hag_name = next((e["name"] for e in hebcal.events_on(d + dt.timedelta(days=1)) if e["kind"] == "yom_tov"), None)
    touches = (fri and hebcal.is_yomtov(d + dt.timedelta(days=2))) or (fri and hebcal.is_yomtov(d + dt.timedelta(days=1))) \
        or (sat and (yt or hebcal.is_yomtov(d + dt.timedelta(days=1)))) or (erev_yt and (d + dt.timedelta(days=2)).weekday() == 5)
    kind = "both" if (shab and hag_name) or touches else "shabbat" if shab else "hag"
    title = ("שבת פרשת " + parasha) if (shab and parasha) else "שבת" if shab else None
    if not shab:
        title = ("ערב " + hag_name) if (erev_yt and hag_name and not hag_name.startswith("ערב")) else hag_name or "ערב חג"
    hanukkah = any(e["kind"] == "hanukkah" for e in hebcal.events_on(d)) or any(
        e["kind"] == "hanukkah" for e in hebcal.events_on(d + dt.timedelta(days=1)))
    if shab and hag_name:
        title += " · " + hag_name
    elif shab and hanukkah:
        title += " · חנוכה"
    span = hebcal.rest_span(d)
    out = {"kind": kind, "title": title, "hebrew_range": hebcal.range_he(*span) if span else None, "candle_lighting": None,
           "candle_lighting_hm": None, "havdalah": None, "havdalah_hm": None, "source": None}
    c = h = None
    if span:
        a, b = span
        cok, evs = ycal
        if cok:                                   # the block's own times: candles on its erev, havdalah on its last day (any date)
            c, h = find_event(evs, "candles", a), find_event(evs, "havdalah", b)
        if is_today and ok:                       # today's sensors fill gaps, only when they are for THIS block
            sc, sh = vals.get("candles"), vals.get("havdalah")
            c = c or (sc if sc and sc.date() == a else None)
            h = h or (sh if sh and sh.date() == b else None)
    if c or h:
        out.update(candle_lighting=iso(c), candle_lighting_hm=hm(c), havdalah=iso(h), havdalah_hm=hm(h), source="ha")
        if c:
            remember_candles(c.date(), c)
    elif span:
        c = remembered_candles(span[0])
        if c:
            out.update(candle_lighting=iso(c), candle_lighting_hm=hm(c), source="cache")
    return out


def _shkia_iso(g, d, devs_d, tv):
    """ISO shkia of civil day g: today's sensor if g is today, else the daily calendar's «שקיעה» (devs of d reused when g == d,
    else one cached calendar call). None when HA has nothing (never a guessed time)."""
    sv = tv.get("shkia")
    if sv and sv.date() == g:
        return iso(sv)
    if g == d and devs_d is not None:
        return iso(find_event(devs_d, "shkia", g))
    ok, evs = calendar_events("daily_calendar", g, g + dt.timedelta(days=1))
    return iso(find_event(evs, "shkia", g)) if ok else None


def day(date=None, now=None):
    """GET /v1/jewish/day?date= and MCP get_zmanim_and_hebrew_date(date): CONTRACT.md §1 (v0.2)."""
    now = now or now_il()
    today = today_il(now)
    d = parse_date(date, today)
    is_today = d == today
    fri, sat = d.weekday() == 4, d.weekday() == 5
    same_week = _shabbat_of(d) == _shabbat_of(today) and d >= today - dt.timedelta(days=6)
    need_states = is_today or (same_week and (fri or sat))
    ok, vals, fetched = ha_values() if need_states else (False, {}, None)
    tv = vals if (is_today and ok) else {}
    span = hebcal.rest_span(d)
    ya, yb = (min(d, span[0]), max(d, span[1]) + dt.timedelta(days=1)) if span else (d, d + dt.timedelta(days=1))
    ya, yb = min(ya, d - dt.timedelta(days=10)), max(yb, d + dt.timedelta(days=UPCOMING_FETCH_DAYS))   # v0.3: holiday runs + upcoming, same call
    dok, devs = calendar_events("daily_calendar", d, d + dt.timedelta(days=2 if is_today else 1))   # r1f: today also needs tomorrow's Hebrew date
    yok, yevs = calendar_events("yearly_calendar", ya, yb)
    if not need_states:
        fetched = iso(now_il()) if (dok or yok) else None
    parasha = vals.get("parasha") if ok and same_week else None
    hsrc = holiday_source(yok, yevs)
    hday, after_tzeit, tzeit_src = hebrew_day(d, now, is_today, tv, devs if dok else None)   # r1f: holidays by the HEBREW day
    hol, up = hebcal.holidays_today(hday, hsrc), hebcal.upcoming(hday, src=hsrc, civil=d)
    if after_tzeit:                               # r1f: tonight's Hanukkah candle (already lit) is the Hebrew day's number
        for e in hol:
            if e["kind"] == "hanukkah":
                e["candle_tonight"] = e["candle_tonight"] - 1 if e.get("candle_tonight") else 8
    for e in hol + ([up] if up else []):          # v0.3: an evening-starting fast (Tisha B'Av) -> "starts" = shkia of the day before
        if hebcal.starts_evening_before(e):
            start_day = dt.date.fromisoformat(e["date"]) if "date" in e else hday - dt.timedelta(days=e["day"] - 1)
            e["starts"] = _shkia_iso(start_day - dt.timedelta(days=1), d, devs if dok else None, tv)
    zm, src = {}, {}
    for k in ZMANIM_KEYS + ("candles", "havdalah"):
        v, s = None, None
        sv = tv.get(k)
        if sv and sv.date() == d and k not in ("candles", "havdalah"):
            v, s = sv, "ha_state"
        elif k in DAILY_EVENT_KEYS and dok:
            v = find_event(devs, k, d)
            s = "ha_calendar" if v else None
        elif k in YEARLY_EVENT_KEYS:
            v = find_event(yevs, k, d) if yok else None
            s = "ha_calendar" if v else None
            if not v and sv and sv.date() == d:
                v, s = sv, "ha_state"
        zm[k], src[k] = hm(v), s
    ha_ok = bool((is_today and ok) or dok or yok)
    ha_date = tv.get("date") or (hebrew_date_event(devs, hday) if dok else None)
    y, m, dd = hebcal.from_gregorian(hday)
    return {
        "date": d.isoformat(), "weekday": (d.isoweekday() % 7) + 1, "weekday_he": hebcal.WEEKDAY_HE[d.weekday()],
        "gregorian_he": hebcal.gregorian_he(d),
        "hebrew_date": ha_date or hebcal.date_he(hday), "hebrew_date_source": "ha" if ha_date else "local",
        "hebrew_day": hday.isoformat(), "after_tzeit": after_tzeit, "tzeit_source": tzeit_src,   # r1f
        "hebrew": {"day": dd, "month": hebcal.month_name(y, m), "year": y},
        "is_today": is_today, "is_friday": fri, "is_shabbat": sat,
        "is_erev": bool(tv["erev"]) if tv.get("erev") is not None else (fri or hebcal.is_erev_yomtov(d)),
        "issur_melacha": bool(tv["issur_melacha"]) if tv.get("issur_melacha") is not None else None,
        "holiday_today": hol[0] if hol else None,
        "holidays_today": hol,
        "upcoming": up,
        "holiday_source": "ha" if yok else "local",
        "parasha": parasha if (fri or sat) else None,
        "daf_yomi": tv.get("daf_yomi"),
        "shabbat": _shabbat_block(d, is_today, vals if is_today else {}, ok and is_today, parasha, (yok, yevs)),
        "zmanim": zm,
        "zmanim_sources": src,
        "zmanim_source": ("ha_calendar" if not is_today else "ha") if any(src.values()) else ("unavailable" if not ha_ok else "none"),
        "location": tv.get("location"),
        "ha_available": ha_ok, "fetched_at": fetched,
    }


def w_day(_p, q):
    with deadline():   # r1b N2: states + both calendars of this request within ~6 s (kit -> CC timeout is 8 s)
        return day((q.get("date") or [None])[0])


ROUTES = (("GET", "/v1/jewish/day", w_day),)
CALLBACK_ROUTES = frozenset((m, p) for m, p, _ in ROUTES)


def register_routes(router):
    for _m, path, fn in ROUTES:
        router.get(path, fn)
