"""Which encoder a transcode uses (app.engine.gpu): when the GPU is checked again."""
import json
import os
import tempfile
import threading
import unittest
from unittest import mock

from app import watch
from app.engine import gpu
from tests.test_engine_adapt import ENGINES, extract


class RateControlTest(unittest.TestCase):
    def test_cqp_only_driver_is_not_selected(self):
        def encode(args, **kwargs):
            unsupported = "h264_nvenc" in args or all(flag in args for flag in ("-b:v", "-maxrate", "-bufsize"))
            return mock.Mock(returncode=int(unsupported))
        with mock.patch.object(gpu.os.path, "exists", return_value=True), mock.patch.object(gpu.subprocess, "run", encode):
            self.assertEqual(gpu._test("ffmpeg"), "cpu")


class GpuTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now, self.found, self.checks = 1000000.0, "cpu", 0
        for target, name, new in ((gpu, "CACHE", os.path.join(folder.name, "gpu.json")), (gpu, "_test", self.check),
                                  (gpu.time, "time", lambda: self.now)):
            patch = mock.patch.object(target, name, new)
            patch.start()
            self.addCleanup(patch.stop)

    def check(self, ff):
        self.checks += 1
        return self.found

    def after(self, seconds, want, checks):
        self.now += seconds
        self.assertEqual((gpu.detect("ffmpeg"), self.checks), (want, checks))

    def test_a_machine_without_a_gpu_is_checked_once(self):
        self.after(0, "cpu", 1)
        self.found = "vaapi"
        self.after(7 * 86400, "cpu", 1)

    def test_coax_starting_checks_again(self):
        self.after(0, "cpu", 1)
        self.found = "vaapi"
        gpu.startup("ffmpeg")
        self.after(1, "vaapi", 2)

    def test_a_gpu_lost_before_the_first_stream_is_still_looked_for(self):
        self.found = "vaapi"
        gpu.startup("ffmpeg")
        self.found = "cpu"
        self.after(900, "cpu", 2)
        self.found = "vaapi"
        self.after(900, "vaapi", 3)

    def test_two_streams_at_once_make_one_check(self):
        """A slow failed check once overwrote that another had just found the GPU."""
        began, go = threading.Event(), threading.Event()

        def slow(ff):
            began.set()
            go.wait(5)
            return self.check(ff)

        self.found, answers = "vaapi", []
        with mock.patch.object(gpu, "_test", slow):
            threads = [threading.Thread(target=lambda: answers.append(gpu.detect("ffmpeg"))) for _ in range(2)]
            threads[0].start()
            began.wait(5)
            threads[1].start()
            threads[1].join(0.2)
            self.assertTrue(threads[1].is_alive())
            go.set()
            for thread in threads:
                thread.join(5)
        self.assertEqual((answers, self.checks), (["vaapi", "vaapi"], 1))

    def test_a_gpu_that_disappeared_is_looked_for_every_15_minutes(self):
        self.found = "vaapi"
        self.after(0, "vaapi", 1)
        self.found = "cpu"
        self.after(899, "vaapi", 1)
        self.after(1, "cpu", 2)
        self.after(899, "cpu", 2)
        self.after(1, "cpu", 3)
        self.found = "vaapi"
        self.after(900, "vaapi", 4)

    def test_a_gpu_lost_across_a_restart_is_still_looked_for(self):
        self.found = "nvenc"
        self.after(0, "nvenc", 1)
        self.found = "cpu"
        gpu.startup("ffmpeg")
        self.after(1, "cpu", 2)
        self.found = "nvenc"
        self.after(900, "nvenc", 3)

    def test_a_damaged_file_or_a_clock_set_back_checks_again(self):
        for text in ("", "[]", "{}", json.dumps({"hw": "x", "had": True, "at": self.now})):
            with open(gpu.CACHE, "w") as handle:
                handle.write(text)
            before = self.checks
            self.after(0, "cpu", before + 1)
        self.found = "vaapi"
        gpu.startup("ffmpeg")
        self.after(-5000, "vaapi", self.checks + 1)

    def test_the_engines_and_browser_playback_share_the_answer(self):
        self.found = "vaapi"
        for name in ENGINES:
            log = []
            ns = extract(name, {"HW", "hwpick"}, {"gpu": gpu, "FF": "ffmpeg", "log": log.append})
            self.assertEqual((ns["hwpick"](), log), ("vaapi", ["transcoding with Intel/AMD graphics (VAAPI)"]))
        watches = mock.Mock(hw=None)
        self.assertEqual((watch.Watches._hw(watches), self.checks), ("vaapi", 1))
        self.now, self.found = self.now + 900, "cpu"
        self.assertEqual((watch.Watches._hw(watches), self.checks), ("cpu", 2))


if __name__ == "__main__":
    unittest.main()
