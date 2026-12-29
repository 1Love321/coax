"""Requests carry the user record and its open profile, and what they store names users by id."""
import contextlib
import json
import os
import time
import unittest
from unittest import mock

from app import access as accessmod
from app import auth
from app import clientapi
from app import server as servermod
from tests.test_pvr_api import _channel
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
        self.users.update("Sam", blocked=True)
        self.assertEqual(self.ask("GET", "/me", token), (401, {"error": "this device is not signed in"}))

    def test_blocked_user_session_is_signed_out(self):
        cookie = {"Cookie": "%s=%s" % (auth.COOKIE, self.app.sessions.create(self.sam))}
        with remote():
            self.assertEqual(self.request("GET", "/api/auth/me", headers=cookie)[1]["user"], "Sam")
            self.users.update("Sam", blocked=True)
            self.assertIsNone(self.request("GET", "/api/auth/me", headers=cookie)[1]["user"])

    def test_a_device_that_survived_a_block_is_refused_its_media_address(self):
        device_id, _ = self.app.devices.create(self.sam, "TV", "tv", "viewer")
        t = clientapi.mint(self.app.identity["key"], device_id, "abc")
        self.users.update("Sam", blocked=True)
        status, data, _ = self.request("GET", "/stream/abc.m3u8?t=" + t)
        self.assertEqual(status, 403)
        self.assertIn("This channel is not shared with you.", str(data))

    def test_blocking_through_the_web_route_ends_the_media_address_away_from_home(self):
        device_id, _ = self.app.devices.create(self.sam, "TV", "tv", "viewer")
        t = clientapi.mint(self.app.identity["key"], device_id, "abc")
        self.assertEqual(self.request("PUT", "/api/users/" + self.sam, {"blocked": True})[0], 200)
        with remote():
            self.assertEqual(self.request("GET", "/stream/abc.m3u8?t=" + t)[0], 401)

    def test_profile_ceiling_lowers_the_device(self):
        token = self.login()
        pid = self.users.add_profile("Sam", "Kids")
        self.users.set_profile("Sam", pid, role="viewer")
        self.app.devices.set_profile(self.app.devices.list()[0]["id"], pid)
        status, me = self.ask("GET", "/me", token)
        self.assertEqual((status, me["role"], me["profile_id"]), (200, "viewer", pid))
        self.assertNotIn("email", me)   # below its account's role

    def test_a_device_whose_profile_is_gone_is_signed_out(self):
        token = self.login()
        pid = self.users.add_profile("Sam", "Kids")
        device = self.app.devices.list()[0]["id"]
        self.app.devices.set_profile(device, pid)
        t = clientapi.mint(self.app.identity["key"], device, "abc")
        self.users.delete_profile("Sam", pid)   # not through the route, so the device is still stored
        self.assertEqual(self.ask("GET", "/me", token), (401, {"error": "this device is not signed in"}))
        with remote():
            self.assertEqual(self.request("GET", "/stream/abc.m3u8?t=" + t)[0], 401)
        self.app.devices.set_profile(device, None)   # a device from before profiles is on the main one
        self.assertEqual(self.ask("GET", "/me", token)[1]["profile_id"], self.users.profile("Sam", None)["id"])

    def test_home_cap_is_the_default_users_role(self):
        self.users.set_role(self.users.default()["id"], "viewer")
        status, answer = self.ask("POST", "/profiles/select", body={"name": "default"})
        self.assertEqual((status, answer["user"], answer["role"]), (200, "default", "viewer"), answer)
        self.assertEqual(self.app.devices.list()[0]["user"], self.users.default()["id"])

    def test_a_new_role_for_the_default_user_keeps_its_devices(self):
        token = self.ask("POST", "/profiles/select", body={"name": "default"})[1]["token"]
        uid = self.users.default()["id"]
        for path, body, role in (("/api/users/%s" % uid, {"role": "viewer"}, "viewer"),
                                 ("/api/users/default/role", {"role": "recorder"}, "recorder")):
            self.assertEqual(self.request("PUT", path, body)[0], 200)
            status, me = self.ask("GET", "/me", token)
            self.assertEqual((status, me.get("role")), (200, role), path)

    def test_a_raised_default_role_reaches_the_home_devices_made_below_it(self):
        uid = self.users.default()["id"]
        self.users.set_role(uid, "viewer")
        token = self.ask("POST", "/profiles/select", body={"name": "default"})[1]["token"]
        for path, body, role in (("/api/users/%s" % uid, {"role": "recorder"}, "recorder"),
                                 ("/api/users/default/role", {"role": "admin"}, "admin")):
            self.assertEqual(self.request("PUT", path, body)[0], 200)
            self.assertEqual(self.ask("GET", "/me", token)[1].get("role"), role, path)

    def test_a_home_device_is_offered_no_account_change(self):
        token = self.ask("POST", "/profiles/select", body={"name": "default"})[1]["token"]
        self.assertNotIn("email", self.ask("GET", "/me", token)[1])
        refused = (403, {"error": "sign in to change your account"})
        self.assertEqual(self.ask("PUT", "/me", token, {"email": "a@example.com"}), refused)
        self.assertEqual(self.ask("PUT", "/me/password", token, {"current": "", "password": PASSWORD}), refused)
        self.assertIn("email", self.ask("GET", "/me", self.login())[1])

    def test_a_report_names_nobody_in_the_household(self):
        self.users.add_profile("Sam", "Rosalind")
        self.users.update(self.users.default()["id"], name="Grandma")
        status, out = self.ask("POST", "/report/preview", self.login(),
                               {"what": "Grandma and Rosalind lost Sam's default channel", "log": ""})
        self.assertEqual((status, out["what"]),
                         (200, "<private> and <private> lost <private>'s default channel"))

    def test_a_default_user_made_late_follows_the_home_setting(self):
        """As after a cut-short migration: no default user is on disk when the first home request asks for one."""
        self.store.update(lambda cfg: cfg["access"].update(home_device_admin=False))
        status, answer = self.ask("POST", "/profiles/select", body={"name": "default"})
        self.assertEqual((status, answer.get("role")), (200, "viewer"), answer)

    def test_a_profile_deleted_mid_request_never_becomes_the_main_one(self):
        pid = self.users.add_profile("Sam", "Kids")
        self.users.set_profile("Sam", pid, role="viewer")
        token = self.login()
        self.app.devices.set_profile(self.app.devices.list()[0]["id"], pid)
        with self.deleted_after_the_check(pid):
            status, me = self.ask("GET", "/me", token)
        self.assertEqual((status, me.get("profile"), me.get("role")), (200, "Kids", "viewer"), me)

    def deleted_after_the_check(self, pid):
        check = servermod.Handler._profile_gone

        def gone(account, profile):
            answer = check(account, profile)
            self.users.delete_profile(account["id"], pid)
            return answer
        return mock.patch.object(servermod.Handler, "_profile_gone", staticmethod(gone))

    def test_the_check_names_the_profile(self):
        self.users.set_pin("Sam", "246824")
        token, owner = self.login(), self.users.profile("Sam", None)["id"]
        with mock.patch.object(self.users, "check_pin", wraps=self.users.check_pin) as check:
            self.assertEqual(self.ask("POST", "/profiles/select", token, {"name": "Sam", "pin": "246824"})[0], 200)
        self.assertEqual(check.call_args.args[2], owner)

    def test_rename_keeps_devices_signed_in(self):
        token = self.login()
        self.users.update("Sam", name="Samantha")
        status, me = self.ask("GET", "/me", token)
        self.assertEqual((status, me["user"]), (200, "Samantha"))

    def test_deleting_a_user_ends_its_devices_and_sessions(self):
        token = self.login()
        self.request("POST", "/api/auth/login", {"name": "Sam", "password": PASSWORD})
        self.assertEqual(self.request("DELETE", "/api/users/Sam")[0], 200)
        self.assertEqual((self.app.devices.list(), self.app.sessions.items), ([], {}))
        self.assertEqual(self.ask("GET", "/me", token)[0], 401)


