"""Streams in a format many players cannot decode are transcoded from their start, with Transcode off."""
import http.server
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from app import hub as hubmod
from app import screen
from tests.fixtures.hub.support import channel, config, provider

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "engine"))
import unusual  # noqa: E402

# An engine resumes from a file named after its channel, in /tmp for every test run on this machine.
CHANNELS = itertools.count(os.getpid() * 1000)


def table(*streams, pad=0):
    """A PAT and a PMT with these (stream type, descriptors), in packets."""
    def packets(pid, sec):
        sec = b"\0" + sec
        out = b""
        for n, i in enumerate(range(0, len(sec), 184)):
            out += bytes([0x47, (0 if n else 0x40) | pid >> 8, pid & 255, 0x10 | n]) + sec[i:i + 184].ljust(184, b"\xff")
        return out

    def section(tid, body):
        sec = bytes([tid, 0xB0 | (len(body) + 4) >> 8, (len(body) + 4) & 255]) + body
        return sec + unusual.aslots._crc(sec).to_bytes(4, "big")
    info = b"\x80" + bytes([pad]) + b"\0" * pad if pad else b""
    body = b"\0\1\xc1\0\0\xe1\0" + bytes([0xF0, len(info)]) + info
    for n, (st, desc) in enumerate(streams):
        body += bytes([st, 0xE1, n + 1, 0xF0, len(desc)]) + desc
    return packets(0, section(0, b"\0\1\xc1\0\0\0\1\xf0\0")) + packets(0x1000, section(2, body))


class LookTests(unittest.TestCase):
    def test_tables(self):
        dts, h264, aac = (0x82, b""), (0x1B, b""), (0x0F, b"")
        for streams, what in (([h264, aac], ""), ([(0x02, b""), (0x81, b"")], ""), ([(0x24, b""), (0x87, b"")], ""),
                              ([h264, dts], "DTS sound"), ([h264, dts, aac], ""), ([h264, (0x11, b"")], "LATM sound"),
                              ([h264, (6, b"\x7b\1\0")], "DTS sound"), ([(0xEA, b""), aac], "VC-1 video"),
                              ([(6, b"\5\4AV01"), dts], "AV1"), ([h264, (6, b"\x56\1\0")], ""), ([h264], "")):
            self.assertEqual(unusual.Look().see(table(*streams)), what, streams)

    def test_a_table_over_two_packets_and_in_pieces(self):
        data = b"G\x1f\xff\x10" + b"\xff" * 184 + table((0x1B, b""), (0x82, b""), pad=180)
        look = unusual.Look()
        self.assertEqual([look.see(data[i:i + 188]) for i in range(0, len(data), 188)], [None, None, None, "DTS sound"])

    def test_an_ac4_track(self):
        h264, aac = (0x1B, b""), (0x0F, b"")
        for track, found in (((6, b"\5\4AC-4"), True), ((6, b"\x52\1\0\x7f\2\x15\0"), True), ((6, b"\5\4AC-3"), False),
                             ((6, b"\x7f\2\x06\0"), False), ((6, b"\x7f"), False)):
            look = unusual.Look()
            self.assertEqual((look.see(table(h264, track, aac)), look.ac4), ("", found), track)

    def test_mp4(self):
        self.assertEqual(unusual.Look().see(b"\0\0\0\x18ftypiso6" + b"\0" * 600 + b"stsd\0\0vp09\0stsd\0mp4a"), "VP9 video")
        self.assertEqual(unusual.Look().see(b"\0\0\0\x18ftypiso6" + b"\0" * 600 + b"stsd\0\0av01\0stsd\0dtsc"), "AV1")
        self.assertEqual(unusual.Look().see(b"\0\0\0\x18ftypiso6" + b"\0" * 600 + b"stsd\0\0avc1\0stsd\0mp4a"), "")

    def test_the_init_segment_decides_not_a_media_one(self):
        look = unusual.Look()
        self.assertIsNone(look.see(b"\0\0\0\x18styp" + b"\0" * 900))
        self.assertEqual(look.see(b"\0\0\0\x18ftypiso6" + b"\0" * 600 + b"stsd\0\0vp09"), "VP9 video")

    def test_a_damaged_table_is_passed_over(self):
        good = table((0x1B, b""), (0x82, b""))
        for at, value in ((188 + 7, 4), (188 + 18, 0x0F), (188 + 23, 0x0F)):     # its length, a pid, the sound's type
            bad = bytearray(good)
            bad[at] = value
            look = unusual.Look()
            self.assertIsNone(look.see(bytes(bad)), at)
            self.assertEqual(look.see(good), "DTS sound", at)


