"""Requests carry the user record and its open profile, and what they store names users by id."""
import time
import unittest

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


class RecordingOwnerTests(RecordingsCase):
    def test_recording_owner_is_the_user_id(self):
        mine = self.started(self.rae)
        self.assertEqual(self.app.recorders.store.get(mine)["owner"], self.app.users.id_of("Rae"))
        status, answer = self.ask("POST", "/recordings", None, {"channel": 3, "end": time.time() + 600})
        self.assertEqual(status, 201, answer)
        self.assertEqual(self.app.recorders.store.get(answer["id"])["owner"], self.app.users.default()["id"])


if __name__ == "__main__":
    unittest.main()