class ProfileRouteTests(ApiTestCase):
    """Profiles belong to the signed-in user."""
    ask = UsersServerTests.ask
    login = UsersServerTests.login
    REFUSED = (403, {"error": "Only this account's main profile can change profiles."})

    def setUp(self):
        super().setUp()
        self.users = self.app.users
        self.users.add("Keith", PASSWORD)
        self.users.add("Dana", PASSWORD, "recorder")
        self.kids = self.users.add_profile("Dana", "Kids")

    def pick(self, token=None, **body):
        return self.ask("POST", "/profiles/select", token, body)

    def link(self, approver=None, **body):
        """A TV's token, linked by the approver (a device token; None: at home without a sign-in)."""
        link = self.ask("POST", "/link/start", body={"device_name": "Den TV", "kind": "tv"})[1]
        status, answer = self.ask("POST", "/link/approve", approver, dict(body, user_code=link["user_code"]))
        self.assertEqual(status, 200, answer)
        return self.ask("POST", "/link/poll", body={"device_code": link["device_code"]})[1]["token"]

    def me(self, token=None):
        return self.ask("GET", "/me", token)[1]

    def test_a_profile_deleted_during_a_link_expires_it(self):
        approver = self.login("Dana")
        self.assertEqual(self.pick(approver, id=self.kids)[0], 200)
        link = self.ask("POST", "/link/start", body={"device_name": "Den TV", "kind": "tv"})[1]
        status, answer = self.ask("POST", "/link/approve", approver, {"user_code": link["user_code"]})
        self.assertEqual(status, 200, answer)
        with UsersServerTests.deleted_after_the_check(self, self.kids):
            status, answer = self.ask("POST", "/link/poll", body={"device_code": link["device_code"]})
        self.assertEqual((status, answer), (200, {"status": "expired"}))
        self.assertEqual(len(self.app.devices.list()), 1)

    def test_profiles_lists_only_the_callers_user(self):
        status, answer = self.ask("GET", "/profiles", self.login("Dana"))
        owner = self.users.profile("Dana", None)["id"]
        self.assertEqual((status, answer), (200, [
            {"id": owner, "name": "Dana", "role": "recorder", "pin": False, "owner": True},
            {"id": self.kids, "name": "Kids", "role": "recorder", "pin": False, "owner": False}]))
        self.users.set_profile("Dana", self.kids, role="viewer")
        self.assertEqual(self.ask("GET", "/profiles", self.login("Dana"))[1][1]["role"], "viewer")

    def test_select_cannot_reach_another_users_profile(self):
        token = self.login("Dana")
        other = self.users.profile("Keith", None)["id"]
        for body in ({"id": other}, {"name": "Keith"}, {"id": "p_nope"}, {"id": 5}, {}):
            self.assertEqual(self.pick(token, **body), (404, {"error": "no such profile"}), body)
        self.assertEqual(self.me(token)["user"], "Dana")
        status, answer = self.pick(token, id=self.kids)
        self.assertEqual((status, answer["user"], answer["profile"], answer["profile_id"]),
                         (200, "Dana", "Kids", self.kids))
        self.assertEqual(self.pick(token, name="dana")[1]["profile"], "Dana")

    def test_home_without_token_gets_the_default_user(self):
        self.assertEqual([p["name"] for p in self.ask("GET", "/profiles")[1]], ["default"])
        status, answer = self.pick(name="default")
        self.assertEqual((status, answer["user"], answer["profile"]), (200, "default", "default"), answer)
        self.assertEqual(self.app.devices.list()[0]["user"], self.users.default()["id"])
        self.assertEqual(self.pick(name="Keith")[0], 404)

    def test_select_with_pin_and_wrong_pin(self):
        self.users.set_pin("Dana", "1111", self.kids)
        token = self.login("Dana")
        self.assertEqual(self.pick(token, id=self.kids, pin="2222"), (403, {"error": "Wrong PIN."}))
        self.assertEqual(self.pick(token, id=self.kids)[0], 403)
        self.assertEqual(self.pick(token, id=self.kids, pin="1111")[0], 200)

    def test_pin_tries_are_counted_per_profile_not_per_name(self):
        theirs = self.users.add_profile("Keith", "Kids")
        self.users.set_pin("Keith", "135713", theirs)
        self.users.set_pin("Dana", "1111", self.kids)
        mine, other = self.login("Dana"), self.login("Keith")
        for _ in range(auth.FAIL_LIMIT):
            self.app.pin_fails.clear("127.0.0.1")
            self.assertEqual(self.pick(mine, id=self.kids, pin="2222")[0], 403)
        self.app.pin_fails.clear("127.0.0.1")
        self.assertEqual(self.pick(other, id=theirs, pin="135713")[0], 200)

    def test_a_user_blocked_during_the_pick_is_refused_and_keeps_its_device(self):
        token, real = self.login("Dana"), self.app.devices.set_profile

        def slow(*args, **kwargs):
            made = real(*args, **kwargs)
            self.users.update("Dana", blocked=True)
            return made
        with mock.patch.object(self.app.devices, "set_profile", slow):
            self.assertEqual(self.pick(token, id=self.kids)[0], 403)
        self.assertEqual(len(self.app.devices.list()), 1)

    def test_only_the_owner_profile_manages_profiles(self):
        token = self.login("Dana")
        status, made = self.ask("POST", "/profiles", token, {"name": "Guest"})
        self.assertEqual((status, made["name"], made["role"], made["owner"]), (200, "Guest", "recorder", False))
        with open(os.path.join(os.path.dirname(__file__), "fixtures", "clientapi", "profile.json")) as handle:
            self.assertEqual({k: type(v) for k, v in made.items()}, {k: type(v) for k, v in json.load(handle).items()})
        status, changed = self.ask("PUT", "/profiles/" + made["id"], token,
                                   {"name": "Visitor", "role": "viewer", "pin": "1234", "cut": ["3"], "owner": True})
        self.assertEqual((status, changed), (200, dict(made, name="Visitor", role="viewer", pin=True)))
        self.assertEqual(self.users.profile("Dana", made["id"])["cut"], ["3"])
        self.assertFalse(self.ask("PUT", "/profiles/" + made["id"], token, {"pin": None})[1]["pin"])
        other = self.users.profile("Keith", None)["id"]
        for method in ("PUT", "DELETE"):
            self.assertEqual(self.ask(method, "/profiles/" + other, token, {"name": "x"}),
                             (404, {"error": "no such profile"}), method)
        owner = self.users.profile("Dana", None)["id"]
        self.assertEqual(self.ask("DELETE", "/profiles/" + owner, token)[0], 400)
        self.assertEqual(self.ask("PUT", "/profiles/" + owner, token, {"role": "viewer"})[0], 400)
        self.assertEqual(self.ask("POST", "/profiles", token, {"name": "kids"})[0], 400)
        self.assertEqual(self.pick(token, id=self.kids)[0], 200)   # no ceiling, and still not the owner's say
        for method, path in (("POST", "/profiles"), ("PUT", "/profiles/" + made["id"]), ("DELETE", "/profiles/" + made["id"])):
            self.assertEqual(self.ask(method, path, token, {"name": "New"}), self.REFUSED, method)
        self.assertEqual(self.ask("POST", "/profiles", body={"name": "New"}), self.REFUSED)   # at home, no token
        tv = self.link(self.login("Dana"), role="viewer")   # the owner profile, on a device below its account's role
        self.assertEqual(self.ask("POST", "/profiles", tv, {"name": "New"}), self.REFUSED)
        self.assertEqual([p["name"] for p in self.users.get("Dana")["profiles"]], ["Dana", "Kids", "Visitor"])

    def test_another_profile_changes_nothing_of_the_account(self):
        token = self.login("Keith")
        kids = self.users.add_profile("Keith", "Kids")   # an admin's, without a ceiling
        self.assertEqual(self.pick(token, id=kids)[0], 200)
        device = self.app.devices.list()[0]["id"]
        changed = {"password": "another-pass"}
        for method, path, body in (("PUT", "/api/users/Keith", changed), ("PUT", "/api/users/Dana", changed),
                                   ("PUT", "/api/users/Keith/role", {"role": "viewer"}),
                                   ("PUT", "/api/users/Dana/role", {"role": "viewer"}), ("DELETE", "/api/users/Dana", None),
                                   ("POST", "/api/users/Keith/app-password", {}), ("DELETE", "/api/users/Keith/app-password", None),
                                   ("POST", "/api/users", {"name": "Eve", "password": PASSWORD}),
                                   ("PUT", "/api/users/Keith/pin", {"pin": "246824"}), ("DELETE", "/api/users/Keith/pin", None),
                                   ("PUT", "/api/users/Dana/pin", {"pin": "246824"}),
                                   ("PUT", "/api/devices/" + device, {"name": "x"}), ("DELETE", "/api/devices/" + device, None),
                                   ("PUT", "/client/v1/me", {"email": "a@b.c"}),
                                   ("PUT", "/client/v1/me/password", {"current": PASSWORD, "password": "another-pass"})):
            status = self.request(method, path, body, {"Authorization": "Bearer " + token})[0]
            self.assertEqual(status, 403, (method, path))
        self.assertNotIn("email", self.me(token))
        self.assertEqual(self.users.check("Keith", PASSWORD), "Keith")

    def test_only_the_main_profile_is_a_manager_or_admin(self):
        token = self.login("Keith")
        owner = self.users.profile("Keith", None)["id"]
        kids = self.users.add_profile("Keith", "Kids")
        self.users.update("Keith", grants={"lineups": [], "add": [], "cut": []})
        self.assertEqual([p["role"] for p in self.ask("GET", "/profiles", token)[1]], ["admin", "recorder"])
        for pid, role, free in ((kids, "recorder", False), (owner, "admin", True)):
            self.assertEqual(self.pick(token, id=pid)[1]["role"], role)
            self.assertEqual(self.me(token)["role"], role)
            user, profile = self.users.get("Keith"), self.users.profile("Keith", pid)
            self.assertEqual(accessmod.unfiltered(user, profile), free)
            self.assertEqual(accessmod.channels({"channels": [{"id": 1}], "lineups": []}, user, profile),
                             None if free else set())
            self.assertEqual(accessmod.role(user, profile, "admin", True, None), role)

    def test_a_home_link_needs_the_main_profiles_pin(self):
        self.users.set_pin(self.users.default()["id"], "246824")
        link = self.ask("POST", "/link/start", body={"device_name": "Den TV", "kind": "tv"})[1]

        def approve(**body):
            return self.ask("POST", "/link/approve", body=dict(body, user_code=link["user_code"]))
        self.assertEqual(approve(), (403, {"error": "This profile needs its PIN."}))
        self.assertEqual(approve(pin="1111"), (403, {"error": "Wrong PIN."}))
        self.assertEqual(self.ask("POST", "/link/poll", body={"device_code": link["device_code"]})[1], {"status": "pending"})
        self.assertEqual(approve(pin="246824")[0], 200)
        self.app.pin_fails.clear("127.0.0.1")
        for _ in range(auth.FAIL_LIMIT):
            self.assertEqual(approve(pin="1111")[0], 403)
        self.assertEqual(approve(pin="246824")[0], 429)

    def test_the_default_users_device_has_no_password_to_change(self):
        token = self.pick(name="default")[1]["token"]
        status, answer = self.ask("PUT", "/me/password", token, {"current": PASSWORD, "password": "another-pass"})
        self.assertEqual(status, 403, answer)
        self.assertEqual(self.users.check("default", "another-pass"), None)

    def test_a_profile_change_is_saved_whole_or_not_at_all(self):
        token = self.login("Keith")
        pid = self.users.add_profile("Keith", "Guest")
        owner = self.users.profile("Keith", None)["id"]
        self.assertEqual(self.ask("PUT", "/profiles/" + owner, token, {"name": "x", "pin": "1234"})[0], 400)   # an admin's
        self.assertEqual((self.users.profile("Keith", owner)["name"], self.users.profile("Keith", owner)["pin"]),
                         ("Keith", False))
        path = "/profiles/" + pid
        for bad in ({"pin": "12"}, {"pin": 1234}, {"role": "owner"}, {"cut": [3]}, {"name": ""}):
            self.assertEqual(self.ask("PUT", path, token, dict({"name": "x"}, **bad))[0], 400, bad)
        self.assertEqual(self.users.profile("Keith", pid)["name"], "Guest")
        self.assertEqual(self.ask("PUT", path, token, {"role": "viewer", "pin": "1234"})[0], 200)
        answer = self.ask("PUT", path, token, {"role": None})[1]   # never a manager, so its short PIN will do
        self.assertEqual((answer["role"], answer["pin"]), ("recorder", True))

    def test_deleting_a_profile_signs_its_devices_out(self):
        token = self.login("Dana")
        moved = self.login("Dana")
        self.assertEqual(self.pick(moved, id=self.kids)[0], 200)
        link = self.ask("POST", "/link/start", body={"device_name": "Den TV", "kind": "tv"})[1]
        self.assertEqual(self.ask("POST", "/link/approve", moved, {"user_code": link["user_code"]})[0], 200)
        self.assertEqual(self.ask("DELETE", "/profiles/" + self.kids, token), (200, {}))
        self.assertEqual(self.ask("GET", "/me", moved)[0], 401)
        self.assertEqual(self.ask("GET", "/me", token)[0], 200)
        # A TV approved from the deleted profile and not collected yet gets nothing.
        self.assertEqual(self.ask("POST", "/link/poll", body={"device_code": link["device_code"]})[1], {"status": "expired"})
        self.assertEqual(len(self.app.devices.list()), 1)

    def test_me_names_user_and_profile(self):
        token = self.login("Dana")
        self.pick(token, id=self.kids)
        me = self.me(token)
        self.assertEqual((me["user"], me["user_id"], me["profile"], me["profile_id"]),
                         ("Dana", self.users.id_of("Dana"), "Kids", self.kids))
        self.assertFalse({"user_id", "profile", "profile_id"} & set(self.me()))   # at home, no token

    def test_explicit_viewer_link_stays_limited_after_default_role_changes(self):
        uid = self.users.default()["id"]
        self.users.set_role(uid, "admin")
        token = self.link(role="viewer")
        for role in ("viewer", "admin"):
            self.assertEqual(self.request("PUT", "/api/users/%s" % uid, {"role": role})[0], 200)
            self.assertEqual(self.me(token)["role"], "viewer")

    def test_home_link_goes_to_the_default_user(self):
        self.users.update("Dana", blocked=True)
        for name in ("Keith", "Dana"):   # ignored, whoever it names
            self.assertEqual(self.me(self.link(name=name))["user"], "default")

    def test_a_tv_lands_on_the_approvers_profile(self):
        self.users.set_pin("Dana", "1111")
        phone = self.login("Dana")
        self.pick(phone, id=self.kids)
        self.assertEqual(self.me(self.link(phone))["profile_id"], self.kids)

    def test_a_tv_keeps_the_pin_of_the_approvers_profile(self):
        self.users.set_pin("Dana", "1111", self.kids)
        tv = self.link(self.login("Dana"), role="viewer")
        self.assertEqual((self.pick(tv, id=self.kids, pin="1111")[1]["role"], self.me(tv)["role"]), ("recorder", "recorder"))
        second = self.link(tv)
        me = self.me(second)
        self.assertEqual((me["profile_id"], me["role"]), (self.kids, "recorder"))
        self.users.set_pin("Dana", "2222", self.kids)
        self.assertEqual(self.me(second)["role"], "viewer")


