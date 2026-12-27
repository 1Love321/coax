"""An app of coax that decodes MPEG-2 gets the antenna as it is sent (?as_sent=1); everyone else gets it converted."""
import sys
import threading
import unittest

from app import hub as hubmod
from app import pvr
from tests.fixtures.hub.support import channel, config, fake_stream_url, provider, wait_for
from tests.test_client_api import MediaTokenTests as _MediaTokenCase
from tests.test_server_api import StubSession

# Says what it was told about transcoding, then sends video until it is stopped.
ENGINE = """
import os, sys, time
sys.path.insert(0, %r)
from tests.test_screen import pes
print("[x] told " + os.environ.get("COAX_TRANSCODE", "nothing"), file=sys.stderr, flush=True)
while True: sys.stdout.buffer.write(pes(1.0)); sys.stdout.buffer.flush(); time.sleep(.02)
"""


def antenna(**extra):
    return config([dict(provider("p5", 0, fmt="ts"), type="hdhomerun", server="http://tuner"), provider("p1", 1)],
                  [channel(1, [("p5", "5.1"), ("p1", "a")]), channel(2, [("p1", "a")])], **extra)


class HubTests(unittest.TestCase):
    def play(self, cfg, as_sent, limit=None):
        import os
        hub = hubmod.Hub(lambda: cfg, stream_url=fake_stream_url,
                         engine_command=lambda *a: [sys.executable, "-c", ENGINE % os.getcwd()])
        s = hub.open("uuid-1", "ip", "ua")
        self.addCleanup(s.close)
        said, watch = [], s._watch
        s._watch = lambda line: (said.append(line), watch(line))
        if as_sent:
            s.play_as_sent()
        if limit:
            s.limit_to(limit)
        threading.Thread(target=lambda: [None for _ in s.iter_bytes()], daemon=True).start()
        self.assertTrue(wait_for(lambda: any("told" in line for line in said) and s.had_video))
        return s, next(line.split("told ")[1] for line in said if "told" in line)

    def test_who_gets_it_converted(self):
        off, on = antenna(transcode="off"), antenna(transcode="720p60")
        for cfg, as_sent, limit, told in ((off, False, None, "1080p60"), (off, True, None, "nothing"),
                                          (on, True, None, "720p60"), (off, True, (720, 0), "1080p60")):
            s, said = self.play(cfg, as_sent, limit)
            self.assertEqual(said, told)
            self.assertEqual(s.transcoded, told != "nothing")
            s.close()

    def test_the_next_engine_too(self):
        s, _said = self.play(antenna(transcode="off"), True)
        s._kill(s.proc, close_stdout=False)
        self.assertTrue(wait_for(lambda: s.spawns >= 2 and s.proc is not None))
        self.assertFalse(s.transcoded)


class AddressTests(unittest.TestCase):
    def test_only_an_antenna_channel_has_one(self):
        cfg = antenna(transcode="off")
        one, two = (pvr.stream_descs(cfg, None, ch, "http://coax:7780")[0] for ch in cfg["channels"])
        self.assertEqual(one["source_url"], "http://coax:7780/stream/uuid-1.ts?as_sent=1")
        self.assertEqual(one["url"], "http://coax:7780/stream/uuid-1.ts")
        self.assertNotIn("source_url", two)
        cfg["transcode"] = "1080p60"      # Settings convert everything
        self.assertNotIn("source_url", pvr.stream_descs(cfg, None, cfg["channels"][0], "http://coax:7780")[0])


class RequestTests(_MediaTokenCase):
    def test_the_address_asks_for_it(self):
        asked = []

        class Session(StubSession):
            def play_as_sent(self):
                asked.append(True)

            def iter_bytes(self):
                yield b"G" * 188
        self.hub.tune = lambda uuid, *a: (Session([], self.hub), False)
        for query, want in (("", 0), ("?as_sent=0", 0), ("?as_sent=1", 1), ("?as_sent=1&t=" + self.mint(), 1)):
            asked.clear()
            self.assertEqual(self.get("/stream/u1.ts" + query, None)[0], 200)
            self.assertEqual(len(asked), want, query)


if __name__ == "__main__":
    unittest.main()
