import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from app.invites import Invites


class InvitesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.inv = Invites(self.dir)

    def read(self):
        with open(os.path.join(self.dir, "invites.json")) as handle:
            return handle.read()

    def test_a_code_works_once(self):
        row, code = self.inv.make("u_1", name_hint="Sam", role="viewer", grants={"lineups": "all"})
        self.assertEqual(self.inv.look(code)["id"], row["id"])
        self.assertEqual(self.inv.take(code, lambda r: r["role"]), "viewer")
        self.assertIsNone(self.inv.look(code))
        self.assertIsNone(self.inv.take(code, lambda r: 1))

    def test_the_file_never_holds_the_code(self):
        _, code = self.inv.make("u_1")
        self.assertNotIn(code, self.read())
        self.assertEqual(os.stat(os.path.join(self.dir, "invites.json")).st_mode & 0o777, 0o600)

    def test_a_damaged_row_is_dropped_and_the_others_stay(self):
        row, code = self.inv.make("u_1")
        rows = json.loads(self.read())
        rows.update(a=5, b={"id": "x"}, c=dict(row, expires="soon"))
        with open(self.inv.path, "w") as handle:
            json.dump(rows, handle)
        self.assertEqual([r["id"] for r in self.inv.list()], [row["id"]])
        self.assertEqual(len(json.loads(self.read())), 1)
        self.assertEqual((self.inv.drop_maker("u_2"), self.inv.look(code)["id"]), (0, row["id"]))

    def test_a_file_that_is_not_a_dict_holds_no_invites(self):
        with open(self.inv.path, "w") as handle:
            handle.write('[{"id": "x"}]')
        self.assertEqual((self.inv.list(), self.inv.look("nope")), ([], None))
        self.inv.drop_lineup("l1")
        self.assertEqual(self.inv.drop_maker("u_1"), 0)
        _, code = self.inv.make("u_1")
        self.assertIsNotNone(self.inv.look(code))

    def test_it_ends_after_seven_days(self):
        _, code = self.inv.make("u_1", now=1000)
        self.assertIsNotNone(self.inv.look(code, now=1000 + 7 * 86400 - 1))
        self.assertIsNone(self.inv.look(code, now=1000 + 7 * 86400))
        self.assertIsNone(self.inv.take(code, lambda r: 1, now=1000 + 7 * 86400))
        self.assertEqual(self.inv.list(now=1000 + 7 * 86400), [])
        self.assertEqual(json.loads(self.read()), {})

    def test_bad_input_is_refused(self):
        for bad in ({"role": "owner"}, {"name_hint": "x" * 65}, {"name_hint": None}, {"email": "sam"}, {"email": 3},
                    {"email": "x,sam@example.com"}, {"email": "a@b;c"}, {"email": "<svg/onload=alert(1)>@x"}):
            with self.assertRaises(ValueError, msg=bad):
                self.inv.make("u_1", **bad)
        self.assertEqual(self.inv.list(), [])
        self.assertIsNone(self.inv.look(None))
        self.assertIsNone(self.inv.take(5, lambda r: 1))

    def test_a_refused_use_keeps_the_invite(self):
        _, code = self.inv.make("u_1")
        def taken(row): raise ValueError("There is already an account named Sam.")
        with self.assertRaises(ValueError):
            self.inv.take(code, taken)
        self.assertIsNotNone(self.inv.look(code))

    def test_it_is_gone_before_it_is_used(self):
        _, code = self.inv.make("u_1")
        def crashes(row):
            self.assertEqual(json.loads(self.read()), {})
            raise OSError("disk full")
        with self.assertRaises(OSError):
            self.inv.take(code, crashes)
        self.assertIsNotNone(self.inv.look(code))

    def mailed(self, now=None):
        row, code = self.inv.make("u_1", email="sam@example.com", now=now)
        self.inv.email_code(row["id"], now=now)
        return row, code

    def test_a_mailed_code_is_forgotten_with_its_invite(self):
        row, code = self.mailed()
        self.inv.take(code, lambda r: 1)
        self.assertEqual(self.inv.codes, {})
        row, _ = self.mailed()
        self.inv.revoke(row["id"])
        self.assertEqual(self.inv.codes, {})
        self.mailed()
        self.inv.drop_maker("u_1")
        self.assertEqual(self.inv.codes, {})
        for save in (self.inv.list, lambda: self.inv.make("u_2"), lambda: self.inv.drop_maker("u_9")):
            self.mailed(now=1000)   # long expired
            save()
            self.assertEqual(self.inv.codes, {}, save)

    def test_a_kept_invite_keeps_its_tries_and_sends(self):
        row, code = self.mailed()
        held = dict(self.inv.codes[row["id"]])
        def taken(r): raise ValueError("There is already an account named Sam.")
        with self.assertRaises(ValueError):
            self.inv.take(code, taken)
        self.inv.recode(row["id"], lambda r, c: None)
        self.inv.drop_lineup("l1")
        self.assertEqual(self.inv.codes, {row["id"]: held})

    def test_the_fifty_first_is_refused(self):
        for _ in range(50):
            self.inv.make("u_1", now=1000)
        with self.assertRaises(ValueError):
            self.inv.make("u_1", now=1000)
        self.inv.make("u_1", now=1000 + 7 * 86400)   # the expired ones make room

    def test_two_takes_at_once_use_it_once(self):
        _, code = self.inv.make("u_1")
        barrier, used, results = threading.Barrier(8), [], []
        def use(row):
            used.append(row)
            time.sleep(0.05)
            return "made"
        def take():
            barrier.wait()
            results.append(self.inv.take(code, use))
        threads = [threading.Thread(target=take) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(used), 1)
        self.assertEqual(len(results), 8)
        self.assertEqual([r for r in results if r is not None], ["made"])

    def test_the_oldest_is_listed_first(self):
        first, code = self.inv.make("u_1", now=1000)
        second, _ = self.inv.make("u_1", now=2000)
        def taken(row): raise ValueError("taken")
        with self.assertRaises(ValueError):
            self.inv.take(code, taken, now=3000)
        self.assertEqual(self.inv.list(now=3000), [first, second])

    def test_revoke(self):
        row, code = self.inv.make("u_1")
        self.assertTrue(self.inv.revoke(row["id"]))
        self.assertIsNone(self.inv.look(code))
        self.assertFalse(self.inv.revoke(row["id"]))

    def test_a_new_code_replaces_the_old_only_when_sent(self):
        row, old = self.inv.make("u_1", email="sam@example.com")
        def fails(r, c): raise OSError("no route")
        with self.assertRaises(OSError):
            self.inv.recode(row["id"], fails)
        self.assertIsNotNone(self.inv.look(old))
        got = []
        self.assertEqual(self.inv.recode(row["id"], lambda r, c: got.append(c)), row)
        self.assertIsNone(self.inv.look(old))
        self.assertEqual(self.inv.look(got[0])["id"], row["id"])
        with self.assertRaises(ValueError):
            self.inv.recode("nope", fails)

    def test_an_invite_revoked_while_its_mail_goes_out_stays_revoked(self):
        row, old = self.inv.make("u_1", email="sam@example.com")
        got = []
        def send(r, c):
            got.append(c)
            self.inv.revoke(r["id"])   # the lock is not held while mail is sent
        with self.assertRaises(ValueError):
            self.inv.recode(row["id"], send)
        self.assertIsNone(self.inv.look(old))
        self.assertIsNone(self.inv.look(got[0]))

    def test_invites_end_with_their_maker_and_lose_a_deleted_lineup(self):
        _, a = self.inv.make("u_1", grants={"lineups": ["l1", "l2"]})
        _, b = self.inv.make("u_2")
        _, c = self.inv.make("u_2", grants={"lineups": "all"})
        self.inv.drop_lineup("l1")
        self.assertEqual(self.inv.look(a)["grants"]["lineups"], ["l2"])
        self.inv.drop_lineup("l2")
        self.assertEqual(self.inv.look(a)["grants"]["lineups"], [])
        self.assertEqual(self.inv.look(c)["grants"]["lineups"], "all")
        self.assertEqual(self.inv.drop_maker("u_1"), 1)
        self.assertIsNone(self.inv.look(a))
        self.assertIsNotNone(self.inv.look(b))


class EmailCodeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.inv = Invites(tmp.name)

    def wrong(self, code):
        return "%06d" % ((int(code) + 1) % 1000000)

    def test_a_code_is_six_digits_and_good_for_ten_minutes(self):
        code = self.inv.email_code("a", now=1000)
        self.assertRegex(code, r"^[0-9]{6}$")
        self.assertTrue(self.inv.check_email_code("a", code, now=1599))
        self.assertTrue(self.inv.check_email_code("a", code, now=1599))   # a taken name asks again
        self.assertFalse(self.inv.check_email_code("a", code, now=1600))
        self.assertFalse(self.inv.check_email_code("b", code, now=1000))

    def test_a_new_code_replaces_the_last(self):
        first = self.inv.email_code("a", now=1000)
        with mock.patch("secrets.randbelow", return_value=(int(first) + 1) % 1000000):
            second = self.inv.email_code("a", now=1001)
        self.assertFalse(self.inv.check_email_code("a", first, now=1003))
        self.assertTrue(self.inv.check_email_code("a", second, now=1003))

    def test_a_failed_resend_keeps_the_code_already_mailed(self):
        first = self.inv.email_code("a", now=1000, send=lambda code: None)

        def down(code):
            raise OSError("no mail")
        with self.assertRaises(OSError):
            self.inv.email_code("a", now=1001, send=down)
        self.assertTrue(self.inv.check_email_code("a", first, now=1003))
        with self.assertRaises(OSError):   # and before any code went, nothing passes
            self.inv.email_code("b", now=1000, send=down)
        self.assertFalse(self.inv.check_email_code("b", "", now=1000))
        self.assertEqual(len(self.inv.codes["a"]["sent"]), 2)   # the failed send counts toward the hour

    def test_five_wrong_tries_end_it(self):
        code = self.inv.email_code("a", now=1000)
        for _ in range(5):
            self.assertFalse(self.inv.check_email_code("a", self.wrong(code), now=1000))
        self.assertFalse(self.inv.check_email_code("a", code, now=1000))

    def test_what_is_not_a_code_is_wrong_not_an_error(self):
        code = self.inv.email_code("a", now=1000)
        for bad in (None, 5, "\u00e9", "\ud800"):
            self.assertFalse(self.inv.check_email_code("a", bad, now=1000), repr(bad))
        self.assertTrue(self.inv.check_email_code("a", code, now=1000))

    def test_three_codes_an_hour(self):
        for at in (1000, 1001, 1002):
            code = self.inv.email_code("a", now=at)
        with self.assertRaisesRegex(ValueError, "Too many codes were sent. Try again in an hour."):
            self.inv.email_code("a", now=1003)
        self.assertTrue(self.inv.check_email_code("a", code, now=1003))   # the refusal costs nothing
        self.inv.email_code("b", now=1003)
        self.inv.email_code("a", now=1000 + 3600)


if __name__ == "__main__":
    unittest.main()
