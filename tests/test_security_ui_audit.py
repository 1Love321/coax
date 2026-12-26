"""The security and UI audit: cross-site requests to the web API, fetches that must stay on the public internet, and
the Stop button's page behavior."""

import datetime
import http.client
import json
import os
import re
import shutil
import socket
import ssl
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import requests
import urllib3
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app import netguard
from tests import test_server_api as apitests
from tests import test_ui_pages as uitests

WEB = os.path.join(os.path.dirname(__file__), "..", "app", "web")


class CrossSiteTest(apitests.ApiTestCase):
    SAVE = {"server": {"base_url": "http://10.0.0.2:7780"}}

    def own(self):
        return "http://127.0.0.1:%d" % self.port

    def test_another_site_cannot_change_anything(self):
        before = self.store.get()["server"]["base_url"]
        for headers in ({"Origin": "http://evil.example"}, {"Origin": "null"},
                        {"Origin": "http://127.0.0.1:1"},   # the same host, another port: another origin
                        {"Origin": self.own(), "Sec-Fetch-Site": "cross-site"},
                        {"Sec-Fetch-Site": "same-site"}):
            for method, path, body in (("PUT", "/api/config", self.SAVE), ("POST", "/api/providers/p1/refresh", None),
                                       ("DELETE", "/api/providers/p1", None)):
                self.assertEqual(self.request(method, path, body, headers=headers)[0], 403, (headers, path))
        self.assertEqual(self.store.get()["server"]["base_url"], before)

    def test_coax_own_page_and_other_clients_can(self):
        for headers in ({"Origin": self.own()}, {"Origin": self.own().upper().replace("HTTP", "http")},
                        {"Sec-Fetch-Site": "same-origin"}, {"Sec-Fetch-Site": "none"}, {}):
            self.assertEqual(self.request("PUT", "/api/config", self.SAVE, headers=headers)[0], 200, headers)
        # Behind a proxy that changes the Host: the browser's own word, or the Base URL.
        self.assertEqual(self.request("PUT", "/api/config", self.SAVE, headers={
            "Origin": "https://coax.example", "Sec-Fetch-Site": "same-origin"})[0], 200)
        self.assertEqual(self.request("PUT", "/api/config", self.SAVE, headers={"Origin": "http://10.0.0.2:7780"})[0], 200)

    def test_a_body_must_be_json(self):
        for kind in ("application/x-www-form-urlencoded", "text/plain", "multipart/form-data; boundary=x"):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            conn.request("PUT", "/api/config", body=json.dumps(self.SAVE), headers={"Content-Type": kind})
            self.assertEqual(conn.getresponse().status, 415, kind)
            conn.close()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("PUT", "/api/config", body=json.dumps(self.SAVE),
                     headers={"Content-Type": "application/json; charset=utf-8"})
        self.assertEqual(conn.getresponse().status, 200)
        conn.close()
        # The page sends no body and no type for an action with nothing to say: still fine.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/api/status/stop")
        self.assertEqual(conn.getresponse().status, 400)   # reached the route: type is missing
        conn.close()

class PublicAddressTest(unittest.TestCase):
    def test_only_public_addresses_count(self):
        for text in ("100.64.1.1", "100.100.100.100", "198.18.0.1", "192.0.0.1", "127.0.0.1", "10.0.0.1", "169.254.1.1",
                     "224.0.0.1", "240.0.0.1", "0.0.0.0", "::1", "::", "fe80::1%eth0", "fc00::1", "ff02::1",
                     "::ffff:127.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::", "2001:0:4136:e378::1"):
            self.assertFalse(netguard._public_ip(text), text)
        for text in ("8.8.8.8", "2606:4700:4700::1111"):
            self.assertTrue(netguard._public_ip(text), text)

    def test_one_private_answer_refuses_the_name(self):
        with mock.patch.object(socket, "getaddrinfo", return_value=[
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("100.64.1.1", 0))]):
            self.assertEqual(netguard._public_addresses("art.example"), [])
            self.assertTrue(netguard._local_host("http://art.example/x.jpg"))


