"""The recordings file store (app.recordings.store) in a temp folder."""
import os
import tempfile
import unittest
from collections import namedtuple
from unittest import mock

from app.recordings import store

Usage = namedtuple("Usage", "total used free")
ROW = {"file": "v0-1.m4s", "duration": 4.0, "keys": ['#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://made-up"'],
       "map": "v0-init.mp4", "discontinuity": False}


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.root = os.path.join(tmp.name, "recordings")
        os.mkdir(self.root)
        self.store = store.Store(self.root)

    def new(self, start=100.0, owner="pat"):
        channel = {"uid": "c1", "name": "Raccoon Network HD", "url": "https://8.8.8.8/a.m3u8?token=abc"}
        return self.store.create(owner, channel, "p1", "s1", start, start + 60, "shared")

    def done(self, end, megabytes=0):
        rec = self.store.create("pat", {"uid": "c1", "name": "Raccoon Network HD"}, "p1", "s1", end - 60, end, "shared")
        if megabytes:
            self.store.write(rec["id"], "seg-1.m4s", b"x" * (megabytes << 20))
        return self.store.update(rec["id"], state="done")["id"]

    def kept(self):
        return {rec["id"] for rec in self.store.all()}

    def test_prune_by_age_spares_what_is_recording(self):
        day = 86400
        old, new = self.done(10 * day), self.done(19 * day)
        running = self.store.create("pat", {"uid": "c1", "name": "Cat Courtroom"}, "p1", "s2", 0, 5 * day, "shared")["id"]
        self.assertEqual(self.store.prune(0, 0, 20 * day), [])     # no limit
        self.assertEqual([rec["id"] for rec in self.store.prune(7, 0, 20 * day)], [old])
        self.assertEqual(self.kept(), {new, running})

    def test_prune_never_follows_a_different_recordings_id_or_folder(self):
        live = self.new()["id"]
        wrong = self.done(60)
        self.store.update(wrong, id=live)
        outside = self.done(120)
        folder = os.path.join(self.root, outside)
        moved = os.path.join(self.tmp, "moved")
        os.rename(folder, moved)
        os.symlink(moved, folder)
        with self.assertLogs("coax.recordings", "WARNING"):
            self.assertEqual(self.store.prune(1, 0, 3 * 86400), [])
        self.assertEqual(self.store.get(live)["state"], "recording")
        self.assertTrue(os.path.isfile(os.path.join(moved, "recording.json")))

    def test_first_cleanup_after_restart_respects_recent_playback(self):
        rec = self.done(120)
        self.store.playing(rec)
        restarted = store.Store(self.root)
        self.assertEqual(restarted.prune(1, 0, 3 * 86400), [])
        os.utime(os.path.join(self.root, rec, ".played"), (1, 1))
        self.assertEqual([r["id"] for r in restarted.prune(1, 0, 3 * 86400)], [rec])

    def test_size_limit_waits_for_playback_before_deleting_a_newer_recording(self):
        with mock.patch.object(self.store, "full", return_value=False):
            old, playing, new = (self.done(end, 1) for end in (100, 200, 300))
        with mock.patch.object(store.time, "monotonic", return_value=10) as clock:
            self.store.playing(playing)
            self.assertEqual([r["id"] for r in self.store.prune(0, 1.5 / 1024, 400)], [old])
            self.assertEqual(self.kept(), {playing, new})
            clock.return_value += store.PLAYBACK_GRACE + 1
            self.assertEqual([r["id"] for r in self.store.prune(0, 1.5 / 1024, 600)], [playing])
            self.assertEqual(self.kept(), {new})

    def test_prune_keeps_counting_a_folder_it_cannot_delete(self):
        with mock.patch.object(self.store, "full", return_value=False):
            first, second, third = (self.done(end, 1) for end in (100, 200, 300))
        delete = self.store.delete

        def locked(rec_id):
            if rec_id == first:
                raise PermissionError
            delete(rec_id)

        with mock.patch.object(self.store, "delete", locked), self.assertLogs("coax.recordings", "WARNING"):
            removed = self.store.prune(0, 2.5 / 1024, 1000)
        self.assertEqual([rec["id"] for rec in removed], [second])
        self.assertEqual(self.kept(), {first, third})

    def test_prune_by_size_deletes_the_oldest_first_and_counts_a_shared_file_once(self):
        with mock.patch.object(self.store, "full", return_value=False):
            first, second, third = self.done(100, 2), self.done(200, 2), self.done(300)
            self.store.link(second, third, "seg-1.m4s")            # one file in both: 4 MB in all, not 6
        self.assertEqual(self.store.prune(0, 5 / 1024, 1000), [])
        self.assertEqual([rec["id"] for rec in self.store.prune(0, 3 / 1024, 1000)], [first])
        self.assertEqual(self.kept(), {second, third})

    def read(self, rec_id, name="recording.json"):
        with open(os.path.join(self.root, rec_id, name), "rb") as handle:
            return handle.read()

    def test_create_and_get(self):
        rec = self.new()
        self.assertRegex(rec["id"], r"\A[0-9a-f]{32}\Z")
        self.assertEqual(rec, {
            "id": rec["id"], "owner": "pat", "profiles": [], "channel": {"uid": "c1", "name": "Raccoon Network HD"},
            "provider": "p1", "stream": "s1", "start": 100.0, "end": 160.0, "copy": "shared", "systems": [],
            "key_ids": [], "state": "recording", "reason": "", "refused": [], "tracks": [], "program": None})
        self.assertEqual(store.Store(self.root).get(rec["id"]), rec)

    def test_all_newest_first_and_skips_what_is_not_a_recording(self):
        old, new = self.new(100.0), self.new(900.0)
        os.mkdir(os.path.join(self.root, "lost+found"))
        os.mkdir(os.path.join(self.root, "0" * 32))
        self.assertEqual([r["id"] for r in self.store.all()], [new["id"], old["id"]])
        self.assertEqual(store.Store(os.path.join(self.tmp, "missing")).all(), [])

    def test_reown_moves_owners_and_resume_points(self):
        mine, home, other = self.new(owner="Pat"), self.new(owner=""), self.new(owner="u_done")
        self.store.set_position(mine["id"], "Pat", 5.0)
        self.store.set_position(mine["id"], "", 7.0)
        mapping = {"pat": "u_pat", "": "u_home"}
        self.assertEqual(self.store.reown(mapping), 2)
        self.assertEqual([self.store.get(r["id"])["owner"] for r in (mine, home, other)], ["u_pat", "u_home", "u_done"])
        self.assertEqual((self.store.position(mine["id"], "u_pat"), self.store.position(mine["id"], "u_home")), (5.0, 7.0))
        self.assertEqual(self.store.reown(mapping), 0)

    def test_reown_passes_over_a_recording_it_cannot_write(self):
        bad, good = self.new(900.0), self.new(100.0)
        write = store._write_json

        def fail(path, value):
            if bad["id"] in path:
                raise OSError("read-only")
            write(path, value)

        with mock.patch.object(store, "_write_json", fail), self.assertLogs("coax.recordings", "WARNING"), \
                self.assertRaises(OSError):
            self.store.reown({"pat": "u_pat"})
        self.assertEqual(self.store.get(good["id"])["owner"], "u_pat")

    def test_reown_passes_over_a_recording_without_an_owner(self):
        bad, numbered, listed, good = (self.new(start, owner="Pat") for start in (900.0, 700.0, 500.0, 100.0))
        for rec, text in ((bad, '{"start": 1}'), (numbered, '{"owner": 7}'), (listed, "[1]")):
            with open(os.path.join(self.root, rec["id"], "recording.json"), "w") as handle:
                handle.write(text)
        with open(os.path.join(self.root, good["id"], "positions.json"), "w") as handle:
            handle.write("[1]")
        with self.assertLogs("coax.recordings", "WARNING") as logs:
            self.assertEqual(self.store.reown({"pat": "u_pat"}), 1)
        self.assertEqual(len(logs.output), 3)
        self.assertEqual(self.store.get(good["id"])["owner"], "u_pat")

    def test_update_and_delete(self):
        rec = self.new()
        self.assertEqual(self.store.update(rec["id"], state="done")["state"], "done")
        self.assertEqual(self.store.get(rec["id"])["state"], "done")
        self.store.delete(rec["id"])
        self.assertEqual(os.listdir(self.root), [])
        self.assertIsNone(self.store.get(rec["id"]))
        self.store.delete(rec["id"])

    def test_nothing_brings_a_deleted_recording_back(self):
        rec_id = self.new()["id"]
        self.store.delete(rec_id)
        for call in (lambda: self.store.update(rec_id, state="done"),
                     lambda: self.store.add_track(rec_id, {"id": "v0", "kind": "video", "line": ""}),
                     lambda: self.store.append(rec_id, "v0", ROW),
                     lambda: self.store.write(rec_id, "v0-1.m4s", b"x"),
                     lambda: self.store.set_position(rec_id, "pat", 1.0)):
            self.assertRaises(KeyError, call)
        self.assertEqual(os.listdir(self.root), [])

    def test_tracks_keep_order_and_no_source_address(self):
        rec_id = self.new()["id"]
        url = "https://8.8.8.8/v.m3u8?token=abc"
        self.store.add_track(rec_id, {"id": "v0", "kind": "video", "line": "#V", "url": url})
        self.store.add_track(rec_id, {"id": "a0", "kind": "audio", "line": "#A", "url": ""})
        self.store.add_track(rec_id, {"id": "a1", "kind": "audio", "line": "#B"})
        self.assertEqual(self.store.get(rec_id)["tracks"], [
            {"id": "v0", "kind": "video", "line": "#V"},
            {"id": "a0", "kind": "audio", "line": "#A", "url": ""},
            {"id": "a1", "kind": "audio", "line": "#B"}])
        self.assertNotIn(b"token=abc", self.read(rec_id))

    def test_rows_keep_order_across_a_restart(self):
        rec_id = self.new()["id"]
        second = dict(ROW, file="v0-2.m4s", discontinuity=True)
        self.store.append(rec_id, "v0", ROW)
        store.Store(self.root).append(rec_id, "v0", second)
        self.assertEqual(store.Store(self.root).rows(rec_id, "v0"), [ROW, second])
        self.assertEqual(self.store.rows(rec_id, "a0"), [])
        self.assertEqual(self.store.rows(rec_id, "../v0"), [])
        self.assertRaises(ValueError, self.store.append, rec_id, "../v0", ROW)

    def test_has_rows(self):
        rec_id = self.new()["id"]
        path = os.path.join(self.root, rec_id, "v0.jsonl")
        self.assertFalse(self.store.has_rows(rec_id, "v0"))
        with open(path, "w") as handle:
            handle.write('{"file": "v0-')   # torn by a crash
        self.assertFalse(self.store.has_rows(rec_id, "v0"))
        os.remove(path)
        self.store.append(rec_id, "v0", ROW)
        self.assertTrue(self.store.has_rows(rec_id, "v0"))
        self.assertFalse(self.store.has_rows(rec_id, "../v0"))
        self.assertFalse(self.store.has_rows("0" * 32, "v0"))

    def test_a_torn_row_does_not_take_the_next_one_with_it(self):
        rec_id = self.new()["id"]
        self.store.append(rec_id, "v0", ROW)
        with open(os.path.join(self.root, rec_id, "v0.jsonl"), "a") as handle:
            handle.write('{"file": "v0-')
        second = dict(ROW, file="v0-2.m4s")
        self.store.append(rec_id, "v0", second)
        with self.assertLogs("coax.recordings", "WARNING"):
            self.assertEqual(self.store.rows(rec_id, "v0"), [ROW, second])

    def test_write_and_path(self):
        rec_id = self.new()["id"]
        self.store.write(rec_id, "v0-1.m4s", b"segment")
        path = self.store.path(rec_id, "v0-1.m4s")
        self.assertEqual(path, os.path.realpath(os.path.join(self.root, rec_id, "v0-1.m4s")))
        self.assertEqual(self.read(rec_id, "v0-1.m4s"), b"segment")
        for name in ("../recording.json", "/etc/passwd", "a%2f..%2fb.mp4", "recording.json", "a.mp4\n", "A.mp4", "",
                     "a" * 65 + ".mp4"):
            self.assertIsNone(self.store.path(rec_id, name), name)
            self.assertRaises(ValueError, self.store.write, rec_id, name, b"x")
        self.assertEqual(sorted(os.listdir(os.path.join(self.root, rec_id))), ["recording.json", "v0-1.m4s"])

    def test_link_is_one_file_or_a_copy(self):
        one, two = self.new()["id"], self.new()["id"]
        self.store.write(one, "v0-1.mp4", b"segment")
        paths = [os.path.join(self.root, rec_id, "v0-1.mp4") for rec_id in (one, two)]
        self.store.link(one, two, "v0-1.mp4")
        self.assertTrue(os.path.samefile(*paths))
        self.store.link(one, two, "v0-1.mp4")   # there already, from a try that was cut short
        self.assertEqual(self.read(two, "v0-1.mp4"), b"segment")
        os.remove(paths[1])
        with mock.patch("os.link", side_effect=OSError("not here")):
            self.store.link(one, two, "v0-1.mp4")
        self.assertFalse(os.path.samefile(*paths))
        self.assertEqual(self.read(two, "v0-1.mp4"), b"segment")
        self.store.delete(one)
        self.assertEqual(self.read(two, "v0-1.mp4"), b"segment")

    def test_link_checks_what_write_checks(self):
        one, two = self.new()["id"], self.new()["id"]
        self.store.write(one, "v0-1.mp4", b"x")
        self.assertRaises(ValueError, self.store.link, one, two, "../recording.json")
        with mock.patch("shutil.disk_usage", return_value=Usage(0, 0, store.FLOOR - 1)):
            self.assertRaises(store.Full, self.store.link, one, two, "v0-1.mp4")
        for gone, ids in (("0" * 32, ("0" * 32, two)), ("1" * 32, (one, "1" * 32))):
            with self.assertRaises(KeyError) as caught:
                self.store.link(*ids, "v0-1.mp4")
            self.assertEqual(caught.exception.args, (gone,))
        self.assertEqual(os.listdir(os.path.join(self.root, two)), ["recording.json"])

    def test_create_with_tracks(self):
        tracks = [{"id": "v0", "kind": "video", "line": "#V", "target": 6}]
        rec = self.store.create("pat", {"uid": "c1", "name": "x"}, "p1", "s1", 1, 2, "shared", tracks=tracks)
        self.assertEqual(self.store.get(rec["id"])["tracks"], tracks)

    def test_a_symlink_out_of_the_folder_is_refused(self):
        rec_id = self.new()["id"]
        outside = os.path.join(self.tmp, "outside.mp4")
        with open(outside, "wb") as handle:
            handle.write(b"secret")
        os.symlink(outside, os.path.join(self.root, rec_id, "x.mp4"))
        self.assertIsNone(self.store.path(rec_id, "x.mp4"))

    def test_bad_ids_are_unknown(self):
        rec = self.new()
        for bad in ("", ".", "..", "../recordings", rec["id"].upper(), rec["id"] + "\n", "0" * 32, None):
            self.assertIsNone(self.store.get(bad), repr(bad))
            self.assertIsNone(self.store.path(bad, "a.mp4"), repr(bad))
            self.assertEqual(self.store.rows(bad, "v0"), [])
            self.assertEqual(self.store.position(bad, "pat"), 0.0)
            self.assertRaises(KeyError, self.store.update, bad, state="done")
            self.store.delete(bad)
        self.assertEqual(self.store.all(), [rec])

    def test_write_stops_at_the_floor_but_the_state_can_still_be_saved(self):
        rec_id = self.new()["id"]
        with mock.patch("shutil.disk_usage", return_value=Usage(0, 0, store.FLOOR - 1)):
            self.assertRaises(store.Full, self.store.write, rec_id, "v0-1.m4s", b"x")
            self.store.update(rec_id, state="stopped")
        self.assertEqual(os.listdir(os.path.join(self.root, rec_id)), ["recording.json"])
        with mock.patch("shutil.disk_usage", return_value=Usage(0, 0, store.FLOOR)):
            self.store.write(rec_id, "v0-1.m4s", b"x")

    def test_positions_are_per_user(self):
        rec_id = self.new()["id"]
        self.assertEqual(self.store.position(rec_id, "pat"), 0.0)
        self.store.set_position(rec_id, "pat", 12.5)
        self.store.set_position(rec_id, "mia", 90)
        again = store.Store(self.root)
        self.assertEqual((again.position(rec_id, "pat"), again.position(rec_id, "mia")), (12.5, 90.0))

    @unittest.skipIf(os.geteuid() == 0, "root reads anything")
    def test_a_folder_that_cannot_be_read_is_not_deleted(self):
        rec_id = self.new()["id"]
        folder = os.path.join(self.root, rec_id)
        self.addCleanup(os.chmod, folder, 0o700)
        os.chmod(folder, 0)
        self.assertRaises(OSError, self.store.get, rec_id)
        self.assertRaises(OSError, self.store.update, rec_id, state="done")

    def test_a_corrupt_recording_is_not_deleted(self):
        rec_id = self.new()["id"]
        with open(os.path.join(self.root, rec_id, "recording.json"), "w") as handle:
            handle.write("{")
        self.assertRaises(ValueError, self.store.get, rec_id)

    @unittest.skipIf(os.geteuid() == 0, "root reads anything")
    def test_all_lists_the_others_and_logs_an_unreadable_one_once(self):
        good, locked, corrupt = self.new(100.0), self.new(200.0), self.new(300.0)
        folder = os.path.join(self.root, locked["id"])
        self.addCleanup(os.chmod, folder, 0o700)
        os.chmod(folder, 0)
        with open(os.path.join(self.root, corrupt["id"], "recording.json"), "w") as handle:
            handle.write("{")
        with self.assertLogs("coax.recordings", "WARNING") as logs:
            self.assertEqual(self.store.all(), [good])
        self.assertEqual(len(logs.output), 2)
        self.assertNotIn(self.root, " ".join(logs.output))
        with self.assertNoLogs("coax.recordings", "WARNING"):
            self.assertEqual(self.store.all(), [good])

    def test_an_interrupted_delete_can_be_repeated(self):
        rec_id = self.new()["id"]
        self.store.write(rec_id, "v0-2.m4s", b"x")

        def failing(real):
            def remove(path, *args, **kwargs):
                if os.path.basename(path) == "v0-2.m4s":
                    raise OSError("made up")
                real(path, *args, **kwargs)
            return remove

        with mock.patch("os.remove", failing(os.remove)), mock.patch("os.unlink", failing(os.unlink)):
            self.assertRaises(OSError, self.store.delete, rec_id)
        self.assertEqual(self.store.get(rec_id)["id"], rec_id)
        self.store.delete(rec_id)
        self.assertEqual(os.listdir(self.root), [])

    @unittest.skipIf(os.geteuid() == 0, "root reads anything")
    def test_an_unreadable_file_is_not_an_empty_one(self):
        rec_id = self.new()["id"]
        self.store.set_position(rec_id, "pat", 12.0)
        self.store.set_position(rec_id, "mia", 90.0)
        path = os.path.join(self.root, rec_id, "positions.json")
        os.chmod(path, 0)
        self.assertRaises(OSError, self.store.set_position, rec_id, "pat", 13.0)
        os.chmod(path, 0o600)
        self.assertEqual((self.store.position(rec_id, "pat"), self.store.position(rec_id, "mia")), (12.0, 90.0))

    def test_usable_needs_an_existing_folder(self):
        self.assertTrue(self.store.usable())
        self.assertFalse(store.Store("").usable())
        missing = store.Store(os.path.join(self.tmp, "missing"))
        self.assertFalse(missing.usable())
        self.assertRaises(OSError, missing.create, "pat", {"uid": "c1", "name": "x"}, "p1", "s1", 1, 2, "shared")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "missing")))


if __name__ == "__main__":
    unittest.main()
