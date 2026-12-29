"""https at home: the TLS port beside the plain one, its DNS record at a fake Cloudflare and its certificate from a fake
ACME server. The client was also run against Pebble, Let's Encrypt's own test server (not part of this suite)."""
import base64
import contextlib
import datetime
import hashlib
import http.client
import json
import os
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from app import acme, cloudflare, homehttps
from app import config as configmod
from app import server as servermod
from tests.test_cloudflare import TOKEN, FakeCloudflare
from tests.test_server_api import ApiTestCase

HOME = "coax-home.example.com"
LAN = "192.168.1.50"


def certificate(names=(HOME,), begins=-1, days=90, key=None):
    """(chain, key) as PEM, self-signed, valid from `begins` days from now."""
    private = key or serialization.load_pem_private_key(acme.new_key(), None)
    start = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=begins)
    subject = x509.Name([])
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(private.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(start)
            .not_valid_after(start + datetime.timedelta(days=days))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in names]), critical=True)
            .sign(private, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM), private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def eventually(check, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


class TLSPortTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.pem = os.path.join(self.dir, "tls.pem")
        self.context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        self.load()
        self.tls = servermod.make_server(self.app, "127.0.0.1", 0, tls=self.context)
        self.tls_port = self.tls.server_address[1]
        threading.Thread(target=self.tls.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.client = ssl.create_default_context()
        self.client.check_hostname, self.client.verify_mode = False, ssl.CERT_NONE
        self.store.update(lambda c: (c["home_https"].update(hostname=HOME), c["server"].update(base_url="http://%s:7780" % LAN)))

    def tearDown(self):
        self.tls.shutdown()
        self.tls.server_close()
        super().tearDown()

    def load(self):
        chain, key = certificate()
        with open(self.pem, "wb") as handle:
            handle.write(chain + key)
        if hasattr(self, "tls"):
            context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            context.load_cert_chain(self.pem)
            self.tls.use_tls(context)
        else:
            self.context.load_cert_chain(self.pem)
        return chain

    def ask(self, port, path, method="GET", body=None, **headers):
        """(status, body, headers) of one request to the plain or the TLS port."""
        conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=10, context=self.client) if port == self.tls_port \
            else http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request(method, path, json.dumps(body) if body is not None else None,
                     dict({"Content-Type": "application/json"}, **{k.replace("_", "-"): v for k, v in headers.items()}))
        resp = conn.getresponse()
        out = resp.status, resp.read(), resp.headers
        conn.close()
        return out

    def connect(self):
        return self.client.wrap_socket(socket.create_connection(("127.0.0.1", self.tls_port), timeout=10), server_hostname=HOME)

    def test_who_asks_is_judged_as_on_the_plain_port(self):
        self.app.users.add("helper", "longpassword")
        cases = [{}, {"X_Forwarded_For": "192.168.1.9"}, {"X_Real_IP": "192.168.1.9"}, {"CF_Connecting_IP": "192.168.1.9"},
                 {"Authorization": "Bearer nobody"}, {"Cookie": "coax_session=nobody"}]
        paths = ["/", "/api/config", "/api/channels", "/client/v1/profiles", "/output/none.m3u", "/healthz", "/internal/streams/1",
                 "/stream/none.ts"]
        seen = set()
        for local in (True, False):
            for signin in (False, True):
                self.store.update(lambda c: c["access"].update(require_signin_at_home=signin))
                with mock.patch.object(servermod.authmod, "is_local_ip", return_value=local):
                    for headers in cases:
                        for path in paths:
                            plain, tls = (self.ask(port, path, **headers)[0] for port in (self.port, self.tls_port))
                            self.assertEqual(plain, tls, (path, headers, local, signin))
                            seen.add(plain)
        self.assertLessEqual({200, 302, 401}, seen)   # the cases do tell them apart

    def test_configured_home_name_is_local_only_on_tls(self):
        self.assertEqual(self.ask(self.tls_port, "/api/config", Host=HOME)[0], 200)
        self.assertEqual(self.ask(self.port, "/api/config", Host=HOME)[0], 401)
        self.assertEqual(self.ask(self.tls_port, "/api/config", Host="other.example.org")[0], 401)
        self.assertEqual(self.ask(self.tls_port, "/api/config", Host=HOME, X_Forwarded_For="192.168.1.9")[0], 401)

    def test_a_page_of_another_site_changes_nothing(self):
        host = "%s:%d" % (HOME, self.tls_port)
        for origin, status in (("https://coax.example.com", 403), ("http://" + host.replace("home", "x"), 403),
                               ("https://" + host, 200)):
            self.assertEqual(self.ask(self.tls_port, "/api/home-https", "PUT", {"hostname": ""}, Host=host, Origin=origin)[0], status)

    def test_addresses_are_the_secure_ones(self):
        handler = servermod.Handler.__new__(servermod.Handler)
        handler.server = self.tls
        for asked, want in ((HOME + ":9443", ":9443"), (HOME, ":7782"), ("evil.example.net:1", ":7782"), (HOME + ":x", ":7782")):
            handler.headers = {"Host": asked}
            self.assertEqual(handler._xc_base(), "https://" + HOME + want)
        self.store.update(lambda c: c["home_https"].update(hostname=""))
        with self.assertRaisesRegex(servermod.ApiError, "switched off"):
            handler._xc_base()
        handler.server, handler.headers = self.httpd, {"Host": HOME}
        self.assertEqual(handler._xc_base(), "http://%s:7780" % LAN)

    def test_the_cookie_is_for_https_only(self):
        self.app.users.add("helper", "longpassword")
        login = {"name": "helper", "password": "longpassword"}
        cookies = [self.ask(port, "/api/auth/login", "POST", login)[2].get("Set-Cookie") or "" for port in (self.port, self.tls_port)]
        self.assertTrue(all("coax_session=" in c for c in cookies), cookies)
        self.assertEqual(["Secure" in c for c in cookies], [False, True])

    def test_a_viewer_who_left_is_noticed_and_one_who_waits_is_not(self):
        seen, done = [], threading.Event()

        class Session:
            limit, device, client_gone = 0, None, None

            def limit_by(self, *_a):
                pass

            def iter_bytes(self):
                yield b"G" * 188
                for _ in range(200):
                    seen.append(self.client_gone())
                    if seen[-1]:
                        break
                    time.sleep(0.02)
                done.set()

            def close(self, *_a, **_k):
                pass
        with mock.patch.object(self.hub, "view", lambda *a, **k: (Session(), False)), \
                mock.patch.object(servermod.Handler, "_need_stream", lambda *_a: None):
            conn = self.connect()
            conn.sendall(b"GET /stream/x.ts HTTP/1.0\r\n\r\n")
            got = b""
            while not got.endswith(b"G" * 188):
                got += conn.recv(4096)
            self.assertTrue(eventually(lambda: len(seen) > 5))
            self.assertFalse(any(seen))
            conn.close()
            self.assertTrue(done.wait(5))
            self.assertTrue(seen[-1])

    def stalled(self, chunks):
        """A viewer over TLS that stopped reading, with coax's send waiting on it."""
        self.hub.chunks = chunks
        self.add_provider()
        channel = self.request("POST", "/api/channels", {"name": "One", "streams": [{"provider": "p1", "stream_id": "5"}]})[1]["uuid"]
        raw = socket.create_connection(self.tls.server_address[:2], 10)
        self.addCleanup(raw.close)
        conn = self.client.wrap_socket(raw.dup(), server_hostname=HOME)
        self.addCleanup(conn.close)
        conn.sendall(("GET /stream/%s.ts HTTP/1.0\r\n\r\n" % channel).encode())
        first = conn.recv(4096)
        self.assertIn(b"200", first)
        time.sleep(0.5)
        self.assertEqual(self.hub.closed, [])
        return raw, conn, first

    def test_a_viewer_that_closed_during_a_send_frees_the_line(self):
        raw, _conn, _first = self.stalled([b"G" * 188 * 100000] * 20)
        raw.shutdown(socket.SHUT_WR)
        self.assertTrue(eventually(lambda: len(self.hub.closed) == 1))

    def test_a_browser_that_closed_during_a_send_ends_its_watch(self):
        watch = mock.Mock(done=threading.Event())
        watch.pipe.chunks = lambda: iter([b"G" * 188 * 100000] * 20)
        watch.end.side_effect = lambda *_a: watch.done.set()
        with mock.patch.object(type(self.app), "watches", mock.Mock(play=lambda *_a, **_k: watch)), \
                mock.patch.object(servermod.Handler, "_watch_target", lambda *_a: (None, None, {}, "One")):
            raw = socket.create_connection(self.tls.server_address[:2], 10)
            self.addCleanup(raw.close)
            conn = self.client.wrap_socket(raw.dup(), server_hostname=HOME)
            self.addCleanup(conn.close)
            conn.sendall(b"GET /api/watch HTTP/1.0\r\n\r\n")
            self.assertIn(b"200", conn.recv(4096))
            time.sleep(0.5)
            self.assertFalse(watch.done.is_set())
            raw.shutdown(socket.SHUT_WR)
            self.assertTrue(watch.done.wait(5))
        watch.end.assert_called_with("stopped")

    def test_a_viewer_that_stalls_and_reads_on_misses_nothing(self):
        # A TLS send that timed out has to go on with the same bytes, with questions about the viewer in between.
        chunks = [os.urandom(188 * 50000) for _ in range(4)]
        _raw, conn, first = self.stalled(chunks)
        time.sleep(2.5)
        self.assertEqual(self.hub.closed, [])
        got = first + b"".join(iter(lambda: conn.recv(1 << 20), b""))
        self.assertTrue(got.partition(b"\r\n\r\n")[2] == b"".join(chunks))   # not assertEqual: it would print both

    def test_a_write_to_a_closed_connection_is_a_broken_pipe(self):
        a, b = socket.socketpair()
        got = {}

        def serve():
            with self.context.wrap_socket(a, server_side=True) as tls:
                try:
                    for _ in range(200):
                        tls.sendall(b"x" * 65536)
                except Exception as exc:  # noqa: BLE001
                    got["exc"] = exc
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        peer = self.client.wrap_socket(b, server_hostname=HOME)
        peer.recv(10)
        peer.close()
        thread.join(5)
        self.assertIsInstance(got.get("exc"), servermod.DISCONNECT_ERRORS)

    def test_asking_whether_a_viewer_left_never_disturbs_what_is_being_sent(self):
        # The shared stream asks from its own thread while the viewer's thread writes, here to a slow reader.
        a, b = socket.socketpair()
        sent, gone, tls = [], [], []
        accepted = threading.Event()

        def serve():
            tls.append(self.context.wrap_socket(a, server_side=True))
            tls[0].settimeout(10)
            accepted.set()
            try:
                for _ in range(100):
                    tls[0].sendall(b"x" * 65536)
                sent.append("all")
            except Exception as exc:  # noqa: BLE001
                sent.append(repr(exc))
        writer = threading.Thread(target=serve, daemon=True)
        writer.start()
        peer = self.client.wrap_socket(b, server_hostname=HOME)
        self.addCleanup(peer.close)
        self.assertTrue(accepted.wait(5))

        def ask():
            while writer.is_alive():
                gone.append(tls[0].closed_by_peer())
        asker = threading.Thread(target=ask, daemon=True)
        asker.start()
        got = 0
        while got < 100 * 65536 and not (sent and sent != ["all"]):
            got += len(peer.recv(65536))
            time.sleep(0.0005)
        writer.join(5)
        asker.join(5)
        tls[0].close()
        self.assertEqual(sent, ["all"])
        self.assertTrue(gone)
        self.assertFalse(any(gone))

    def test_the_question_never_undoes_a_new_timeout(self):
        # _send_live sets one second in its own thread, while the shared stream asks from another.
        a, b = socket.socketpair()
        self.addCleanup(b.close)
        tls = self.context.wrap_socket(a, server_side=True, do_handshake_on_connect=False)
        self.addCleanup(tls.close)
        tls.settimeout(60)
        sender = threading.Thread(target=tls.settimeout, args=(1.0,), daemon=True)

        def recv(_n):
            sender.start()
            sender.join(0.2)
            raise ssl.SSLWantReadError()
        tls.recv = recv
        self.assertFalse(tls.closed_by_peer())
        sender.join(5)
        self.assertEqual(tls.gettimeout(), 1.0)

    def test_the_goodbye_and_the_question_never_meet(self):
        # Two threads in one TLS connection corrupt its memory and end the whole process, so this runs in one of its own.
        script = """
import socket, ssl, sys, threading, time
from app import server
context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
context.load_cert_chain(sys.argv[1])
httpd = server.CoaxHTTPServer(("127.0.0.1", 0), None, tls=context)
client = ssl._create_unverified_context()
for _ in range(60):
    a, b = socket.socketpair()
    other = threading.Thread(target=lambda: b.do_handshake())
    b = client.wrap_socket(b, do_handshake_on_connect=False)
    other.start()
    tls = context.wrap_socket(a, server_side=True)
    other.join()
    ended = threading.Event()
    def ask():
        while not ended.is_set():
            try:
                tls.closed_by_peer()
            except (OSError, ValueError):
                return
            time.sleep(0.00001)   # without a pause the goodbye waits seconds for the lock, on a busy machine too many
    asking = [threading.Thread(target=ask) for _ in range(2)]
    [t.start() for t in asking]
    httpd.shutdown_request(tls)
    ended.set()
    [t.join() for t in asking]
    b.close()
print("done")
"""
        out = subprocess.run([sys.executable, "-c", script, self.pem], capture_output=True, text=True, timeout=30)
        self.assertEqual((out.returncode, out.stdout.strip()), (0, "done"), out.stderr[-2000:])

    def test_a_new_certificate_cuts_no_stream(self):
        go = threading.Event()

        class Session:
            limit, device, client_gone = 0, None, None

            def limit_by(self, *_a):
                pass

            def iter_bytes(self):
                yield b"before"
                go.wait(5)
                yield b"-after"

            def close(self, *_a, **_k):
                pass
        with mock.patch.object(self.hub, "view", lambda *a, **k: (Session(), False)), \
                mock.patch.object(servermod.Handler, "_need_stream", lambda *_a: None):
            conn = self.connect()
            conn.sendall(b"GET /stream/x.ts HTTP/1.0\r\n\r\n")
            got = b""
            while not got.endswith(b"before"):
                got += conn.recv(4096)
            new = x509.load_pem_x509_certificate(self.load()).public_bytes(serialization.Encoding.DER)
            other = self.connect()
            self.assertEqual(other.getpeercert(True), new)
            other.close()
            self.assertNotEqual(conn.getpeercert(True), new)
            go.set()
            while chunk := conn.recv(4096):
                got += chunk
            conn.unwrap()   # raises unless the server said goodbye: a strict client takes the answer for cut off
        self.assertTrue(got.endswith(b"before-after"), got[-40:])

    def test_a_connection_that_says_nothing_holds_up_nobody(self):
        silent = socket.create_connection(("127.0.0.1", self.tls_port))
        plain = socket.create_connection(("127.0.0.1", self.tls_port))
        plain.sendall(b"GET /healthz HTTP/1.0\r\n\r\n")   # no TLS
        plain.settimeout(5)
        with contextlib.suppress(ConnectionResetError):
            self.assertNotIn(b"200", plain.recv(100))
        self.assertEqual(self.ask(self.tls_port, "/healthz")[:2], (200, b"ok"))
        silent.close()
        plain.close()

    def test_settings_routes(self):
        put = lambda name: self.request("PUT", "/api/home-https", {"hostname": name})[:2]
        self.store.update(lambda c: c["home_https"].update(hostname=""))
        self.assertIn("Tunnel first", put(HOME)[1]["error"])
        self.store.update(lambda c: c["tunnel"].update(api_token=TOKEN, hostname="coax.example.com"))
        self.assertEqual(self.request("GET", "/api/home-https")[1]["suggested"], HOME)
        self.assertEqual(put("coax.example.com")[0], 400)
        self.assertEqual(put("https://x")[0], 400)
        status, data = put("Coax-Home.example.com")
        self.assertEqual((status, data["hostname"]), (200, HOME))
        self.assertNotIn(TOKEN, json.dumps(data))
        for method, path, body in (("PUT", "/api/tunnel", {"mode": "off", "hostname": HOME}),
                                   ("POST", "/api/tunnel/connect", {"api_token": TOKEN, "hostname": HOME})):
            self.app.users.add("helper", "longpassword") if self.app.users.empty() else None
            status, answer, _ = self.request(method, path, body)
            self.assertEqual((status, "at home" in answer["error"]), (400, True), answer)
        # The other name saved between a request's look and its save.
        self.store.update(lambda c: (c["home_https"].update(hostname=""), c["tunnel"].update(hostname="")))
        update = self.store.update
        for method, path, body, why in (("PUT", "/api/tunnel", {"mode": "off", "hostname": HOME}, "at home"),
                                          ("POST", "/api/tunnel/connect", {"api_token": TOKEN, "hostname": HOME}, "at home"),
                                          ("PUT", "/api/home-https", {"hostname": HOME}, "tunnel's name")):
            other = "home_https" if why == "at home" else "tunnel"

            def late(mutate):
                update(lambda c: c[other].update(hostname=HOME))
                return update(mutate)
            with mock.patch.object(self.store, "update", late), \
                    mock.patch.object(cloudflare, "connect", lambda *_a: dict.fromkeys(configmod.TUNNEL_CONNECT, "x")):
                status, answer, _ = self.request(method, path, body)
                self.assertEqual((status, why in answer["error"]), (400, True), (path, answer))
            update(lambda c: c[other].update(hostname=""))
        self.assertEqual(put(HOME)[0], 200)
        # Neither a whole-config save nor a restore touches it, and the port stays free for it.
        self.request("PUT", "/api/config", {"home_https": {"hostname": "other.example.com"}})
        self.store.replace(configmod.default_config())
        self.assertEqual(self.store.get()["home_https"]["hostname"], HOME)
        self.assertEqual(self.request("PUT", "/api/config", {"server": {"port": servermod.HTTPS_PORT}})[0], 400)


class FakeServer:
    """Stands for the TLS port."""
    made, closed, renewed = 0, 0, 0

    def use_tls(self, _context):
        self.renewed += 1

    def __call__(self, context):
        self.made += 1
        return self

    def serve_forever(self, **_k):
        pass

    def shutdown(self):
        pass

    def server_close(self):
        self.closed += 1


class HomeHTTPSTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.cf = FakeCloudflare()
        self.issued, self.refusal, self.days, self.begins = [], None, 90, 0
        test = self

        class Client:
            def __init__(self, *_a):
                pass

            def certificate(self, host, publish):
                with publish("_acme-challenge." + host, "proof"):
                    test.issued.append([dict(r) for r in test.cf.records if r["type"] == "TXT"])
                    if test.refusal:
                        raise acme.AcmeError(test.refusal)
                return certificate((host,), test.begins, test.days)
        for patch in (mock.patch.object(cloudflare, "API", self.cf.base), mock.patch.object(acme, "Client", Client)):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.cf.close)
        self.port_made = FakeServer()
        self.home = homehttps.HomeHTTPS(self.store, self.port_made, 7782)
        self.store.update(lambda c: (c["tunnel"].update(api_token=TOKEN), c["server"].update(base_url="http://%s:7780" % LAN),
                                     c["home_https"].update(hostname=HOME)))

    def records(self, kind="A"):
        return [r for r in self.cf.records if r["type"] == kind]

    def writes(self):
        return [c for c in self.cf.calls if c[0] != "GET"]

    def set(self, **home):
        self.store.update(lambda c: c["home_https"].update(home))

    def test_record_certificate_and_port(self):
        self.cf.records.append({"id": "theirs", "type": "TXT", "name": "_acme-challenge." + HOME, "content": '"other"'})
        self.home._pass()
        record, = self.records()
        self.assertEqual((record["name"], record["content"], record["proxied"]), (HOME, LAN, False))
        self.assertEqual(len(self.issued[0]), 2)
        self.assertEqual([r["id"] for r in self.records("TXT")], ["theirs"])
        self.assertEqual(self.home.status()["state"], "on")
        self.assertEqual(self.home.status()["url"], "https://%s:7782" % HOME)
        path = self.home._file(HOME)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        before = len(self.writes())
        self.home._pass()   # all is right: nothing is written and no second certificate asked
        self.assertEqual((len(self.writes()), len(self.issued), self.port_made.made), (before, 1, 1))

    def test_renewed_at_two_thirds_of_its_life(self):
        for days in (90, 64, 45, 6):
            for age, count in ((0.6, 0), (0.7, 1)):
                self.issued.clear()
                chain, key = certificate(begins=-days * age, days=days)
                configmod.atomic_write(self.home._file(HOME), chain + key)
                self.home._pass()
                self.assertEqual(len(self.issued), count, (days, age))

    def test_a_certificate_of_no_use_never_replaces_the_one_in_use(self):
        chain, key = certificate(begins=-70)
        path = self.home._file(HOME)
        configmod.atomic_write(path, chain + key)
        (good, good_key), (above, other_key) = certificate(), certificate(("ca",))
        cases = {"no certificate": (b"<html>busy</html>", key), "another name": certificate(("x.example.com",)),
                 "another key": (good, other_key), "over": certificate(begins=-91), "a cut chain": (good + above[:-40], good_key)}
        for what, answer in cases.items():
            with mock.patch.object(acme.Client, "certificate", lambda *_a: answer), self.subTest(what):
                self.home._serve_saved()
                with self.assertRaisesRegex(homehttps.Problem, "cannot use"):
                    self.home._pass()
                with open(path, "rb") as handle:
                    self.assertEqual(handle.read(), chain + key)
                self.home._serve_saved()
                self.assertEqual((self.home.status()["state"], self.port_made.closed), ("on", 0))
                self.assertEqual([n for n in os.listdir(self.home.dir) if n.endswith(".new")], [])

    def test_a_saved_certificate_that_does_not_load_is_replaced(self):
        configmod.atomic_write(self.home._file(HOME), certificate()[0] + certificate()[1])   # another one's key
        self.home._serve_saved()
        self.assertNotEqual(self.home.status()["state"], "on")
        self.home._pass()
        self.assertEqual((len(self.issued), self.home.status()["state"]), (1, "on"))

    def test_an_open_port_outlives_its_file(self):
        self.home._pass()
        configmod.atomic_write(self.home._file(HOME), certificate()[0] + certificate()[1])
        self.home._serve_saved()
        self.assertEqual((self.home.status()["state"], self.port_made.closed), ("on", 0))
        self.home._pass()   # and the file is replaced
        self.assertEqual(len(self.issued), 2)
        self.assertTrue(self.home._saved(HOME)[0])
        os.remove(self.home._file(HOME))
        self.home._status["until"] = time.time() - 1   # until the one in memory is over
        self.home._serve_saved()
        self.assertEqual(self.port_made.closed, 1)

    def test_a_certificate_that_comes_after_the_stop_opens_no_port(self):
        self.home.stop()
        self.home._pass()
        self.assertEqual((len(self.issued), self.home._server), (1, None))

    def test_a_full_disk_is_named_and_the_port_stays(self):
        self.home._pass()   # the record and the account are there
        self.home._account()
        configmod.atomic_write(self.home._file(HOME), b"".join(certificate(begins=-70)))
        with mock.patch.object(configmod, "atomic_write", side_effect=OSError(28, "No space left on device")), \
                self.assertRaisesRegex(homehttps.Problem, "No space left"):
            self.home._serve_saved()
            self.home._pass()
        self.assertEqual(self.home.status()["state"], "on")

    def test_a_record_of_somebody_else_is_never_changed(self):
        for other in ({"type": "A", "content": "203.0.113.9"}, {"type": "CNAME", "content": "example.net"},
                      {"type": "AAAA", "content": "2001:db8::1"}, {"type": "A", "content": LAN, "proxied": True}):
            self.cf.records[:] = [dict({"id": "theirs", "name": HOME, "proxied": False}, **other)]
            with self.assertRaisesRegex(cloudflare.CloudflareError, "never changes"):
                self.home._pass()
            self.assertEqual((self.writes(), self.issued), ([], []))
        # One that is right already is used, and still not coax's.
        self.cf.records[:] = [{"id": "theirs", "name": HOME, "type": "A", "content": LAN, "proxied": False}]
        self.home._pass()
        self.assertEqual(self.store.get()["home_https"]["record_id"], "")
        self.set(hostname="")
        self.home._pass()
        self.assertEqual(self.records()[0]["id"], "theirs")

    def test_its_own_record_follows_the_base_url_until_somebody_changes_it(self):
        self.home._pass()
        self.store.update(lambda c: c["server"].update(base_url="http://192.168.1.60:7780"))
        self.home._pass()
        self.assertEqual([r["content"] for r in self.records()], ["192.168.1.60"])
        self.records()[0]["content"] = "192.168.1.99"
        with self.assertRaisesRegex(cloudflare.CloudflareError, "192.168.1.99"):
            self.home._pass()
        self.set(hostname="")
        self.home._pass()
        self.assertEqual([r["content"] for r in self.records()], ["192.168.1.99"])

    def test_another_name_or_none_takes_the_old_record_away(self):
        self.home._pass()
        self.set(hostname="tv.example.com")
        self.home._pass()
        self.assertEqual([r["name"] for r in self.records()], ["tv.example.com"])
        self.set(hostname="")
        self.home._serve_saved()
        self.home._pass()
        self.assertEqual((self.records(), self.port_made.closed), ([], 2))   # with the first name, and at the end
        self.assertEqual(self.store.get()["home_https"], configmod.default_home_https())
        self.assertEqual(self.home.status()["state"], "off")
        self.home._pass()

    def test_a_token_that_may_not_edit_dns_says_so(self):
        self.cf.dns_forbidden = True
        with self.assertRaisesRegex(cloudflare.CloudflareError, "Authentication error.*Zone > DNS > Edit"):
            self.home._pass()
        with self.assertRaisesRegex(cloudflare.CloudflareError, "Zone > DNS > Edit"):
            cloudflare._dns(TOKEN, "POST", "/zones/zone1/dns_records", {}, "Adding")

    def test_a_check_record_left_behind_is_taken_over(self):
        # The try before was cut off with the record still there; Let's Encrypt asks for the same value again.
        self.cf.records.append({"id": "left", "type": "TXT", "name": "_acme-challenge." + HOME, "content": '"proof"'})
        self.home._pass()
        self.assertEqual((self.home.status()["state"], self.records("TXT")), ("on", []))

    def test_its_own_record_is_known_without_the_id(self):
        self.home._pass()
        self.set(record_id="", record_address="", record_name="")   # the answer or the save got lost
        self.home._pass()
        self.set(hostname="")
        self.home._pass()
        self.assertEqual(self.records(), [])

    def test_switching_off_a_record_that_is_gone_or_changed(self):
        for change in (lambda r: self.cf.records.remove(r), lambda r: r.update(proxied=True), lambda r: r.update(type="AAAA"),
                       lambda r: r.update(name="other.example.com")):
            self.cf.records.clear()
            self.set(hostname=HOME)
            self.home._pass()
            change(self.records()[0])
            left = [dict(r) for r in self.cf.records]
            self.set(hostname="")
            self.home._pass()
            self.assertEqual((self.cf.records, self.store.get()["home_https"]["record_id"]), (left, ""))

    def test_an_old_record_the_token_may_not_remove_does_not_block_the_new_name(self):
        real = cloudflare._call
        for token, answer in (("", None), (TOKEN, (403, {}))):
            self.store.update(lambda c: c["tunnel"].update(api_token=TOKEN))
            self.cf.records.clear()
            self.set(hostname=HOME)
            self.home._pass()
            old = self.store.get()["home_https"]["record_id"]
            self.store.update(lambda c: (c["tunnel"].update(api_token=token), c["home_https"].update(hostname="tv.example.com" if token else "")))
            with mock.patch.object(cloudflare, "_call", lambda t, m, path, *a, **k: answer if path.endswith(old) else real(t, m, path, *a, **k)):
                self.home._pass()
            self.assertIn(HOME, self.home.status()["note"])
            self.assertEqual(self.home.status()["state"], "on" if token else "off")

    def test_another_name_closes_the_port_at_once(self):
        self.home._pass()
        self.store.listeners.append(self.home.on_config)
        self.set(hostname="tv.example.com")   # with the thread busy, or not running as here
        self.assertEqual((self.home.status()["state"], self.port_made.closed), ("starting", 1))

    def test_a_port_that_cannot_be_opened_is_said(self):
        chain, key = certificate()
        configmod.atomic_write(self.home._file(HOME), chain + key)
        with mock.patch.object(self.home, "make_server", side_effect=OSError(48, "Address already in use")):
            self.home.start()
            self.addCleanup(self.home.stop)
            self.assertTrue(eventually(lambda: "cannot open port 7782 (Address already in use)" in self.home.status()["error"]))
        self.assertEqual(self.home.status()["state"], "error")

    def test_a_full_disk_does_not_end_the_thread(self):
        self.home.start()
        self.addCleanup(self.home.stop)
        self.assertTrue(eventually(lambda: self.home.status()["state"] == "on"))
        self.set(hostname="tv.example.com")
        with mock.patch.object(homehttps.configmod, "atomic_write", side_effect=OSError(28, "No space left on device")):
            self.home.again()
            self.assertTrue(eventually(lambda: self.home._retry()[0] == 1))
        self.home.again()
        self.assertTrue(eventually(lambda: self.home.status()["state"] == "on"))

    def test_failures_wait_and_are_kept_over_a_restart(self):
        self.refusal = "Let's Encrypt: no"
        self.home.start()
        self.assertTrue(eventually(lambda: self.home.status()["state"] == "error"))
        self.assertTrue(eventually(lambda: self.home._retry()[0] == 1))
        self.assertEqual(self.records("TXT"), [])
        self.home.stop()
        again = homehttps.HomeHTTPS(self.store, self.port_made, 7782)
        self.store.listeners.append(again.on_config)
        again.start()
        self.addCleanup(again.stop)
        self.assertTrue(eventually(lambda: again.status()["error"] == self.refusal))
        time.sleep(0.2)
        self.assertEqual(len(self.issued), 1)   # not asked again so soon
        self.refusal = None
        again.again()   # the user pressed the button
        self.assertTrue(eventually(lambda: again.status()["state"] == "on"))
        self.assertEqual((again.status()["error"], again._retry()), ("", (0, 0)))

    def test_a_certificate_that_counts_is_served_while_the_renewal_fails(self):
        chain, key = certificate(begins=-80, days=90)
        configmod.atomic_write(self.home._file(HOME), chain + key)
        self.refusal = "Let's Encrypt cannot be reached"
        self.home.start()
        self.addCleanup(self.home.stop)
        self.assertTrue(eventually(lambda: self.home.status()["error"] == self.refusal))
        self.assertEqual(self.home.status()["state"], "on")

    def test_an_ended_certificate_is_not_served(self):
        chain, key = certificate(begins=-91, days=90)
        configmod.atomic_write(self.home._file(HOME), chain + key)
        self.home._serve_saved()
        self.assertEqual(self.port_made.made, 0)

    def test_the_address_comes_from_the_base_url(self):
        for url, want in (("http://192.168.1.50:7780", LAN), ("http://10.1.2.3", "10.1.2.3"), ("http://100.64.0.9:1", "100.64.0.9")):
            self.assertEqual(homehttps.lan_address(url), want)
        for url in ("", "http://203.0.113.9:7780", "http://127.0.0.1:7780", "http://169.254.1.1", "http://[fd00::1]:7780"):
            with self.assertRaises(homehttps.Problem, msg=url):
                homehttps.lan_address(url)
        with mock.patch.object(homehttps.socket, "gethostbyname", return_value=LAN):
            self.assertEqual(homehttps.lan_address("http://tower:7780"), LAN)
        with mock.patch.object(homehttps.socket, "gethostbyname", side_effect=OSError):
            with self.assertRaisesRegex(homehttps.Problem, "IP address"):
                homehttps.lan_address("http://tower.local:7780")


