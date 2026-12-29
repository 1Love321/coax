"""Channel logos from coax's own copy: the real HTTP server against a fake logo host. Nothing leaves 127.0.0.1."""
import json
import os
import shutil
import struct
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock
from urllib.parse import quote

from app import cleanup
from app import guide
from app import logos
from tests.test_server_api import ApiTestCase

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 100


class Host:
    def __init__(self):
        host = self
        self.hits, self.body = [], PNG

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                host.hits.append(self.path)
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/unknown")
                    self.end_headers()
                    return
                self.send_response(200 if host.body else 500)
                self.send_header("Content-Type", "application/octet-stream")   # as many logo hosts say
                self.send_header("Content-Length", str(len(host.body)))
                self.end_headers()
                self.wfile.write(host.body)

            def log_message(self, *a):
                pass
        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Logos(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.host = Host()
        self.addCleanup(self.host.close)
        patch = mock.patch.object(guide, "CACHE_DIR", os.path.join(self.dir, "cache"))
        patch.start()
        self.addCleanup(patch.stop)
        logos._given.clear()
        logos._failed.clear()
        self.logo = self.host.url + "/one.png?a=1&b=2"
        self.store.update(lambda cfg: cfg["channels"].append(
            {"id": 901, "name": "Raccoon Network HD", "number": "901", "logo": self.logo, "streams": []}))

    def get(self, url):
        return self.request("GET", "/logo?u=" + quote(url, safe=""))

    def test_a_channel_logo_is_fetched_once_and_kept(self):
        status, body, res = self.get(self.logo)
        self.assertEqual((status, body, res.getheader("Content-Type")), (200, PNG, "image/png"))
        self.assertIn("max-age=604800", res.getheader("Cache-Control"))
        self.host.body = b""                       # the host is gone: coax's copy answers, a restart included
        logos._failed.clear()
        self.assertEqual(self.get(self.logo)[:2], (200, PNG))
        self.assertEqual(self.host.hits, ["/one.png?a=1&b=2"])

    def test_concurrent_requests_share_one_download(self):
        cfg = self.store.get()
        start = threading.Barrier(6)

        def read(_):
            start.wait(timeout=5)
            return logos.get(cfg, self.logo)
        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(list(pool.map(read, range(6))), [("image/png", PNG, logos.RENEW)] * 6)
        self.assertEqual(len(self.host.hits), 1)

    def test_a_failed_write_cleans_up_and_waits_before_retrying(self):
        cfg = self.store.get()
        with mock.patch.object(logos.os, "replace", side_effect=OSError("full")):
            self.assertEqual(logos.get(cfg, self.logo), ("image/png", PNG, logos.RETRY))
        self.assertIsNone(logos.get(cfg, self.logo))
        self.assertEqual(len(self.host.hits), 1)
        self.assertEqual(os.listdir(os.path.dirname(logos._path(self.logo))), [])

    def test_a_slow_host_is_stopped_between_short_reads(self):
        with mock.patch("requests.get") as fetch, mock.patch.object(logos, "time") as clock:
            resp = fetch.return_value.__enter__.return_value
            resp.status_code = 200
            resp.raw.read1.side_effect = [PNG, b"x", b""]
            clock.monotonic.side_effect = [0, 4, 16]
            self.assertIsNone(logos._fetch(self.logo))
            self.assertEqual(resp.raw.read1.call_count, 2)

    def test_an_oversized_image_is_not_kept(self):
        self.host.body = PNG + bytes(logos.MAX)
        self.assertEqual(self.get(self.logo)[0], 302)
        self.assertFalse(os.path.exists(logos._path(self.logo)))

    def test_a_redirect_is_left_to_the_player(self):
        url = self.host.url + "/redirect"
        logos.note(url)
        status, _, res = self.get(url)
        self.assertEqual((status, res.getheader("Location")), (302, url))
        self.assertEqual(self.host.hits, ["/redirect"])

    def test_only_a_known_logo_is_fetched(self):
        self.store.update(lambda cfg: cfg["channels"].append(
            {"id": 902, "name": "Empty", "number": "902", "logo": "", "streams": []}))
        self.assertEqual(self.get(self.host.url + "/other.png")[0], 404)
        self.assertEqual(self.get("file:///etc/passwd")[0], 404)
        self.assertEqual(self.request("GET", "/logo")[0], 404)
        self.assertEqual(self.host.hits, [])
        mine = logos.link("http://coax:7780/", self.host.url + "/game.png")     # one coax gave out itself
        self.assertEqual(mine, "http://coax:7780/logo?u=" + quote(self.host.url + "/game.png", safe=""))
        self.assertEqual(self.get(self.host.url + "/game.png")[0], 200)
        self.assertEqual(logos.link("http://coax:7780", ""), "")

    def test_what_is_no_picture_is_refused_and_not_asked_for_again_at_once(self):
        self.host.body = b"<svg onload=alert(1)>"       # never served by coax: the player is sent to where it is
        for _ in range(2):
            status, body, res = self.get(self.logo)
            self.assertEqual((status, body, res.getheader("Location")), (302, b"", self.logo))
        self.assertEqual(len(self.host.hits), 1)
        self.assertEqual(self.get(self.host.url + "/unknown.svg")[0], 404)       # and nobody is sent to an address coax does not know

    def wait_for_renewal(self):
        end = time.monotonic() + 5
        while self.logo in logos._renewing and time.monotonic() < end:
            time.sleep(.01)
        self.assertNotIn(self.logo, logos._renewing)

    def test_a_busy_encoder_returns_the_plain_copy_with_a_short_lifetime(self):
        with logos._marking:
            self.assertEqual(logos.get(self.store.get(), self.logo, rewind=True), ("image/png", PNG, logos.RETRY))

    def test_plain_copy_does_not_wait_for_a_mark(self):
        cfg = self.store.get()
        plain = logos.get(cfg, self.logo)
        started, finish = threading.Event(), threading.Event()

        def hold(*args):
            started.set()
            finish.wait(5)
        with mock.patch.object(logos, "_badged", side_effect=hold), ThreadPoolExecutor(2) as pool:
            pool.submit(logos.get, cfg, self.logo, rewind=True)
            try:
                self.assertTrue(started.wait(2))
                self.assertEqual(pool.submit(logos.get, cfg, self.logo).result(2), plain)
            finally:
                finish.set()

    def test_a_week_old_logo_is_renewed_and_kept_when_that_fails(self):
        cfg = self.store.get()
        self.assertEqual(logos.get(cfg, self.logo), ("image/png", PNG, logos.RENEW))
        gif = b"GIF89a" + b"y" * 50
        self.host.body = gif
        later = time.time() + logos.RENEW + 1
        started, finish = threading.Event(), threading.Event()

        def hold(url):
            started.set()
            finish.wait(5)
            return gif
        with mock.patch.object(logos, "_fetch", side_effect=hold) as fetch:
            try:
                for _ in range(2):
                    self.assertEqual(logos.get(cfg, self.logo, now=later), ("image/png", PNG, logos.RETRY))
                    self.assertTrue(started.wait(2))
                fetch.assert_called_once_with(self.logo)
            finally:
                finish.set()
                self.wait_for_renewal()
        self.assertEqual(logos.get(cfg, self.logo), ("image/gif", gif, logos.RENEW))
        os.utime(logos._path(self.logo), (0, 0))
        self.host.body = b""
        self.assertEqual(logos.get(cfg, self.logo), ("image/gif", gif, logos.RETRY))
        self.wait_for_renewal()
        self.assertGreater(os.path.getmtime(logos._path(self.logo)), time.time() - 60)     # in use: the cleanup leaves it

    def test_cleanup_removes_a_logo_not_renewed_for_a_month(self):
        cfg = self.store.get()
        logos.get(cfg, self.logo)
        path = logos._path(self.logo)
        data_dir = os.path.dirname(os.path.dirname(os.path.dirname(path)))
        cleanup.run(cfg, data_dir, tmp_dir=os.path.dirname(path))
        self.assertTrue(os.path.exists(path))
        cleanup.run(cfg, data_dir, tmp_dir=os.path.dirname(path), now=time.time() + 31 * 86400)
        self.assertFalse(os.path.exists(path))

    def test_a_channel_without_a_logo_has_its_gracenote_stations(self):
        station = self.host.url + "/station.png"
        index = os.path.join(self.dir, "cache", "gracenote-index-USA94112.json")
        os.makedirs(os.path.dirname(index), exist_ok=True)
        with open(index, "w") as f:
            json.dump({"stations": {"10760": {"station_id": "10760", "call_sign": "KTVU", "name": "KTVU", "logo": station},
                                    "10600": {"station_id": "10600", "call_sign": "KNTV", "name": "KNTV", "logo": ""}}}, f)
        ch = {"id": 902, "name": "KTVU-HD", "number": "902", "logo": "", "streams": [],
              "guide": {"mode": "gracenote", "station_id": "10760"}}
        self.store.update(lambda c: (c["channels"].append(dict(ch)),
                                     c.setdefault("gracenote", {}).__setitem__("regions", [{"country": "USA", "postal": "94112"}])))
        plain = dict(self.store.get(), gracenote={})
        cfg = self.store.get()
        self.assertEqual(logos.of(cfg, ch), station)
        from app.guide import gracenote
        with mock.patch.dict("sys.modules", {"app.guide.gracenote": gracenote}):
            rows = {r["id"]: r for r in self.request("GET", "/api/channels")[1]["channels"]}
        self.assertEqual(rows[902]["station_logo"], station)
        self.assertFalse(rows[902]["logo"])
        self.assertNotIn("station_logo", rows[901])
        def save(**body):
            status, row, _ = self.request("PUT", "/api/channels/902", body)
            self.assertEqual(status, 200, row)
            return row
        self.assertFalse(save(logo=self.logo).get("station_logo"))
        self.assertEqual(save(logo="")["station_logo"], station)
        self.assertFalse(save(guide=dict(ch["guide"], station_id="10600"))["station_logo"])
        self.assertEqual(save(guide=ch["guide"])["station_logo"], station)
        self.assertNotIn("station_logo", self.store.get()["channels"][-1])
        self.assertEqual(self.get(station)[0], 200)                                 # and coax keeps a copy of it
        self.assertEqual(logos.of(cfg, dict(ch, logo=self.logo)), self.logo)        # its own logo wins
        self.assertEqual(logos.of(cfg, dict(ch, guide={"mode": "xmltv", "station_id": "10760"})), "")
        self.assertEqual(logos.of(cfg, dict(ch, guide={"mode": "gracenote", "station_id": "10600"})), "")
        self.assertEqual(logos.of(cfg, dict(ch, guide={"mode": "gracenote", "station_id": "1"})), "")
        self.assertEqual(logos.of(plain, ch), "")                                   # no region, no index
        other = self.host.url + "/other-station.png"                                # after a restart: known from the config
        with open(index, "w") as f:
            json.dump({"stations": {"10760": {"station_id": "10760", "call_sign": "KTVU", "name": "KTVU", "logo": other}}}, f)
        logos._given.clear()
        self.assertEqual(logos.get(cfg, other), ("image/png", PNG, logos.RENEW))
        self.assertIsNone(logos.get(cfg, self.host.url + "/nobody.png"))
        self.assertEqual(logos.note(self.host.url + "/dvr.png"), self.host.url + "/dvr.png")
        self.assertEqual(logos.get(cfg, self.host.url + "/dvr.png"), ("image/png", PNG, logos.RENEW))

    def test_the_logo_of_a_channel_that_rewinds_has_another_address(self):
        plain, marked = logos.link("http://coax:7780", self.logo), logos.link("http://coax:7780", self.logo, rewind=True)
        self.assertEqual(marked, plain + "&b=rewind")

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is not installed")
    def test_the_rewind_mark_is_put_on_once_and_the_plain_logo_stays(self):
        with open(logos.BADGE, "rb") as f:
            self.host.body = real = f.read()               # a picture ffmpeg can read: 96 by 96
        status, body, res = self.request("GET", "/logo?u=%s&b=rewind" % quote(self.logo, safe=""))
        self.assertEqual((status, res.getheader("Content-Type"), body[:8]), (200, "image/png", PNG[:8]))
        self.assertEqual(struct.unpack(">II", body[16:24]), (360, 270))             # the frame the mark sits in
        self.assertEqual(self.get(self.logo)[:2], (200, real))
        with mock.patch.object(logos.subprocess, "run", side_effect=AssertionError("made again")):
            self.assertEqual(self.request("GET", "/logo?u=%s&b=rewind" % quote(self.logo, safe=""))[1], body)
        self.assertEqual(len(self.host.hits), 1)

    def test_a_logo_the_mark_cannot_be_put_on_is_given_plain(self):
        run = logos.subprocess.run
        with mock.patch.object(logos.subprocess, "run", side_effect=run) as ran:
            for _ in range(2):      # no real picture: ffmpeg is asked once, not at every request
                status, body, _res = self.request("GET", "/logo?u=%s&b=rewind" % quote(self.logo, safe=""))
                self.assertEqual((status, body), (200, PNG))
                self.assertIn("max-age=600", _res.getheader("Cache-Control"))
        self.assertEqual(ran.call_count, 1)
