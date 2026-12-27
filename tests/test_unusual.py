"""Streams in a format many players cannot decode are transcoded from their start, with Transcode off."""
import http.server
import os
import shutil
import subprocess
import sys
import threading
import time
import unittest

from app import hub as hubmod
from app import screen
from tests.fixtures.hub.support import channel, config, provider

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "engine"))
import unusual  # noqa: E402


def table(*streams, pad=0):
    """A PAT and a PMT with these (stream type, descriptors), in packets."""
    def packets(pid, sec):
        sec = b"\0" + sec
        out = b""
        for n, i in enumerate(range(0, len(sec), 184)):
            out += bytes([0x47, (0 if n else 0x40) | pid >> 8, pid & 255, 0x10 | n]) + sec[i:i + 184].ljust(184, b"\xff")
        return out

    def section(tid, body):
        return bytes([tid, 0xB0 | (len(body) + 4) >> 8, (len(body) + 4) & 255]) + body + b"\0\0\0\0"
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
                              ([(6, b"\5\4AV01"), dts], "AV1 video and DTS sound"), ([h264, (6, b"\x56\1\0")], ""), ([h264], "")):
            self.assertEqual(unusual.Look().see(table(*streams)), what, streams)

    def test_a_table_over_two_packets_and_in_pieces(self):
        data = b"G\x1f\xff\x10" + b"\xff" * 184 + table((0x1B, b""), (0x82, b""), pad=180)
        look = unusual.Look()
        self.assertEqual([look.see(data[i:i + 188]) for i in range(0, len(data), 188)], [None, None, None, "DTS sound"])

    def test_mp4(self):
        self.assertEqual(unusual.Look().see(b"\0\0\0\x18ftypiso6" + b"\0" * 600 + b"stsd\0\0av01\0stsd\0mp4a"), "AV1 video")
        self.assertEqual(unusual.Look().see(b"\0\0\0\x18ftypiso6" + b"\0" * 600 + b"stsd\0\0avc1\0stsd\0mp4a"), "")
        self.assertEqual(unusual.Look().see(b"\0" * 900), "")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class EngineTests(unittest.TestCase):
    """The real hub and engines on a local feed."""

    def feed(self, *sound):
        data = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30", "-f", "lavfi", "-i",
                               "sine=r=48000", "-t", "12", "-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-pix_fmt", "yuv420p",
                               *sound, "-f", "mpegts", "-"], capture_output=True, check=True).stdout

        class Feed(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                body = data
                if self.path.endswith(".m3u8"):
                    body = b"#EXTM3U\n#EXT-X-TARGETDURATION:12\n#EXT-X-MEDIA-SEQUENCE:5\n#EXTINF:12.0,\ns.ts\n"
                elif self.path.startswith("/internal"):
                    body = b"[]" if self.path.endswith("streams") else b'{"uuid": "u"}'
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

    def play(self, port, kind):
        cfg = config([provider("p1", 1, fmt=kind)], [channel(1, [("p1", "a")])], transcode="off")
        cfg.setdefault("server", {})["port"] = port
        url = "http://127.0.0.1:%d/live.%s" % (port, "ts" if kind == "ts" else "m3u8")
        hub = hubmod.Hub(lambda: cfg, stream_url=lambda *a: url)
        s = hub.open("uuid-1", "ip", "ua")
        self.addCleanup(s.close)
        got = bytearray()

        def read():
            for data in s.iter_bytes():
                got.extend(data)
        threading.Thread(target=read, daemon=True).start()
        end = time.monotonic() + 40
        while time.monotonic() < end and not (screen.last_pts(got) and len(got) > 700000):
            time.sleep(0.3)
        s.close()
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


if __name__ == "__main__":
    unittest.main()