class UserApiTests(ApiTestCase):
    """The admin routes the Users page calls."""
    ask = UsersServerTests.ask
    login = UsersServerTests.login

    def setUp(self):
        super().setUp()
        self.users = self.app.users
        self.users.add("Keith", PASSWORD)
        self.users.add("Dana", PASSWORD, "recorder")
        self.dana = self.users.id_of("Dana")

    def api(self, method, path, body=None, token=None):
        headers = {"Authorization": "Bearer " + token} if token else {}
        return self.request(method, "/api" + path, body, headers)[:2]

    def account(self, key="Dana"):
        return self.users.get(key)

    def test_put_changes_only_sent_fields(self):
        before = self.account()
        status, answer = self.api("PUT", "/users/" + self.dana, {"name": "Dee"})
        self.assertEqual((status, set(answer)), (200, {"users", "apps", "accounts"}), answer)
        self.assertEqual(self.account(self.dana), dict(before, name="Dee"))

    def test_put_ignores_unknown_fields(self):
        before = self.account()
        status, _ = self.api("PUT", "/users/Dana", {"default": True, "id": "u_x", "hash": "x", "profiles": []})
        self.assertEqual((status, self.account()), (200, before))

    def test_put_is_all_or_nothing(self):
        token, before = self.login("Dana"), self.account()
        for bad in ({"role": "boss"}, {"blocked": "false"}, {"grants": {}}, {"password": "short"}, {"name": "Keith"}):
            body = dict({"name": "Dee", "password": "another-pass"}, **bad)
            self.assertEqual(self.api("PUT", "/users/Dana", body)[0], 400, bad)
            self.assertEqual(self.account(), before, bad)
        self.assertEqual(self.ask("GET", "/me", token)[0], 200)

    def test_put_name_and_password_together_signs_out(self):
        token = self.login("Dana")
        self.assertEqual(self.api("PUT", "/users/Dana", {"name": "Dee", "password": "another-pass"})[0], 200)
        self.assertEqual(self.ask("GET", "/me", token)[0], 401)
        self.assertEqual(self.users.check("Dee", "another-pass"), "Dee")

    def test_grants_change_keeps_the_user_signed_in(self):
        token = self.login("Dana")
        grants = {"lineups": ["main"], "add": [], "cut": ["3"]}
        self.assertEqual(self.api("PUT", "/users/Dana", {"grants": grants, "name": "Dee"})[0], 200)
        self.assertEqual(self.account("Dee")["grants"], grants)
        self.assertEqual(self.ask("GET", "/me", token)[0], 200)

    def test_block_signs_out_and_refuses_sign_in(self):
        self.login("Dana")
        self.assertEqual(self.api("PUT", "/users/Dana", {"blocked": True})[0], 200)
        self.assertEqual(self.app.devices.list(), [])
        self.assertEqual(self.ask("POST", "/login", body={"name": "Dana", "password": PASSWORD,
                                                          "device_name": "Phone", "kind": "app"})[0], 401)
        self.assertEqual(self.api("PUT", "/users/Dana", {"blocked": False})[0], 200)
        self.login("Dana")

    def test_default_user_role_is_editable_but_it_cannot_be_blocked_or_deleted(self):
        key = self.users.default()["id"]
        self.assertEqual(self.api("PUT", "/users/" + key, {"role": "viewer"})[0], 200)
        self.assertEqual(self.users.default()["role"], "viewer")
        self.assertEqual(self.api("PUT", "/users/" + key, {"blocked": True}),
                         (400, {"error": "The default user cannot be blocked."}))
        self.assertEqual(self.api("DELETE", "/users/" + key),
                         (400, {"error": "The default user cannot be deleted."}))

    def test_an_account_without_an_id_is_not_renamed(self):
        with open(self.users.path) as handle:
            records = json.load(handle)
        for record in records:
            del record["id"]
        with open(self.users.path, "w") as handle:
            json.dump(records, handle)
        self.assertEqual(self.api("PUT", "/users/Dana", {"name": "Dee"}),
                         (400, {"error": "Restart coax before renaming this account."}))
        self.assertEqual(self.api("PUT", "/users/Dana", {"name": "Dana", "role": "viewer"})[0], 200)

    def test_list_never_holds_a_hash_or_pin(self):
        self.users.set_pin("Dana", "246824")
        app = self.users.new_app_password("Dana")
        token = self.login("Dana")
        self.login("Dana")
        status, answer = self.api("GET", "/users")
        self.assertEqual(status, 200)
        text = json.dumps(answer)
        with open(self.users.path) as handle:
            record = next(u for u in json.load(handle) if u["name"] == "Dana")
        for secret in (app, token, PASSWORD, "246824", record["hash"], record["app"], record["profiles"][0]["pin"],
                       "pin_digits", '"hash"'):
            self.assertNotIn(secret, text)
        dana = next(a for a in answer["accounts"] if a["name"] == "Dana")
        self.assertEqual((dana["pin"], dana["app"], dana["devices"]), (True, True, 2))
        self.assertEqual(dana["used"], max(d["used"] for d in self.app.devices.list(self.dana)))
        keith = next(a for a in answer["accounts"] if a["name"] == "Keith")
        self.assertEqual((keith["devices"], keith["used"]), (0, 0))

    def test_profile_routes_for_another_user(self):
        status, made = self.api("POST", "/users/Dana/profiles", {"name": "Kids"})
        self.assertEqual((status, made["name"], made["owner"]), (200, "Kids", False), made)
        path = "/users/%s/profiles/%s" % (self.dana, made["id"])
        status, changed = self.api("PUT", path, {"name": "Guest", "role": "viewer", "pin": "1234", "cut": ["3"]})
        self.assertEqual((status, changed), (200, dict(made, name="Guest", role="viewer", pin=True)))
        phone, tv = self.login("Dana"), self.login("Dana")
        self.app.devices.set_profile(self.app.devices.list()[1]["id"], made["id"])
        self.assertEqual(self.api("DELETE", path), (200, {}))
        self.assertEqual((self.ask("GET", "/me", phone)[0], self.ask("GET", "/me", tv)[0]), (200, 401))
        self.assertEqual(len(self.app.devices.list()), 1)
        self.assertEqual(self.api("PUT", path, {"name": "x"})[0], 404)
        self.assertEqual(self.api("DELETE", path)[0], 404)
        owner = self.users.profile("Dana", None)["id"]
        self.assertEqual(self.api("DELETE", "/users/Dana/profiles/" + owner),
                         (400, {"error": "The main profile cannot be deleted."}))

    def test_unknown_user_is_404(self):
        for method, path, body in (("PUT", "/users/nobody", {"role": "viewer"}), ("PUT", "/users/nobody", {}),
                                   ("POST", "/users/nobody/profiles", {"name": "x"}),
                                   ("PUT", "/users/nobody/profiles/p_1", {"name": "x"}),
                                   ("DELETE", "/users/nobody/profiles/p_1", None), ("GET", "/devices?user=nobody", None)):
            self.assertEqual(self.api(method, path, body)[0], 404, path)
        self.assertEqual(self.api("PUT", "/users/nobody", {"password": "another-pass"}),
                         (404, {"error": "There is no account named nobody."}))

    def test_devices_of_one_user_name_their_profile(self):
        keith, dana = self.login("Keith"), self.login("Dana")
        kids = self.users.add_profile("Dana", "Kids")
        self.login("Dana")
        self.app.devices.set_profile(self.app.devices.list()[2]["id"], kids)
        status, answer = self.api("GET", "/devices?user=" + self.dana)
        self.assertEqual((status, [(d["user"], d["profile"]) for d in answer["devices"]]),
                         (200, [("Dana", "Dana"), ("Dana", "Kids")]))
        self.assertEqual(len(self.api("GET", "/devices")[1]["devices"]), 3)
        self.assertEqual(len(self.api("GET", "/devices?user=Dana", token=dana)[1]["devices"]), 2)
        for other in ("Keith", "nobody"):
            self.assertEqual(self.api("GET", "/devices?user=" + other, token=dana)[0], 403, other)
        self.assertEqual(len(self.api("GET", "/devices?user=Dana", token=keith)[1]["devices"]), 2)

    def test_non_admin_is_403(self):
        recorder, admin = self.login("Dana"), self.login("Keith")
        kids = self.users.add_profile("Keith", "Kids")
        self.app.devices.set_profile(self.app.devices.list()[1]["id"], kids)
        before = self.users.detail()
        for token in (recorder, admin):
            for method, path, body in (("GET", "/users", None), ("PUT", "/users/Keith", {"blocked": False}),
                                       ("POST", "/users/Keith/profiles", {"name": "x"}),
                                       ("PUT", "/users/Keith/profiles/" + kids, {"name": "x"}),
                                       ("DELETE", "/users/Keith/profiles/" + kids, None)):
                self.assertEqual(self.api(method, path, body, token)[0], 403, path)
        self.assertEqual(self.api("GET", "/devices?user=Dana", token=admin)[0], 403)
        self.assertEqual(self.users.detail(), before)


class LineupDeleteTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.users = self.app.users
        self.users.add("Keith", PASSWORD)
        self.users.add("Dana", PASSWORD, "viewer")
        self.assertEqual(self.request("POST", "/api/lineups", {"name": "Other"})[0], 200)
        self.default = self.users.default()["id"]
        for who in ("Dana", self.default):
            self.users.update(who, grants={"lineups": ["other", "kept"], "add": [], "cut": []})

    def lineups(self):
        return [lineup["id"] for lineup in self.store.get()["lineups"]]

    def test_a_deleted_lineup_leaves_every_users_grants(self):
        self.assertEqual(self.request("DELETE", "/api/lineups/other")[0], 200)
        for who in ("Dana", self.default):
            self.assertEqual(self.users.get(who)["grants"]["lineups"], ["kept"], who)
        self.assertEqual(self.users.get("Keith")["grants"]["lineups"], "all")

    def test_a_lineup_stays_when_the_users_cannot_be_saved(self):
        with mock.patch.object(auth, "_save", side_effect=OSError("disk")), self.assertLogs("coax.server", "ERROR"):
            self.assertEqual(self.request("DELETE", "/api/lineups/other")[0], 500)
        self.assertIn("other", self.lineups())
        with open(self.users.path, "w") as handle:
            handle.write("{")
        self.assertEqual(self.request("DELETE", "/api/lineups/other")[0], 400)
        self.assertIn("other", self.lineups())


