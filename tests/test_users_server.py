"""Requests carry the user record and its open profile, and what they store names users by id."""
import json
import time
import unittest
from unittest import mock

from app import auth
from app import clientapi
from tests.test_recordings_api import RecordingsCase
from tests.test_server_api import ApiTestCase
from tests.test_auth_server import remote

PASSWORD = "s3cret-pass"


class UsersServerTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.users = self.app.users
        self.users.add("Keith", PASSWORD)
        self.users.add("Sam", PASSWORD, "recorder")
        self.sam = self.users.id_of("Sam")

    def ask(self, method, path, token=None, body=None, **headers):
        if token:
            headers["Authorization"] = "Bearer " + token
        status, data, _ = self.request(method, "/client/v1" + path, body, headers)
        return status, data

    def login(self, name="Sam"):
        status, data = self.ask("POST", "/login", body={"name": name, "password": PASSWORD,
                                                        "device_name": "Phone", "kind": "app"})
        self.assertEqual(status, 200, data)
        return data["token"]

    def test_a_sign_in_stores_ids(self):
        self.login()
        device, = self.app.devices.list()
        self.assertEqual((device["user"], device["profile"]), (self.sam, self.users.profile(self.sam, None)["id"]))
        self.request("POST", "/api/auth/login", {"name": "Sam", "password": PASSWORD})
        self.assertEqual([v["user"] for v in self.app.sessions.items.values()], [self.sam])
        self.assertEqual(self.request("GET", "/api/devices")[1]["devices"][0]["user"], "Sam")   # the page shows names

    def test_blocked_user_token_is_refused(self):
        token = self.login()
        self.users.set_blocked("Sam", True)
        self.assertEqual(self.ask("GET", "/me", token), (401, {"error": "this device is not signed in"}))

    def test_blocked_user_session_is_signed_out(self):
        cookie = {"Cookie": "%s=%s" % (auth.COOKIE, self.app.sessions.create(self.sam))}
        with remote():
            self.assertEqual(self.request("GET", "/api/auth/me", headers=cookie)[1]["user"], "Sam")
            self.users.set_blocked("Sam", True)
            self.assertIsNone(self.request("GET", "/api/auth/me", headers=cookie)[1]["user"])

    def test_blocked_user_media_address_is_refused(self):
        device_id, _ = self.app.devices.create(self.sam, "TV", "tv", "viewer")
        t = clientapi.mint(self.app.identity["key"], device_id, "abc")
        self.users.set_blocked("Sam", True)
        status, data, _ = self.request("GET", "/stream/abc.m3u8?t=" + t)
        self.assertEqual(status, 403)
        self.assertIn("This channel is not shared with you.", str(data))

    def test_profile_ceiling_lowers_the_device(self):
        token = self.login()
        pid = self.users.add_profile("Sam", "Kids")
        self.users.set_profile("Sam", pid, role="viewer")
        self.app.devices.set_profile(self.app.devices.list()[0]["id"], pid)
        status, me = self.ask("GET", "/me", token)
        self.assertEqual((status, me["role"], me["profile_id"]), (200, "viewer", pid))
        self.assertNotIn("email", me)   # below its account's role

    def test_deleted_profile_falls_to_the_owner_profile(self):
        token = self.login()
        pid = self.users.add_profile("Sam", "Kids")
        self.app.devices.set_profile(self.app.devices.list()[0]["id"], pid)
        self.users.delete_profile("Sam", pid)
        status, me = self.ask("GET", "/me", token)
        self.assertEqual((status, me["profile_id"]), (200, self.users.profile("Sam", None)["id"]))

    def test_home_cap_is_the_default_users_role(self):
        self.users.set_role(self.users.default()["id"], "viewer")
        status, answer = self.ask("POST", "/profiles/select", body={"name": "Keith"})
        self.assertEqual((status, answer["user"], answer["role"]), (200, "Keith", "viewer"), answer)
        self.assertEqual(self.app.devices.list()[0]["user"], self.users.id_of("Keith"))

    def test_the_check_names_the_profile(self):
        self.users.set_pin("Keith", "246824")
        owner = self.users.profile("Keith", None)["id"]
        with mock.patch.object(self.users, "check_pin", wraps=self.users.check_pin) as check:
            self.assertEqual(self.ask("POST", "/profiles/select", body={"name": "Keith", "pin": "246824"})[0], 200)
        self.assertEqual(check.call_args.args[2], owner)

    def test_rename_keeps_devices_signed_in(self):
        token = self.login()
        self.users.rename("Sam", "Samantha")
        status, me = self.ask("GET", "/me", token)
        self.assertEqual((status, me["user"]), (200, "Samantha"))

    def test_deleting_a_user_ends_its_devices_and_sessions(self):
        token = self.login()
        self.request("POST", "/api/auth/login", {"name": "Sam", "password": PASSWORD})
        self.assertEqual(self.request("DELETE", "/api/users/Sam")[0], 200)
        self.assertEqual((self.app.devices.list(), self.app.sessions.items), ([], {}))
        self.assertEqual(self.ask("GET", "/me", token)[0], 401)


class NoIdTests(ApiTestCase):
    """users.json from before ids, the migration not run (main.migrate_users logs a failure and serves anyway)."""
    ask = UsersServerTests.ask
    login = UsersServerTests.login

    def setUp(self):
        super().setUp()
        self.users = self.app.users
        rows = [{"name": "Keith", "role": "admin", "hash": auth.hash_password(PASSWORD),
                 "pin": auth.hash_password("246824"), "pin_digits": 6},
                {"name": "Sam", "role": "viewer", "hash": auth.hash_password(PASSWORD)}]
        with open(self.users.path, "w") as handle:
            json.dump(rows, handle)

    def device(self, name, role):
        """Made directly, as an unmigrated devices.json holds it: by name."""
        return self.app.devices.create(name, name, "tv", role)[1]

    def test_a_viewer_cannot_set_the_admins_pin(self):
        token = self.device("Sam", "viewer")
        status, _, _ = self.request("PUT", "/api/users/Keith/pin", {"pin": "999999"}, {"Authorization": "Bearer " + token})
        self.assertEqual(status, 403)
        self.assertTrue(self.users.check_pin("Keith", "246824"))

    def test_a_viewer_lists_only_its_own_devices(self):
        self.device("Keith", "admin")
        token = self.device("Sam", "viewer")
        status, data, _ = self.request("GET", "/api/devices", headers={"Authorization": "Bearer " + token})
        self.assertEqual((status, [d["user"] for d in data["devices"]]), (200, ["Sam"]))

    def test_a_client_sign_in_works(self):
        status, me = self.ask("GET", "/me", self.login())
        self.assertEqual((status, me["user"]), (200, "Sam"))

    def test_a_web_sign_in_gives_a_session(self):
        _, _, res = self.request("POST", "/api/auth/login", {"name": "Sam", "password": PASSWORD})
        cookie = {"Cookie": res.getheader("Set-Cookie").split(";")[0]}
        with remote():
            self.assertEqual(self.request("GET", "/api/auth/me", headers=cookie)[1]["user"], "Sam")


class RecordingOwnerTests(RecordingsCase):
    def test_recording_owner_is_the_user_id(self):
        mine = self.started(self.rae)
        self.assertEqual(self.app.recorders.store.get(mine)["owner"], self.app.users.id_of("Rae"))
        status, answer = self.ask("POST", "/recordings", None, {"channel": 3, "end": time.time() + 600})
        self.assertEqual(status, 201, answer)
        self.assertEqual(self.app.recorders.store.get(answer["id"])["owner"], self.app.users.default()["id"])


if __name__ == "__main__":
    unittest.main()
