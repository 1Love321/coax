"""The admin routes for invite links, and invites that end with their maker."""
import json
import os
import unittest
from unittest import mock

from app import auth
from tests.test_auth_server import remote
from tests.test_server_api import ApiTestCase

PASSWORD = "s3cret-pass"
BASE = "http://10.0.0.2:7780"


class InvitesServerTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.users = self.app.users
        self.users.add("Keith", PASSWORD)
        self.users.add("Ann", PASSWORD)
        self.ann = self.users.id_of("Ann")
        self.store.update(lambda cfg: cfg["server"].update(base_url=BASE + "/"))

    def ask(self, method, path, body=None, user="Ann"):
        cookie = "%s=%s" % (auth.COOKIE, self.app.sessions.create(self.users.id_of(user)))
        with remote():
            return self.request(method, path, body, {"Cookie": cookie})[:2]

    def invite(self, user="Ann", **fields):
        body = dict({"name_hint": "Bo", "email": "", "role": "viewer", "grants": {"lineups": "all"}}, **fields)
        status, answer = self.ask("POST", "/api/invites", body, user)
        self.assertEqual(status, 200, answer)
        return answer

    def test_an_admin_makes_lists_and_revokes_one(self):
        answer = self.invite()
        prefix = BASE + "/invite.html?code="
        self.assertTrue(answer["link"].startswith(prefix), answer["link"])
        code = answer["link"][len(prefix):]
        row = self.app.invites.look(code)
        self.assertEqual((row, answer["home_only"], answer["invites"]), (answer["invite"], True, [answer["invite"]]))
        self.assertEqual(row["made_by"], self.ann)
        status, listed = self.ask("GET", "/api/invites")
        self.assertEqual((status, listed), (200, {"invites": [row]}))
        with open(self.app.invites.path) as handle:
            key, = json.load(handle)
        self.assertNotIn(code, json.dumps(listed))
        self.assertNotIn(key, json.dumps(listed))
        self.assertEqual(self.ask("DELETE", "/api/invites/" + row["id"]), (200, {"invites": []}))
        self.assertIsNone(self.app.invites.look(code))
        self.assertEqual(self.ask("DELETE", "/api/invites/" + row["id"])[0], 404)

    def test_at_home_the_maker_is_the_default_user(self):
        status, answer, _ = self.request("POST", "/api/invites", {"grants": {"lineups": "all"}})
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["invite"]["made_by"], self.users.default()["id"])
        self.users.set_role(self.users.default()["id"], "viewer")
        self.assertEqual(self.request("PUT", "/api/users/default/role", {"role": "viewer"})[0], 200)
        self.assertEqual(len(self.app.invites.list()), 1)   # the default user never ends one

    def test_a_manager_and_a_viewer_cannot(self):
        for role in ("manager", "viewer"):
            self.users.add(role, PASSWORD, role)
            for method, path in (("GET", "/api/invites"), ("POST", "/api/invites"),
                                 ("DELETE", "/api/invites/0123456789ab")):
                self.assertEqual(self.ask(method, path, user=role)[0], 403, (role, method))

    def test_no_admin_account_no_invite(self):
        self.users.delete("Ann")
        self.users.delete("Keith")
        status, answer, _ = self.request("POST", "/api/invites", {"grants": {"lineups": "all"}})
        self.assertEqual((status, answer), (400, {"error": "Make an admin account first."}))
        self.assertEqual(self.app.invites.list(), [])

    def test_a_refused_invite_is_not_stored(self):
        for body in ({}, {"grants": {"cut_add": ["1"]}}, {"grants": {"lineups": "all"}, "role": "owner"}):
            self.assertEqual(self.ask("POST", "/api/invites", body)[0], 400, body)
        self.store.update(lambda cfg: cfg["server"].update(base_url=""))
        self.assertEqual(self.ask("POST", "/api/invites", {"grants": {"lineups": "all"}})[0], 409)
        self.assertEqual(self.app.invites.list(), [])

    def test_changes_to_grants_are_refused_not_dropped(self):
        for key in ("cut_add", "cut_remove", "add_add", "add_remove"):
            status, answer = self.ask("POST", "/api/invites", {"grants": {"lineups": "all", key: ["1"]}})
            self.assertEqual((status, answer), (400, {"error": "An invite takes whole lists."}), key)
        self.assertEqual(self.app.invites.list(), [])

    def test_the_link_uses_a_connected_tunnel(self):
        for state, base, home_only in (("connected", "https://tv.example.com", False), ("starting", BASE, True)):
            self.app.tunnel = mock.Mock(status=lambda state=state: {"state": state, "url": "https://tv.example.com"})
            status, answer, _ = self.request("POST", "/api/invites", {"grants": {"lineups": "all"}})
            self.assertEqual(status, 200, answer)
            self.assertTrue(answer["link"].startswith(base + "/invite.html?code="), answer["link"])
            self.assertEqual(answer["home_only"], home_only)

    def test_invites_end_with_their_maker(self):
        for method, path, body in (("DELETE", "", None), ("PUT", "", {"blocked": True}),
                                   ("PUT", "", {"role": "manager"}), ("PUT", "/role", {"role": "manager"})):
            with self.subTest(method=method, path=path, body=body):
                self.users.add("Max", PASSWORD)
                kept, gone = self.invite()["invite"], self.invite("Max")["invite"]
                self.assertEqual(gone["made_by"], self.users.id_of("Max"))
                status, answer = self.ask(method, "/api/users/Max" + path, body)
                self.assertEqual(status, 200, answer)
                left = [row["id"] for row in self.app.invites.list()]
                self.assertIn(kept["id"], left)
                self.assertNotIn(gone["id"], left)
                if method != "DELETE":
                    self.users.delete("Max")

    def test_a_new_password_or_the_same_role_keeps_them(self):
        self.users.add("Max", PASSWORD)
        self.invite("Max")
        for path, body in (("", {"password": "another-pass"}), ("", {"role": "admin", "blocked": False}),
                           ("/role", {"role": "admin"})):
            self.assertEqual(self.ask("PUT", "/api/users/Max" + path, body)[0], 200)
        self.assertEqual(len(self.app.invites.list()), 1)

    def test_a_restore_ends_the_invites_of_a_maker_it_takes_away(self):
        self.users.add("Max", PASSWORD, "manager")
        status, made, _ = self.request("POST", "/api/backups", {})
        self.assertEqual(status, 200, made)
        self.users.set_role("Max", "admin")
        kept, gone = self.invite()["invite"], self.invite("Max")["invite"]
        os.remove(self.users.path)   # a restore brings back users only to a server without accounts
        name = self.request("GET", "/api/backups")[1]["backups"][0]["name"]
        status, answer, _ = self.request("POST", "/api/backups/%s/restore" % name, {})
        self.assertEqual(status, 200, answer)
        self.assertEqual(self.users.get("Max")["role"], "manager")
        self.assertEqual([row["id"] for row in self.app.invites.list()], [kept["id"]], gone)

    def test_a_deleted_lineup_leaves_the_grants(self):
        self.store.update(lambda cfg: cfg.update(lineups=[dict(cfg["lineups"][0], id="l1", name="One")]
                                                 + cfg["lineups"]))
        row = self.invite(grants={"lineups": ["l1", "main", "nope"]})["invite"]
        self.assertEqual(row["grants"]["lineups"], ["l1", "main"])   # an unknown id is dropped
        self.assertEqual(self.ask("DELETE", "/api/lineups/l1")[0], 200)
        self.assertEqual(self.app.invites.list()[0]["grants"]["lineups"], ["main"])


if __name__ == "__main__":
    unittest.main()
