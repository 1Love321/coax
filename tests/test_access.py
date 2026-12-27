"""app.access: what a user and profile may list and play."""
import unittest

from app import access

CFG = {"lineups": [{"id": "A", "channels": ["1", "2"]},
                   {"id": "B", "enabled": False, "channels": ["3"]},
                   {"id": "C", "enabled": True, "channels": ["2", "4"]}],
       "channels": [{"id": i} for i in "1234"]}


def user(role="viewer", lineups="all", add=(), cut=()):
    return {"role": role, "grants": {"lineups": lineups, "add": list(add), "cut": list(cut)}}


def profile(role=None, cut=(), owner=None):
    """The main profile unless it has a ceiling, which the main one cannot."""
    return {"role": role, "cut": list(cut), "owner": role is None if owner is None else owner}


class AccessTest(unittest.TestCase):
    def test_all_lineups_is_no_filter(self):
        u = user()
        self.assertTrue(access.unfiltered(u, None))
        self.assertIsNone(access.channels(CFG, u, profile()))
        self.assertIsNone(access.lineup_ids(CFG, u, None))
        self.assertTrue(access.may_play(CFG, u, None, "999"))

    def test_admin_ignores_grants(self):
        for role in ("admin", "manager"):
            u = user(role, [], cut=["1"])
            self.assertIsNone(access.channels(CFG, u, profile()))
            self.assertIsNone(access.lineup_ids(CFG, u, None))
            self.assertTrue(access.may_play(CFG, u, None, "3"))

    def test_profile_role_ceiling_binds_an_admin_to_the_grants(self):
        u, p = user("admin", ["A"], cut=["1"]), profile("viewer")   # no profile cut: the ceiling alone
        self.assertEqual(access.channels(CFG, u, p), {"2"})
        self.assertFalse(access.unfiltered(u, p))
        self.assertEqual(access.lineup_ids(CFG, u, p), {"A"})

    def test_a_profile_cut_holds_for_an_admin(self):
        cfg = dict(CFG, channels=CFG["channels"] + [{"id": 5}])   # 5 is in no lineup
        for role in ("admin", "manager"):
            u, p = user(role, [], cut=["4"]), profile(cut=["2"])
            self.assertFalse(access.unfiltered(u, p))
            self.assertFalse(access.may_play(cfg, u, p, "2"))
            for cid in ("1", "4", "5"):   # the user's grants do not bind an admin
                self.assertTrue(access.may_play(cfg, u, p, cid))
            self.assertEqual(access.lineup_ids(cfg, u, p), {"A", "C"})
            self.assertEqual(access.lineup_ids(cfg, u, profile(cut=["1", "2"])), {"C"})

    def test_a_viewer_with_all_loses_only_the_profile_cut(self):
        cfg = dict(CFG, channels=CFG["channels"] + [{"id": 5}])
        self.assertEqual(access.channels(cfg, user(), profile(cut=["2"])), {"1", "3", "4", "5"})
        self.assertEqual(access.channels(cfg, user(cut=["4"]), profile(cut=["2"])), {"1", "3", "5"})

    def test_a_profile_cut_only_removes(self):
        cfg = dict(CFG, channels=CFG["channels"] + [{"id": 5}])
        for u in (user(cut=["4"]), user("admin", cut=["4"]), user("recorder", ["A"], add=["4"], cut=["1"])):
            for ceiling in (None, "viewer"):
                before = access.channels(cfg, u, profile(ceiling))
                after = access.channels(cfg, u, profile(ceiling, ["2"]))
                if before is None:   # no filter is every channel
                    before = {"1", "2", "3", "4", "5"}
                self.assertEqual(after, before - {"2"}, (u, ceiling))

    def test_granted_lineup_minus_cut(self):
        u = user(lineups=["A"], cut=["2"])
        self.assertEqual(access.channels(CFG, u, None), {"1"})
        self.assertTrue(access.may_play(CFG, u, None, "1"))
        self.assertFalse(access.may_play(CFG, u, None, "2"))
        self.assertFalse(access.may_play(CFG, u, None, "4"))

    def test_all_lineups_with_a_cut_is_every_channel_but_the_cut(self):
        u = user(cut=["2"])
        self.assertEqual(access.channels(CFG, u, None), {"1", "3", "4"})
        self.assertEqual(access.lineup_ids(CFG, u, None), {"A", "C"})

    def test_add_needs_a_switched_on_lineup(self):
        u = user(lineups=["A"], add=["4", "3", "77"])
        self.assertEqual(access.channels(CFG, u, None), {"1", "2", "4"})

    def test_a_switched_off_lineup_grants_nothing(self):
        u = user(lineups=["B"])
        self.assertEqual(access.channels(CFG, u, None), set())
        self.assertEqual(access.lineup_ids(CFG, u, None), set())

    def test_profile_cut_narrows_and_cannot_add(self):
        u = user(lineups=["A"])
        self.assertEqual(access.channels(CFG, u, profile(cut=["1", "4"])), {"2"})
        everything = user()
        self.assertFalse(access.unfiltered(everything, profile(cut=["1"])))
        self.assertEqual(access.channels(CFG, everything, profile(cut=["1"])), {"2", "3", "4"})

    def test_deleted_lineup_and_channel_ids_are_ignored(self):
        u = user(lineups=["A", "Z"], cut=["88"])
        self.assertEqual(access.channels(CFG, u, None), {"1", "2"})
        self.assertEqual(access.lineup_ids(CFG, u, None), {"A"})

    def test_lineup_ids_lists_only_lineups_with_something(self):
        u = user(lineups=["A"], add=["4"], cut=["1", "2"])
        self.assertEqual(access.lineup_ids(CFG, u, None), {"C"})

    def test_a_granted_lineup_does_not_pull_in_others_sharing_a_channel(self):
        self.assertEqual(access.lineup_ids(CFG, user(lineups=["A"]), None), {"A"})
        self.assertEqual(access.lineup_ids(CFG, user(lineups=["A"], add=["2"]), None), {"A"})
        self.assertEqual(access.lineup_ids(CFG, user(lineups=["C"], add=["2"]), None), {"C"})
        self.assertEqual(access.lineup_ids(CFG, user(lineups=[], add=["2"]), None), {"A"})

    def test_channel_ids_are_compared_as_text(self):
        cfg = {"lineups": [{"id": "A", "channels": [1, 2]}]}
        u = user(lineups=["A"], cut=["2"])
        self.assertEqual(access.channels(cfg, u, None), {"1"})
        self.assertTrue(access.may_play(cfg, u, None, 1))
        self.assertFalse(access.may_play(cfg, u, None, 2))

    def test_role_is_the_lowest_of_user_profile_and_cap(self):
        recorder, admin = user("recorder"), user("admin")
        self.assertEqual(access.role(recorder, {"role": "viewer"}, "admin", False, None), "viewer")
        self.assertEqual(access.role(admin, profile(), "viewer", True, None), "admin")
        self.assertEqual(access.role(admin, profile(owner=False), "viewer", True, None), "recorder")   # not the main profile
        self.assertEqual(access.role(admin, None, "viewer", False, None), "viewer")
        self.assertEqual(access.role(admin, None, "viewer", True, "manager"), "manager")
        self.assertEqual(access.role(admin, {"role": "recorder"}, "viewer", True, None), "recorder")


if __name__ == "__main__":
    unittest.main()
