"""push-r1: Web Push for the shopping list (an item is ADDED, a checked one comes back = rebuy, or r1.4: RESTORED = uncheck / undo).

Who gets it: every signed-in user of the home PWA (pubauth allowlist) who turned «התראות» on, except the user who added the
item on the web. Telegram / api adds (no web user) notify everyone, including the sender (בלבוסטע decision 1).
Identity: the kit forwards `X-Kit-User: u_<12 hex>` (pubauth's per-install HMAC uid, never an email); api.py copies it into
payload["_user"] ONLY on the narrow callback-token path. Subscriptions live in sqlite (push_subs), keyed by endpoint.

Sender: RFC 8291 (aes128gcm) + RFC 8292 (VAPID, ES256) on `cryptography` only, stdlib http.client to ONE vetted public IP with
SNI/cert of the endpoint host: https, port 443, host allowlist, no IP literals, no private/loopback/link-local address, no redirects.
404/410 -> the row is deleted; 400/401/403/413 -> fails+1 (deleted at 5); 429/5xx -> one retry. Payload: item names only.
Off unless PUSH_ENABLED=1 AND a readable P-256 key at PUSH_VAPID_KEY_FILE AND PUSH_VAPID_SUB = an https origin.
Never logs or prints the key, an endpoint, a subscription secret, an item name or a full user id (r1.4: one masked form u_xx…).
r1.4 log lines (stderr, "[push] ..."): "sent user=u_xx… items=N devices_ok=K/M" per push that reached a device, and one
"skip reason=<adder|no_subs|no_open|hour_cap|failed> ..." line whenever a notify / due batch ends with nothing sent.
"""

import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.parse

from .router import HTTPResult

ENDPOINT_HOSTS = frozenset(("fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com"))
ENDPOINT_MAX = 1024
ENDPOINT_PATH = re.compile(r"/[A-Za-z0-9_\-:./%=+~]{1,1000}")
USER_RX = re.compile(r"u_[0-9a-f]{12}")
B64U = re.compile(r"[A-Za-z0-9_\-]+={0,2}")
TTL = 3600
TOPIC = "shopping-list"
TAG = "shopping-list"
WINDOW_S = 10            # coalescing: flush 10 s after the LAST add ...
HARD_CAP_S = 30          # ... but never later than 30 s after the FIRST one
MIN_GAP_S = 30           # per user: at most one push every 30 s ...
HOUR_MAX = 30            # ... and 30 per hour
MAX_PER_USER = 5
MAX_TOTAL = 20
MAX_FAILS = 5
STALE_S = 14 * 86400     # = pubauth ABS_S: a device that never re-subscribed (app start reconcile) for 14 days is dropped
NAMES_MAX = 3
NAME_CHARS = 40
JWT_TTL = 12 * 3600
HTTP_TIMEOUT = 10
TABLE_SQL = ("CREATE TABLE IF NOT EXISTS push_subs (endpoint TEXT PRIMARY KEY, user TEXT NOT NULL, p256dh TEXT NOT NULL, "
             "auth TEXT NOT NULL, created INTEGER NOT NULL, last_seen INTEGER NOT NULL, fails INTEGER NOT NULL DEFAULT 0)")

_lock = threading.RLock()
_state = {"cfg": None, "thread": None, "stop": None}
_pending = {}            # user -> {"ids": [...], "first": t, "last": t}
_sent = {}               # user -> [send times] (last hour)
_stats = {"sent": 0, "gone": 0, "failed": 0, "throttled": 0, "dropped": 0}


def log(*a):
    print("[push]", *a, file=sys.stderr, flush=True)


def mask(u):
    """r1.4: the only user form that is ever logged: u_ + the first 2 hex + … (enough to tell two devices' owners apart)."""
    return (u[:4] + "…") if isinstance(u, str) and USER_RX.fullmatch(u) else "none"


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s):
    if not isinstance(s, str) or not B64U.fullmatch(s):
        raise ValueError("base64url")
    s = s.rstrip("=")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# ---------------------------------------------------------------------- config (env + key file; never printed)
