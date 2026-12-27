"""Antenna signal figures (app/tunersignal.py), with the answers the tuner and Channels DVR gave on Dec 26."""
import contextlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from app import tunersignal  # noqa: E402
from app.providers import catalog  # noqa: E402
from tests.fixtures.hub.support import Reader, channel, config, provider, wait_for  # noqa: E402
from tests.test_hub import make  # noqa: E402

DEV = "107AD491"


def stream(number="11.1", quality=73, count=12, recent=0, device=DEV):
    def figure(last):
        return {"last": last, "mean": last, "min": last, "max": last, "count": count}
    return {"tuner": {"device_id": device, "channel": number, "signal": {
        "strength": figure(100), "quality": figure(quality), "symbol": figure(100), "signal_err_pct": 0,
        "net_err_pct": 0, "drop_pct": 0, "recent_signal_err_pct": recent, "recent_net_err_pct": 0,
        "stream_timeouts": 0}}}


STATUS = [{"Resource": "tuner0", "VctNumber": "2.1", "VctName": "KTVU", "Frequency": 557000000,
           "SignalStrengthPercent": 100, "SignalQualityPercent": 100, "SymbolQualityPercent": 100,
           "TargetIP": "192.168.1.10", "NetworkRate": 9000000}, {"Resource": "tuner2"}]
LINEUP = [{"GuideNumber": "2.1", "GuideName": "KTVU", "SignalStrength": 100, "SignalQuality": 100, "URL": "x"},
          {"GuideNumber": "22.1", "GuideName": "KTSF", "URL": "y"}]


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.path = os.path.join(self.dir, "cache", "tuner-signal.json")
        catalogs = {"p5": {"device_id": DEV, "streams": [{"stream_id": "2.1"}, {"stream_id": "22.1"}]},
                    "dvr": {"streams": [{"stream_id": DEV + "/11.1"}]}}
        patch = mock.patch.object(catalog, "load", lambda pid: catalogs.get(pid))
        patch.start()
        self.addCleanup(patch.stop)
        self.cfg = {"providers": [{"id": "p5", "type": "hdhomerun", "server": "http://tuner"},
                                  {"id": "dvr", "type": "dvrhdhr"}, {"id": "p1", "type": "xtream"}]}
        self.now = 1797114000.0
        self.playing, self.gets, self.dvr_reads = [], [], 0
        self.streams = [stream()]
        self.answers = {"status.json": STATUS, "lineup.json": LINEUP}
        self.signals = self.make()

    def make(self):
        return tunersignal.Signals(lambda: self.cfg, self.activity, self.get, lambda: self.now,
                                   playing=lambda: self.playing, path=self.path)

    def activity(self):
        self.dvr_reads += 1
        if self.streams is None:
            raise OSError("down")
        return {"streams": self.streams}

    def get(self, url):
        self.gets.append(url)
        answer = self.answers[url.rsplit("/", 1)[1]]
        if answer is None:
            raise OSError("timed out")
        return answer

    def poll(self, seconds=5):
        self.signals.poll()
        self.now += seconds

    def figures(self, reading):
        return tuple(reading[k] for k in ("strength", "quality", "symbol", "recent_err"))


class Parse(Base):
    def test_dvr(self):
        self.assertEqual(self.figures(tunersignal.parse_dvr(stream(), at=5.0)), (100, 73, 100, 0))
        self.assertIsNone(tunersignal.parse_dvr({}))
        self.assertIsNone(tunersignal.parse_dvr({"tuner": None}))
        for bad in (None, "100", True, float("nan")):
            self.assertIsNone(tunersignal.parse_dvr(stream(quality=bad)), bad)
        self.assertIsNone(tunersignal.parse_dvr(stream(recent="x"))["recent_err"])
        self.assertIsNone(tunersignal.parse_dvr(stream(count=0)))   # not measured yet

    def test_status_skips_idle_tuners_and_keeps_zero(self):
        out = tunersignal.parse_status(STATUS)
        self.assertEqual(list(out), ["2.1"])
        self.assertEqual(self.figures(out["2.1"]), (100, 100, 100, None))
        self.assertEqual(tunersignal.parse_status([dict(STATUS[0], SymbolQualityPercent=0)])["2.1"]["symbol"], 0)
        self.assertEqual(tunersignal.parse_status([dict(STATUS[0], SymbolQualityPercent="x")]), {})
        self.assertEqual(tunersignal.parse_status({"oops": 1}), {})