class DeltaTests(ApiTestCase):
    """A page sends what it changed, so its older copy does not undo another admin's change."""
    def setUp(self):
        super().setUp()
        self.users = self.app.users
        self.users.add("Keith", PASSWORD)
        self.users.add("Dana", PASSWORD, "viewer")
        self.dana = self.users.id_of("Dana")

    def test_grant_deltas_apply_to_what_is_stored(self):
        self.users.update("Dana", grants={"lineups": ["main"], "add": ["9"], "cut": ["1", "2"]})
        status = self.request("PUT", "/api/users/" + self.dana, {"grants": {
            "cut_add": ["3", "1"], "cut_remove": ["2"], "add_add": ["8"], "add_remove": ["9"]}})[0]
        self.assertEqual(status, 200)
        self.assertEqual(self.users.get("Dana")["grants"], {"lineups": ["main"], "add": ["8"], "cut": ["1", "3"]})
        self.assertEqual(self.request("PUT", "/api/users/" + self.dana, {"grants": {"cut_add": "3"}})[0], 400)
        self.assertEqual(self.request("PUT", "/api/users/" + self.dana,
                                      {"grants": {"lineups": None, "cut_add": ["3"]}})[0], 400)

    def test_a_grant_of_an_unknown_lineup_is_dropped(self):
        self.assertEqual(self.request("PUT", "/api/users/" + self.dana,
                                      {"grants": {"lineups": ["gone", "main"], "cut": []}})[0], 200)
        self.assertEqual(self.users.get("Dana")["grants"]["lineups"], ["main"])

    def test_profile_cut_deltas_apply_to_what_is_stored(self):
        pid = self.users.add_profile("Dana", "Kids")
        self.users.set_profile("Dana", pid, cut=["1", "2"])
        status = self.request("PUT", "/api/users/%s/profiles/%s" % (self.dana, pid),
                              {"cut_add": ["3"], "cut_remove": ["1"]})[0]
        self.assertEqual(status, 200)
        self.assertEqual(self.users.profile("Dana", pid)["cut"], ["2", "3"])