def _env_on():
    return os.environ.get("PUSH_ENABLED", "0") == "1"


def sub_ok(sub):
    """VAPID sub = the app's public https origin (בלבוסטע decision 6): https://host[:port], no path/query/userinfo, never mailto."""
    if not isinstance(sub, str) or len(sub) > 200:
        return False
    try:
        u = urllib.parse.urlsplit(sub)
        port = u.port
    except ValueError:
        return False
    return (u.scheme == "https" and bool(u.hostname) and not u.username and not u.password and u.path in ("", "/")
            and not u.query and not u.fragment and port in (None, 443) and "." in u.hostname)


def load_config(force=False):
    """-> {"on": bool, "reason": str, "key": private key | None, "pub": 65 bytes | None, "sub": str, "fp": 8 hex}."""
    with _lock:
        if _state["cfg"] is not None and not force:
            return _state["cfg"]
        cfg = {"on": False, "reason": "", "key": None, "pub": None, "sub": "", "fp": ""}
        if not _env_on():
            cfg["reason"] = "disabled"
        else:
            sub = os.environ.get("PUSH_VAPID_SUB", "")
            path = os.environ.get("PUSH_VAPID_KEY_FILE", "/run/secrets/push/vapid_private.pem")
            if not sub_ok(sub):
                cfg["reason"] = "sub_invalid"
            else:
                try:
                    from cryptography.hazmat.primitives import serialization
                    from cryptography.hazmat.primitives.asymmetric import ec
                    with open(path, "rb") as f:
                        key = serialization.load_pem_private_key(f.read(), password=None)
                    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
                        cfg["reason"] = "key_not_p256"
                    else:
                        pub = key.public_key().public_bytes(serialization.Encoding.X962,
                                                            serialization.PublicFormat.UncompressedPoint)
                        cfg.update(on=True, key=key, pub=pub, sub=sub.rstrip("/"), fp=hashlib.sha256(pub).hexdigest()[:8])
                except FileNotFoundError:
                    cfg["reason"] = "key_missing"
                except PermissionError:
                    cfg["reason"] = "key_unreadable"
                except ImportError:
                    cfg["reason"] = "no_cryptography"
                except Exception:   # noqa: BLE001 (a malformed PEM: never echo its content)
                    cfg["reason"] = "key_invalid"
        _state["cfg"] = cfg
        return cfg


def enabled():
    return load_config()["on"]


def status_line():
    cfg = load_config()
    if cfg["on"]:
        return f"push=on key={cfg['fp']} subs={count()}"
    return f"push=off reason={cfg['reason']}"


# ---------------------------------------------------------------------- store (sqlite, CC's own connection)
def _db():
    from .database import connection
    return connection


def init_db():
    with _lock:
        c = _db()
        c.execute(TABLE_SQL)
        c.commit()


def count(user=None):
    with _lock:
        init_db()
        q, a = ("SELECT COUNT(*) FROM push_subs", ()) if user is None else ("SELECT COUNT(*) FROM push_subs WHERE user=?", (user,))
        return _db().execute(q, a).fetchone()[0]


def users():
    with _lock:
        init_db()
        return [r[0] for r in _db().execute("SELECT DISTINCT user FROM push_subs ORDER BY user")]


def subs_of(user):
    with _lock:
        init_db()
        return [dict(zip(("endpoint", "p256dh", "auth", "fails"), r)) for r in
                _db().execute("SELECT endpoint, p256dh, auth, fails FROM push_subs WHERE user=? ORDER BY created", (user,))]