class Poll(Base):
    def test_nothing_playing_reads_only_the_lineup_every_15_minutes(self):
        for _ in range(361):   # half an hour
            self.poll()
        self.assertEqual(self.gets, ["http://tuner/lineup.json"] * 3)
        self.assertEqual(self.dvr_reads, 0)
        self.assertEqual(self.signals.idle(DEV), {"2.1": {"strength": 100, "quality": 100}})   # 22.1 has none

    def test_no_direct_tuner_no_reads(self):
        self.cfg["providers"] = self.cfg["providers"][1:]
        self.playing = [("p1", "a")]
        self.poll()
        self.assertEqual((self.gets, self.dvr_reads), ([], 0))

    def test_status_json_every_poll_only_while_a_direct_session_plays(self):
        self.playing = [("p5", "2.1")]
        for _ in range(3):
            self.poll()
        self.assertEqual(self.gets.count("http://tuner/status.json"), 3)
        self.assertEqual(self.figures(self.signals.live(DEV, "2.1")), (100, 100, 100, None))
        self.assertEqual(len(self.signals.recent(DEV, "2.1")), 3)
        self.assertEqual(self.signals.of("p5", "2.1"), self.signals.live(DEV, "2.1"))
        self.playing = []
        self.poll()
        self.assertEqual(self.gets.count("http://tuner/status.json"), 3)
        self.assertEqual(self.signals.recent(DEV, "2.1"), [])   # a new play never inherits old readings
        self.assertIsNone(self.signals.of("p5", "2.1"))

    def test_dvr_session(self):
        self.playing = [("dvr", DEV + "/11.1")]
        self.poll()
        self.assertEqual(self.figures(self.signals.live(DEV, "11.1")), (100, 73, 100, 0))
        self.assertEqual(self.dvr_reads, 1)
        self.assertNotIn("http://tuner/status.json", self.gets)

    def test_unchanged_dvr_figures_are_no_new_reading_and_go_stale(self):
        self.playing = [("dvr", DEV + "/11.1")]
        self.poll()
        self.poll()
        self.assertEqual(len(self.signals.recent(DEV, "11.1")), 1)
        self.streams = [stream(count=13)]
        self.poll()
        self.assertEqual(len(self.signals.recent(DEV, "11.1")), 2)
        for _ in range(4):
            self.poll()
        self.assertIsNone(self.signals.live(DEV, "11.1"))
        self.assertEqual(self.signals.recent(DEV, "11.1"), [])

    def test_a_dead_source_is_none_after_20_s_and_does_not_stop_the_other(self):
        self.playing = [("p5", "2.1"), ("dvr", DEV + "/11.1")]
        self.poll()
        self.answers["status.json"], self.streams = None, [stream(count=13)]
        self.poll()
        self.assertEqual(len(self.signals.recent(DEV, "11.1")), 2)
        self.assertEqual(len(self.signals.recent(DEV, "2.1")), 1)
        self.streams, self.answers["status.json"] = None, STATUS
        self.poll()
        self.assertEqual(len(self.signals.recent(DEV, "2.1")), 2)
        self.answers["status.json"] = None
        self.now += 21
        self.poll(0)
        self.assertIsNone(self.signals.live(DEV, "2.1"))
        self.assertIsNone(self.signals.live(DEV, "11.1"))


    def test_readings_across_an_outage_are_not_consecutive(self):
        self.playing = [("dvr", DEV + "/11.1")]
        self.streams = [stream(recent=25)]
        self.poll(0)
        self.streams = None
        for _ in range(60):   # 300 s of a silent DVR
            self.now += 5
            self.poll(0)
        self.streams = [stream(recent=25, count=13)]
        self.now += 5
        self.poll(0)
        self.assertEqual([r["at"] for r in self.signals.recent(DEV, "11.1")], [self.now])

    def test_restart_forgets_the_recent_readings_of_one_channel_only(self):
        self.playing = [("p5", "2.1"), ("dvr", DEV + "/11.1")]
        self.poll()
        self.signals.restart(DEV, "11.1")
        self.assertEqual(self.signals.recent(DEV, "11.1"), [])
        self.assertEqual(len(self.signals.recent(DEV, "2.1")), 1)
        self.assertIsNotNone(self.signals.history(DEV, "11.1"))
        self.poll()
        self.assertEqual(self.signals.recent(DEV, "11.1"), [])   # the figures from before the switch stay out

    def test_a_failed_lineup_read_keeps_the_figures_and_tries_at_the_next_due_time(self):
        self.poll(900)
        good, self.answers["lineup.json"] = self.answers["lineup.json"], None
        self.poll(5)
        self.assertEqual(self.signals.idle(DEV), {"2.1": {"strength": 100, "quality": 100}})
        self.answers["lineup.json"] = [dict(good[0], SignalQuality=80)]
        self.poll(900)
        self.assertEqual(len(self.gets), 2)   # not before it is due
        self.poll()
        self.assertEqual(self.signals.idle(DEV)["2.1"]["quality"], 80)


