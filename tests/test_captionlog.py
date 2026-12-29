"""The captions coax's apps send (POST /client/v1/captions)."""
import json
import os
import time
from unittest import mock

from app import audit, captionlog, cleanup, config, server
from tests.test_auth_server import remote
from tests.test_drm_relay import RelayCase

PLAY = "11111111-2222-3333-4444-555555555555"


def batch(**more):
    return dict({"play": PLAY, "id": "3", "stream": "fairplay", "state": "playing", "track": True, "at": 12.5,
                 "lines": [[11, 13.5, "HELLO\nTHERE"], [12, None, "\x1bCOAX \ud83d"]]}, **more)


class CaptionTests(RelayCase):
    def setUp(self):
        super().setUp()
        self.path = os.path.join(self.store.data_dir, "captions")
        self.switch(True)

    def switch(self, on):
        self.store.update(lambda cfg: cfg["access"].update(collect_captions=on))

    def send(self, body, token=True):
        return self.ask("POST", "/captions", self.token if token is True else token, body)[0]

    def kept(self):
        out = []
        for name in sorted(os.listdir(self.path)) if os.path.exists(self.path) else ():
            with open(os.path.join(self.path, name), encoding="utf-8") as file:
                out += [json.loads(line) for line in file]
        return out

    def test_a_batch_is_kept_without_who_sent_it(self):
        with remote():
            self.assertEqual([self.send(batch()), self.send(batch(id=3, lines=[], track=False))], [204, 204])
        first, second = self.kept()
        self.assertEqual(set(first), {"play", "uid", "stream", "state", "track", "at", "time", "lines"})
        self.assertEqual((first["uid"], first["lines"]), ("3", [[11, 13.5, "HELLO\nTHERE"], [12, None, "COAX ?"]]))
        self.assertEqual((second["lines"], second["track"]), ([], False))
        self.assertNotIn("/client/v1/captions", [r.get("path") for r in audit.read(self.store.data_dir)])

    def test_a_batch_that_cannot_be_written_is_said_once(self):
        with remote(), mock.patch("os.makedirs", side_effect=OSError("disk full")), self.assertLogs("coax.captionlog", "ERROR") as logs:
            self.assertEqual([self.send(batch()), self.send(batch())], [204, 204])
        self.assertEqual(len(logs.output), 1)

    def test_only_while_an_admin_has_it_on(self):
        said = lambda: self.ask("GET", "/capabilities", self.token)[1].get("captions")
        self.assertEqual(said(), captionlog.EVERY)
        self.switch(False)
        self.assertEqual((said(), self.send(batch())), (None, 404))
        self.assertFalse(os.path.exists(self.path))

    def test_refused(self):
        for bad in (batch(play="x"), batch(id="../3"), batch(id=True), batch(stream="rtmp"), batch(state=[]), batch(track=1), batch(at="1"),
                    batch(at=float("nan")), batch(at=1e300), batch(lines=None), batch(lines=[["1", 2, "x"]]), batch(lines=[[1, 2]]),
                    batch(lines=[[1, 2, 3]]), batch(lines=[[1, 2, "x"]] * (captionlog.LINES + 1))):
            self.assertEqual(self.send(bad), 400, bad)
        self.assertEqual(self.send(batch(id="99")), 404)
        self.assertEqual(self.send(batch(lines=[[1, 2, "x" * 300000]])), 413)
        with remote():
            self.assertEqual(self.send(batch(), token=None), 401)
        self.assertEqual(self.kept(), [])

    def test_a_channel_that_is_not_shared_with_the_sender(self):
        with mock.patch.object(server.Handler, "_filtered", return_value=True), mock.patch.object(server.Handler, "_may_play", return_value=False):
            self.assertEqual(self.send(batch()), 403)
        self.assertEqual(self.kept(), [])

    def test_it_is_off_until_an_admin_turns_it_on(self):
        self.assertIs(config.default_config()["access"]["collect_captions"], False)
        self.assertEqual(self.request("PUT", "/api/config", {"access": {"collect_captions": "yes"}})[0], 400)
        self.assertEqual(self.request("PUT", "/api/config", {"access": {"collect_captions": False}})[0], 200)
        self.assertEqual(self.send(batch()), 404)

    def test_a_day_has_an_end_and_old_days_go(self):
        day = lambda ago: time.strftime("%Y%m%d.jsonl", time.gmtime(time.time() - ago * 86400))
        os.mkdir(self.path)
        for name in (day(captionlog.DAYS), day(captionlog.DAYS - 1), "mine.jsonl"):
            open(os.path.join(self.path, name), "w").close()
        cleanup.run(self.store.get(), self.store.data_dir, tmp_dir=self.path)
        self.assertEqual(self.send(batch()), 204)
        self.assertEqual(sorted(os.listdir(self.path)), sorted([day(captionlog.DAYS - 1), day(0), "mine.jsonl"]))
        with mock.patch.object(captionlog, "DAY_MOST", 10):
            self.assertEqual(self.send(batch()), 204)
        self.assertEqual(len(self.kept()), 1)