class StaleLineupGrantTests(ApiTestCase):
    """Lineup ids are used again, so a grant never outlives its lineup, whatever removed or makes it."""
    def setUp(self):
        super().setUp()
        self.users = self.app.users
        self.users.add("Keith", PASSWORD)
        self.users.add("Dana", PASSWORD, "viewer")

    def grant(self, *lineups):
        self.users.update("Dana", grants={"lineups": list(lineups)})

    def granted(self):
        return self.users.get("Dana")["grants"]["lineups"]

    def test_a_new_lineup_is_nobodys(self):
        self.grant("other", "main")   # left by something that removed the lineup without saying so
        self.assertEqual(self.request("POST", "/api/lineups", {"name": "Other"})[0], 200)
        self.assertEqual(self.granted(), ["main"])

    def test_a_config_save_that_removes_a_lineup_takes_its_grants(self):
        self.assertEqual(self.request("POST", "/api/lineups", {"name": "Other"})[0], 200)
        self.grant("other", "main")
        lineups = [lu for lu in self.store.get()["lineups"] if lu["id"] != "other"]
        self.assertEqual(self.request("PUT", "/api/config", {"lineups": lineups})[0], 200)
        self.assertEqual(self.granted(), ["main"])

    def test_a_restore_takes_the_grants_of_lineups_it_does_not_have(self):
        self.users.default()
        self.grant("gone", "main")   # as a backup's users.json can hold
        backup = self.request("POST", "/api/backups")[1]
        os.remove(self.users.path)
        status, answer, _ = self.request("POST", "/api/backups/%s/restore" % backup["name"])
        self.assertEqual(status, 200, answer)
        self.assertEqual(self.granted(), ["main"])