def upsert(user, endpoint, p256dh, auth, now=None):
    """Same endpoint again = refresh (last_seen; a different user on the same device takes it over). Caps: 5 per user (oldest
    dropped), 20 in total (refused)."""
    now = int(now if now is not None else time.time())
    with _lock:
        init_db()
        c = _db()
        row = c.execute("SELECT user FROM push_subs WHERE endpoint=?", (endpoint,)).fetchone()
        if row is None and c.execute("SELECT COUNT(*) FROM push_subs").fetchone()[0] >= MAX_TOTAL:
            raise HTTPResult(409, {"error": "too_many_devices", "detail": "subscription limit reached"})
        if row is None:
            c.execute("INSERT INTO push_subs (endpoint, user, p256dh, auth, created, last_seen, fails) VALUES (?,?,?,?,?,?,0)",
                      (endpoint, user, p256dh, auth, now, now))
        else:
            c.execute("UPDATE push_subs SET user=?, p256dh=?, auth=?, last_seen=?, fails=0 WHERE endpoint=?",
                      (user, p256dh, auth, now, endpoint))
        extra = c.execute("SELECT endpoint FROM push_subs WHERE user=? ORDER BY last_seen DESC, created DESC LIMIT -1 OFFSET ?",
                          (user, MAX_PER_USER)).fetchall()
        for (ep,) in extra:
            c.execute("DELETE FROM push_subs WHERE endpoint=?", (ep,))
        c.commit()
        return "updated" if row is not None else "created"


def delete(endpoint, user=None):
    with _lock:
        init_db()
        c = _db()
        if user is None:
            n = c.execute("DELETE FROM push_subs WHERE endpoint=?", (endpoint,)).rowcount
        else:
            n = c.execute("DELETE FROM push_subs WHERE endpoint=? AND user=?", (endpoint, user)).rowcount
        c.commit()
        return n


def bump_fail(endpoint):
    with _lock:
        c = _db()
        c.execute("UPDATE push_subs SET fails=fails+1 WHERE endpoint=?", (endpoint,))
        n = c.execute("DELETE FROM push_subs WHERE endpoint=? AND fails>=?", (endpoint, MAX_FAILS)).rowcount
        c.commit()
        return n


def purge_stale(now=None):
    now = int(now if now is not None else time.time())
    with _lock:
        init_db()
        c = _db()
        n = c.execute("DELETE FROM push_subs WHERE last_seen < ?", (now - STALE_S,)).rowcount
        c.commit()
        return n


def purge(user=None):
    with _lock:
        init_db()
        c = _db()
        n = (c.execute("DELETE FROM push_subs") if user is None else c.execute("DELETE FROM push_subs WHERE user=?", (user,))).rowcount
        c.commit()
        return n


# ---------------------------------------------------------------------- validation (subscribe body, endpoint)
def user_of(v):
    return v if isinstance(v, str) and USER_RX.fullmatch(v) else None


def endpoint_ok(ep):
    """Syntactic gate (kit + CC): https, allowlisted host, no port but 443, no userinfo/query/fragment, no IP literal."""
    if not isinstance(ep, str) or not (20 <= len(ep) <= ENDPOINT_MAX) or any(ch.isspace() for ch in ep):
        return False
    try:
        u = urllib.parse.urlsplit(ep)
        port = u.port
    except ValueError:
        return False
    host = (u.hostname or "")
    return (u.scheme == "https" and host in ENDPOINT_HOSTS and u.netloc == host and port is None
            and not u.query and not u.fragment and bool(ENDPOINT_PATH.fullmatch(u.path)))


def keys_ok(p256dh, auth):
    try:
        pk, au = unb64u(p256dh), unb64u(auth)
    except (ValueError, TypeError):
        return False
    if len(pk) != 65 or pk[0] != 4 or len(au) != 16:
        return False
    try:
        from cryptography.hazmat.primitives.asymmetric import ec
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), pk)
    except Exception:   # noqa: BLE001 (not a point on P-256)
        return False
    return True


def ip_ok(ip):
    """A public unicast address only (no private, loopback, link-local, multicast, reserved, unspecified, CGNAT, v4-mapped private)."""
    try:
        a = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    bad = a.is_private or a.is_loopback or a.is_link_local or a.is_multicast or a.is_reserved or a.is_unspecified
    if a.version == 6:
        bad = bad or a.is_site_local
    return a.is_global and not bad


