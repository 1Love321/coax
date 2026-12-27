"""The message on screen when a channel has no video: its reasons, its place on the clock, and the hub's part of it."""

import http.server
import os
import select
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
from tests.fixtures.hub.support import channel, config, fake_stream_url, provider, wait_for


def pes(seconds, pid=256):
    """One MPEG-TS packet that starts a video picture at this time."""
    t = int(seconds * 90000) % (1 << 33)
    stamp = bytes([0x21 | (t >> 30 & 7) << 1, t >> 22 & 255, 1 | (t >> 14 & 254), t >> 7 & 255, 1 | (t << 1 & 254)])
    head = bytes([0x47, 0x40 | pid >> 8, pid & 255, 0x10]) + b"\0\0\1\xe0\0\0\x80\x80\x05" + stamp
    return head + b"\xff" * (188 - len(head))


# Video at 10 s, then stuck; video again once the file exists. Each start notes the end of the message it was given.
ENGINE = """
import os, sys, time
sys.path.insert(0, %r)
from tests.test_screen import pes
from app.hub import NUL_PKT
d = %r
with open(d + "/starts", "a") as f: f.write(os.environ.get("COAX_OUT_END", "-") + "\\n")
out = sys.stdout.buffer
def send(b): out.write(b); out.flush()
print("[x] recording: Channels DVR is not recording this channel", file=sys.stderr, flush=True)
if not os.path.exists(d + "/back"):
    if %r: send(pes(10.0))
    print("[x] playlist error (403 Client Error: Forbidden for url: http://h/live/user/secret/1.m3u8); retry 1 in 1s", file=sys.stderr)
    if %r: print("[x] feed unreachable for 15s; no backup stream on this channel, so staying on this feed", file=sys.stderr, flush=True)
while not os.path.exists(d + "/back"): send(NUL_PKT); time.sleep(.02)
while True: send(pes(99.0)); time.sleep(.02)
"""


class FakeScreen:
    made = []

    def __init__(self, title, text, start, fmt):
        self.title, self.said, self.start, self.stopped = title, [text], start, False
        self.fd, self.w = os.pipe()
        os.write(self.w, pes(start) + pes(start + 5))
        FakeScreen.made.append(self)

    def say(self, text):
        self.said.append(text)

    def read(self):
        return os.read(self.fd, 188 * 2)

    def stop(self):
        self.stopped = True


class ReasonTests(unittest.TestCase):
    def test_reasons(self):
        for line, said in (
                ("playlist error (403 Client Error: Forbidden for url: http://h/u/p/1); retry 2 in 2s", "The source answered HTTP 403 (Forbidden)."),
                ("HTTP 410 Gone; no backup stream on this channel, so staying on this feed", "The source answered HTTP 410 (Gone)."),
                ("stream error (HTTP 599); reconnect 1 in 0.2s", "The source answered HTTP 599."),
                ("feed unreachable for 15s; no backup stream on this channel, so staying on this feed", "The source is not answering."),
                ("no new video for 28s; no backup stream on this channel, so staying on this feed", "The source stopped sending video."),
                ("stream is DRM-protected (cenc), which coax cannot decrypt [ref 00000000]", "The stream is DRM-protected and coax cannot play it.")):
            self.assertEqual(screen.reason(line)[1], said)
        self.assertIsNone(screen.reason("backup stream 2 of 3 is not answering (refused with HTTP 503 before any video)"))
        for line in ("[hlsloop x] recording: could not check or extend recordings (404 Client Error: Not Found for url: http://dvr/)",
                     "[hlsloop x] viewer buffer: Channels DVR not reachable (HTTPConnectionPool: Max retries exceeded)"):
            self.assertIsNone(screen.reason(line))
        self.assertIsNone(screen.reason("status: reserve 40s, 403 segments"))

    def test_last_pts(self):
        self.assertEqual(screen.last_pts(pes(3) + pes(5) + pes(4) + hubmod.NUL_PKT), 5)
        self.assertEqual(screen.last_pts(b"half a packet" + pes(3) + pes(6)), 6)
        self.assertEqual(screen.last_pts(pes((1 << 33) / 90000 - 1) + pes(2)), 2)      # past the clock's wrap
        self.assertIsNone(screen.last_pts(hubmod.NUL_PKT * 3))


