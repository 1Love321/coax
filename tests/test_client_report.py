"""An app's problem report: cleaned, kept on the server, listed for a manager, never more than a few."""
import base64
import tempfile
import unittest

from app import reports
from tests.test_client_api import ClientApiCase, remote

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\nxx").decode()


class ClientReportTests(ClientApiCase):
    def test_send_read_and_discard(self):
        token = self.login()[1]["token"]
        status, seen = self.ask("POST", "/report/preview", token, {"what": "mail a@b.example", "log": "at 203.0.113.9\nok"})
        self.assertEqual((status, seen), (200, {"what": "mail <email>", "log": "at <ip>\nok"}))
        body = {"what": "audio cut out", "log": "GET http://x.example/t/1.ts failed", "app": "Apple TV",
                "app_version": "1.0", "device": "Den", "screenshot": PNG}
        status, sent = self.ask("POST", "/report", token, body)
        self.assertEqual(status, 200, sent)
        rows = self.request("GET", "/api/reports")[1]
        self.assertEqual([(r["id"], r["what"], r["account"], r["app"]) for r in rows],
                         [(sent["id"], "audio cut out", "Sam", "Apple TV")])
        kept = self.request("GET", "/api/reports/" + sent["id"])[1]
        self.assertNotIn("x.example", kept["log"])
        self.assertEqual(kept["screenshot"], PNG)
        self.assertIn("server_log", kept)
        with remote():
            self.assertEqual(self.ask("POST", "/report", body=body)[0], 401)
            self.assertEqual(self.request("GET", "/api/reports", headers={"Authorization": "Bearer " + token})[0], 403)
        self.assertEqual(self.request("DELETE", "/api/reports/" + sent["id"])[0], 204)
        self.assertEqual(self.request("GET", "/api/reports/" + sent["id"])[0], 404)

    def test_names_are_one_line_and_a_cut_log_starts_at_a_line(self):
        token = self.login()[1]["token"]
        log = "password=" + "x" * reports.LOG_CHARS + "\nlast"
        sent = self.ask("POST", "/report", token, {"app": "@someone\n## hi", "log": log})[1]
        kept = self.request("GET", "/api/reports/" + sent["id"])[1]
        self.assertEqual((kept["app"], kept["log"]), ("someone ## hi", "last"))

    def test_a_long_one_line_value_is_shortened_not_erased(self):
        token = self.login()[1]["token"]
        status, seen = self.ask("POST", "/report/preview", token, {"what": "a " * 3000})
        self.assertEqual((status, seen["what"]), (200, ("a " * 3000)[:4000]))
        sent = self.ask("POST", "/report", token, {"device": "d" * 101})[1]
        self.assertEqual(self.request("GET", "/api/reports/" + sent["id"])[1]["device"], "d" * 100)

    def test_a_posted_report_no_longer_waits(self):
        token = self.login()[1]["token"]
        ids = [self.ask("POST", "/report", token, {"what": "x"})[1]["id"] for _ in range(reports.PER_ACCOUNT)]
        self.assertEqual(self.request("POST", "/api/reports/%s/posted" % ids[0], {})[0], 204)
        self.assertNotIn(ids[0], [r["id"] for r in self.request("GET", "/api/reports")[1]])
        self.assertEqual(self.ask("POST", "/report", token, {"what": "x"})[0], 200)
        self.assertEqual(self.request("POST", "/api/reports/%s/posted" % ("0" * 32), {})[0], 404)
        self.assertEqual(self.request("GET", "/api/reports/" + ids[0])[0], 404)

    def test_what_is_refused(self):
        token = self.login()[1]["token"]
        self.assertEqual(self.ask("POST", "/report", token, {"what": "x" * 40001})[0], 400)
        self.assertEqual(self.ask("POST", "/report", token, {"screenshot": "bm90IGEgcG5n"})[0], 400)
        self.assertEqual(self.ask("POST", "/report", token, {"log": ["no"]})[0], 400)
        huge = PNG + "A" * reports.SHOT_CHARS   # refused, never dropped without a word
        self.assertEqual(self.ask("POST", "/report", token, {"screenshot": huge})[0], 400)
        for _ in range(reports.PER_ACCOUNT):
            self.assertEqual(self.ask("POST", "/report", token, {"what": "x"})[0], 200)
        self.assertEqual(self.ask("POST", "/report", token, {"what": "x"})[0], 429)


class ReportStoreTest(unittest.TestCase):
    def test_old_and_extra_reports_go(self):
        with tempfile.TemporaryDirectory() as folder:
            for n in range(reports.KEEP + 3):
                reports.save(folder, {"what": str(n)}, "a%d" % n, now=1000 + n)
            rows = reports.listing(folder, now=2000)
            self.assertEqual((len(rows), rows[0]["what"]), (reports.KEEP, str(reports.KEEP + 2)))
            self.assertEqual(reports.listing(folder, now=2000 + reports.KEEP_SECONDS), [])


if __name__ == "__main__":
    unittest.main()
