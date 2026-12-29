"""Channels-DVR-proxied HDHomeRun provider: catalog from DVR /devices, stream at DVR's stream.mpg."""

import json
import unittest

from app import providers
from app.providers import dvrhdhr, net
from tests.test_providers_support import FakeProvider


DEVICES = [
    {"DeviceID": "107AD491", "FriendlyName": "HDHomeRun QUATRO", "FirmwareName": "hdhomerun5_atsc",
     "IPAddress": "192.168.1.184", "TunerCount": 4,
     "Channels": [
         {"GuideNumber": "2.1", "GuideName": "KTVU-HD", "Enabled": 1, "Logo": "http://x/l.png"},
         {"GuideNumber": "2.2", "GuideName": "FOXWX", "Hidden": 1, "Enabled": 0},
         {"GuideNumber": "2.3", "GuideName": "MOVIES!", "Enabled": 0},
     ]},
    # DVR's own M3U sources are not tuners even though they report tuner counts.
    {"DeviceID": "M3U-coaxmain", "FriendlyName": "Coax", "Provider": "m3u", "TunerCount": 6,
     "Channels": [{"GuideNumber": "1", "GuideName": "CNN", "Enabled": 1}]},
]


class DvrHdhrTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeProvider()
        self._sleep = net.sleep
        net.sleep = lambda seconds: None
        self.provider = {"id": "d1", "type": "dvrhdhr", "server": self.fake.url}
        self.fake.set("/devices", (200, {"Content-Type": "application/json"}, json.dumps(DEVICES).encode()))

    def tearDown(self):
        net.sleep = self._sleep
        self.fake.close()

    def test_catalog_reads_only_real_tuners_and_their_enabled_channels(self):
        got = dvrhdhr.fetch_catalog(self.provider)
        self.assertEqual(got["groups"], ["HDHomeRun"])
        self.assertEqual(got["tuners"], 4)      # the real tuner's, not the M3U source's 6
        self.assertEqual([(s["stream_id"], s["name"], s["format"]) for s in got["streams"]],
                         [("107AD491/2.1", "KTVU-HD", "ts")])
        self.assertEqual(got["streams"][0]["url"],
                         self.fake.url + "/devices/107AD491/channels/2.1/stream.mpg")

    def test_a_partial_count_is_not_a_cap_for_the_whole_provider(self):
        other = dict(DEVICES[0], DeviceID="107AD492")
        del other["TunerCount"]
        self.fake.set("/devices", (200, {"Content-Type": "application/json"}, json.dumps(DEVICES + [other]).encode()))
        got = dvrhdhr.fetch_catalog(self.provider)
        self.assertEqual(len(got["streams"]), 2)
        self.assertEqual(got["tuners"], 0)
        import tempfile
        from unittest import mock
        from app.providers import catalog
        with tempfile.TemporaryDirectory() as data, mock.patch.object(catalog, "DATA_DIR", data):
            self.fake.set("/devices", (200, {"Content-Type": "application/json"}, json.dumps(DEVICES).encode()))
            self.assertEqual(catalog.refresh(self.provider)["tuners"], 4)
            self.fake.set("/devices", (200, {"Content-Type": "application/json"}, json.dumps(DEVICES + [other]).encode()))
            catalog.refresh(self.provider)
            self.assertNotIn("tuners", catalog.load("d1"))

    def test_catalog_fetch_dispatches_dvrhdhr(self):
        # Round 47: catalog.fetch must route dvrhdhr like every other type (the scheduler and
        # manual refresh go through it; calling fetch_catalog directly bypassed the bug).
        from app.providers import catalog
        self.assertEqual(catalog.fetch(self.provider), dvrhdhr.fetch_catalog(self.provider))

    def test_stream_url_and_dispatch(self):
        self.assertEqual(providers.stream_url(self.provider, None, "107AD491/2.1"),
                         self.fake.url + "/devices/107AD491/channels/2.1/stream.mpg")
        self.assertEqual(providers.stream_format(self.provider, {"stream_id": "107AD491/2.1"}), "ts")
        self.assertEqual(providers.test_connection(self.provider)["streams"], 1)

    def test_matcher_and_hub_rank_treat_it_as_hdhomerun(self):
        from app.sports import match
        from app.hub import _provider_rank
        self.assertEqual(match.KINDS["dvrhdhr"], "hdhomerun")
        self.assertEqual(_provider_rank({"type": "dvrhdhr"}), 0)

    def test_not_a_dvr(self):
        self.fake.set("/devices", (200, {"Content-Type": "application/json"}, b'{"channels": []}'))
        self.assertFalse(dvrhdhr.test_connection(self.provider)["ok"])


if __name__ == "__main__":
    unittest.main()