class Bad(unittest.TestCase):
    @staticmethod
    def rows(*symbols, err=()):
        return [{"strength": 100, "quality": 70, "symbol": s, "recent_err": e}
                for s, e in zip(symbols, err or [None] * len(symbols))]

    def test_only_errors_decide(self):
        fine = [dict(self.rows(100)[0], quality=q) for q in (63, 65, 67, 69, 71, 73, 75, 77, 79, 81)]
        self.assertFalse(tunersignal.bad(fine))
        self.assertFalse(tunersignal.bad(self.rows(100, 0, 100)))
        self.assertTrue(tunersignal.bad(self.rows(85, 80, 88)))
        self.assertFalse(tunersignal.bad(self.rows(85, 80)))
        self.assertTrue(tunersignal.bad(self.rows(0, 0)))
        self.assertFalse(tunersignal.bad(self.rows(0)))
        self.assertTrue(tunersignal.bad(self.rows(100, 100, err=(25, 30))))
        self.assertFalse(tunersignal.bad(self.rows(100, 100, err=(25, 5))))
        self.assertFalse(tunersignal.bad([]))


class Trouble(Base):
    def setUp(self):
        super().setUp()
        self.told = []
        self.signals.trouble = lambda *a: self.told.append(a)
        self.playing = [("dvr", DEV + "/11.1")]

    def test_told_only_on_a_new_reading(self):
        self.streams = [stream(recent=25)]
        self.poll()
        self.streams = [stream(recent=25, count=13)]
        self.poll()
        self.poll()     # the same figures again
        self.assertEqual(self.told, [("dvr", DEV + "/11.1")])

    def test_a_channels_dvr_viewer_never_causes_a_call(self):
        self.playing = [("dvr", DEV + "/11.1")]
        self.streams = [stream(), stream("2.1", recent=25)]     # watched in Channels DVR, not through coax
        self.poll()
        self.streams = [stream(count=13), stream("2.1", recent=25, count=13)]
        self.poll()
        self.assertEqual(self.told, [])

    def test_both_paths_to_one_tuner_channel_make_one_reading(self):
        self.playing = [("p5", "2.1"), ("dvr", DEV + "/2.1")]
        self.streams = [stream("2.1", recent=25)]
        self.answers["status.json"] = [dict(STATUS[0], SymbolQualityPercent=40)]
        self.poll()
        self.assertEqual([r["recent_err"] for r in self.signals.recent(DEV, "2.1")], [25])
        self.assertEqual(self.told, [])     # one bad moment is not two

    def test_an_error_in_the_hub_does_not_end_the_pass(self):
        def fail(*a):
            raise RuntimeError("hub")
        self.signals.trouble = fail
        for n in (12, 13):
            self.streams = [stream(recent=25, count=n)]
            with self.assertLogs("coax.tunersignal", "ERROR") if n == 13 else contextlib.nullcontext():
                self.poll()
        self.assertTrue(os.path.exists(self.path))

    def tune(self):
        """A real session on the tuner, its engine up but with no video read from it yet, and the signal reader."""
        tuner = dict(provider("p5", 0, fmt="ts"), type="hdhomerun", server="http://tuner")
        cfg = config([tuner, provider("p1", 1, fmt="ts")], [channel(1, [("p5", "2.1"), ("p1", "a")])])
        h, eng = make(cfg)
        h._delivers = lambda *a: True
        self.cfg = cfg
        signals = h.signals = tunersignal.Signals(lambda: cfg, self.activity, self.get, lambda: self.now,
                                                  playing=h.playing, path=self.path, trouble=h.signal_trouble)
        s = h.open("uuid-1", "ip", "ua")
        r = Reader(s)
        self.addCleanup(s.close)

        def video():
            r.start()
            self.addCleanup(r.finished.wait, 10)
            self.addCleanup(r.stop)
            self.assertTrue(wait_for(lambda: s.proc is not None and s.video_proc is s.proc))
        return s, eng, signals, video

    def symbol(self, percent):
        self.answers["status.json"] = [dict(STATUS[0], SymbolQualityPercent=percent)]

    def test_readings_from_before_the_video_do_not_count(self):
        s, eng, signals, video = self.tune()
        self.symbol(0)
        for _ in range(2):
            signals.poll()
            self.now += 5
        video()
        self.symbol(85)
        for _ in range(2):
            signals.poll()
            self.now += 5
            self.assertFalse(getattr(s, "auto_switching", False))
        self.assertEqual((s.cur_key, eng.count()), (("p5", "2.1"), 1))
        signals.poll()
        self.assertTrue(wait_for(lambda: s.cur_key == ("p1", "a")))

    def test_readings_start_over_when_a_failed_over_stream_is_described(self):
        s, eng, signals, video = self.tune()
        video()
        s._watch("[tsloop] no new video; switching to stream 2 of 2")
        self.symbol(0)
        for _ in range(2):
            signals.poll()
            self.now += 5
        s._watch('[tsloop] provider format: {"video": "MPEG-2 1080i"}')
        self.assertEqual(signals.recent(DEV, "2.1"), [])

    def test_bad_readings_move_the_session_to_the_backup(self):
        s, eng, signals, video = self.tune()
        video()
        self.symbol(40)
        for _ in range(2):
            signals.poll()
            self.now += 5
        self.assertEqual((s.cur_key, eng.count()), (("p5", "2.1"), 1))
        signals.poll()
        self.assertTrue(wait_for(lambda: s.cur_key == ("p1", "a") and eng.count() == 2))
        self.assertTrue(wait_for(lambda: signals.recent(DEV, "2.1") == []))