def resolve(host):
    """-> one vetted public IP for the allowlisted host (DNS answered once; the connection goes to THIS IP: no rebinding)."""
    if host not in ENDPOINT_HOSTS:
        raise PermissionError("host_not_allowed")
    infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    for fam, _t, _p, _c, sa in infos:
        if fam in (socket.AF_INET, socket.AF_INET6) and ip_ok(sa[0]):
            return sa[0]
    raise PermissionError("no_public_address")


# ---------------------------------------------------------------------- RFC 8291 + RFC 8292
def _hmac(k, m):
    return hmac.new(k, m, hashlib.sha256).digest()


def encrypt(plaintext, ua_public, auth_secret, as_private=None, salt=None, rs=4096):
    """RFC 8291 §3.4 / RFC 8188 aes128gcm, one record. as_private / salt only for the RFC test vector."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if as_private is None:
        as_private = ec.generate_private_key(ec.SECP256R1())
    salt = salt if salt is not None else os.urandom(16)
    as_public = as_private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    ecdh = as_private.exchange(ec.ECDH(), ua_key)
    prk_key = _hmac(auth_secret, ecdh)
    ikm = _hmac(prk_key, b"WebPush: info\x00" + ua_public + as_public + b"\x01")
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    if len(plaintext) + 1 + 16 > rs:
        raise ValueError("payload too large")
    ct = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)
    return salt + struct.pack("!IB", rs, len(as_public)) + as_public + ct


def vapid_auth(endpoint, cfg, now=None):
    """RFC 8292: 'vapid t=<ES256 JWT>, k=<public key>'. aud = the endpoint's origin, sub = the app's https origin."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    u = urllib.parse.urlsplit(endpoint)
    now = int(now if now is not None else time.time())
    head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    body = b64u(json.dumps({"aud": f"{u.scheme}://{u.netloc}", "exp": now + JWT_TTL, "sub": cfg["sub"]},
                           separators=(",", ":")).encode())
    r, s = decode_dss_signature(cfg["key"].sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256())))
    sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"vapid t={head}.{body}.{b64u(sig)}, k={b64u(cfg['pub'])}"


