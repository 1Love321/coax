"""The user record in users.json: ids, profiles, grants, blocking and the default user."""
import json
import tempfile
import threading
import time
import unittest
from unittest import mock

from app import auth

PW = "s3cret-pass"


class UsersTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.users = auth.Users(folder.name)

    def add(self, name="Dana", role="viewer"):
        if self.users.empty():
            self.users.add("Admin", PW)
        self.users.add(name, PW, role)
        return self.users.get(name)

    def stored(self):
        with open(self.users.path) as handle:
            return json.load(handle)

    def test_an_address_is_one_recipient(self):
        for bad in ("x,sam@example.com", "a@b;c", "<svg/onload=alert(1)>@x", "a@b.co(x)", '"a"@b.co', "a b@c.co", "mailto:sam@example.com"):
            with self.assertRaisesRegex(ValueError, "^That is not an email address.$", msg=bad):
                auth.Users._check_email(bad)
        self.assertEqual(auth.Users._check_email(" sam+tv.o'b@ex-ample.co.uk "), "sam+tv.o'b@ex-ample.co.uk")

    def test_add_takes_grants_and_an_email_in_one_write(self):
        self.users.add("Admin", PW)
        with mock.patch.object(auth, "_save", wraps=auth._save) as save:
            self.users.add("Mia", PW, "viewer", grants={"lineups": ["main"], "add": [], "cut": ["3"]},
                           email="m@example.com")
        self.assertEqual(save.call_count, 1)
        mia = self.users.get("Mia")
        self.assertEqual((mia["grants"], mia["email"]), ({"lineups": ["main"], "add": [], "cut": ["3"]}, "m@example.com"))
        for bad in ({"grants": {}}, {"email": "no"}):
            with self.assertRaises(ValueError, msg=bad):
                self.users.add("Nia", PW, "viewer", **bad)
        self.assertIsNone(self.users.get("Nia"))

    def test_add_gives_id_grants_and_owner_profile(self):
        self.add()
        u = self.users.get("dana")
        self.assertRegex(u["id"], r"^u_[0-9a-f]{8}$")
        self.assertRegex(u["profiles"][0]["id"], r"^p_[0-9a-f]{8}$")
        self.assertEqual(u["grants"], {"lineups": "all", "add": [], "cut": []})
        self.assertEqual([(p["name"], p["owner"]) for p in u["profiles"]], [("Dana", True)])
        self.assertEqual(self.users.get(u["id"])["name"], "Dana")
        self.assertEqual(self.users.id_of("DANA"), u["id"])
        self.assertIsNone(self.users.get("nobody"))
        self.assertIsNone(self.users.id_of("nobody"))
        self.assertNotIn("scrypt", json.dumps(self.users.detail()))
        with self.assertRaisesRegex(ValueError, "already"):
            self.users.add(u["id"].upper(), PW)

    def test_rename_keeps_id_and_password(self):
        before = self.add()["id"]
        self.assertEqual(self.users.update(before, name=" Dee "), "Dee")
        self.assertEqual(self.users.get("Dee")["id"], before)
        self.assertEqual(self.users.check("Dee", PW), "Dee")
        self.assertEqual(self.users.update("dee", name="DEE"), "DEE")   # only the case of its own name
        for taken in ("admin", self.users.id_of("Admin"), ""):
            with self.assertRaises(ValueError):
                self.users.update(before, name=taken)

    def test_default_user_is_made_once_and_cannot_sign_in(self):
        self.add()
        first = self.users.default()
        self.assertEqual(self.users.default()["id"], first["id"])
        self.assertEqual((first["name"], first["role"], first["default"]), ("default", "admin", True))
        self.assertEqual([(p["name"], p["owner"]) for p in first["profiles"]], [("default", True)])
        self.assertEqual([u["id"] for u in self.users.detail()][0], first["id"])
        self.assertEqual(len(self.users.detail()), 3)
        self.assertEqual(self.users.list(), ["Admin", "Dana"])
        self.assertIsNone(self.users.check("default", PW))
        self.assertEqual(self.users.login("default", PW, lambda name: name), (None, None))
        self.assertIsNone(self.users.change_password("default", PW, PW, lambda: None))
        for refused in (lambda: self.users.delete(first["id"]), lambda: self.users.update("default", blocked=True),
                        lambda: self.users.update("default", password=PW),
                        lambda: self.users.new_app_password("default")):
            with self.assertRaisesRegex(ValueError, "default user"):
                refused()

    def test_default_user_does_not_count_as_an_account(self):
        self.users.default()
        self.assertTrue(self.users.empty())
        self.assertTrue(self.users.none_made())
        with self.assertRaisesRegex(ValueError, "first account"):
            self.users.add("Dana", PW, "viewer")
        self.users.add("Keith", PW)
        self.users.add("Sam", PW, "viewer")
        with self.assertRaisesRegex(ValueError, "only admin"):   # the default user is an admin and does not count
            self.users.set_role("Keith", "viewer")
        self.users.delete("Sam")
        self.users.delete("Keith")   # the last account may go
        self.assertTrue(self.users.none_made())

    def test_an_account_already_named_default(self):
        self.add("default")
        self.assertEqual(self.users.default()["name"], "default 2")

    def test_the_default_user_is_never_made_over_an_unreadable_file(self):
        with open(self.users.path, "w") as handle:
            handle.write('[{"name": "Keith", "ha')
        with self.assertRaisesRegex(ValueError, "cannot read"):
            self.users.default()
        with open(self.users.path) as handle:
            self.assertEqual(handle.read(), '[{"name": "Keith", "ha')

    def test_profile_role_must_be_below_the_users(self):
        self.add(role="recorder")
        pid = self.users.add_profile("Dana", "Kids")
        self.assertRegex(pid, r"^p_[0-9a-f]{8}$")
        self.users.set_profile("Dana", pid, role="viewer", cut=["7"], name="Small", colour="red")
        p = self.users.profile("Dana", pid)
        self.assertEqual((p["name"], p["role"], p["cut"]), ("Small", "viewer", ["7"]))
        for bad in ("recorder", "admin", "owner"):
            with self.assertRaises(ValueError):
                self.users.set_profile("Dana", pid, role=bad)
        for fields in ({"cut": "7"}, {"name": " "}, {"name": "dana"}):
            with self.assertRaises(ValueError):
                self.users.set_profile("Dana", pid, **fields)
        with self.assertRaises(ValueError):
            self.users.add_profile("Dana", "small")
        with self.assertRaisesRegex(ValueError, "profile name"):
            self.users.add_profile("Dana", " ")
        self.users.delete_profile("Dana", pid)
        self.assertEqual(len(self.users.get("Dana")["profiles"]), 1)
        with self.assertRaisesRegex(ValueError, "no such profile"):
            self.users.set_profile("Dana", pid, name="Gone")

    def test_a_cut_list_cannot_grow_without_end(self):
        pid = self.add()["profiles"][0]["id"]
        self.users.set_profile("Dana", pid, cut_add=[str(n) for n in range(auth.MAX_IDS)])
        with self.assertRaisesRegex(ValueError, "at most 5000 channels"):
            self.users.set_profile("Dana", pid, cut_add=["one more"])
        self.users.set_profile("Dana", pid, cut_remove=["0"], cut_add=["one more"])   # a swap still fits
        self.assertEqual(len(self.users.get("Dana")["profiles"][0]["cut"]), auth.MAX_IDS)

    def test_an_id_is_short_and_a_whole_list_is_limited_too(self):
        pid = self.add()["profiles"][0]["id"]
        with self.assertRaisesRegex(ValueError, "list of ids"):
            self.users.set_profile("Dana", pid, cut_add=["x" * 129])
        with self.assertRaisesRegex(ValueError, "at most 5000 channels"):
            self.users.set_profile("Dana", pid, cut=[str(n) for n in range(auth.MAX_IDS + 1)])
        self.users.set_profile("Dana", pid, cut=["7", "7", "8"])
        self.assertEqual(self.users.get("Dana")["profiles"][0]["cut"], ["7", "8"])

    def test_a_profile_name_is_text(self):
        pid = self.add()["profiles"][0]["id"]
        with self.assertRaisesRegex(ValueError, "1 to 64 characters"):
            self.users.set_profile("Dana", pid, name=["a"])

    def test_a_user_has_at_most_ten_profiles(self):
        self.add()
        for n in range(9):      # the main profile is the first of the ten
            self.users.add_profile("Dana", "Kid %d" % n)
        with self.assertRaisesRegex(ValueError, "up to 10 profiles"):
            self.users.add_profile("Dana", "One more")
        self.assertEqual(len(self.users.get("Dana")["profiles"]), 10)

    def test_owner_profile_cannot_be_deleted_or_capped(self):
        owner = self.add(role="manager")["profiles"][0]["id"]
        with self.assertRaisesRegex(ValueError, "cannot be deleted"):
            self.users.delete_profile("Dana", owner)
        with self.assertRaisesRegex(ValueError, "main profile"):
            self.users.set_profile("Dana", owner, role="viewer")
        self.assertEqual(self.users.profile("Dana", None)["id"], owner)
        self.assertEqual(self.users.profile("Dana", "p_nothing")["id"], owner)
        self.assertIsNone(self.users.profile("nobody", None))

    def test_pin_lives_on_the_profile(self):
        self.add()
        pid = self.users.add_profile("Dana", "Kids")
        self.users.set_pin("Dana", "1234", pid)
        self.assertTrue(self.users.check_pin("Dana", "1234", pid))
        self.assertFalse(self.users.check_pin("Dana", "1234"))
        self.assertIsNotNone(self.users.pin_mark("Dana", pid))
        self.assertIsNone(self.users.pin_mark("Dana"))
        self.assertEqual([p["pin"] for p in self.users.get("Dana")["profiles"]], [False, True])
        self.assertNotIn("pin", self.stored()[1])
        with self.assertRaisesRegex(ValueError, "no such profile"):   # never the owner's by mistake
            self.users.set_pin("Dana", "5555", "p_nothing")
        self.users.clear_pin("Dana", pid)
        self.assertIsNone(self.users.pin_mark("Dana", pid))

    def test_pin_length_follows_the_profiles_role(self):
        owner = self.add(role="manager")["profiles"][0]["id"]
        pid = self.users.add_profile("Dana", "Kids")
        with self.assertRaisesRegex(ValueError, "manager or an admin"):
            self.users.set_pin("Dana", "1234", owner)
        self.users.set_pin("Dana", "1234", pid)   # only the main profile is a manager
        self.assertEqual(self.users.profile("Dana", pid)["role"], "recorder")
        self.users.clear_pin("Dana", pid)
        self.users.set_profile("Dana", pid, role="viewer")
        self.users.set_pin("Dana", "1234", pid)
        self.users.set_role("Dana", "admin")   # the capped profile's PIN stays long enough
        self.users.set_role("Dana", "viewer")
        demoted = self.users.get("Dana")["profiles"][1]["role"], self.users.profile("Dana", pid)["role"]
        self.assertEqual(demoted, (None, None))   # never reported above the user's
        self.users.set_role("Dana", "admin")
        self.assertEqual(self.users.profile("Dana", pid)["role"], "viewer")   # a demotion never drops a ceiling

    def test_blocked_user_cannot_sign_in(self):
        self.add()
        app = self.users.new_app_password("Dana")
        self.users.update("Dana", blocked=True)
        self.assertTrue(self.users.get("Dana")["blocked"])
        self.assertIsNone(self.users.check("Dana", PW))
        self.assertIsNone(self.users.check_app("Dana", app))
        self.assertEqual(self.users.login("Dana", PW, lambda name: name), (None, None))
        self.users.update("Dana", blocked=False)
        self.assertEqual(self.users.check("Dana", PW), "Dana")
        with self.assertRaisesRegex(ValueError, "only admin"):
            self.users.update("Admin", blocked=True)

    def test_grants_drop_unknown_keys_and_keep_unknown_ids(self):
        self.add()
        self.users.update("Dana", grants={"lineups": ["gone"], "add": ["999"], "cut": [], "extra": 1})
        self.assertEqual(self.users.get("Dana")["grants"], {"lineups": ["gone"], "add": ["999"], "cut": []})
        self.assertEqual(self.stored()[1]["grants"], {"lineups": ["gone"], "add": ["999"], "cut": []})
        for bad in (None, {}, {"cut": ["1"]}, {"lineups": "none"}, {"lineups": [1]}, {"lineups": "all", "cut": "1"}):
            with self.assertRaises(ValueError):
                self.users.update("Dana", grants=bad)

    def test_a_record_from_before_ids_still_reads(self):
        old = {"name": "Keith", "hash": auth.hash_password(PW), "pin": auth.hash_password("123456"), "pin_digits": 6}
        with open(self.users.path, "w") as handle:
            json.dump([old], handle)
        u = self.users.get("keith")
        self.assertEqual((u["id"], u["role"], u["pin"]), ("Keith", "admin", True))   # no id: it goes by its name
        self.assertEqual(u["grants"], {"lineups": "all", "add": [], "cut": []})
        self.assertEqual([(p["name"], p["owner"], p["pin"]) for p in u["profiles"]], [("Keith", True, True)])
        self.assertTrue(self.users.check_pin("Keith", "123456"))
        self.users.clear_pin("Keith")
        self.assertFalse(self.users.check_pin("Keith", "123456"))


class FavoriteTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.users = folder.name, auth.Users(folder.name)
        self.users.add("Keith", PW)
        self.users.add("Sam", PW, "viewer")

    def test_add_and_remove_onto_the_stored_list_of_one_profile(self):
        kids = self.users.add_profile("Sam", "Kids")
        self.assertEqual(self.users.change_favorites("Sam", None, ["1", "2"], []), ["1", "2"])
        self.assertEqual(self.users.change_favorites("Sam", None, ["3"], ["1"]), ["2", "3"])
        self.assertEqual(self.users.favorites("Sam", kids), [])
        self.assertEqual(auth.Users(self.folder).favorites("Sam", None), ["2", "3"])
        self.assertNotIn("favorites", json.dumps(self.users.detail()))

    def test_the_limit_and_a_profile_that_is_gone(self):
        many = [str(i) for i in range(auth.MAX_IDS)]
        self.users.change_favorites("Sam", None, many, [])
        with self.assertRaisesRegex(ValueError, "at most"):
            self.users.change_favorites("Sam", None, ["x"], [])
        with self.assertRaisesRegex(ValueError, "no such profile"):
            self.users.favorites("Sam", "p_gone")

    def test_two_devices_changing_them_at_once(self):
        old = [str(i) for i in range(10)]
        self.users.change_favorites("Sam", None, old, [])
        save, start, failed = auth._save, threading.Barrier(2), []

        def slow(path, users):   # between one change's read and its save: without the lock the other's is lost
            time.sleep(0.01)
            save(path, users)

        def device(changes):
            try:
                start.wait()
                for add, remove in changes:
                    self.users.change_favorites("Sam", None, add, remove)
            except Exception as exc:  # noqa: BLE001 - a thread's failure has to reach the test
                failed.append(exc)

        # One only adds and one only removes, so every order of the two ends in the same list.
        phone = threading.Thread(target=device, args=([([str(i)], []) for i in range(10, 20)],))
        tv = threading.Thread(target=device, args=([([], [i]) for i in old],))
        with mock.patch.object(auth, "_save", slow):
            phone.start()
            tv.start()
            phone.join()
            tv.join()
        self.assertEqual(failed, [])
        self.assertEqual(self.users.favorites("Sam", None), [str(i) for i in range(10, 20)])

    def test_a_record_from_before_ids_goes_by_the_users_id(self):
        with open(self.users.path, "w") as handle:
            json.dump([{"name": "Keith", "hash": auth.hash_password(PW)}], handle)
        self.users.change_favorites("Keith", "Keith", ["1"], [])
        self.assertEqual(self.users.favorites("Keith", None), ["1"])


if __name__ == "__main__":
    unittest.main()