class RestoreDeviceTests(ApiTestCase):
    """A server with no accounts takes the backup's users, its default user's id with them. Home devices stay."""
    ask = UsersServerTests.ask

    def restored(self, accounts):
        with open(self.app.users.path, "w") as handle:
            json.dump(accounts, handle)
        backup = self.request("POST", "/api/backups")[1]
        os.remove(self.app.users.path)
        token = self.ask("POST", "/profiles/select", body={"name": "default"})[1]["token"]
        old = self.app.users.default()["id"]
        status, answer, _ = self.request("POST", "/api/backups/%s/restore" % backup["name"])
        self.assertEqual(status, 200, answer)
        self.assertNotIn("errors", answer)
        new = self.app.users.default()["id"]
        self.assertNotEqual(new, old)
        status, me = self.ask("GET", "/me", token)
        self.assertEqual((status, me.get("user_id")), (200, new), me)
        self.assertEqual([d["user"] for d in self.app.devices.list()], [new])   # and a later save keeps it that way
        with open(self.app.devices.path) as handle:
            self.assertEqual([d["user"] for d in json.load(handle).values()], [new])

    def test_a_backup_of_today(self):
        backed = auth.Users(self.dir)
        backed.default()
        with open(backed.path) as handle:
            self.restored(json.load(handle))

    def test_a_backup_from_before_ids(self):
        self.restored([{"name": "Dana", "hash": auth.hash_password(PASSWORD)}])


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
        self.next_program()
        status, answer = self.ask("POST", "/recordings", None, {"channel": 3, "end": time.time() + 600})
        self.assertEqual(status, 201, answer)
        self.assertEqual(self.app.recorders.store.get(answer["id"])["owner"], self.app.users.default()["id"])


