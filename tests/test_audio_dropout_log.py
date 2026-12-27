"""What the log says when sound stops: the audio feeder's dropout lines and the passthrough output watch."""
import unittest

from tests.test_audio_slots import aslots, lang, packets, pes, program

AC3 = bytes([0x0B, 0x77, 0, 0, 0x08, 0x40, 0x43]) + bytes(249)   # one 48 kHz frame, 256 bytes (64 kbps, 2/0)


def video(pts):
    return packets(0x101, pes(0xE0, pts, b"\x00" * 20))


class DropoutLogTest(unittest.TestCase):
    def run_feed(self, audio_offset):
        """8 s of picture; audio_offset(second) says where that second's audio sits, None for no audio."""
        logs = []
        f = aslots.Feeder("", logs.append)
        f.feed(program([(0x81, 0x102, lang("eng"))]))
        for i in range(8 * 30):
            t = 900000 + i * 3000
            off = audio_offset(i // 30)
            f.feed(video(t) + (b"" if off is None else packets(0x102, pes(0xBD, t + off, AC3))))
        return f, "\n".join(logs)

    def test_track_stops_and_returns(self):
        f, out = self.run_feed(lambda s: None if 2 <= s < 6 else 0)
        self.assertIn("no sound from the provider", out)
        self.assertIn("eng ac3 pid 258", out)
        self.assertIn("sound is back", out)
        self.assertEqual(f.gaps, 1)

    def test_frames_thrown_away(self):
        f, out = self.run_feed(lambda s: -3 * 90000 if s >= 2 else 0)
        self.assertIn("being thrown away", out)
        self.assertIn("behind audio already sent", out)

    def test_healthy_says_nothing(self):
        f, out = self.run_feed(lambda s: 0)
        self.assertNotIn("no sound", out)
        self.assertNotIn("thrown away", out)

    def test_output_watch(self):
        logs = []
        w = aslots.OutputWatch(logs.append)
        sound = packets(0x102, pes(0xC0, 0, b"\x00" * 20))
        w.see(1, video(0) + sound, 0.0)
        w.see(1, video(0), 5.0)
        w.see(1, sound, 8.0)
        self.assertEqual(len(logs), 2)
        self.assertIn("back after 8s", logs[1])


if __name__ == "__main__":
    unittest.main()