class FakeACME:
    """RFC 8555 as far as one DNS check goes. Every signature is checked, each nonce is good once, and one is refused."""

    def __init__(self, records):
        self.nonces, self.used, self.refuse, self.order, self.csr = set(), set(), 1, "pending", None
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def answer(self, status, body=None, raw=None, **headers):
                nonce = base64.urlsafe_b64encode(os.urandom(12)).decode()
                fake.nonces.add(nonce)
                raw = raw if raw is not None else json.dumps(body or {}).encode()
                self.send_response(status)
                for key, value in dict(headers, Replay_Nonce=nonce, Content_Length=len(raw)).items():
                    self.send_header(key.replace("_", "-"), str(value))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(raw)

            def do_HEAD(self):
                self.answer(200)

            def do_GET(self):
                self.answer(200, {k: fake.base + k for k in ("newNonce", "newAccount", "newOrder")})

            def do_POST(self):
                read = lambda text: base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
                jws = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                head, sig = json.loads(read(jws["protected"])), read(jws["signature"])
                fake.jwk = head.get("jwk") or fake.jwk
                x, y = (int.from_bytes(read(fake.jwk[k]), "big") for k in "xy")
                ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key().verify(
                    encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")),
                    (jws["protected"] + "." + jws["payload"]).encode(), ec.ECDSA(hashes.SHA256()))
                assert head["url"] == fake.base + self.path[1:] and head["nonce"] in fake.nonces
                fake.nonces.remove(head["nonce"])
                if fake.refuse:
                    fake.refuse -= 1
                    return self.answer(400, {"type": acme.BAD_NONCE, "detail": "old nonce"})
                body = json.loads(read(jws["payload"])) if jws["payload"] else None
                at = self.path[1:]
                if at == "newAccount":
                    assert body == {"termsOfServiceAgreed": True}
                    return self.answer(201, Location=fake.base + "account")
                assert head["kid"] == fake.base + "account"
                if at == "chall":
                    thumb = hashlib.sha256(json.dumps(fake.jwk, sort_keys=True, separators=(",", ":")).encode()).digest()
                    text = "tok." + base64.urlsafe_b64encode(thumb).decode().rstrip("=")
                    want = base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).decode().rstrip("=")
                    fake.order = "ready" if records == {"_acme-challenge." + HOME: want} else "invalid"
                elif at == "auth":
                    state = {"ready": "valid"}.get(fake.order, fake.order)
                    return self.answer(200, {"status": state, "challenges": [dict(
                        {"type": "dns-01", "token": "tok", "url": fake.base + "chall"},
                        **({"error": {"detail": "wrong TXT record"}} if state == "invalid" else {}))]})
                elif at == "finalize":
                    fake.csr, fake.order = x509.load_der_x509_csr(read(body["csr"])), "valid"
                elif at == "cert":
                    return self.answer(200, raw=b"the chain")
                self.answer(200, {"status": fake.order, "authorizations": [fake.base + "auth"], "finalize": fake.base + "finalize",
                                  "certificate": fake.base + "cert"}, Location=fake.base + "order")
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = "http://127.0.0.1:%d/" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