class RestartTests(unittest.TestCase):
    def env(self, route, **was):
        with mock.patch.dict(os.environ, was), mock.patch("os.execve") as run:
            unusual.restart("DTS sound", "1080p60", lambda m: None, [], {"a", "b"}, route)
        return run.call_args[0][2]

    def test_it_keeps_the_route_and_the_stream_playing(self):
        env = self.env("127.0.0.1:1", COAX_PROXY="", COAX_ADAPT="1080p60", COAX_NEWSTREAM="1", COAX_OUT_END="5")
        self.assertEqual((env["COAX_PROXY"], env["COAX_TRANSCODE"], env["COAX_RESTART"], env["COAX_OUT_END"]),
                         ("127.0.0.1:1", "1080p60", "1", "5"))
        self.assertEqual(sorted(env["COAX_AV1"].split("\n")), ["a", "b"])
        self.assertFalse({"COAX_ADAPT", "COAX_NEWSTREAM"} & set(env))
        self.assertNotIn("COAX_PROXY", self.env("", COAX_PROXY="127.0.0.1:1"))
        self.assertEqual(self.env(None, COAX_PROXY="127.0.0.1:1")["COAX_PROXY"], "127.0.0.1:1")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class EngineTests(unittest.TestCase):
    """The real hub and engines on a local feed, without the message on screen: once it shows, a tune only gets it."""

    def setUp(self):
        for name in ("SCREEN_AFTER", "SCREEN_TUNE"):
            patch = mock.patch.object(hubmod, name, 600)
            patch.start()
            self.addCleanup(patch.stop)

    def feed(self, *sound, files=None, backups=None, linger=0):
        data = files or subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30", "-f", "lavfi", "-i",
                               "sine=r=48000", "-t", "12", "-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-pix_fmt", "yuv420p",
                               *sound, "-f", "mpegts", "-"], capture_output=True, check=True).stdout

        # The same packets, called AV1 by the program table, its video under the stream id AV1 has.
        av1 = b"" if files else b"".join(table((6, b"\5\4AV01"), (0x0F, b""))[188:] if data[i + 1] & 0x5F == 0x50 and data[i + 2] == 0
                                         else data[i:i + 188] if data[i + 1] & 0x5F != 0x41 or data[i + 2] else
                                         data[i:i + 188].replace(b"\0\0\1\xe0", b"\0\0\1\xbd", 1) for i in range(0, len(data), 188))
        opened, busy = [], [0.0]
        self.opened = opened

        class Feed(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                body = av1 if self.path.startswith("/av1") else data
                opened.append(self.path)
                refuse = 404 if self.path.startswith("/dead") else 509 if self.path.startswith("/live") and time.monotonic() < busy[0] else 0
                if linger and self.path.startswith("/av1"):
                    busy[0] = time.monotonic() + linger     # the line still counts the connection just closed
                if refuse:
                    self.send_response(refuse)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if files is not None and not self.path.startswith("/internal"):
                    with open(os.path.join(files, os.path.basename(self.path)), "rb") as f:
                        body = f.read()
                elif self.path.endswith(".m3u8"):
                    body = b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=5,CODECS="av01.0.08M.08,mp4a"\nav1.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=3\nlive.m3u8\n' \
                        if self.path.startswith("/master") else b"#EXTM3U\n#EXT-X-TARGETDURATION:12\n#EXT-X-MEDIA-SEQUENCE:5\n#EXTINF:12.0,\n" + (b"av1.ts\n" if self.path.startswith("/av1") else b"s.ts\n")
                elif self.path.startswith("/internal"):
                    body = json.dumps(backups or []).encode() if self.path.endswith("streams") else b'{"uuid": "u"}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass    # the engine starts again as a transcoding one
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Feed)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv.server_address[1]

    def play(self, port, kind, name="live", socks=None, said=None, wait=40):
        cfg = config([provider("p1", 1, fmt=kind)], [channel(next(CHANNELS), [("p1", "a")])], transcode="off")
        cfg.setdefault("server", {})["port"] = port
        url = "http://127.0.0.1:%d/%s.%s" % (port, name, "ts" if kind == "ts" else "m3u8")
        hub = hubmod.Hub(lambda: cfg, stream_url=lambda *a: url)
        s = hub.open(cfg["channels"][0]["uuid"], "ip", "ua")
        self.last = s
        self.addCleanup(s.close)
        s.egress_socks = socks
        watch = s._watch
        s._watch = lambda line: (said is not None and said.append(line), watch(line))
        got = bytearray()

        def read():
            for data in s.iter_bytes():
                got.extend(data)
        threading.Thread(target=read, daemon=True).start()
        end = time.monotonic() + wait
        while time.monotonic() < end and not (screen.last_pts(got) and len(got) > 300000):
            time.sleep(0.3)
        s.close()
        self.assertTrue(s.had_video and screen.last_pts(got), "no video")      # format_of names a default for nothing
        return s, got

    def test_dts_is_transcoded_and_aac_is_not(self):
        for sound, preset, codecs in ((("-c:a", "dca", "-strict", "-2"), "1080p60", {"aac"}), (("-c:a", "aac"), None, {"aac"})):
            port = self.feed(*sound)
            for kind in ("ts", "hls"):
                with self.subTest(kind=kind, sound=sound[1]):
                    s, got = self.play(port, kind)
                    self.assertEqual(s.tc_preset, preset)
                    fmt = screen.format_of(got)
                    self.assertEqual({codec for codec, _rate, _n in fmt["audio"]}, codecs)      # never the DTS first
                    tables = {bytes(got[i + 5:i + 188]) for i in range(0, len(got) - 187, 188)
                              if got[i] == 0x47 and got[i + 1] & 0x5F == 0x50 and got[i + 2] == 0}
                    self.assertEqual(len(tables), 1)

    def test_a_backup_after_a_dead_stream(self):
        """It goes on with the backup, by the backup's own route: the tuned stream's leads nowhere here."""
        for kind, ext, socks in (("hls", "m3u8", "127.0.0.1:1"), ("ts", "ts", None)):
            with self.subTest(kind=kind):
                rows, said = [], []
                port = self.feed("-c:a", "dca", "-strict", "-2", backups=rows)
                rows += [{"url": "http://127.0.0.1:%d/%s.%s" % (port, name, ext), "socks": way}
                         for name, way in (("dead", socks or ""), ("live", ""))]
                s, got = self.play(port, kind, "dead", socks, said)
                at = next(i for i, line in enumerate(said) if "starting again with transcoding" in line)
                self.assertTrue(any("switching to stream 2" in line for line in said[:at]))
                self.assertFalse([line for line in said[at + 1:] if "stream a failed" in line or "switching" in line
                                  or "did not line up" in line or "404 Client Error" in line])
                self.assertEqual({codec for codec, _rate, _n in screen.format_of(got)["audio"]}, {"aac"})

    def test_av1_goes_to_the_backup(self):
        for kind, ext in (("hls", "m3u8"), ("ts", "ts")):
            with self.subTest(kind=kind):
                rows, said = [], []
                port = self.feed("-c:a", "aac", backups=rows)
                rows += [{"url": "http://127.0.0.1:%d/%s.%s" % (port, name, ext), "socks": ""} for name in ("av1", "av1b", "live")]
                s, _got = self.play(port, kind, "av1", None, said)
                self.assertEqual([line.split("] ")[-1].split(" [ref")[0] for line in said if "switching to stream" in line],
                                 ["AV1 video is not supported; switching to stream 2 of 3",
                                  "AV1 video is not supported; switching to stream 2 of 2"])       # the second AV1 one, then the good one
                self.assertIsNone(s.tc_preset)

    def test_av1_leaves_a_one_connection_line_to_its_backup(self):
        rows, said = [], []
        port = self.feed("-c:a", "aac", backups=rows, linger=3)
        rows += [{"url": "http://127.0.0.1:%d/%s.ts" % (port, name)} for name in ("av1", "live")]
        self.play(port, "ts", "av1", None, said)
        self.assertEqual(self.opened.count("/av1.ts"), 1)
        self.assertTrue(any("busy answer (HTTP 509)" in line for line in said))

    def test_a_converted_backup_never_goes_back_to_av1(self):
        for kind, ext in (("hls", "m3u8"), ("ts", "ts")):
            with self.subTest(kind=kind):
                rows, said = [], []
                port = self.feed("-c:a", "dca", "-strict", "-2", backups=rows)
                rows += [{"url": "http://127.0.0.1:%d/%s.%s" % (port, name, ext), "socks": ""} for name in ("live", "av1", "dead")]
                s, got = self.play(port, kind, "av1", None, said)
                self.assertEqual(s.tc_preset, "1080p60")
                at = max(i for i, path in enumerate(self.opened) if path.startswith("/av1"))
                self.assertGreater(len([path for path in self.opened[at:] if path.startswith(("/live", "/s.ts"))]), 1)
                self.assertFalse([line for line in said if "a failed" in line and "AV1" not in line])

    def test_a_variant_that_is_not_av1_is_taken(self):
        s, _got = self.play(self.feed("-c:a", "aac"), "hls", "master")
        self.assertIsNone(s.tc_preset)
        self.assertNotIn("/av1.m3u8", self.opened)

    def test_who_is_told_not_to_play_av1(self):
        plain = {}
        for setting, extra, had_video, told in (
                ("off", plain, False, "1"), ("off", plain, True, "1"), ("1080p60", plain, False, None),
                ("off", {"transcode_input": True}, False, None),
                ("off", {"type": "hdhomerun", "server": "http://tuner"}, False, "1")):
            cfg = config([dict(provider("p1", 1), **extra)], [channel(1, [("p1", "a")])], transcode=setting)
            s = hubmod.Hub(lambda: cfg, stream_url=lambda *a: "fake://a").open("uuid-1", "ip", "ua")
            s.had_video = had_video
            if had_video:
                s.tc_preset = "1080p60"
            with mock.patch.object(hubmod.subprocess, "Popen") as popen, mock.patch.object(s, "_pump_stderr"):
                s._spawn()
            self.assertEqual(popen.call_args[1]["env"].get("COAX_NO_AV1"), told)
            self.assertEqual("COAX_ADAPT" in popen.call_args[1]["env"], (setting, extra, had_video) == ("off", plain, False))
            s.proc = None
            s.close()

    def test_av1_without_a_backup_gets_the_message(self):
        for kind, ext in (("hls", "m3u8"), ("ts", "ts")):
            with self.subTest(kind=kind):
                rows, said = [], []
                port = self.feed("-c:a", "aac", backups=rows)
                rows += [{"url": "http://127.0.0.1:%d/%s.%s" % (port, name, ext), "socks": ""} for name in ("av1", "av1b")]
                with self.assertRaisesRegex(AssertionError, "no video"):
                    self.play(port, kind, "av1", None, said, 12)
                self.assertEqual(len([line for line in said if "switching to stream" in line]), 1)     # not back and forth
                self.assertTrue(any("AV1 video is not supported; no backup stream on this channel" in line for line in said))
                self.assertEqual(self.last.why[1], "AV1 video is not supported.")
                self.assertIsNotNone(self.last.stuck_at)
                self.assertFalse(self.last.had_video)

    def test_fmp4(self):
        for sound, preset in ((("-c:a", "dca", "-strict", "-2"), "1080p60"), (("-c:a", "aac"), None)):
            with self.subTest(sound=sound[1]), tempfile.TemporaryDirectory() as tmp:
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30", "-f", "lavfi", "-i",
                                "sine=r=48000", "-t", "24", "-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-pix_fmt",
                                "yuv420p", *sound, "-f", "hls", "-hls_time", "4", "-hls_list_size", "0", "-hls_segment_type", "fmp4",
                                "-hls_flags", "omit_endlist", os.path.join(tmp, "live.m3u8")], cwd=tmp, check=True)
                s, got = self.play(self.feed(files=tmp), "hls")
                self.assertEqual(s.tc_preset, preset)
                self.assertEqual({codec for codec, _rate, _n in screen.format_of(got)["audio"]}, {"aac"})


if __name__ == "__main__":
    unittest.main()
