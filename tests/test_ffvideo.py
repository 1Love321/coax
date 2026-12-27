"""The ffmpeg video arguments for browser playback (app.ffvideo): the ways to try and their filters."""
import unittest

from app import ffvideo

PLAN = {"video": "transcode", "tonemap": True, "source_video": "hevc", "height": 720, "bitrate": 4000, "fps": 29.97}


class FfvideoTest(unittest.TestCase):
    def test_a_copy_needs_no_encoder(self):
        self.assertEqual(ffvideo.attempts({"video": "copy"}, "vaapi"), [("copy", False)])
        self.assertEqual(ffvideo.video_args({"video": "copy"}, "copy", False), ([], ["-c:v", "copy"]))

    def test_the_gpu_first_then_the_cpu(self):
        self.assertEqual(ffvideo.attempts(PLAN, "vaapi"),
                         [("vaapi", True), ("vaapi", False), ("vaapi_upload", False), ("cpu", True), ("cpu", False)])
        self.assertEqual(ffvideo.attempts(PLAN, None), [("cpu", True), ("cpu", False)])

    def test_an_old_format_starts_at_the_upload(self):
        old = dict(PLAN, tonemap=False, source_video="mpeg4")
        self.assertEqual(ffvideo.attempts(old, "vaapi"), [("vaapi_upload", False), ("vaapi", False), ("cpu", False)])

    def test_gpu_and_cpu_arguments(self):
        inputs, out = ffvideo.video_args(PLAN, "vaapi", True)
        self.assertEqual(inputs[:2], ["-hwaccel", "vaapi"])
        self.assertIn("tonemap_vaapi", out[out.index("-vf") + 1])
        self.assertIn("scale_vaapi=w=-2:h=720", out[out.index("-vf") + 1])
        self.assertEqual(out[out.index("-c:v") + 1], "h264_vaapi")
        _, nv = ffvideo.video_args(PLAN, "nvenc", False)
        self.assertEqual(nv[nv.index("-c:v") + 1], "h264_nvenc")
        self.assertNotIn("tonemap", nv[nv.index("-vf") + 1])
        inputs, cpu = ffvideo.video_args(PLAN, "cpu", False)
        self.assertEqual((inputs, cpu[cpu.index("-c:v") + 1]), ([], "libx264"))


if __name__ == "__main__":
    unittest.main()
