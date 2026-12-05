"""push-r1: Web Push sender (RFC 8291 test vector, VAPID JWT), config gate, sqlite store + caps, endpoint/SSRF gates,
404/410 cleanup, retry, coalescing + throttle, shopping hooks (added / rebuy / r1.4 restored notify; exists / raised / checked / no-op restores do not),
and the CC HTTP surface (X-Kit-User only on the callback path). No network: the transport and DNS are fakes."""
import base64
import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shopping_helpers import JsonStoreMixin, shopping  # noqa: F401,E402  (sets up the fake database)
from command_center import api, push  # noqa: E402

from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature  # noqa: E402

CB = "cb-" + "y" * 30          # test-only value
UA, UB = "u_" + "a" * 12, "u_" + "b" * 12
SUB = "https://home.example.test"
FCM = "https://fcm.googleapis.com/fcm/send/"


def d(s):
    s = "".join(s.split())
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def ua_keys():
    k = ec.generate_private_key(ec.SECP256R1())
    pub = k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return k, push.b64u(pub), push.b64u(os.urandom(16))


class PushBase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.ktmp = tempfile.TemporaryDirectory()
        self.keyfile = Path(self.ktmp.name) / "vapid_private.pem"
        key = ec.generate_private_key(ec.SECP256R1())   # generated per run, never stored outside this temp dir
        self.keyfile.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                   serialization.NoEncryption()))
        # its own name (r1.3): JsonStoreMixin keeps GROCERY_LIST_STORE=json in self.env; sharing the name leaked it to later modules
        self.push_env = mock.patch.dict(os.environ, {"PUSH_ENABLED": "1", "PUSH_VAPID_SUB": SUB,
                                                "PUSH_VAPID_KEY_FILE": str(self.keyfile)})
        self.push_env.start()
        push.load_config(force=True)
        push.init_db()
        push.purge()
        push._pending.clear()
        push._sent.clear()
        self.calls = []
        self.replies = []
        self.p_post = mock.patch.object(push, "_post", self.fake_post)
        self.p_post.start()

    def tearDown(self):
        self.p_post.stop()
        self.push_env.stop()
        push.purge()
        push._pending.clear()
        push._sent.clear()
        push.load_config(force=True)
        self.ktmp.cleanup()
        super().tearDown()

    def fake_post(self, endpoint, headers, body):
        self.calls.append((endpoint, dict(headers), body))
        r = self.replies.pop(0) if self.replies else 201
        if isinstance(r, Exception):
            raise r
        return (r, None) if isinstance(r, int) else r

    def sub(self, user, n=1):
        out = []
        for i in range(n):
            k, p, a = ua_keys()
            ep = FCM + f"{user}-{i}-" + "x" * 20
            push.upsert(user, ep, p, a)
            out.append((ep, k, a))
        return out