class _PinnedHTTPS(http.client.HTTPSConnection):
    """HTTPS to a fixed, already vetted IP; SNI + certificate check against the endpoint host name."""

    def __init__(self, host, ip, timeout):
        super().__init__(host, 443, timeout=timeout, context=ssl.create_default_context())
        self._ip = ip

    def connect(self):
        sock = socket.create_connection((self._ip, 443), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _post(endpoint, headers, body):
    """-> (status, retry_after). The real transport (tests replace it). Never follows a redirect (http.client does not)."""
    u = urllib.parse.urlsplit(endpoint)
    ip = resolve(u.hostname)
    c = _PinnedHTTPS(u.hostname, ip, HTTP_TIMEOUT)
    try:
        c.request("POST", u.path, body=body, headers=headers)
        r = c.getresponse()
        r.read(4096)
        return r.status, r.getheader("Retry-After")
    finally:
        c.close()


def send_one(sub, data, cfg=None, sleep=time.sleep):
    """-> 'ok' | 'gone' | 'failed' | 'error'. One retry on 429/5xx (Retry-After capped at 5 s)."""
    cfg = cfg or load_config()
    if not cfg["on"]:
        return "error"
    ep = sub["endpoint"]
    if not endpoint_ok(ep):
        delete(ep)
        return "gone"
    body = encrypt(data, unb64u(sub["p256dh"]), unb64u(sub["auth"]))
    h = {"TTL": str(TTL), "Urgency": "normal", "Topic": TOPIC, "Content-Encoding": "aes128gcm",
         "Content-Type": "application/octet-stream", "Content-Length": str(len(body)), "Authorization": vapid_auth(ep, cfg)}
    for attempt in (0, 1):
        try:
            st, ra = _post(ep, h, body)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            log("send error", type(exc).__name__)
            return "error"
        if 200 <= st < 300:
            return "ok"
        if st in (404, 410):
            delete(ep)
            return "gone"
        if (st == 429 or st >= 500) and attempt == 0:
            try:
                wait = min(5.0, max(0.0, float(ra))) if ra else 1.0
            except ValueError:
                wait = 1.0
            sleep(wait)
            continue
        if st in (400, 401, 403, 413):
            bump_fail(ep)
        log("send failed", st)
        return "failed"
    return "failed"


# ---------------------------------------------------------------------- payload, coalescing, throttle
def payload(names):
    """Item names only (no adder, no emails, no URL: the service worker opens a fixed URL)."""
    names = [" ".join(str(n).split())[:NAME_CHARS] for n in names if str(n).strip()]
    shown, more = names[:NAMES_MAX], max(0, len(names) - NAMES_MAX)
    lead = "נוסף לרשימה" if len(names) == 1 else "נוספו לרשימה"
    body = f"{lead}: " + ", ".join(shown) + (f" ועוד {more}" if more else "")
    return json.dumps({"v": 1, "kind": "shopping", "title": "רשימת הקניות", "body": body, "tag": TAG, "n": len(names)},
                      ensure_ascii=False).encode()


def notify_added(ids, adder=None, now=None):
    """Hook from shopping.py after a successful mutate: ids of items ADDED or RE-BOUGHT. Never raises, never blocks on I/O."""
    try:
        if not ids or not enabled():
            return 0
        now = now if now is not None else time.time()
        adder = user_of(adder)
        n = 0
        with _lock:
            us = users()
            for u in us:
                if u == adder:
                    continue
                b = _pending.setdefault(u, {"ids": [], "first": now, "last": now})
                b["last"] = now
                for i in ids:
                    if i not in b["ids"]:
                        b["ids"].append(i)
                n += 1
        if n == 0:   # r1.4: say why nothing was queued (no subscriber at all, or the only subscriber(s) did it themselves)
            log("skip reason=%s items=%d" % ("adder" if us else "no_subs", len(ids)))
        return n
    except Exception as exc:   # noqa: BLE001 (a push problem must never break adding an item)
        log("notify hook error", type(exc).__name__)
        return 0


def _hour_ok(u, now):
    q = _sent[u] = [t for t in _sent.get(u, []) if now - t < 3600]
    return len(q) < HOUR_MAX and (not q or now - q[-1] >= MIN_GAP_S)


def due(now=None):
    """-> [(user, ids)] whose window closed (10 s quiet or 30 s since the first add) and whose throttle allows a push now."""
    now = now if now is not None else time.time()
    out = []
    with _lock:
        for u in list(_pending):
            b = _pending[u]
            if now - b["last"] < WINDOW_S and now - b["first"] < HARD_CAP_S:
                continue
            q = [t for t in _sent.get(u, []) if now - t < 3600]
            if len(q) >= HOUR_MAX:
                _pending.pop(u)
                _stats["dropped"] += 1
                log("skip reason=hour_cap user=%s" % mask(u))
                continue
            if not _hour_ok(u, now):
                _stats["throttled"] += 1
                continue   # stays pending: goes out once the 30 s gap has passed (still one push)
            out.append((u, _pending.pop(u)["ids"]))
    return out


def open_names(ids):
    """Re-read the list at flush time: only ids that still exist and are still unchecked, in the order they were added."""
    from . import shopping
    try:
        st = shopping.store().read()
    except Exception:   # noqa: BLE001 (store off / corrupt: nothing to say)
        return []
    by = {e["id"]: e for e in st["items"] if not e.get("checked")}
    return [by[i]["item"] for i in ids if i in by]


def flush(now=None, sleep=time.sleep):
    now = now if now is not None else time.time()
    res = []
    for u, ids in due(now):
        names = open_names(ids)
        if not names:   # r1.4: every queued item was checked / removed again before the window closed
            log("skip reason=no_open user=%s items=%d" % (mask(u), len(ids)))
            continue
        data = payload(names)
        any_ok, subs, k = False, subs_of(u), 0
        if not subs:
            log("skip reason=no_subs user=%s items=%d" % (mask(u), len(names)))
            continue
        for s in subs:
            r = send_one(s, data, sleep=sleep)
            _stats[{"ok": "sent", "gone": "gone"}.get(r, "failed")] += 1
            any_ok |= r == "ok"
            k += r == "ok"
            res.append((u, r))
        if any_ok:
            with _lock:
                _sent.setdefault(u, []).append(now)
            log("sent user=%s items=%d devices_ok=%d/%d" % (mask(u), len(names), k, len(subs)))
        else:
            log("skip reason=failed user=%s items=%d devices=%d" % (mask(u), len(names), len(subs)))
    return res


def _loop(stop):
    last_purge = 0.0
    while not stop.wait(1.0):
        try:
            now = time.time()
            if now - last_purge > 3600:
                n = purge_stale(now)
                last_purge = now
                if n:
                    log("stale subscriptions removed:", n)
            flush(now)
        except Exception as exc:   # noqa: BLE001
            log("loop error", type(exc).__name__)


def start():
    """Called once from api.run(): logs the state (never the key), starts the flush thread only when on."""
    cfg = load_config(force=True)
    log(status_line() if cfg["on"] else f"push=off reason={cfg['reason']}")
    if not cfg["on"]:
        return False
    init_db()
    with _lock:
        if _state["thread"] is None:
            _state["stop"] = threading.Event()
            _state["thread"] = threading.Thread(target=_loop, args=(_state["stop"],), name="push-flush", daemon=True)
            _state["thread"].start()
    return True


# ---------------------------------------------------------------------- HTTP (kit -> CC, callback token, exact paths)
def _need_user(p):
    u = user_of(p.get("_user"))
    if u is None:
        raise HTTPResult(403, {"error": "no_user", "detail": "signed-in user required"})
    return u


def w_key(_p, _q):
    cfg = load_config()
    return {"enabled": True, "key": b64u(cfg["pub"])} if cfg["on"] else {"enabled": False}


def w_subscribe(p, _q):
    u = _need_user(p)
    if not enabled():
        raise HTTPResult(503, {"error": "push_off"})
    ep, keys = p.get("endpoint"), p.get("keys")
    if not endpoint_ok(ep):
        raise HTTPResult(400, {"error": "bad_request", "detail": "endpoint"})
    if not (isinstance(keys, dict) and set(keys) == {"p256dh", "auth"} and keys_ok(keys["p256dh"], keys["auth"])):
        raise HTTPResult(400, {"error": "bad_request", "detail": "keys"})
    r = upsert(u, ep, keys["p256dh"], keys["auth"])
    return {"ok": True, "subscription": r}


def w_unsubscribe(p, _q):
    u = _need_user(p)
    ep = p.get("endpoint")
    if not isinstance(ep, str) or len(ep) > ENDPOINT_MAX:
        raise HTTPResult(400, {"error": "bad_request", "detail": "endpoint"})
    return {"ok": True, "removed": delete(ep, u)}


ROUTES = (
    ("GET", "/v1/shopping/push/key", w_key),
    ("POST", "/v1/shopping/push/subscribe", w_subscribe),
    ("POST", "/v1/shopping/push/unsubscribe", w_unsubscribe),
)
CALLBACK_ROUTES = frozenset((m, path) for m, path, _ in ROUTES)


def register_routes(router):
    for method, path, fn in ROUTES:
        (router.get if method == "GET" else router.post)(path, fn)


def main(argv):
    """python -m command_center.push status | purge --user u_<12hex> | purge --all   (prints counts / state only)."""
    if argv[:1] == ["status"]:
        print(status_line())
        return 0
    if argv[:1] == ["purge"] and argv[1:] == ["--all"]:
        print(f"purged={purge()}")
        return 0
    if argv[:1] == ["purge"] and len(argv) == 3 and argv[1] == "--user" and user_of(argv[2]):
        print(f"purged={purge(argv[2])}")
        return 0
    print("usage: python -m command_center.push status | purge --user u_<12 hex> | purge --all", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