class Internal(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.hits += 1
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", "6")
        self.end_headers()
        self.wfile.write(b"SECRET")

    def log_message(self, *args):
        pass


class GuardedFetchTest(unittest.TestCase):
    """netguard's requests adapter: what the DRM relay and recordings fetch with."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.http = requests.Session()
        self.http.trust_env = False
        self.http.mount("http://", netguard._PublicAdapter())
        self.http.mount("https://", netguard._PublicAdapter())
        self.addCleanup(self.http.close)
        self.real = socket.getaddrinfo

    def fetch(self, url, **kwargs):
        return self.http.get(url, timeout=5, **kwargs)

    def resolver(self, *answers):
        """art.example answers these addresses in turn (the last one stays); real lookups go on for the rest."""
        left = list(answers)

        def lookup(host, port, *args, **kwargs):
            if host != "art.example":
                return self.real(host, port, *args, **kwargs)
            address = left.pop(0) if len(left) > 1 else left[0]
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port or 0))]
        return lookup

    def test_a_name_that_rebinds_after_the_check_never_reaches_this_network(self):
        internal = HTTPServer(("127.0.0.1", 0), Internal)
        internal.hits = 0
        thread = threading.Thread(target=internal.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(internal.server_close)
        self.addCleanup(internal.shutdown)
        url = "http://art.example:%d/x.png" % internal.server_address[1]
        with mock.patch.object(socket, "getaddrinfo", self.resolver("8.8.8.8", "127.0.0.1")):
            with self.assertRaises(requests.ConnectionError):
                self.fetch(url)
        self.assertEqual(internal.hits, 0)

    def test_it_connects_to_the_address_it_checked(self):
        asked = []

        def connect(address, *args, **kwargs):
            asked.append(address)
            raise OSError("no route")
        with mock.patch.object(socket, "getaddrinfo", self.resolver("8.8.8.8", "8.8.4.4")), \
                mock.patch.object(urllib3.util.connection, "create_connection", connect):
            with self.assertRaises(requests.ConnectionError):
                self.fetch("http://art.example/x.png")
        self.assertEqual(len(asked), 1)
        self.assertIn(asked[0][0], ("8.8.8.8", "8.8.4.4"))   # a literal address, never the name again

    def test_the_certificate_is_still_checked_against_the_name(self):
        key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "art.example")])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=1))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("art.example")]), critical=False)
                .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                .sign(key, hashes.SHA256()))
        pem = os.path.join(self.root, "art.pem")
        with open(pem, "wb") as handle:
            handle.write(cert.public_bytes(serialization.Encoding.PEM))
            handle.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
        server = HTTPServer(("127.0.0.1", 0), Internal)
        server.hits = 0
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(pem)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        with mock.patch.object(netguard, "_public_addresses", lambda host: ["127.0.0.1"]):
            body = self.fetch("https://art.example:%d/x.png" % port, verify=pem).content   # the name, at the pinned address
            self.assertEqual(body, b"SECRET")
            with self.assertRaises(requests.ConnectionError):
                self.fetch("https://other.example:%d/x.png" % port, verify=pem)
        self.assertEqual(server.hits, 1)

def web(name):
    with open(os.path.join(WEB, name), encoding="utf-8") as handle:
        return handle.read()


@unittest.skipUnless(uitests.NODE, "node is not installed")
class PageTest(unittest.TestCase):
    def test_the_hidden_attribute_beats_a_class_that_sets_display(self):
        self.assertRegex(web("app.css"), r"(?m)^\[hidden\]\s*\{\s*display:\s*none\s*!important;\s*\}")

    STOP = """
const toasts = [], errors = [];
const make = () => ({ disabled: false, dataset: { stop: "channel", ch: "7", inst: "0", n: "Film" } });
let shown = [make()], polls = 0;
const root = {};
const $$ = () => shown;
const toast = (title) => toasts.push(title);
const toastError = (title) => errors.push(title);
const poll = () => { polls += 1; };
const old = shown[0];
const confirmDialog = async () => { shown = [make()]; return true; };   // a poll replaced the card under the dialog
"""

    def stop(self, answer):
        source = uitests.source("status.js")
        fns = re.search(r"^function sameStop\(b\) \{.*?^}\n", source, re.S | re.M).group(0) + \
            re.search(r"^async function onStop\(b\) \{.*?^}\n", source, re.S | re.M).group(0)
        return uitests.run(self.STOP + "const api = { stopStream: %s };" % answer + fns + """
onStop(old).then(() => console.log(JSON.stringify(
  { now: shown[0].disabled, old: old.disabled, toasts, errors, polls })));""")

    def test_stop_acts_on_the_button_shown_after_a_poll(self):
        got = self.stop("async () => ({ ok: true })")
        self.assertTrue(got["now"])
        self.assertEqual(got["toasts"], ["Stream stopped"])

    def test_a_failed_stop_enables_the_button_shown_now(self):
        got = self.stop("async () => { shown[0].disabled = true; throw new Error('no'); }")
        self.assertFalse(got["now"])
        self.assertEqual(got["errors"], ["Could not stop the stream"])

    def test_stop_says_when_nothing_was_playing(self):
        got = self.stop("async () => ({ ok: false, text: 'Nothing was playing.' })")
        self.assertEqual(got["toasts"], ["Nothing to stop"])


if __name__ == "__main__":
    unittest.main()