class History(Base):
    def test_stop_waits_for_a_save_under_way(self):
        self.playing = [("p5", "2.1")]
        write, entered = tunersignal.configmod.atomic_write, threading.Event()

        def slow(*args):
            entered.set()
            time.sleep(0.3)
            write(*args)
        with mock.patch.object(tunersignal.configmod, "atomic_write", slow):
            thread = threading.Thread(target=self.signals.poll)
            thread.start()
            self.addCleanup(thread.join)
            self.assertTrue(entered.wait(5))
            self.signals.stop()
            self.assertTrue(os.path.exists(self.path))

    def test_a_tuner_at_a_new_address_is_not_filed_under_the_old_device(self):
        catalog.load("p5")["tuner_server"] = "http://old-tuner"
        self.playing = [("p5", "2.1")]
        self.signals.poll()
        self.assertEqual((self.signals.of("p5", "2.1"), self.signals.idle(DEV)), (None, {}))
        self.assertEqual(self.signals.provider(self.cfg["providers"][0]), {})

    def test_low_average_errors_and_the_provider_view(self):
        self.playing = [("dvr", DEV + "/11.1")]
        for i, (quality, recent) in enumerate(((63, 0), (81, 0), (72, 25))):
            self.streams = [stream(quality=quality, recent=recent, count=i + 1)]
            self.poll()
        want = {"low": 63, "avg": 72, "errors_pct": 33.3}
        self.assertEqual(self.signals.history(DEV, "11.1"), want)
        self.assertIsNone(self.signals.history(DEV, "2.1"))
        self.assertEqual(self.signals.provider(self.cfg["providers"][1]), {DEV + "/11.1": dict(want)})
        self.assertEqual(self.signals.provider(self.cfg["providers"][0]), {"2.1": {"strength": 100, "quality": 100}})

    def test_written_once_a_minute_and_old_days_dropped(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w") as f:
            json.dump({DEV + "/2.1": {"2000-01-01": [1, 1, 1, 1]}}, f)
        self.signals = self.make()
        self.playing = [("p5", "2.1")]
        writes = []
        real = tunersignal.configmod.atomic_write
        with mock.patch.object(tunersignal.configmod, "atomic_write", lambda p, d: (writes.append(p), real(p, d))):
            for _ in range(24):   # two minutes
                self.poll()
        self.assertEqual(len(writes), 2)
        with open(self.path) as f:
            days = json.load(f)[DEV + "/2.1"]
        self.assertNotIn("2000-01-01", days)
        self.assertEqual(self.make().history(DEV, "2.1"), {"low": 100, "avg": 100, "errors_pct": 0.0})

    def test_a_damaged_file_starts_empty_and_logs_once(self):
        os.makedirs(os.path.dirname(self.path))
        for text in ("{nonsense", "[1]", '{"a/1": {"2026-12-26": [1]}}', '{"a/1": 5}'):
            with open(self.path, "w") as f:
                f.write(text)
            with self.assertLogs("coax.tunersignal", "INFO") as logs:
                signals = self.make()
            self.assertEqual(len(logs.records), 1, text)
            self.assertIsNone(signals.history("a", "1"))

    def test_no_device_auth_anywhere(self):
        self.answers["status.json"] = [dict(STATUS[0], DeviceAuth="SECRET")]
        self.answers["lineup.json"] = [dict(LINEUP[0], DeviceAuth="SECRET")]
        self.playing = [("p5", "2.1")]
        with self.assertNoLogs("coax.tunersignal"):
            self.poll()
        self.assertNotIn("SECRET", json.dumps([self.signals.live(DEV, "2.1"), self.signals.provider(self.cfg["providers"][0])]))


class Wiring(unittest.TestCase):
    def test_start_reads_a_tuner_and_channels_dvr_over_http_and_stop_saves(self):
        answers = {"/status.json": STATUS, "/lineup.json": LINEUP, "/dvr/activity": {"streams": [stream()]}}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps(answers[self.path]).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        url = "http://127.0.0.1:%d" % server.server_address[1]
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        cfg = {"channels_dvr": {"url": url},
               "providers": [{"id": "p5", "type": "hdhomerun", "server": url}, {"id": "dvr", "type": "dvrhdhr"}]}
        store = mock.Mock(get=lambda: cfg)
        with mock.patch.object(catalog, "load", lambda pid: {"device_id": DEV}), \
                mock.patch.object(tunersignal.configmod, "DATA_DIR", folder):
            signals = tunersignal.start(store, lambda: [("p5", "2.1"), ("dvr", DEV + "/11.1")])
            end = time.monotonic() + 5
            while time.monotonic() < end and not (signals.live(DEV, "2.1") and signals.idle(DEV)):
                time.sleep(0.02)
            signals.stop()
        self.assertEqual(signals.live(DEV, "2.1")["quality"], 100)
        self.assertEqual(signals.live(DEV, "11.1")["quality"], 73)
        self.assertIn("2.1", signals.idle(DEV))
        with open(os.path.join(folder, "cache", "tuner-signal.json")) as f:
            self.assertEqual(sorted(json.load(f)), [DEV + "/11.1", DEV + "/2.1"])


class HubStatus(unittest.TestCase):
    def test_the_stream_playing_now_not_the_one_tuned(self):
        h, _ = make(config([provider("p1", 1)], [channel(1, [("p1", "s1")])]))
        s = h.open("uuid-1", "1.2.3.4", "DVR")
        self.addCleanup(s.close)
        h.signals = mock.Mock(of=lambda pid, sid: {"k": (pid, sid)})
        self.assertEqual(h.playing(), [("p1", "s1")])
        s.cur_key = ("p2", "b")   # what a failover leaves
        self.assertEqual(h.playing(), [("p2", "b")])
        self.assertEqual(h.status()[0]["signal"], {"k": ("p2", "b")})
        h.signals = None
        self.assertIsNone(h.status()[0]["signal"])


if __name__ == "__main__":
    unittest.main()