class AcmeTests(unittest.TestCase):
    def setUp(self):
        self.records = {}
        self.server = FakeACME(self.records)
        self.addCleanup(self.server.httpd.server_close)
        self.addCleanup(self.server.httpd.shutdown)
        patch = mock.patch.multiple(acme, DNS_WAIT=0, POLL=0.01)
        patch.start()
        self.addCleanup(patch.stop)

    @contextlib.contextmanager
    def publish(self, name, value):
        self.records[name] = value
        try:
            yield
        finally:
            del self.records[name]

    def test_a_certificate(self):
        chain, key = acme.Client(acme.new_key(), self.server.base).certificate(HOME, self.publish)
        self.assertEqual(chain, b"the chain")
        names = self.server.csr.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        self.assertEqual(names.get_values_for_type(x509.DNSName), [HOME])
        self.assertEqual(self.server.csr.public_key(), serialization.load_pem_private_key(key, None).public_key())
        self.assertEqual(self.records, {})

    def test_what_the_server_refuses_is_said(self):
        with self.assertRaisesRegex(acme.AcmeError, "wrong TXT record"):
            acme.Client(acme.new_key(), self.server.base).certificate(HOME, lambda name, _value: self.publish(name, "wrong"))

    def test_maintenance(self):
        for status, raw in ((503, b"<html>busy"), (503, b'{"detail": "The service is down for maintenance"}'), (200, b"<html>")):
            resp = acme.requests.Response()
            resp.status_code, resp._content = status, raw
            with mock.patch.object(acme.requests.Session, "request", return_value=resp), \
                    self.assertRaisesRegex(acme.AcmeError, "maintenance" if b"detail" in raw else "HTTP %d" % status):
                acme.Client(acme.new_key())

    def test_no_connection(self):
        with self.assertRaisesRegex(acme.AcmeError, "cannot be reached"):
            acme.Client(acme.new_key(), "http://127.0.0.1:9/")


if __name__ == "__main__":
    unittest.main()
