"""Tests for app.streamprobe: which format differences would freeze a passthrough switch, and HLS parsing."""

import functools
import http.server
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

import requests

from app import streamprobe

H264 = {"video": "H.264 · 1920x1080 · 59.94 fps · 4.1 Mbps", "audio": "AAC-LC · 48 kHz stereo · 96 kbps"}


class FormatTest(unittest.TestCase):
    def test_bitrates_are_ignored(self):
        other = {"video": "H.264 · 1920x1080 · 59.94 fps · 3.2 Mbps", "audio": "AAC-LC · 48 kHz stereo · 128 kbps"}
        self.assertTrue(streamprobe.same(H264, other))

    def test_another_video_codec_differs(self):
        other = dict(H264, video="HEVC · 1920x1080 · 59.94 fps · 4.1 Mbps")
        self.assertFalse(streamprobe.same(H264, other))
        self.assertEqual(streamprobe.text(other), "HEVC · 1920x1080 · 59.94 fps, AAC-LC · 48 kHz stereo")

    def test_another_frame_rate_differs(self):
        self.assertFalse(streamprobe.same(H264, dict(H264, video="H.264 · 1920x1080 · 50 fps · 4.1 Mbps")))

    def test_another_resolution_differs(self):
        self.assertFalse(streamprobe.same(H264, dict(H264, video="H.264 · 1280x720 · 59.94 fps · 4.1 Mbps")))

    def test_another_audio_format_differs(self):
        for audio in ("HE-AAC · 48 kHz stereo · 96 kbps", "AAC-LC · 48 kHz 5.1 · 384 kbps",
                      "AAC-LC · 44.1 kHz stereo · 96 kbps", "Dolby Digital · 48 kHz 5.1 · 384 kbps", ""):
            with self.subTest(audio=audio):
                self.assertFalse(streamprobe.same(H264, dict(H264, audio=audio)))

    def test_missing_audio_on_the_other_stream_differs(self):
        self.assertFalse(streamprobe.same(H264, {"video": H264["video"]}))

    def test_a_field_the_sample_could_not_read_is_not_a_difference(self):
        # A short sample often lists the audio codec and no rate or layout: fmtprobe leaves out what it could not
        # read, and an unknown field must not refuse a switch the player would have survived.
        self.assertTrue(streamprobe.same(H264, dict(H264, audio="AAC-LC")))
        self.assertTrue(streamprobe.same(dict(H264, audio="AAC-LC"), H264))
        self.assertTrue(streamprobe.same(H264, dict(H264, video="H.264 · 1920x1080")))
        self.assertTrue(streamprobe.same(H264, dict(H264, video="H.264 · 59.94 fps")))    # no size in the middle
        self.assertFalse(streamprobe.same(H264, dict(H264, video="H.264 · 50 fps")))
        # A field both describe still decides, and a stream with no audio at all is still a loss of sound.
        self.assertFalse(streamprobe.same(H264, dict(H264, audio="HE-AAC")))
        self.assertFalse(streamprobe.same(H264, dict(H264, audio="AAC-LC · 44.1 kHz stereo")))
        self.assertFalse(streamprobe.same(H264, {"video": H264["video"]}))


