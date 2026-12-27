"""The one Plex sign-in (app.guide.plexaccount): kept for the guide."""
import os
import stat
import tempfile
import unittest
from unittest import mock

from app import guide, plextv
from app.guide import plexaccount, plexguide, plexjob


class Answer:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


class FakePlexTv:
    """plex.tv's sign-in codes: POST /api/v2/pins makes one, GET /api/v2/pins/<id> says whether it was used."""

    def __init__(self):
        self.trust_env = True
        self.token = None        # set once the user has signed in
        self.seen = []

    def post(self, url, **kw):
        self.seen.append(("POST", url, kw.get("headers") or {}))
        return Answer(201, {"id": 42, "code": "abcd"})

    def get(self, url, **kw):
        self.seen.append(("GET", url, kw.get("headers") or {}))
        return Answer(200, {"id": 42, "authToken": self.token})


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = tmp.name
        os.makedirs(os.path.join(self.data, "cache"))
        patch = mock.patch.object(guide, "CACHE_DIR", os.path.join(self.data, "cache"))
        patch.start()
        self.addCleanup(patch.stop)


class SignInTest(Base):
    def setUp(self):
        super().setUp()
        self.tv = FakePlexTv()
        self.done = []
        self.account = plexaccount.Account(self.data, session=self.tv, on_done=lambda: self.done.append(1))

    def test_start_gives_a_sign_in_page_for_the_browser(self):
        got = self.account.start()
        self.assertEqual(got["pin_id"], "42")
        self.assertTrue(got["auth_url"].startswith("https://app.plex.tv/auth#?"))
        self.assertIn("code=abcd", got["auth_url"])

    def test_nothing_is_kept_while_the_user_has_not_signed_in(self):
        pin = self.account.start()["pin_id"]
        self.assertEqual(self.account.poll(pin)["state"], "waiting")
        self.assertEqual(plexguide.account_token(), "")
        self.assertEqual(self.done, [])

    def test_the_token_is_kept_once_the_user_signed_in(self):
        pin = self.account.start()["pin_id"]
        self.tv.token = "tok-account"
        got = self.account.poll(pin)
        self.assertEqual(got["state"], "done")
        self.assertNotIn("tok-account", got["message"])
        self.assertEqual(plexguide.account_token(), "tok-account")
        self.assertEqual(self.done, [1])

    def test_the_kept_token_is_readable_by_coax_only(self):
        plexguide.save_account("tok-account")
        mode = stat.S_IMODE(os.stat(plexguide.account_path()).st_mode)
        self.assertEqual(mode, 0o600)

    def test_each_write_of_the_sign_in_goes_through_a_file_of_its_own(self):
        opened = []
        real = os.replace
        with mock.patch.object(plexguide.os, "replace", lambda src, dst: (opened.append(src), real(src, dst))):
            plexguide.save_account("one")
            plexguide.save_account("two")
        self.assertEqual(len(set(opened)), 2)
        self.assertEqual(plexguide.account_token(), "two")
        self.assertEqual(os.listdir(os.path.dirname(plexguide.account_path())), ["plex-account.json"])

    def test_a_write_that_fails_leaves_no_file_behind(self):
        with mock.patch.object(plexguide.json, "dump", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                plexguide.save_account("one")
        self.assertEqual(os.listdir(os.path.dirname(plexguide.account_path())), [])

    def test_an_unknown_sign_in_is_an_error(self):
        self.assertEqual(self.account.poll("7")["state"], "error")

    def test_sign_out_forgets_the_token(self):
        plexguide.save_account("tok-account")
        self.account.sign_out()
        self.assertEqual(plexguide.account_token(), "")
        self.assertFalse(os.path.exists(plexguide.account_path()))
        self.account.sign_out()     # twice is fine

    def test_client_id_is_made_once_and_kept(self):
        first = plextv.client_id(self.data)
        self.assertTrue(first.startswith("coax-"))
        self.assertEqual(plextv.client_id(self.data), first)
        with open(os.path.join(self.data, "cache", "plex-client-id")) as handle:
            self.assertEqual(handle.read().strip(), first)
        self.assertEqual(self.account.start() and self.tv.seen[-1][2]["X-Plex-Client-Identifier"], first)

    def test_an_old_sign_in_expires(self):
        pin = self.account.start()["pin_id"]
        self.account._pins[pin]["created"] -= plextv.PIN_LIFETIME + 1
        self.assertIn("expired", self.account.poll(pin)["message"])

    def test_an_unusable_token_is_never_kept(self):
        pin = self.account.start()["pin_id"]
        self.tv.token = "bad\r\ntoken"
        self.assertEqual(self.account.poll(pin)["state"], "error")
        self.assertEqual(plexguide.account_token(), "")

    def test_a_sign_out_during_the_check_wins(self):
        pin = self.account.start()["pin_id"]
        self.tv.token = "tok-account"
        real = self.account._pin_token

        def checked(pin_id):
            token = real(pin_id)
            self.account.sign_out()
            return token
        with mock.patch.object(self.account, "_pin_token", checked):
            got = self.account.poll(pin)
        self.assertEqual(got["state"], "error")
        self.assertIn("superseded", got["message"])
        self.assertEqual(plexguide.account_token(), "")
        self.assertEqual(self.done, [])


class KeptTokenTest(Base):
    def test_the_daily_cleanup_keeps_the_sign_in(self):
        from app import cleanup
        plexguide.save_account("tok-account")
        old = 946684800     # the file's age must not matter
        os.utime(plexguide.account_path(), (old, old))
        cleanup.run({"plex_guide": {"enabled": False}}, self.data, tmp_dir=os.path.join(self.data, "tmp"))
        self.assertEqual(plexguide.account_token(), "tok-account")

    def test_a_broken_token_file_is_no_sign_in(self):
        with open(plexguide.account_path(), "w") as handle:
            handle.write("{not json")
        self.assertEqual(plexguide.account_token(), "")


class StatusTest(Base):
    CONFIG = {"plex_guide": {"enabled": True}, "channels": []}

    def status(self):
        return plexjob.status(self.CONFIG)

    def test_not_connected_without_a_sign_in(self):
        got = self.status()
        self.assertEqual((got["connected"], got["via"]), (False, ""))

    def test_connected_by_the_account(self):
        plexguide.save_account("tok-account")
        got = self.status()
        self.assertEqual((got["connected"], got["via"]), (True, "account"))

    def test_the_status_never_holds_a_token(self):
        plexguide.save_account("tok-account")
        self.assertNotIn("tok-", repr(self.status()))

    def test_the_job_reads_the_stations_with_the_account(self):
        plexguide.save_account("tok-account")
        used = []
        config = dict(self.CONFIG, gracenote={"regions": [{"country": "USA", "postal": "10001"}]})
        with mock.patch.object(plexjob, "own_programs", lambda start, stop: {}), \
                mock.patch.object(plexguide, "region_stations", lambda config, token, now=None: used.append(token) or []):
            plexjob.run(config)
        self.assertEqual(used, ["tok-account"])


if __name__ == "__main__":
    unittest.main()