class FormatTests(unittest.TestCase):
    def test_a_format_it_cannot_make_gets_no_message(self):
        for change in ({"audio": [("aac", 48000, 2), ("truehd", 48000, 6)]}, {"audio": [("aac", 48000, 2), ("aac_latm", 48000, 2)]},
                       {"codec": "vc1"}):
            with mock.patch.object(screen.subprocess, "Popen") as popen, self.assertRaises(ValueError):
                screen.Screen("t", "x", 1.0, dict(screen.DEFAULT, **change))
            popen.assert_not_called()

    def test_the_codec_is_never_swapped(self):
        streams = b'{"streams": [{"codec_type": "video", "codec_name": "vc1", "width": 640, "height": 360}, ' \
                  b'{"codec_type": "audio", "codec_name": "dts", "sample_rate": "48000", "channels": 6}]}'
        with mock.patch.object(screen.subprocess, "run", return_value=mock.Mock(stdout=streams)):
            fmt = screen.format_of(b"x")
        self.assertEqual((fmt["codec"], fmt["audio"]), ("vc1", [("dts", 48000, 6)]))

    def test_a_sample_without_a_keyframe_keeps_its_codec(self):
        for codec, makes in (("mpeg2video", True), ("h264", True), ("hevc", False)):     # HEVC could be 4K
            streams = b'{"streams": [{"codec_type": "video", "codec_name": "%s", "width": 0, "height": 0}]}' % codec.encode()
            with mock.patch.object(screen.subprocess, "run", return_value=mock.Mock(stdout=streams)):
                fmt = screen.format_of(b"x")
            self.assertTrue(fmt["codec"].startswith(codec))
            self.assertEqual((fmt["codec"] in screen.VIDEO, fmt["size"]), (makes, screen.DEFAULT["size"]))


class ScreenHubTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        FakeScreen.made = []
        for target, name, value in ((hubmod, "SCREEN_AFTER", 0.2), (hubmod, "SCREEN_CHECK", 0.4), (screen, "Screen", FakeScreen),
                                    (screen, "format_of", lambda data: {})):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def play(self, streams, delivers=lambda *a: True, video=True, stuck=True, limit=1):
        cfg = self.cfg = config([provider("p1", limit), provider("p2", 1)], [channel(1, streams)], transcode="off")
        code = ENGINE % (os.getcwd(), self.d, video, stuck)
        self.hub = hubmod.Hub(lambda: cfg, stream_url=fake_stream_url, engine_command=lambda *a: [sys.executable, "-c", code])
        self.hub._delivers = delivers
        s = self.hub.open("uuid-1", "ip", "ua")
        self.addCleanup(s.close)
        self.got = bytearray()

        def read():
            for data in s.iter_bytes():
                self.got += data
        threading.Thread(target=read, daemon=True).start()
        return s

    def starts(self):
        with open(self.d + "/starts") as f:
            return f.read().split()

    def shown(self, end):
        self.assertTrue(wait_for(lambda: FakeScreen.made and FakeScreen.made[0].said[-1].endswith(end), 10),
                        FakeScreen.made and FakeScreen.made[0].said)
        return FakeScreen.made[0]

    def test_mid_show_with_a_backup(self):
        s = self.play([("p1", "a"), ("p2", "b")])
        shown = self.shown("Retune this channel to switch to its backup stream.")
        self.assertEqual(shown.title, "This stream stopped")
        self.assertTrue(s.retune)
        self.assertIn("HTTP 403 (Forbidden)", shown.said[-1])
        self.assertNotIn("secret", "".join(shown.said))
        self.assertAlmostEqual(shown.start, 10.1)
        self.assertEqual(self.hub.line_status()[1]["used"], 0)      # the check gave its line back
        retune = self.hub.open("uuid-1", "ip", "ua")                # while the first is still open
        self.assertEqual(retune.stream_id, "b")
        retune.close()
        s.close()
        self.assertTrue(shown.stopped)

    def test_mid_show_without_a_backup_then_video_again(self):
        s = self.play([("p1", "a")])
        shown = self.shown("No backup source was found. coax keeps trying.")
        self.assertFalse(s.retune)
        s.reserve_empty = True
        open(self.d + "/back", "w").close()
        self.assertTrue(wait_for(lambda: pes(99.0) in self.got, 10))
        self.assertFalse(s.reserve_empty)       # or nobody could join it now
        self.assertTrue(shown.stopped)
        self.assertIsNone(s.screen)
        starts = self.starts()
        self.assertEqual((len(starts), starts[0]), (2, "-"))
        self.assertAlmostEqual(float(starts[1]) + hubmod.MUX_DELAY, 15.2, 2)    # the message ended at 15.1
        self.assertFalse(len(self.got) % 188)
        self.assertEqual(len(FakeScreen.made), 1)
        self.assertFalse(self.hub._is_bad("p1", "a"))

    def test_dead_backup(self):
        self.play([("p1", "a"), ("p2", "b")], delivers=lambda *a: False)
        self.shown("No backup source was found. coax keeps trying.")

    def test_backup_on_the_line_in_use_is_not_read(self):
        read = []
        self.play([("p1", "a"), ("p1", "b")], delivers=lambda *a: read.append(a))
        self.shown("Retune this channel to try it.")
        self.assertEqual(read, [])

    def test_failed_tune(self):
        s = self.play([("p1", "a")], video=False)
        shown = self.shown("No backup source was found. coax keeps trying.")
        self.assertEqual(shown.title, "Channel failed to tune")
        self.assertTrue(wait_for(lambda: len(self.got) > 188))
        self.assertFalse(s.had_video)       # the message is not video: a backup may still take over
        self.assertTrue(self.hub._is_bad("p1", "a"))
        open(self.d + "/back", "w").close()     # its format may differ from the message's: never spliced in
        self.shown("The channel is back.\nRetune this channel to watch it.")
        self.assertFalse(self.hub._is_bad("p1", "a"))
        self.assertNotIn(pes(99.0), self.got)
        self.assertEqual(self.starts(), ["-"])

    def test_failed_tune_does_not_wait_for_the_engine_without_a_backup(self):
        with mock.patch.object(hubmod, "SCREEN_TUNE", 0.3):
            s = self.play([("p1", "a")], video=False, stuck=False)
            self.shown("No backup source was found. coax keeps trying.")
            s.close()
            FakeScreen.made = []
            self.play([("p1", "a"), ("p2", "b")], video=False, stuck=False)
            time.sleep(1.5)
            self.assertEqual(FakeScreen.made, [])       # the engine has yet to try it

    def test_a_failover_at_the_tune_gets_its_time(self):
        with mock.patch.object(hubmod, "SCREEN_TUNE", 7.0):
            s = self.play([("p1", "a"), ("p2", "b")], video=False, stuck=False)
            self.assertTrue(wait_for(lambda: s.why[0]))
            self.hub._bad[("p1", "a")] = [time.monotonic() + 60, 1]
            s.cur_key, s.no_video = ("p2", "b"), 9.0
            s._watch("[hlsloop x] feed unreachable for 10s; switching to stream 2 of 2 [ref 00000000]")
            s._watch("[hlsloop x] playlist error (HTTP 503); retry 1 in 1s")
            self.assertFalse(s._screen_due())
            s.moved_at -= 7
            s.no_video = 9.0
            self.assertTrue(s._screen_due())

    def test_a_switch_after_a_failed_tune_is_not_spliced_in(self):
        s = self.play([("p1", "a"), ("p2", "b")], video=False)
        self.shown("No backup source was found. coax keeps trying.")
        open(self.d + "/back", "w").close()
        self.assertTrue(self.hub.switch(1, 0, "p2", "b", "by hand"))
        self.assertEqual(s.why[1], "")      # the first stream's reason
        self.assertTrue(wait_for(lambda: len(self.starts()) == 2, 10))
        self.assertIsNone(s.stuck_at)
        self.shown("The channel is back.\nRetune this channel to watch it.")
        self.assertNotIn(pes(99.0), self.got)
        self.assertIsNotNone(s.screen)
        self.assertFalse(self.hub._is_bad("p2", "b"))

    def test_the_video_of_the_stream_before_is_not_the_channel_back(self):
        s = self.play([("p1", "a"), ("p2", "b")], video=False)
        shown = self.shown("No backup source was found. coax keeps trying.")
        s.back_since, s.back_at, s.cur_key = time.monotonic() - 5, time.monotonic(), ("p2", "b")
        time.sleep(1.5)
        self.assertNotIn("The channel is back.", "".join(shown.said))

    def test_one_burst_is_not_the_channel_back(self):
        s = self.play([("p1", "a")], video=False)
        shown = self.shown("No backup source was found. coax keeps trying.")
        s.back_at = s.back_since = time.monotonic() - 4
        time.sleep(1.5)
        self.assertNotIn("The channel is back.", "".join(shown.said))
        self.assertTrue(self.hub._is_bad("p1", "a"))

    def test_a_refusal_before_the_stream_answered_does_not_count(self):
        s = self.play([("p1", "a")], video=False, stuck=False)
        self.assertTrue(wait_for(lambda: s.why[0] >= 2 and s.recording is False))
        s.no_video = 9.0
        self.assertTrue(s._screen_due())
        s._watch('[hlsloop x] provider format: {"codec": "h264"}')
        self.assertFalse(s._screen_due())

    def test_the_clock_outlives_a_long_wait(self):
        s = self.play([("p1", "a")], stuck=False)
        self.assertTrue(wait_for(lambda: s.had_video))
        s.close()
        for no_video, proc in ((600.0, s.video_proc), (0.0, object())):     # a long wait; a new engine in one
            s.no_video, s.proc, s.clock, s.tail = no_video, proc, None, bytearray(pes(10.0))
            for _ in range(40):
                s._sent(hubmod.NUL_PKT * 200)
            self.assertIsNone(screen.last_pts(s.tail))
            self.assertAlmostEqual(s._clock(), 10.0)

    def test_a_game_channel_does_not_offer_4k(self):
        s = self.play([("p1", "a"), ("p2", "b")], stuck=False)
        with mock.patch.object(hubmod, "_is_uhd", lambda pid, stream: stream.get("stream_id") == "b"):
            self.assertEqual(len(self.hub._others(s)), 1)
            self.cfg["channels"][0]["game"] = {}
            self.assertEqual(self.hub._others(s), [])

    def test_only_a_stuck_feed(self):
        s = self.play([("p1", "a")], stuck=False)
        self.assertTrue(wait_for(lambda: s.had_video and s.recording is False))
        s.close()       # the copy loop would show it between two of these lines
        s.no_video = 9.0
        for line, due in (("provider is delivering 0.70x real time and the reserve fell 40s to 9s; no backup stream on this channel, so staying on this feed", False),
                          ("no new video for 28s; no backup stream on this channel, so staying on this feed", True),
                          ("this feed delivers new video, no longer stuck", False)):
            s._watch("[hlsloop x] " + line)
            self.assertEqual(s._screen_due(), due, line)

    def test_waits_to_know_of_a_recording(self):
        s = self.play([("p1", "a")])
        s.no_video, s.stuck_at, s.stuck_on, s.screen = 9.0, time.monotonic(), s.cur_key, None
        for known, due in ((None, False), (False, True), (True, False)):
            s.recording = known
            self.assertEqual(s._screen_due(), due)
        s.recording, s.tuned_at = None, time.monotonic() - 16
        self.assertTrue(s._screen_due())
        s.recording = None
        s._watch("[hlsloop x] viewer buffer: off (no Channels DVR address in coax Settings)")
        self.assertIs(s.recording, False)

    def test_a_line_with_two_streams_in_use_is_not_read_either(self):
        read = []
        s = self.play([("p1", "a"), ("p1", "b")], delivers=lambda *a: read.append(a), limit=2)
        self.shown("Retune this channel to try it.")
        self.assertEqual((read, s.closed), ([], False))

    def test_a_message_that_ends_by_itself(self):
        s = self.play([("p1", "a")])
        shown = self.shown("No backup source was found. coax keeps trying.")
        self.assertTrue(wait_for(lambda: pes(shown.start + 5) in self.got))
        shown.read = lambda: None
        os.write(shown.w, b"x")
        self.assertTrue(wait_for(lambda: len(self.starts()) == 2, 10))      # a new engine, on the clock the message left
        self.assertAlmostEqual(float(self.starts()[1]) + hubmod.MUX_DELAY, 15.2, 2)
        self.assertTrue(s.screen_failed)

    def test_never_in_a_recording(self):
        with mock.patch.object(hubmod, "SCREEN_AFTER", 1.0):
            s = self.play([("p1", "a")])
            self.assertTrue(wait_for(lambda: s.recording is False))
        s._watch("[hlsloop x] recording: Channels DVR is recording this channel")
        time.sleep(1.5)
        self.assertEqual(FakeScreen.made, [])
        s._watch("[hlsloop x] recording: Channels DVR is not recording this channel")
        shown = self.shown("No backup source was found. coax keeps trying.")
        s._watch("[hlsloop x] recording: Channels DVR is recording this channel")
        self.assertTrue(wait_for(lambda: shown.stopped, 5))

    def test_a_long_outage_is_one_failure(self):
        self.play([("p1", "a")])
        self.shown("No backup source was found. coax keeps trying.")
        time.sleep(2)
        self.assertEqual(self.hub._bad[("p1", "a")][1], 1)

    def test_transcoding_checks_no_backup_itself(self):
        read = []
        s = self.play([("p1", "a"), ("p2", "b")], delivers=lambda *a: read.append(a), video=False)
        self.shown("No backup source was found. coax keeps trying.")
        s.had_video, s.tc_preset = True, "1080p60"
        self.assertIs(self.hub._any_backup(s), False)
        self.assertEqual(read, [])

    def test_not_on_a_serving_session_or_during_a_switch(self):
        s = self.play([("p1", "a")])
        s.auto_switching = True
        time.sleep(1.5)
        self.assertEqual(FakeScreen.made, [])
        s.auto_switching, s.hls_last_seen = False, time.time()
        time.sleep(0.5)
        self.assertEqual(FakeScreen.made, [])

    def test_no_ffmpeg_keeps_the_stream(self):
        s = self.play([("p1", "a")])
        due, at = s._screen_due, []

        def half_a_packet_out():
            if not due():
                return False
            s._pos = 100
            return True

        def fails(*_a):
            at.append(s._pos)
            raise OSError("no ffmpeg")
        with mock.patch.object(screen, "Screen", fails), mock.patch.object(s, "_screen_due", half_a_packet_out):
            self.assertTrue(wait_for(lambda: s.screen_failed, 10))
        self.assertEqual(at, [100])      # not filled up yet: the engine still has the rest of it
        open(self.d + "/back", "w").close()
        self.assertTrue(wait_for(lambda: pes(99.0) in self.got, 10))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class RealTests(unittest.TestCase):
    """With ffmpeg: the format it reads, the picture it makes, and the engines' part."""

    def sample(self, *args, secs="2"):
        return subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30", "-f", "lavfi", "-i",
                               "sine=r=48000", "-t", secs, "-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-pix_fmt", "yuv420p", *args,
                               "-f", "mpegts", "-"], capture_output=True, check=True).stdout

    def test_format_of(self):
        data = self.sample("-c:a", "ac3", "-ac", "6")
        self.assertEqual(screen.format_of(data), {"codec": "h264", "size": "640x360", "rate": "30/1", "pix": "yuv420p", "audio": [("ac3", 48000, 6)]})
        silent = b"".join(data[i:i + 188] for i in range(0, len(data), 188) if (data[i + 1] & 31) << 8 | data[i + 2] != 257)
        self.assertTrue(all(rate for _codec, rate, _n in screen.format_of(silent)["audio"]))     # announced, never sent
        self.assertEqual(screen.format_of(b""), screen.DEFAULT)

    @unittest.skipUnless(os.path.exists(screen.FONT), "needs the image's font and ffmpeg")
    def test_the_picture(self):
        made = screen.Screen("Title: 100%", "It's\nhere", 95000.0, screen.DEFAULT)
        self.addCleanup(made.stop)
        out, end = b"", time.monotonic() + 10
        while len(out) < 200000 and time.monotonic() < end:
            select.select([made.fd], [], [], 0.5)
            out += made.read()
        self.assertEqual(screen.format_of(out), screen.DEFAULT)
        self.assertGreater(screen.last_pts(out), 95000)

    @unittest.skipUnless(os.path.exists(screen.FONT), "needs the image's font and ffmpeg")
    def test_the_sound_formats(self):
        for codec, channels in (("dts", 6), ("dts", 2), ("aac_latm", 2), ("aac_latm", 6), ("eac3", 6), ("mp2", 2), ("mp3", 2)):
            with self.subTest(codec=codec, channels=channels):
                fmt = dict(screen.DEFAULT, audio=[(codec, 48000, channels)])
                made = screen.Screen("Title", "text", 95000.0, fmt)
                try:
                    out, end = b"", time.monotonic() + 10
                    while len(out) < 200000 and time.monotonic() < end:
                        select.select([made.fd], [], [], 0.5)
                        out += made.read()
                finally:
                    made.stop()
                self.assertEqual(screen.format_of(out), fmt)

    def test_the_engines_go_on_from_the_message(self):
        data = self.sample("-c:a", "aac", secs="12")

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
                self.wfile.write(body)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Feed)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        for engine, path in (("hlsloop", "live.m3u8"), ("tsloop", "live.ts")):
            with self.subTest(engine):
                env = {k: v for k, v in os.environ.items() if not k.startswith("COAX_")}
                env.update(COAX_OUT_END="500.000", COAX_PORT=str(port), COAX_SESSION="~t%d" % port, COAX_CONFIG="/nonexistent")
                proc = subprocess.Popen([sys.executable, "-u", os.path.join(hubmod.ENGINE_DIR, engine + ".py"),
                                         "http://127.0.0.1:%d/%s" % (port, path), "ua", "7"], env=env,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
                try:
                    got, end = b"", time.monotonic() + 20
                    while screen.last_pts(got) is None and time.monotonic() < end:
                        if select.select([proc.stdout], [], [], 0.5)[0]:
                            got += os.read(proc.stdout.fileno(), 65536)
                    first = next(p for p in (screen.last_pts(got[i:i + 188]) for i in range(0, len(got) - 187, 188)) if p is not None)
                    self.assertAlmostEqual(first, 500 + hubmod.MUX_DELAY, delta=0.4)
                finally:
                    hubmod.Session._kill(proc)


if __name__ == "__main__":
    unittest.main()