class PlaylistTest(unittest.TestCase):
    MASTER = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=1280x720\nlow.m3u8\n"
              "#EXT-X-STREAM-INF:BANDWIDTH=4500000,RESOLUTION=1920x1080\nhigh.m3u8\n")
    MEDIA = "#EXTM3U\n#EXTINF:6.0,\na.ts\n#EXTINF:6.0,\nb.ts\n#EXTINF:6.0,\nc.ts\n"

    def test_master_playlist_picks_the_highest_bandwidth_variant(self):
        self.assertEqual(streamprobe._variant(self.MASTER), (4500000, "high.m3u8"))
        self.assertIsNone(streamprobe._variant(self.MEDIA))

    def test_media_playlist_segments_are_absolute(self):
        seg = streamprobe._segments(self.MEDIA, "http://panel/live/u/p/1/index.m3u8")
        self.assertEqual([u for _, u in seg], ["http://panel/live/u/p/1/a.ts", "http://panel/live/u/p/1/b.ts",
                                               "http://panel/live/u/p/1/c.ts"])

    def _describe(self, fmt, answers, url="http://panel/live/u/p/12345.ts"):
        got = {}
        calls = []

        def fake_get(session, url, proxies, deadline, limit):
            calls.append(url)
            body, final = answers.pop(0)
            return body, final

        def fake_probe(ff, data, dur, timeout=30):
            got["data"], got["dur"] = data, dur
            self.assertTrue(0 < timeout <= streamprobe.SAMPLE_SECONDS)     # ffprobe has what is left of the sample's time
            return {"video": "H.264 · 1920x1080 · 59.94 fps", "audio": "AAC-LC · 48 kHz stereo"}

        with mock.patch.object(streamprobe, "_get", fake_get), \
                mock.patch.object(streamprobe, "_ffmpeg", lambda: "ffmpeg"), \
                mock.patch("app.engine.fmtprobe.describe", fake_probe):
            out = streamprobe.describe(fmt, url, "")
        return out, got, calls

    def test_an_hls_stream_probes_the_newest_complete_segment(self):
        out, got, calls = self._describe("hls", [
            (self.MASTER.encode(), "http://panel/live/u/p/12345.m3u8"),
            (self.MEDIA.encode(), "http://panel/live/u/p/high/index.m3u8"),
            (b"segment-bytes", "http://panel/live/u/p/high/b.ts"),
        ])
        self.assertEqual(got["data"], b"segment-bytes")
        self.assertEqual(got["dur"], 6.0)
        self.assertEqual(calls[0], "http://panel/live/u/p/12345.m3u8")
        self.assertEqual(calls[-1], "http://panel/live/u/p/high/b.ts")
        self.assertIn("video", out)

    def test_a_provider_without_an_hls_form_is_probed_as_mpeg_ts(self):
        out, got, calls = self._describe("hls", [(b"\x47" * 188 * 9, "http://panel/live/u/p/12345.m3u8")])
        self.assertEqual(got["data"], b"\x47" * 188 * 9)
        self.assertEqual(len(calls), 1)
        self.assertIn("audio", out)

    def test_a_ts_stream_is_probed_through_its_own_address(self):
        out, got, calls = self._describe("ts", [(b"\x47" * 188 * 32, "http://panel/live/u/p/12345.ts")])
        self.assertEqual(got["data"], b"\x47" * 188 * 32)
        self.assertEqual(calls, ["http://panel/live/u/p/12345.ts"])
        self.assertIn("video", out)

    def test_a_playlist_without_segments_is_a_probe_error(self):
        with self.assertRaisesRegex(streamprobe.ProbeError, "no segments"):
            self._describe("hls", [(b"#EXTM3U\n#EXTINF:6.0,\n", "http://panel/live/u/p/s1.m3u8")])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class DeliversTest(unittest.TestCase):
    """delivers(): does a backup send video now? Real samples from ffmpeg, served over 127.0.0.1."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.dir)

        def ffmpeg(*args):
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=320x240:r=30", "-t", "4",
                            "-c:v", "mpeg2video", "-g", "15"] + list(args), cwd=cls.dir, check=True, timeout=60)
        hls = ["-f", "hls", "-hls_time", "1", "-hls_list_size", "0", "-hls_flags", "omit_endlist"]
        ffmpeg("-f", "mpegts", "a.ts")
        ffmpeg(*hls, "ts.m3u8")
        ffmpeg(*hls, "-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4", "mp4.m3u8")
        ffmpeg("-f", "hls", "-hls_time", "1", "-hls_list_size", "0", "-hls_flags", "omit_endlist+single_file", "single.m3u8")
        cls.write("k.key", b"0123456789abcdef")
        cls.write("k.info", ("k.key\n%s\n" % os.path.join(cls.dir, "k.key")).encode())
        ffmpeg(*hls, "-hls_key_info_file", "k.info", "aes.m3u8")
        with open(os.path.join(cls.dir, "ts.m3u8")) as f:
            clear = f.read()
        aes = cls.read("aes.m3u8").decode()
        cls.write("wrong.key", b"fedcba9876543210")
        for name in ("no", "wrong"):
            cls.write(name + "key.m3u8", re.sub(r'URI="[^"]*"', 'URI="%s.key"' % name, aes).encode())
        cls.write("noiv.m3u8", re.sub(r",IV=0x[0-9a-fA-F]+", "", aes).encode())
        cls.write("ended.m3u8", (clear + "#EXT-X-ENDLIST\n").encode())
        for name, key in (("sample.m3u8", 'METHOD=SAMPLE-AES,URI="k.key"'),
                          ("fairplay.m3u8", 'METHOD=AES-128,URI="skd://x",KEYFORMAT="com.apple.streamingkeydelivery"')):
            cls.write(name, clear.replace("#EXTINF", "#EXT-X-KEY:%s\n#EXTINF" % key, 1).encode())
        cls.write("tables.ts", cls.read("a.ts")[:188 * 3])
        cls.write("empty.m4s", b"")
        cls.write("junk.m4s", b"\x00" * 4000)
        for name in ("empty", "junk"):      # a good init segment alone already states the picture size
            cls.write(name + ".m3u8", ('#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:1,\n%s.m4s\n' % name).encode())
        # As hlsloop judges DRM: the whole playlist, not the newest segment (a clear ad in a DRM channel).
        drm = '#EXT-X-KEY:METHOD=SAMPLE-AES,URI="k.key"\n'
        seg = "#EXTINF:1,\n" + [line for line in clear.splitlines() if line.endswith(".ts")][0] + "\n"
        cls.write("ad.m3u8", ("#EXTM3U\n" + drm + seg * 3 + "#EXT-X-KEY:METHOD=NONE\n" + seg).encode())
        cls.write("stretch.m3u8", ("#EXTM3U\n" + seg * 3 + drm + seg).encode())

        class Handler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                name = self.path.lstrip("/")
                if name == "single.ts":
                    cls.ranges.append(self.headers.get("Range"))
                    first, last = map(int, cls.ranges[-1][6:].split("-"))
                    self.send_response(206)
                    self.end_headers()
                    self.wfile.write(cls.read(name)[first:last + 1])
                    return
                if name == "gone.ts":
                    self.send_response(302)
                    self.send_header("Location", "/black.ts")
                    self.end_headers()
                    return
                if name in ("stall.ts", "tuning.m3u8", "cut.m3u8", "cut.ts"):
                    self.send_response(200)
                    if name == "cut.ts":
                        self.send_header("Content-Length", "4096")
                    self.end_headers()
                if name == "stall.ts":
                    time.sleep(8)
                elif name == "tuning.m3u8":        # a bridge still tuning: no segment at first
                    cls.asked += 1
                    self.wfile.write(cls.read("ts.m3u8") if cls.asked > 1 else b"#EXTM3U\n#EXT-X-TARGETDURATION:1\n")
                elif name == "cut.m3u8":
                    self.wfile.write(b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="k.key"\n#EXTINF:4,\ncut.ts\n')
                elif name == "cut.ts":
                    self.wfile.write(b"x" * 1600)  # the connection ends before the segment does
                else:
                    super().do_GET()

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=cls.dir))
        server.daemon_threads, server.block_on_close = True, False
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        shutil.copy(os.path.join(cls.dir, "a.ts"), os.path.join(cls.dir, "black.ts"))
        cls.base = "http://127.0.0.1:%d/" % server.server_port

    @classmethod
    def write(cls, name, data):
        with open(os.path.join(cls.dir, name), "wb") as f:
            f.write(data)

    @classmethod
    def read(cls, name):
        with open(os.path.join(cls.dir, name), "rb") as f:
            return f.read()

    def setUp(self):
        type(self).asked, type(self).ranges = 0, []

    def test_video_in_every_form_the_engine_plays(self):
        for fmt, name in (("ts", "a.ts"), ("hls", "ts.m3u8"), ("hls", "mp4.m3u8"), ("hls", "aes.m3u8"), ("hls", "noiv.m3u8"),
                          ("hls", "tuning.m3u8"), ("hls", "stretch.m3u8")):
            with self.subTest(name=name, fmt=fmt):
                self.assertTrue(streamprobe.delivers(fmt, self.base + name))

    def test_the_iv_is_the_playlists_or_the_segments_number(self):
        text = ('#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:41\n#EXT-X-KEY:METHOD=AES-128,URI="k"\n#EXTINF:1,\na.ts\n#EXTINF:1,\nb.ts\n'
                '#EXT-X-KEY:METHOD=AES-128,URI="k",IV=0xAB\n#EXTINF:1,\nc.ts\n')
        self.assertEqual([k[2:] for _i, _u, k, _s in streamprobe._keyed(text, "http://h/p.m3u8")],
                         [("http://h/k", n.to_bytes(16, "big")) for n in (41, 42, 0xAB)])

    def test_a_segment_that_is_part_of_a_file_is_asked_for_by_its_range(self):
        self.assertTrue(streamprobe.delivers("hls", self.base + "single.m3u8"))
        size, at = [line[17:].split("@") for line in self.read("single.m3u8").decode().splitlines()
                    if line.startswith("#EXT-X-BYTERANGE:")][-1]
        self.assertEqual(type(self).ranges, ["bytes=%s-%d" % (at, int(at) + int(size) - 1)])
        text = "#EXTM3U\n#EXT-X-BYTERANGE:10@5\n#EXTINF:1,\na.ts\n#EXT-X-BYTERANGE:7\n#EXTINF:1,\na.ts\n#EXTINF:1,\nb.ts\n"
        self.assertEqual([s for *_x, s in streamprobe._keyed(text, "http://h/p.m3u8")], [(10, 5), (7, 15), None])

    def test_a_key_line_of_the_same_format_replaces_the_one_before_it(self):
        text = '#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="k"\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI="k"%s\n#EXTINF:1,\na.ts\n'
        for form, method in (("", "SAMPLE-AES"), (',KEYFORMAT="identity"', "SAMPLE-AES"),
                             (',KEYFORMAT="com.apple.streamingkeydelivery"', "AES-128")):
            self.assertEqual(streamprobe._keyed(text % form, "http://h/p.m3u8")[0][2][0], method, form)

    def test_no_video(self):
        for fmt, name, why in (("hls", "ended.m3u8", "offline placeholder"), ("ts", "gone.ts", "offline placeholder"),
                               ("hls", "sample.m3u8", "license"), ("hls", "fairplay.m3u8", "license"),
                               ("ts", "tables.ts", "no video|no picture"), ("ts", "no.ts", "HTTP 404"),
                               ("hls", "cut.m3u8", ""), ("hls", "empty.m3u8", "no media"),
                               ("hls", "junk.m3u8", "no media"), ("hls", "nokey.m3u8", "HTTP 404"),
                               ("hls", "wrongkey.m3u8", "could not be read|no video|no picture"), ("hls", "ad.m3u8", "license"),
                               ("hls", "a.ts", "not a playlist")):     # the HLS engine cannot play a raw stream
            with self.subTest(name=name):
                with self.assertRaisesRegex(streamprobe.ProbeError, why):
                    streamprobe.delivers(fmt, self.base + name)

    def test_the_whole_check_is_bounded(self):
        started = time.monotonic()
        with mock.patch.object(streamprobe, "CHECK_FETCH", 1.0), mock.patch.object(streamprobe, "CHECK_SECONDS", 2.0):
            with self.assertRaises(streamprobe.ProbeError):
                streamprobe.delivers("ts", self.base + "stall.ts")
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual((streamprobe.CHECK_FETCH, streamprobe.CHECK_SECONDS), (6.0, 10.0))
        seen = []
        with mock.patch("app.engine.fmtprobe.describe",
                        lambda ff, data, dur, timeout=30: seen.append(timeout) or {"video": "H.264 · 1x1"}):
            streamprobe.delivers("ts", self.base + "a.ts")
        self.assertTrue(0 < seen[0] <= 10.0)


class ErrorTextTest(unittest.TestCase):
    def test_an_error_is_never_cut(self):
        # Cut at 160 characters, an address lost the end of its login and the hub's masking no longer matched it.
        long = "x" * 150 + " http://panel/live/user/secretpassword/1.ts"
        self.assertEqual(streamprobe._short(OSError(long)), long)


class SlowSourceTest(unittest.TestCase):
    def test_a_trickling_source_cannot_hold_the_probe_past_its_deadline(self):
        # One byte at a time, slower than the deadline allows: read1 hands back what has arrived, so the bound is
        # the clock and not a 64 KiB chunk (the Switch button is waiting on this, holding the line it took).
        class Raw:
            def __init__(self):
                self.eof = False

            def read1(self, size, decode_content=False):
                time.sleep(0.02)
                return b"x"

        class Resp:
            status_code = 200
            url = "http://panel/live/u/p/1.ts"
            raw = Raw()

            def close(self):
                self.closed = True

        class Session:
            def __init__(self):
                self.resp = Resp()

            def get(self, *a, **kw):
                return self.resp

        started = time.monotonic()
        data, final = streamprobe._get(Session(), "http://panel/live/u/p/1.ts", None,
                                       started + 0.15, 64 * 1024 * 1024)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertLess(len(data), 64 * 1024, "it stopped at the deadline, not after a whole chunk")
        self.assertEqual(final, Resp.url)

    def test_a_trickled_gzip_answer_cannot_hold_the_probe_past_its_deadline(self):
        # A real server that answers gzip regardless and trickles a gzip header that never ends: decoding it made
        # read1 read again and again for decoded bytes, each read inside the read timeout, with no end.
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Encoding", "gzip")
                self.end_headers()
                try:
                    self.wfile.write(b"\x1f\x8b\x08\x08\x00\x00\x00\x00\x00\x03")   # FNAME set: a name follows
                    for _ in range(100):
                        self.wfile.write(b"a")
                        self.wfile.flush()
                        time.sleep(0.05)
                except OSError:
                    pass

            def log_message(self, *a):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        started = time.monotonic()
        data, _final = streamprobe._get(requests.Session(), "http://127.0.0.1:%d/x" % server.server_port, None,
                                        started + 0.3, 64 * 1024)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertTrue(data.startswith(b"\x1f\x8b"), "the bytes come back as sent")


if __name__ == "__main__":
    unittest.main()
