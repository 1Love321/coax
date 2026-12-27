"""auth.migrate: files written by the old code become users with ids and an owner profile."""
import json
import os
import tempfile
import threading
import unittest
from unittest import mock

from app import auth, main
from app.recordings.store import Store

H = auth.hash_password("password123")
P = auth.hash_password("1234")   # how set_pin stores a PIN
NOW = 4_000_000_000   # never past DEVICE_DAYS

OLD_USERS = [{"name": "Keith", "hash": H},                       # no role: an admin
             {"name": "Dana", "hash": H, "role": "viewer", "pin": P, "pin_digits": 4, "email": "d@example.com"}]
OLD_DEVICES = {
    "k1": {"id": "aa", "user": "Dana", "linked_by": "Dana", "name": "TV", "kind": "tv", "cap": "viewer",
           "pin": None, "top": None, "created": 1, "used": NOW},
    "k2": {"id": "bb", "user": "Dana", "linked_by": "keith", "name": "Phone", "kind": "app", "cap": "admin",
           "pin": "mark", "top": "admin", "created": 1, "used": NOW},
    "k3": {"id": "cc", "user": "Gone", "linked_by": "Gone", "name": "Old", "kind": "app", "cap": "viewer",
           "created": 1, "used": NOW}}
OLD_SESSIONS = {"s1": {"user": "Dana", "created": 1, "used": NOW}, "s2": {"user": "Gone", "created": 1, "used": NOW}}


class MigrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.write("users.json", OLD_USERS)
        self.write("devices.json", OLD_DEVICES)
        self.write("sessions.json", OLD_SESSIONS)

    def write(self, name, value):
        with open(os.path.join(self.dir, name), "w") as handle:
            handle.write(value if isinstance(value, str) else json.dumps(value))

    def raw(self, name):
        with open(os.path.join(self.dir, name), "rb") as handle:
            return handle.read()

    def read(self, name):
        return json.loads(self.raw(name))

    def test_accounts_become_users_with_an_owner_profile(self):
        self.assertTrue(auth.migrate(self.dir, True))
        users = auth.Users(self.dir)
        self.assertEqual(users.get("Keith")["role"], "admin")
        dana = users.get("Dana")
        self.assertEqual(dana["email"], "d@example.com")
        self.assertRegex(dana["id"], r"\Au_")
        self.assertEqual([(p["name"], p["owner"], p["pin"]) for p in dana["profiles"]], [("Dana", True, True)])
        self.assertRegex(dana["profiles"][0]["id"], r"\Ap_")
        self.assertTrue(users.check_pin("Dana", "1234"))
        self.assertTrue(users.check("Dana", "password123"))
        self.assertEqual(users.default()["role"], "admin")
        self.assertEqual(users.default()["profiles"][0]["name"], "default")
        self.assertEqual(len(users.detail()), 3)

    def test_default_user_is_a_viewer_when_home_devices_were(self):
        auth.migrate(self.dir, False)
        self.assertEqual(auth.Users(self.dir).default()["role"], "viewer")

    def test_devices_move_to_ids_and_hopped_ones_go_home(self):
        auth.migrate(self.dir, True)
        users, devices = auth.Users(self.dir), self.read("devices.json")
        dana, keith = users.get("Dana"), users.get("Keith")
        self.assertEqual(set(devices), {"k1", "k2"})
        tv, phone = devices["k1"], devices["k2"]
        self.assertEqual((tv["user"], tv["linked_by"], tv["profile"]),
                         (dana["id"], dana["id"], dana["profiles"][0]["id"]))
        self.assertEqual((phone["user"], phone["linked_by"], phone["profile"], phone["pin"], phone["top"], phone["cap"]),
                         (keith["id"], keith["id"], keith["profiles"][0]["id"], None, None, "viewer"))
        self.assertEqual(self.read("sessions.json"), {"s1": dict(OLD_SESSIONS["s1"], user=dana["id"])})

    def test_a_device_that_was_not_switched_keeps_its_pin_lift(self):
        self.write("devices.json", {"k": dict(OLD_DEVICES["k1"], user="Keith", linked_by="keith", cap="viewer",
                                              pin="mark", top="admin")})
        auth.migrate(self.dir, True)
        device = self.read("devices.json")["k"]
        self.assertEqual((device["user"], device["cap"], device["pin"], device["top"]),
                         (auth.Users(self.dir).id_of("Keith"), "viewer", "mark", "admin"))

    def test_names_that_are_no_longer_accounts_are_dropped(self):
        self.write("users-migrating.json", {"users": {"gone": "u_old"}, "profiles": {"gone": "p_old"}})
        self.write("devices.json", dict(OLD_DEVICES, k4=dict(OLD_DEVICES["k3"], id="dd", user="default",
                                                             linked_by="default")))
        self.assertTrue(auth.migrate(self.dir, True))
        self.assertEqual(set(self.read("devices.json")), {"k1", "k2"})

    def recording(self, store, owner):
        return store.create(owner, {"uid": 1, "name": "C"}, "p", "s", 0, 1, "best")["id"]

    def test_owners_wait_for_the_share_to_show_a_recording_to_move(self):
        main.migrate_users(self.dir, {"access": {"home_device_admin": True}})
        marker = os.path.join(self.dir, "users-migrating.json")
        root = os.path.join(self.dir, "share")
        store, dana = Store(root), auth.Users(self.dir).id_of("Dana")
        for step in ("missing", "empty", "only a new one"):
            with self.subTest(step):
                if step == "empty":
                    os.mkdir(root)
                elif step != "missing":
                    self.recording(store, dana)   # made before the share was mounted
                with self.assertNoLogs("coax", "INFO"):
                    main.reown_recordings(self.dir, store).join(30)
                self.assertTrue(os.path.exists(marker))
        for when in ("the share is mounted", "another is, after one was moved"):
            with self.subTest(when):
                old = self.recording(store, "Dana")
                main.reown_recordings(self.dir, store).join(30)
                self.assertEqual(store.get(old)["owner"], dana)

    def test_a_restore_during_a_pass_keeps_its_pairs(self):
        auth.migrate(self.dir, True)
        auth.reown_pending(self.dir, lambda mapping: auth.reown_later(self.dir, {"u_old": "u_new"}) or 1)
        self.assertEqual(self.read("users-migrating.json")["reown"]["u_old"], "u_new")

    def test_swapped_and_chained_ids_keep_no_pair_to_itself(self):
        for moves, want in (((("u_a", "u_b"), ("u_b", "u_a")), {"u_b": "u_a"}),
                            ((("u_a", "u_b"), ("u_b", "u_c")), {"u_a": "u_c", "u_b": "u_c"})):
            with self.subTest(moves=moves):
                self.write("users-migrating.json", {})
                for old, new in moves:
                    auth.reown_later(self.dir, {old: new})
                self.assertEqual(self.read("users-migrating.json")["reown"], want)

    def test_startup_does_not_wait_for_the_recordings(self):
        main.migrate_users(self.dir, {"access": {"home_device_admin": True}})
        store, hung = Store(self.dir), threading.Event()
        self.recording(store, "Dana")
        with mock.patch.object(store, "usable", lambda: hung.wait(30)):
            thread = main.reown_recordings(self.dir, store)
            self.assertTrue(thread.is_alive())
            self.assertTrue(os.path.exists(os.path.join(self.dir, "users-migrating.json")))
            hung.set()
            thread.join(30)
        self.assertFalse(thread.is_alive())

    def test_a_switched_device_gains_no_rights(self):
        self.write("devices.json", {"k": dict(OLD_DEVICES["k1"], user="Dana", linked_by="Keith", cap="admin")})
        auth.migrate(self.dir, True)
        device = self.read("devices.json")["k"]
        self.assertEqual((device["user"], device["cap"]), (auth.Users(self.dir).id_of("Keith"), "viewer"))

    def cut_short(self):
        save = auth._save

        def fail(path, data):
            if path.endswith("users.json"):
                raise OSError("disk")
            save(path, data)

        with mock.patch.object(auth, "_save", fail), self.assertRaises(OSError):
            auth.migrate(self.dir, True)

    def test_a_cut_short_run_moves_no_recordings(self):
        self.cut_short()
        reown = mock.Mock()
        self.assertFalse(auth.reown_pending(self.dir, reown))
        reown.assert_not_called()
        self.assertIn("reown", self.read("users-migrating.json"))

    def test_a_default_user_made_after_a_cut_short_run_gets_the_recordings(self):
        for accounts in (True, False):
            with self.subTest(accounts=accounts):
                if not accounts:
                    for name in os.listdir(self.dir):
                        os.remove(os.path.join(self.dir, name))
                self.cut_short()
                made = auth.Users(self.dir).default()["id"]   # the server went on serving
                reown = mock.Mock(return_value=0)
                auth.migrate(self.dir, True, reown)
                self.assertEqual(reown.call_args[0][0][""], made)
                self.assertEqual(auth.Users(self.dir).default()["id"], made)

    def test_recording_owners_are_mapped(self):
        reown = mock.Mock(return_value=0)
        auth.migrate(self.dir, True, reown)
        users = auth.Users(self.dir)
        reown.assert_called_once_with({"keith": users.id_of("Keith"), "dana": users.id_of("Dana"),
                                       "": users.default()["id"]})

    def test_second_run_changes_nothing(self):
        auth.migrate(self.dir, True)
        names = sorted(os.listdir(self.dir))
        before = [self.raw(n) for n in names]
        self.assertFalse(auth.migrate(self.dir, False))
        self.assertEqual(sorted(os.listdir(self.dir)), names)
        self.assertEqual([self.raw(n) for n in names], before)

    def test_interrupted_run_finishes_with_the_same_ids(self):
        self.cut_short()
        first = self.read("devices.json")
        self.assertTrue(auth.migrate(self.dir, True))
        dana = auth.Users(self.dir).get("Dana")
        devices = self.read("devices.json")
        self.assertEqual(devices, first)
        self.assertEqual((devices["k1"]["user"], devices["k1"]["profile"]), (dana["id"], dana["profiles"][0]["id"]))
        self.assertEqual(self.read("sessions.json")["s1"]["user"], dana["id"])

    def cut_at_the_marker(self):
        save = auth._save

        def fail(path, data):
            if path.endswith("users-migrating.json") and data.get("saved"):
                raise OSError("disk")
            save(path, data)

        with mock.patch.object(auth, "_save", fail), self.assertRaises(OSError):
            auth.migrate(self.dir, True)

    def test_a_rerun_keeps_each_device_on_its_profile(self):
        for cut in (self.cut_short, self.cut_at_the_marker):
            with self.subTest(cut=cut.__name__):
                for name, value in (("users.json", OLD_USERS), ("devices.json", OLD_DEVICES)):
                    self.write(name, value)
                for name in ("users-migrating.json",):
                    if os.path.exists(os.path.join(self.dir, name)):
                        os.remove(os.path.join(self.dir, name))
                cut()
                users = auth.Users(self.dir)   # the server went on serving
                pid = users.add_profile("Dana", "Kids")
                devices = self.read("devices.json")
                devices["k1"].update(profile=pid, cap="admin")
                devices["gone"] = dict(devices["k1"], id="ee", profile="p_gone")
                self.write("devices.json", devices)
                self.assertTrue(auth.migrate(self.dir, True))
                devices = self.read("devices.json")
                self.assertEqual(devices["k1"]["profile"], pid)
                self.assertNotIn("gone", devices)

    def test_a_rerun_leaves_the_default_users_role(self):
        self.cut_at_the_marker()
        users = auth.Users(self.dir)
        users.set_role(users.default()["id"], "viewer")
        self.assertTrue(auth.migrate(self.dir, True))
        self.assertEqual(users.default()["role"], "viewer")

    def test_backups_are_written_once(self):
        auth.migrate(self.dir, True)
        auth.migrate(self.dir, True)
        self.assertEqual(self.read("users.json.bak"), OLD_USERS)
        self.assertEqual(self.read("devices.json.bak"), OLD_DEVICES)
        self.assertEqual(self.read("sessions.json.bak"), OLD_SESSIONS)
        self.assertEqual(os.stat(os.path.join(self.dir, "users.json.bak")).st_mode & 0o777, 0o600)

    def test_a_profile_the_new_code_already_wrote_keeps_its_pin(self):
        self.write("users.json", [{"name": "Dana", "hash": H, "role": "viewer", "profiles": [
            {"id": None, "name": "Dana", "owner": True, "role": None, "cut": [], "pin": P, "pin_digits": 4},
            {"id": "p_kid", "name": "Kid", "owner": False, "role": None, "cut": ["x"]}]}])
        auth.migrate(self.dir, True)
        users = auth.Users(self.dir)
        profiles = users.get("Dana")["profiles"]
        self.assertEqual([p["name"] for p in profiles], ["Dana", "Kid"])
        self.assertRegex(profiles[0]["id"], r"\Ap_")
        self.assertEqual((profiles[1]["id"], profiles[1]["cut"]), ("p_kid", ["x"]))
        self.assertTrue(users.check_pin("Dana", "1234"))

    def test_an_account_named_default_keeps_its_name(self):
        self.write("users.json", [{"name": "Default", "hash": H}])
        reown = mock.Mock(return_value=0)
        auth.migrate(self.dir, True, reown)
        users = auth.Users(self.dir)
        self.assertEqual(users.default()["name"], "default 2")
        mapping = reown.call_args[0][0]
        self.assertEqual((mapping["default"], mapping[""]), (users.id_of("Default"), users.default()["id"]))

    def test_an_unreadable_users_file_leaves_everything_alone(self):
        self.write("users-migrating.json", {"users": {}, "profiles": {}})
        self.write("users.json", "{broken")
        self.assertFalse(auth.migrate(self.dir, True))
        self.assertEqual(self.read("devices.json"), OLD_DEVICES)
        self.assertEqual(self.raw("users.json"), b"{broken")

    def test_an_install_without_accounts_gets_the_default_user(self):
        with tempfile.TemporaryDirectory() as empty:
            reown = mock.Mock(return_value=0)
            self.assertTrue(auth.migrate(empty, False, reown))
            users = auth.Users(empty)
            self.assertEqual((users.default()["role"], users.empty(), users.none_made()), ("viewer", True, True))
            reown.assert_called_once_with({"": users.default()["id"]})
            self.assertEqual(sorted(os.listdir(empty)), ["users-migrating.json", "users.json"])
            self.assertFalse(auth.migrate(empty, True, reown))
            self.assertEqual(auth.Users(empty).default()["role"], "viewer")
            self.assertEqual(reown.call_args_list, [reown.call_args_list[0]] * 2)

    def test_recording_owners_are_retried_with_the_same_map(self):
        reown = mock.Mock(side_effect=[OSError("share"), False, 1])
        with self.assertRaises(OSError):
            auth.migrate(self.dir, True, reown)
        users = auth.Users(self.dir)
        self.assertEqual(users.get("Dana")["id"], self.read("devices.json")["k1"]["user"])
        users.update("Dana", name="Dee")
        written = [self.raw(n) for n in ("users.json", "devices.json", "sessions.json")]
        self.assertFalse(auth.migrate(self.dir, False, reown))   # the folder is missing
        self.assertTrue(os.path.exists(os.path.join(self.dir, "users-migrating.json")))
        self.assertTrue(auth.migrate(self.dir, False, reown))
        self.assertEqual(reown.call_args_list, [reown.call_args_list[0]] * 3)
        self.assertIn("dana", reown.call_args[0][0])
        self.assertEqual([self.raw(n) for n in ("users.json", "devices.json", "sessions.json")], written)


if __name__ == "__main__":
    unittest.main()