class EnforcementTests(RecordingsCase):
    """Dana has lineup main (channels 1, 2 cut, 3 from FastChannels) and not lineup other (channel 4)."""
    NOT_SHARED = (403, {"error": "This channel is not shared with you."})
    GAME = 1_000_006_000

    def setUp(self):
        super().setUp()
        self.users = self.app.users
        self.users.add("Dana", PASSWORD, "recorder")

        def seed(cfg):
            cfg["channels"].append(_channel(4, "Cat Courtroom", number="4"))
            cfg["lineups"][0]["guide"] = "xmltv"
            cfg["lineups"].append({"id": "other", "name": "Other", "guide": "xmltv", "channels": [4], "enabled": True})
        self.mutate(seed)
        self.store_game()
        self.grant(cut=[2])
        status, made = self.login("Dana")
        self.dana, self.device_id = made["token"], made["device_id"]

    def grant(self, lineups=("main",), add=(), cut=()):
        self.users.update("Dana", grants={"lineups": lineups if lineups == "all" else list(lineups),
                                       "add": [str(c) for c in add], "cut": [str(c) for c in cut]})

    def uids(self, lineup="main"):
        status, rows = self.ask("GET", "/lineups/%s/channels" % lineup, self.dana)
        self.assertEqual(status, 200, rows)
        return [row["uid"] for row in rows]

    def listed(self):
        return [row["id"] for row in self.ask("GET", "/lineups", self.dana)[1]]

    def stream(self, path, token=None, method="GET"):
        headers = {"Authorization": "Bearer " + token} if token else {}
        return self.request(method, "/stream/" + path, headers=headers)[0]

    def test_a_favorite_is_only_added_of_a_shared_channel(self):
        status, answer = self.ask("POST", "/favorites", self.dana, {"add": [1, 2, 4, 999]})
        self.assertEqual((status, answer), (200, {"favorites": [1]}))

    def test_lineups_and_channels_leave_out_what_is_not_shared(self):
        self.assertEqual(self.listed(), ["main"])
        self.assertEqual(self.uids(), [1, 3, self.GAME])
        self.assertEqual(self.ask("GET", "/lineups/other/channels", self.dana), (404, {"error": "unknown lineup other"}))

    def test_a_cut_keeps_the_numbers_of_a_numbered_lineup(self):
        self.mutate(lambda cfg: cfg["lineups"][0].update(start_number=100))
        rows = self.ask("GET", "/lineups/main/channels", self.dana)[1]
        self.assertEqual([row["number"] for row in rows], ["100", "102", "6000"])

    def test_source_only_channels_are_not_shared(self):
        with mock.patch.object(self.stubs["app.guide.output"], "source_only", lambda cfg, ch: ch["id"] == 1):
            self.assertNotIn(1, self.uids())
            self.assertEqual(self.ask("GET", "/channels/1/media-token", self.dana), self.NOT_SHARED)
            self.assertEqual(self.stream("u1.ts", self.dana), 403)

    def test_epg_of_a_lineup_not_shared_is_404(self):
        self.assertEqual(self.ask("GET", "/lineups/other/epg", self.dana), (404, {"error": "unknown lineup other"}))
        self.app._browser = mock.Mock()
        self.app._browser.programmes.return_value = {
            cid: [{"start": 1_700_000_000, "stop": 1_700_003_600, "title": "News"}] for cid in (1, 2, 3)}
        answer = self.ask("GET", "/lineups/main/epg?start=1700000000&end=1700086400", self.dana)[1]
        self.assertEqual(sorted({row["channel_uid"] for row in answer}), [1, 3])

    def test_media_token_for_a_cut_channel_is_403(self):
        self.assertEqual(self.ask("GET", "/channels/1/media-token", self.dana)[0], 200)
        for uid in (2, 4):
            self.assertEqual(self.ask("GET", "/channels/%d/media-token" % uid, self.dana), self.NOT_SHARED)

    def test_token_minted_before_a_cut_is_refused_at_home_too(self):
        t = self.ask("GET", "/channels/1/media-token", self.dana)[1]["t"]
        self.assertEqual(self.stream("u1.ts?t=" + t), 200)   # let in
        self.grant(cut=[1, 2])
        for place in (contextlib.nullcontext, remote):
            with place():
                for path in ("u1.ts", "u1.m3u8", "u1/variant.m3u8", "u1/seg/1.ts", "u1/init.mp4"):
                    status, data, _ = self.request("GET", "/stream/%s?t=%s" % (path, t))
                    self.assertEqual(status, 403, path)
                    self.assertIn("This channel is not shared with you.", str(data))

    def test_a_device_token_cannot_play_a_cut_channel(self):
        for place in (contextlib.nullcontext, remote):
            with place():
                for method in ("GET", "HEAD"):
                    for path in ("u2.ts", "u2.m3u8?t=1", "u4.ts"):
                        self.assertEqual(self.stream(path, self.dana, method), 403, (method, path))
                self.assertEqual(self.stream("u1.ts", self.dana), 200)
                self.assertEqual(self.stream("u2", self.dana), 404)   # no address without an extension

    def test_tokenless_stream_at_home_still_plays(self):
        for path in ("u2.ts", "u4.ts", "u2.ts?t=junk"):
            self.assertEqual(self.stream(path), 200, path)

    def test_drm_routes_refuse_a_cut_channel(self):
        self.assertEqual(self.drm("/3/fairplay/certificate", token=self.dana)[0], 200)
        self.grant(cut=[3])
        for path, body in (("manifest", None), ("manifest.mpd", None), ("certificate", None), ("license", b"spc"),
                           ("warp/manifest", None), ("warp/%s.m3u8" % ("0" * 32), None)):
            system = "widevine" if path == "manifest.mpd" else "fairplay"
            path = "/3/fairplay/" + path if path.startswith("warp") else "/3/%s/%s" % (system, path)
            status, answer, _ = self.drm(path, body, token=self.dana)
            self.assertEqual((status, json.loads(answer)), self.NOT_SHARED, path)

        for suffix in ("manifest", "0" * 32 + ".mpd", "0" * 32 + ".dir/v/1.m4s"):
            status, answer, _ = self.drm("/3/widevine/warp/" + suffix, token=self.dana)
            self.assertEqual((status, json.loads(answer)), self.NOT_SHARED, suffix)

    def test_recording_start_on_a_cut_channel_is_403_and_old_ones_still_play(self):
        rec_id = self.started(self.dana)
        self.poll(rec_id)
        self.grant(cut=[3])
        self.assertEqual(self.start(self.dana), self.NOT_SHARED)
        self.assertEqual([row["id"] for row in self.list(self.dana)], [rec_id])
        self.assertEqual(self.ask("GET", "/recordings/%s/fairplay/master.m3u8" % rec_id, self.dana)[0], 200)

    def test_game_channel_follows_its_lineups_grant(self):
        self.assertIn(self.GAME, self.uids())
        self.assertEqual(self.stream("game-6000.ts", self.dana), 503)   # let in; the stub hub has no such channel
        self.grant(cut=[1, 2, 3])   # every channel of the lineup cut: the game keeps it listed
        self.assertEqual((self.listed(), self.uids()), (["main"], [self.GAME]))
        self.grant("all", cut=[1])
        self.assertIn(self.GAME, self.uids())
        self.assertEqual(self.stream("game-6000.ts", self.dana), 503)   # let in; the stub hub has no such channel
        self.grant([], add=[1])   # main is listed for the added channel only
        self.assertEqual((self.listed(), self.uids()), (["main"], [1]))
        self.assertEqual(self.stream("game-6000.ts", self.dana), 403)

    def test_admin_and_all_lineups_see_everything(self):
        self.grant("all")
        for path in ("/lineups", "/lineups/main/channels", "/lineups/other/channels", "/lineups/main/epg?start=1&end=9",
                     "/channels/1/media-token"):
            home = None if path.endswith("token") else self.ask("GET", path)
            for token in (self.dana, self.admin):
                answer = self.ask("GET", path, token)
                self.assertEqual(answer[0], 200, path)
                if home:
                    self.assertEqual(answer, home, path)


if __name__ == "__main__":
    unittest.main()