class Crypto(unittest.TestCase):
    def test_rfc8291_appendix_a_vector(self):
        as_priv = ec.derive_private_key(int.from_bytes(d("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), ec.SECP256R1())
        ua_pub = d("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV- JvLexhqUzORcx aOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4")
        out = push.encrypt(d("V2hlbiBJIGdyb3cgdXAsIEkgd2FudCB0byBiZSBhIHdhdGVybWVsb24"), ua_pub, d("BTBZMqHH6r4Tts7J_aSIgg"),
                           as_private=as_priv, salt=d("DGv6ra1nlYgDCS1FRnbzlw"))
        header = d("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z 9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml mlMoZIIgDll6e3vCYLocInmYWAmS6Tlz AC8wEqKK6PBru3jl7A8")
        ct = d("8pfeW0KbunFT06SuDKoJH9Ql87S1QUrd irN6GcG7sFz1y1sqLgVi1VhjVkHsUoEs bI_0LpXMuGvnzQ")
        self.assertEqual(len(header), 86)
        self.assertEqual(out, header + ct)

    def test_roundtrip_decrypt_as_user_agent(self):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        k, p, a = ua_keys()
        out = push.encrypt(b'{"x":1}', d(p), d(a))
        salt, rs, idlen = out[:16], int.from_bytes(out[16:20], "big"), out[20]
        as_pub = out[21:21 + idlen]
        self.assertEqual((rs, idlen), (4096, 65))
        ecdh = k.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
        ikm = push._hmac(push._hmac(d(a), ecdh), b"WebPush: info\x00" + d(p) + as_pub + b"\x01")
        prk = push._hmac(salt, ikm)
        pt = AESGCM(push._hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]).decrypt(
            push._hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12], out[21 + idlen:], None)
        self.assertEqual(pt, b'{"x":1}\x02')


class Config(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.key = Path(self.tmp.name) / "k.pem"

    def tearDown(self):
        self.tmp.cleanup()
        push.load_config(force=True)

    def state(self, **env):
        with mock.patch.dict(os.environ, env, clear=False):
            for k in ("PUSH_ENABLED", "PUSH_VAPID_SUB", "PUSH_VAPID_KEY_FILE"):
                if k not in env:
                    os.environ.pop(k, None)
            return push.load_config(force=True)

    def test_off_unless_enabled_1(self):
        self.assertEqual(self.state()["reason"], "disabled")
        self.assertEqual(self.state(PUSH_ENABLED="0")["reason"], "disabled")
        self.assertEqual(self.state(PUSH_ENABLED="true")["reason"], "disabled")

    def test_sub_must_be_https_origin(self):
        for bad in ("", "mailto:a@b.example", "http://home.example.test", "https://home.example.test/path",
                    "https://u:p@home.example.test", "https://home.example.test?x=1", "https://localhost", "https://h.example:8443"):
            self.assertEqual(self.state(PUSH_ENABLED="1", PUSH_VAPID_SUB=bad, PUSH_VAPID_KEY_FILE=str(self.key))["reason"],
                             "sub_invalid", bad)
        self.assertTrue(push.sub_ok("https://home.example.test/"))

    def test_key_states(self):
        env = dict(PUSH_ENABLED="1", PUSH_VAPID_SUB=SUB, PUSH_VAPID_KEY_FILE=str(self.key))
        self.assertEqual(self.state(**env)["reason"], "key_missing")
        self.key.write_text("not a key")
        self.assertEqual(self.state(**env)["reason"], "key_invalid")
        self.key.write_bytes(ec.generate_private_key(ec.SECP384R1()).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
        self.assertEqual(self.state(**env)["reason"], "key_not_p256")
        # the shipped keygen writes `openssl ecparam -genkey -noout` = SEC1 "EC PRIVATE KEY"
        self.key.write_bytes(ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
        c = self.state(**env)
        self.assertTrue(c["on"])
        self.assertRegex(push.status_line(), r"^push=on key=[0-9a-f]{8} subs=\d+$")
        self.assertNotIn("PRIVATE", push.status_line())

    def test_status_cli_off(self):
        self.state()
        self.assertEqual(push.status_line(), "push=off reason=disabled")


class Store(PushBase):
    def test_upsert_refresh_and_takeover(self):
        k, p, a = ua_keys()
        ep = FCM + "dev-1-" + "x" * 20
        self.assertEqual(push.upsert(UA, ep, p, a), "created")
        self.assertEqual(push.upsert(UA, ep, p, a), "updated")
        self.assertEqual(push.count(UA), 1)
        push.upsert(UB, ep, p, a)          # another user signs in on the same device
        self.assertEqual((push.count(UA), push.count(UB)), (0, 1))

    def test_caps(self):
        self.sub(UA, 7)
        self.assertEqual(push.count(UA), push.MAX_PER_USER)
        for i in range(3):
            self.sub(f"u_{i:012x}", 5)
        self.assertEqual(push.count(), 20)
        k, p, a = ua_keys()
        with self.assertRaises(push.HTTPResult) as cm:
            push.upsert("u_" + "c" * 12, FCM + "one-more-" + "x" * 20, p, a)
        self.assertEqual(cm.exception.status, 409)

    def test_delete_is_scoped_to_the_user(self):
        (ep, _, _), = self.sub(UA)
        self.assertEqual(push.delete(ep, UB), 0)
        self.assertEqual(push.delete(ep, UA), 1)

    def test_stale_purge(self):
        k, p, a = ua_keys()
        push.upsert(UA, FCM + "old-" + "x" * 20, p, a, now=1000)
        push.upsert(UA, FCM + "new-" + "x" * 20, p, a, now=1000 + push.STALE_S)
        self.assertEqual(push.purge_stale(now=1001 + push.STALE_S), 1)
        self.assertEqual(push.count(UA), 1)

    def test_purge_cli(self):
        self.sub(UA, 2)
        self.sub(UB, 1)
        with mock.patch("builtins.print") as pr:
            self.assertEqual(push.main(["purge", "--user", UA]), 0)
        pr.assert_called_with("purged=2")
        with mock.patch("builtins.print"):
            self.assertEqual(push.main(["purge", "--user", "someone@example.test"]), 2)
            self.assertEqual(push.main(["purge", "--all"]), 0)
        self.assertEqual(push.count(), 0)


class Gates(unittest.TestCase):
    def test_endpoint_ok(self):
        good = ("https://fcm.googleapis.com/fcm/send/abc:APA91b-xyz_0123456789",
                "https://updates.push.services.mozilla.com/wpush/v2/gAAAAABf-0123456789",
                "https://web.push.apple.com/QOtHXX-0123456789abcdef")
        for ep in good:
            self.assertTrue(push.endpoint_ok(ep), ep)
        bad = ("http://fcm.googleapis.com/fcm/send/abc-0123456789", "https://fcm.googleapis.com:8443/fcm/send/abc-0123456789",
               "https://fcm.googleapis.com.evil.example/fcm/send/abc-0123456789", "https://evil.example/fcm.googleapis.com/abc",
               "https://user@fcm.googleapis.com/fcm/send/abc-0123456789", "https://fcm.googleapis.com/fcm/send/abc-0123?x=1",
               "https://fcm.googleapis.com/fcm/send/abc-0123#f", "https://127.0.0.1/fcm/send/abc-0123456789",
               "https://[::1]/fcm/send/abc-0123456789", "https://FCM.googleapis.com/fcm/send/abc-0123456789",
               "https://fcm.googleapis.com:443/fcm/send/abc-0123456789", "https://fcm.googleapis.com/fcm/send/a b-0123456789",
               "https://fcm.googleapis.com/" + "a" * 1100, None, 5)
        for ep in bad:
            self.assertFalse(push.endpoint_ok(ep), ep)

    def test_keys_ok(self):
        _, p, a = ua_keys()
        self.assertTrue(push.keys_ok(p, a))
        self.assertFalse(push.keys_ok(p, push.b64u(os.urandom(15))))
        self.assertFalse(push.keys_ok(push.b64u(b"\x04" + b"\x00" * 64), a))   # not on the curve
        self.assertFalse(push.keys_ok("not base64!", a))

    def test_user_of(self):
        self.assertEqual(push.user_of(UA), UA)
        for v in (None, "", "u_ben", "u_" + "A" * 12, UA + "0", "someone@example.test", " " + UA):
            self.assertIsNone(push.user_of(v))

    def fake_dns(self, *ips):
        return mock.patch.object(socket, "getaddrinfo", lambda h, port, type=0: [
            (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips])

    def test_ssrf_private_answers_refused(self):
        for ip in ("127.0.0.1", "10.1.2.3", "172.30.250.1", "192.168.1.10", "169.254.169.254", "100.64.0.1", "::1",
                   "fe80::1", "fd00::1", "::ffff:10.0.0.1", "0.0.0.0", "224.0.0.1"):
            with self.fake_dns(ip), self.assertRaises(PermissionError, msg=ip):
                push.resolve("fcm.googleapis.com")
        with self.fake_dns("10.0.0.1", "142.250.1.1"):
            self.assertEqual(push.resolve("fcm.googleapis.com"), "142.250.1.1")
        with self.assertRaises(PermissionError):
            push.resolve("evil.example")

    def test_transport_connects_to_the_vetted_ip_with_sni(self):
        seen = {}

        def conn(addr, timeout):
            seen["addr"] = addr
            raise ConnectionRefusedError("test: no network")
        with self.fake_dns("142.250.1.1"), mock.patch.object(socket, "create_connection", conn):
            with self.assertRaises(OSError):
                push._post("https://fcm.googleapis.com/fcm/send/abc-0123456789", {}, b"x")
        self.assertEqual(seen["addr"], ("142.250.1.1", 443))
        c = push._PinnedHTTPS("fcm.googleapis.com", "142.250.1.1", 5)
        self.assertEqual(c.host, "fcm.googleapis.com")
        self.assertTrue(c._context.check_hostname)


class Send(PushBase):
    def one(self):
        (ep, k, a), = self.sub(UA)
        return push.subs_of(UA)[0], ep, k

    def test_ok_headers_and_vapid(self):
        s, ep, _ = self.one()
        self.assertEqual(push.send_one(s, push.payload(["חלב"])), "ok")
        (u, h, body), = self.calls
        self.assertEqual(u, ep)
        self.assertEqual((h["TTL"], h["Urgency"], h["Topic"], h["Content-Encoding"]), ("3600", "normal", "shopping-list", "aes128gcm"))
        t, k = h["Authorization"][len("vapid t="):].split(", k=")
        cfg = push.load_config()
        self.assertEqual(k, push.b64u(cfg["pub"]))
        head, claims, sig = t.split(".")
        cl = json.loads(d(claims))
        self.assertEqual(cl["aud"], "https://fcm.googleapis.com")
        self.assertEqual(cl["sub"], SUB)
        self.assertNotIn("@", cl["sub"])
        self.assertEqual(json.loads(d(head)), {"typ": "JWT", "alg": "ES256"})
        raw = d(sig)
        cfg["key"].public_key().verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                                       f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
        self.assertEqual(int(h["Content-Length"]), len(body))

    def test_410_and_404_delete(self):
        for code in (410, 404):
            s, ep, _ = self.one()
            self.replies = [code]
            self.assertEqual(push.send_one(s, b"{}"), "gone")
            self.assertEqual(push.count(UA), 0)

    def test_400_five_times_deletes(self):
        s, ep, _ = self.one()
        for i in range(push.MAX_FAILS):
            self.replies = [400]
            self.assertEqual(push.send_one(s, b"{}"), "failed")
            self.assertEqual(push.count(UA), 0 if i == push.MAX_FAILS - 1 else 1)

    def test_429_retried_once_then_ok(self):
        s, _, _ = self.one()
        self.replies = [(429, "2"), 201]
        slept = []
        self.assertEqual(push.send_one(s, b"{}", sleep=slept.append), "ok")
        self.assertEqual((len(self.calls), slept), (2, [2.0]))

    def test_5xx_twice_fails_keeps_row(self):
        s, _, _ = self.one()
        self.replies = [503, 502]
        self.assertEqual(push.send_one(s, b"{}", sleep=lambda _x: None), "failed")
        self.assertEqual((len(self.calls), push.count(UA)), (2, 1))

    def test_redirect_is_not_followed(self):
        s, _, _ = self.one()
        self.replies = [(301, None)]
        self.assertEqual(push.send_one(s, b"{}"), "failed")
        self.assertEqual(len(self.calls), 1)

    def test_transport_error_keeps_row(self):
        s, _, _ = self.one()
        self.replies = [OSError("down")]
        self.assertEqual(push.send_one(s, b"{}"), "error")
        self.assertEqual(push.count(UA), 1)

    def test_bad_stored_endpoint_dropped_without_a_request(self):
        k, p, a = ua_keys()
        push.upsert(UA, "https://169.254.169.254/latest/meta-data-xxxx", p, a)
        self.assertEqual(push.send_one(push.subs_of(UA)[0], b"{}"), "gone")
        self.assertEqual(self.calls, [])

    def test_off_sends_nothing(self):
        s, _, _ = self.one()
        with mock.patch.dict(os.environ, {"PUSH_ENABLED": "0"}):
            push.load_config(force=True)
            self.assertEqual(push.send_one(s, b"{}"), "error")
        self.assertEqual(self.calls, [])


class Payload(unittest.TestCase):
    def test_names_only(self):
        j = json.loads(push.payload(["חלב", "ביצים", "לחם", "גבינה", "  "]))
        self.assertEqual(set(j), {"v", "kind", "title", "body", "tag", "n"})
        self.assertEqual(j["body"], "נוספו לרשימה: חלב, ביצים, לחם ועוד 1")
        self.assertEqual((j["tag"], j["n"]), ("shopping-list", 4))
        self.assertEqual(json.loads(push.payload(["חלב"]))["body"], "נוסף לרשימה: חלב")
        self.assertNotIn("url", j)

    def test_long_names_cut(self):
        j = json.loads(push.payload(["א" * 500] * 10))
        self.assertLess(len(push.payload(["א" * 500] * 10)), 1024)
        self.assertIn("ועוד 7", j["body"])


class Coalesce(PushBase):
    def test_window_and_adder_excluded(self):
        self.sub(UA)
        self.sub(UB)
        push.notify_added(["i1"], UA, now=100)
        push.notify_added(["i2", "i1"], UA, now=105)
        self.assertEqual(push.due(now=114), [])
        self.assertEqual(push.due(now=115), [(UB, ["i1", "i2"])])

    def test_hard_cap_30s(self):
        self.sub(UB)
        for t in range(0, 40, 5):
            push.notify_added([f"i{t}"], None, now=1000 + t)
            got = push.due(now=1000 + t)
            if got:
                break
        self.assertEqual(t, 30)
        self.assertEqual(got[0][1], [f"i{x}" for x in range(0, 35, 5)])

    def test_telegram_notifies_everyone(self):
        self.sub(UA)
        self.sub(UB)
        push.notify_added(["i1"], None, now=0)
        self.assertEqual(sorted(u for u, _ in push.due(now=10)), [UA, UB])

    def test_invalid_adder_header_counts_as_none(self):
        self.sub(UA)
        push.notify_added(["i1"], "u_ben", now=0)
        self.assertEqual(push.due(now=10), [(UA, ["i1"])])

    def test_throttle_30s_gap_and_hour_cap(self):
        self.sub(UB)
        push._sent[UB] = [100]
        push.notify_added(["i1"], None, now=105)
        self.assertEqual(push.due(now=120), [])            # window closed, but < 30 s since the last push
        self.assertEqual(push.due(now=130), [(UB, ["i1"])])
        push._sent[UB] = [5000 + i for i in range(30)]
        push.notify_added(["i2"], None, now=5100)
        self.assertEqual(push.due(now=5200), [])            # 30 in the last hour: dropped, not queued
        self.assertNotIn(UB, push._pending)

    def test_nothing_when_off_or_nobody(self):
        self.assertEqual(push.notify_added(["i1"], None, now=0), 0)   # no subscribers
        self.sub(UA)
        with mock.patch.dict(os.environ, {"PUSH_ENABLED": "0"}):
            push.load_config(force=True)
            self.assertEqual(push.notify_added(["i1"], None, now=0), 0)
        push.load_config(force=True)

    def test_hook_never_raises(self):
        with mock.patch.object(push, "users", side_effect=RuntimeError("db gone")):
            self.assertEqual(push.notify_added(["i1"], None), 0)


class Hooks(JsonStoreMixin, PushBase):
    def setUp(self):
        JsonStoreMixin.setUp(self)
        PushBase.setUp(self)
        self.sub(UA)
        self.sub(UB)

    def tearDown(self):
        PushBase.tearDown(self)
        JsonStoreMixin.tearDown(self)

    def ids_pending(self, u):
        return push._pending.get(u, {}).get("ids", [])

    def test_web_add_excludes_adder_and_flush_sends_names(self):
        j = shopping.w_add({"text": "חלב", "_via": "web", "_user": UA}, {})
        iid = j["items"][0]["item"]["id"]
        self.assertEqual((self.ids_pending(UA), self.ids_pending(UB)), ([], [iid]))
        push._pending[UB]["last"] = push._pending[UB]["first"] = 0
        res = push.flush(now=100)
        self.assertEqual(res, [(UB, "ok")])
        self.assertEqual(len(self.calls), 1)

    def test_item_form_add(self):
        shopping.w_add({"item": "לחם", "_via": "web", "_user": UB}, {})
        self.assertEqual(len(self.ids_pending(UA)), 1)
        self.assertEqual(self.ids_pending(UB), [])

    def test_telegram_add_everyone(self):
        shopping.t_add("עגבניות")
        self.assertEqual((len(self.ids_pending(UA)), len(self.ids_pending(UB))), (1, 1))

    def test_exists_and_raised_do_not_notify(self):
        shopping.t_add("חלב")
        push._pending.clear()
        shopping.t_add("חלב")              # exists
        shopping.t_add("חלב 3")            # raised (qty change on an open item)
        self.assertEqual(push._pending, {})

    def test_rebuy_notifies(self):
        j = shopping.w_add({"item": "קפה", "_via": "web", "_user": UA}, {})
        it = j["items"][0]["item"]
        shopping.store().mutate(lambda st, rev: (shopping.ss.set_checked(shopping.ss.find(st, it["id"]), True, rev), None))
        push._pending.clear()
        shopping.w_add({"item": "קפה", "_via": "web", "_user": UA}, {})
        self.assertEqual(self.ids_pending(UB), [it["id"]])

    def test_checked_before_flush_sends_nothing(self):
        j = shopping.w_add({"item": "סוכר", "_via": "web", "_user": UA}, {})
        iid = j["items"][0]["item"]["id"]
        shopping.store().mutate(lambda st, rev: (shopping.ss.set_checked(shopping.ss.find(st, iid), True, rev), None))
        push._pending[UB]["last"] = push._pending[UB]["first"] = 0
        self.assertEqual(push.flush(now=100), [])
        self.assertEqual(self.calls, [])

    def test_add_survives_a_push_failure(self):
        with mock.patch.object(push, "users", side_effect=RuntimeError("x")):
            j = shopping.w_add({"text": "מלח", "_via": "web", "_user": UA}, {})
        self.assertTrue(j["ok"])


class Http(JsonStoreMixin, PushBase):
    def setUp(self):
        JsonStoreMixin.setUp(self)
        PushBase.setUp(self)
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
        PushBase.tearDown(self)
        JsonStoreMixin.tearDown(self)

    def call(self, method, path, body=None, auth="cb", user=None, extra=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        h = {"Content-Type": "application/json"}
        if auth == "cb":
            h["X-Command-Center-Callback"] = CB
        elif auth == "full":
            h["Authorization"] = "Bearer full-test-token"
        if user:
            h["X-Kit-User"] = user
        h.update(extra or {})
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        out = (r.status, json.loads(r.read() or b"null"), r.getheader("Cache-Control"))
        c.close()
        return out

    def body(self):
        _, p, a = ua_keys()
        return {"endpoint": FCM + "dev-" + push.b64u(os.urandom(18)), "keys": {"p256dh": p, "auth": a}}

    def test_key_route(self):
        st, j, cc = self.call("GET", "/v1/shopping/push/key")
        self.assertEqual((st, j["enabled"], cc), (200, True, "no-store"))
        self.assertEqual(len(d(j["key"])), 65)
        with mock.patch.dict(os.environ, {"PUSH_ENABLED": "0"}):
            push.load_config(force=True)
            self.assertEqual(self.call("GET", "/v1/shopping/push/key")[1], {"enabled": False})
        push.load_config(force=True)

    def test_subscribe_needs_the_kit_user(self):
        b = self.body()
        self.assertEqual(self.call("POST", "/v1/shopping/push/subscribe", b)[0], 403)
        self.assertEqual(self.call("POST", "/v1/shopping/push/subscribe", b, user="u_ben")[0], 403)
        self.assertEqual(self.call("POST", "/v1/shopping/push/subscribe", dict(b, _user=UA))[0], 403)   # body cannot set it
        self.assertEqual(self.call("POST", "/v1/shopping/push/subscribe", b, auth="full", user=UA)[0], 403)  # full token: never a user
        self.assertEqual(self.call("POST", "/v1/shopping/push/subscribe", b, auth=None, user=UA)[0], 401)
        st, j, _ = self.call("POST", "/v1/shopping/push/subscribe", b, user=UA)
        self.assertEqual((st, j), (200, {"ok": True, "subscription": "created"}))
        self.assertEqual(push.count(UA), 1)

    def test_subscribe_validation_and_off(self):
        b = self.body()
        for bad in (dict(b, endpoint="https://evil.example/x-0123456789abc"), dict(b, keys={"p256dh": "x", "auth": "y"}),
                    dict(b, keys=dict(b["keys"], extra="1"))):
            self.assertEqual(self.call("POST", "/v1/shopping/push/subscribe", bad, user=UA)[0], 400)
        with mock.patch.dict(os.environ, {"PUSH_ENABLED": "0"}):
            push.load_config(force=True)
            self.assertEqual(self.call("POST", "/v1/shopping/push/subscribe", b, user=UA)[0], 503)
        push.load_config(force=True)

    def test_unsubscribe_own_only(self):
        b = self.body()
        self.call("POST", "/v1/shopping/push/subscribe", b, user=UA)
        self.assertEqual(self.call("POST", "/v1/shopping/push/unsubscribe", {"endpoint": b["endpoint"]}, user=UB)[1]["removed"], 0)
        self.assertEqual(self.call("POST", "/v1/shopping/push/unsubscribe", {"endpoint": b["endpoint"]}, user=UA)[1]["removed"], 1)

    def test_web_add_carries_the_user(self):
        self.call("POST", "/v1/shopping/push/subscribe", self.body(), user=UB)
        b2 = self.body()
        self.call("POST", "/v1/shopping/push/subscribe", b2, user=UA)
        st, j, _ = self.call("POST", "/v1/shopping/add", {"text": "חלב"}, user=UA)
        self.assertEqual(st, 200)
        self.assertEqual(j["items"][0]["item"]["added_by"], "web:ben")   # unchanged contract
        self.assertEqual(sorted(push._pending), [UB])
        push._pending.clear()
        self.call("POST", "/v1/shopping/add", {"text": "לחם"}, auth="full", user=UA)   # api path: header ignored -> everyone
        self.assertEqual(sorted(push._pending), [UA, UB])

    def test_compare_route_gets_no_user_key(self):
        st, j, _ = self.call("POST", "/v1/shopping/compare", {"sites": ["super_hist"], "base_rev": 0}, user=UA)
        self.assertNotEqual((st, j.get("detail", "")), (400, "unknown key(s): _user"))
        self.assertNotIn("_user", json.dumps(j))


class Restore(JsonStoreMixin, PushBase):
    """r1.4: an item that comes BACK to the to-buy list (uncheck on the web / grocery_uncheck / an undo of grocery_clear)
    notifies like an add: same queue (coalescing, throttle), same adder skip, same «נוסף לרשימה: X» body. No-ops do not."""
    def setUp(self):
        JsonStoreMixin.setUp(self)
        PushBase.setUp(self)
        self.sub(UA)
        self.sub(UB)

    def tearDown(self):
        PushBase.tearDown(self)
        JsonStoreMixin.tearDown(self)

    def pend(self, u):
        return push._pending.get(u, {}).get("ids", [])

    def add_checked(self, name):
        j = shopping.w_add({"item": name, "_via": "web", "_user": UA}, {})
        iid = j["items"][0]["item"]["id"]
        shopping._w_set(True)({"id": iid, "_via": "web", "_user": UA}, {})
        push._pending.clear()
        return iid

    def close_window(self):
        for b in push._pending.values():
            b["first"] = b["last"] = 0

    def test_web_uncheck_notifies_others_not_the_user(self):
        iid = self.add_checked("קפה")
        j = shopping._w_set(False)({"id": iid, "_via": "web", "_user": UA}, {})
        self.assertFalse(j["item"]["checked"])
        self.assertEqual((self.pend(UA), self.pend(UB)), ([], [iid]))
        self.close_window()
        self.assertEqual(push.flush(now=100), [(UB, "ok")])
        self.assertEqual(len(self.calls), 1)

    def test_web_uncheck_body_is_the_add_wording(self):
        iid = self.add_checked("קפה")
        shopping._w_set(False)({"id": iid, "_via": "web", "_user": UA}, {})
        self.close_window()
        with mock.patch.object(push, "payload", wraps=push.payload) as pl:
            push.flush(now=100)
        self.assertEqual(pl.call_args[0][0], ["קפה"])   # the same payload() as an add: «נוסף לרשימה: קפה», tag shopping-list
        j = json.loads(push.payload(["קפה"]))
        self.assertEqual((j["body"], j["tag"]), ("נוסף לרשימה: קפה", "shopping-list"))

    def test_web_uncheck_of_an_open_item_is_a_noop(self):
        j = shopping.w_add({"item": "לחם", "_via": "web", "_user": UA}, {})
        push._pending.clear()
        shopping._w_set(False)({"id": j["items"][0]["item"]["id"], "_via": "web", "_user": UA}, {})
        self.assertEqual(push._pending, {})

    def test_web_check_does_not_notify(self):
        j = shopping.w_add({"item": "לחם", "_via": "web", "_user": UA}, {})
        push._pending.clear()
        shopping._w_set(True)({"id": j["items"][0]["item"]["id"], "_via": "web", "_user": UB}, {})
        self.assertEqual(push._pending, {})

    def test_web_uncheck_without_a_user_notifies_everyone(self):
        iid = self.add_checked("קפה")
        shopping._w_set(False)({"id": iid, "_via": "api", "_user": None}, {})
        self.assertEqual((self.pend(UA), self.pend(UB)), ([iid], [iid]))

    def test_telegram_uncheck_notifies_everyone_incl_the_sender(self):
        iid = self.add_checked("חלב")
        out = shopping.t_uncheck("חלב")
        self.assertIn("הוחזר לרשימה", out)
        self.assertEqual((self.pend(UA), self.pend(UB)), ([iid], [iid]))

    def test_telegram_uncheck_of_an_open_item_is_a_noop(self):
        shopping.t_add("חלב")
        push._pending.clear()
        self.assertIn("כבר ברשימה", shopping.t_uncheck("חלב"))
        self.assertEqual(push._pending, {})

    def test_telegram_uncheck_unknown_is_a_noop(self):
        self.assertIn("לא נמצא", shopping.t_uncheck("אין-כזה"))
        self.assertEqual(push._pending, {})

    def test_clear_all_undo_notifies_the_open_items_only(self):
        a = shopping.w_add({"item": "ביצים", "_via": "web", "_user": UA}, {})["items"][0]["item"]["id"]
        b = self.add_checked("סוכר")
        shopping.t_clear()
        push._pending.clear()
        self.assertIn("שוחזרו 2", shopping.t_clear(undo=True))
        self.assertEqual((self.pend(UA), self.pend(UB)), ([a], [a]))   # Telegram tool: everyone; the checked one came back checked
        self.assertNotIn(b, self.pend(UA))

    def test_clear_checked_undo_does_not_notify(self):
        self.add_checked("סוכר")
        shopping.t_clear_checked()
        shopping.t_clear_checked(undo=True)
        st = shopping.store().read()
        self.assertEqual([e["checked"] for e in st["items"]], [True])
        shopping.w_clear_checked({"_via": "web", "_user": UA}, {})
        shopping.w_clear_checked({"_via": "web", "_user": UA, "undo": True}, {})
        self.assertEqual(push._pending, {})

    def test_mixed_add_and_restore_coalesce_into_one_push(self):
        iid = self.add_checked("קפה")
        shopping.w_add({"item": "לחם", "_via": "web", "_user": UA}, {})
        shopping._w_set(False)({"id": iid, "_via": "web", "_user": UA}, {})
        self.assertEqual(len(self.pend(UB)), 2)
        self.close_window()
        self.assertEqual(push.flush(now=100), [(UB, "ok")])
        self.assertEqual(len(self.calls), 1)

    def test_restore_then_rebuy_same_item_is_one_id(self):
        iid = self.add_checked("קפה")
        shopping._w_set(False)({"id": iid, "_via": "web", "_user": UA}, {})
        shopping._w_set(True)({"id": iid, "_via": "web", "_user": UA}, {})
        shopping.w_add({"item": "קפה", "_via": "web", "_user": UA}, {})     # rebuy of the same entry
        self.assertEqual(self.pend(UB), [iid])

    def test_restore_respects_the_30s_gap(self):
        iid = self.add_checked("קפה")
        push._sent[UB] = [100]
        shopping._w_set(False)({"id": iid, "_via": "web", "_user": UA}, {})
        push._pending[UB]["first"] = push._pending[UB]["last"] = 105
        self.assertEqual(push.due(now=120), [])
        self.assertEqual(push.due(now=130), [(UB, [iid])])

    def test_quantity_edit_does_not_notify(self):
        j = shopping.w_add({"item": "קפה", "_via": "web", "_user": UA}, {})
        push._pending.clear()
        shopping.w_update({"id": j["items"][0]["item"]["id"], "qty": 3, "_via": "web", "_user": UB}, {})
        shopping.t_add("קפה 5")    # raised
        self.assertEqual(push._pending, {})

    def test_restore_survives_a_push_failure(self):
        iid = self.add_checked("קפה")
        with mock.patch.object(push, "users", side_effect=RuntimeError("x")):
            j = shopping._w_set(False)({"id": iid, "_via": "web", "_user": UA}, {})
            out = shopping.t_uncheck("קפה")
        self.assertTrue(j["ok"])
        self.assertIn("כבר ברשימה", out)


class RestoreLogs(JsonStoreMixin, PushBase):
    """r1.4: one masked line per push sent, one skip-reason line when nothing goes out (never an id, a name or an endpoint)."""
    def setUp(self):
        JsonStoreMixin.setUp(self)
        PushBase.setUp(self)
        self.lines = []
        self.p_log = mock.patch.object(push, "log", lambda *a: self.lines.append(" ".join(str(x) for x in a)))
        self.p_log.start()

    def tearDown(self):
        self.p_log.stop()
        PushBase.tearDown(self)
        JsonStoreMixin.tearDown(self)

    def test_sent_line_is_masked(self):
        eps = self.sub(UB)
        j = shopping.w_add({"item": "קפה", "_via": "web", "_user": UA}, {})
        push._pending[UB]["first"] = push._pending[UB]["last"] = 0
        push.flush(now=100)
        self.assertEqual(self.lines, ["sent user=u_bb… items=1 devices_ok=1/1"])
        blob = "\n".join(self.lines)
        for bad in (UB, eps[0][0], "קפה", j["items"][0]["item"]["id"]):
            self.assertNotIn(bad, blob)

    def test_skip_adder_and_no_subs(self):
        shopping.w_add({"item": "קפה", "_via": "web", "_user": UA}, {})   # nobody subscribed
        self.sub(UA)
        shopping.w_add({"item": "לחם", "_via": "web", "_user": UA}, {})   # the only subscriber did it
        self.assertEqual(self.lines, ["skip reason=no_subs items=1", "skip reason=adder items=1"])

    def test_skip_no_open(self):
        self.sub(UB)
        j = shopping.w_add({"item": "סוכר", "_via": "web", "_user": UA}, {})
        shopping._w_set(True)({"id": j["items"][0]["item"]["id"], "_via": "web", "_user": UA}, {})
        push._pending[UB]["first"] = push._pending[UB]["last"] = 0
        self.assertEqual(push.flush(now=100), [])
        self.assertEqual(self.lines, ["skip reason=no_open user=u_bb… items=1"])

    def test_skip_failed_and_hour_cap(self):
        self.sub(UB)
        self.replies = [403]
        push.notify_added(["x1"], None, now=0)
        with mock.patch.object(push, "open_names", return_value=["a"]):
            push.flush(now=100)
        self.assertEqual(self.lines[-1], "skip reason=failed user=u_bb… items=1 devices=1")
        push._sent[UB] = [5000 + i for i in range(30)]
        push.notify_added(["x2"], None, now=5100)
        push.due(now=5200)
        self.assertEqual(self.lines[-1], "skip reason=hour_cap user=u_bb…")

    def test_quiet_loop_logs_nothing(self):
        self.sub(UB)
        for t in range(5):
            push.flush(now=1000 + t)
        self.assertEqual(self.lines, [])

    def test_mask(self):
        self.assertEqual((push.mask(UA), push.mask("ben"), push.mask(None)), ("u_aa…", "none", "none"))


class RestoreHttp(JsonStoreMixin, PushBase):
    """r1.4: the PWA's restore = POST /v1/shopping/uncheck through the kit (callback token + X-Kit-User): the user is skipped."""
    def setUp(self):
        JsonStoreMixin.setUp(self)
        PushBase.setUp(self)
        self.p_cb = mock.patch.object(api, "CALLBACK_TOKEN", CB)
        self.p_cb.start()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), api.API)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.sub(UA)
        self.sub(UB)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.p_cb.stop()
        PushBase.tearDown(self)
        JsonStoreMixin.tearDown(self)

    def call(self, path, body, user=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        h = {"Content-Type": "application/json", "X-Command-Center-Callback": CB}
        if user:
            h["X-Kit-User"] = user
        c.request("POST", path, body=json.dumps(body, ensure_ascii=False).encode(), headers=h)
        r = c.getresponse()
        out = (r.status, json.loads(r.read() or b"null"))
        c.close()
        return out

    def test_uncheck_route_carries_the_user(self):
        st, j = self.call("/v1/shopping/add", {"item": "קפה"}, user=UA)
        iid = j["items"][0]["item"]["id"]
        self.assertEqual(self.call("/v1/shopping/check", {"id": iid, "base_rev": j["rev"]}, user=UA)[0], 200)
        push._pending.clear()
        st, j = self.call("/v1/shopping/uncheck", {"id": iid}, user=UA)
        self.assertEqual((st, j["item"]["added_by"]), (200, "web:ben"))   # the label is a constant; the skip keys on X-Kit-User
        self.assertEqual(sorted(push._pending), [UB])

    def test_uncheck_without_or_with_a_bad_header_notifies_everyone(self):
        st, j = self.call("/v1/shopping/add", {"item": "קפה"})
        iid = j["items"][0]["item"]["id"]
        for hdr in (None, "u_ben", UA + "x"):
            self.call("/v1/shopping/check", {"id": iid}, user=UA)
            push._pending.clear()
            self.call("/v1/shopping/uncheck", {"id": iid}, user=hdr)
            self.assertEqual(sorted(push._pending), [UA, UB], hdr)   # never collapsed into one user: None = nobody skipped

    def test_uncheck_body_cannot_set_the_user(self):
        st, j = self.call("/v1/shopping/add", {"item": "קפה"}, user=UB)
        iid = j["items"][0]["item"]["id"]
        self.call("/v1/shopping/check", {"id": iid}, user=UB)
        push._pending.clear()
        self.call("/v1/shopping/uncheck", {"id": iid, "_user": UB}, user=UA)
        self.assertEqual(sorted(push._pending), [UB])


class RestoreLegacy(PushBase):
    """r1.4: the legacy store (GROCERY_LIST_STORE=legacy, Google Tasks) has no check/uncheck and no push hook (unchanged)."""
    def test_legacy_uncheck_refuses_and_queues_nothing(self):
        from command_center import groceries as g
        shopping.configure(None, None)
        self.sub(UA)
        self.assertEqual(g.uncheck_item({"item": "x"}, {}), {"text": g.LEGACY_ONLY})
        self.assertEqual(g.clear_checked({"undo": True}, {}), {"text": g.LEGACY_ONLY})
        self.assertEqual(push._pending, {})


class EnvRestored(unittest.TestCase):
    def test_json_store_and_push_env_both_restored(self):
        # r1.3: Hooks / Http mix JsonStoreMixin + PushBase; os.environ must be exactly as before after setUp + tearDown
        # (the NUC run: GROCERY_LIST_STORE=json leaked into test_groceries -> test_add_splits_known_pair failed)
        for cls, name in ((Hooks, "test_item_form_add"), (Http, "test_key_route"), (Restore, "test_web_check_does_not_notify"),
                          (RestoreLogs, "test_mask"), (RestoreHttp, "test_uncheck_body_cannot_set_the_user")):
            before = dict(os.environ)
            t = cls(name)
            t.setUp()
            t.tearDown()
            self.assertEqual(dict(os.environ), before, cls.__name__)


if __name__ == "__main__":
    unittest.main()
