"""The GitHub issue report names FastChannels and HDHomeRun, and nothing that says which IPTV service is used."""
import unittest

from app import report

CFG = {"providers": [
    {"id": "p1", "name": "Raccoon TV", "type": "xtream", "server": "http://panel.raccoon.example:8080",
     "lines": [{"name": "kitchen", "username": "rc_user", "password": "hunter2secret"}]},
    {"id": "p2", "name": "Cats", "type": "m3u", "m3u_url": "https://lists.cats.example/get.php", "lines": []},
    {"id": "p3", "name": "My FC", "type": "fastchannels", "server": "http://192.168.1.20:5523", "lines": []},
    {"id": "p4", "name": "Attic", "type": "hdhomerun", "server": "http://192.168.1.30", "lines": []},
], "xmltv_sources": [{"id": "x1", "name": "Pigeon Listings", "url": "http://guide.pigeon.example/x.xml"}],
    "lineups": [{"id": "main", "name": "Main"}, {"id": "two", "name": "Raccoon upstairs"}]}


class ReportScrubTest(unittest.TestCase):
    def test_nothing_names_the_service(self):
        scrub = report.scrubber(CFG, ["keith"])
        text = "\n".join(scrub(line) for line in [
            "provider Raccoon TV added by keith; line kitchen (rc_user / hunter2secret)",
            "GET http://panel.raccoon.example:8080/live/rc_user/hunter2secret/5.m3u8 failed",
            "Failed to resolve hostname edge7.unknown-cdn.xyz: No address",
            "HTTPConnectionPool(host='cdn.other-service.tv', port=80): requests.exceptions.ConnectionError",
            "connect to 203.0.113.9:80 and 2001:db8::1 refused, mail admin@service.example",
            "raccoon tv| panel.raccoon.example LISTS.CATS.EXAMPLE",
        ])
        for secret in ("Raccoon", "raccoon", "rc_user", "hunter2", "kitchen", "keith", "unknown-cdn", "other-service",
                       "203.0.113.9", "2001:db8", "admin@", "cats.example", "CATS.EXAMPLE"):
            self.assertNotIn(secret, text)
        self.assertIn("requests.exceptions.ConnectionError", text)

    def test_ordinary_log_text_survives(self):
        scrub = report.scrubber(CFG)
        for line in ("2026-12-26T10:11:12.345 audio: sound is back after about 4s",
                     "coax.hub: transcoding with h264_vaapi, AC-3 5.1 640k in hlsloop.py; index.m3u8 v1.2.5"):
            self.assertEqual(scrub(line), line)

    def test_guide_sources_and_lineup_names(self):
        text = report.scrubber(CFG)("Pigeon Listings at guide.pigeon.example; lineup Raccoon upstairs; Raccoon HD")
        for secret in ("Pigeon", "pigeon", "Raccoon"):
            self.assertNotIn(secret, text)

    def test_providers_line(self):
        self.assertEqual(report.providers_line(CFG), "FastChannels, HDHomeRun, IPTV x2 (not named)")


if __name__ == "__main__":
    unittest.main()
