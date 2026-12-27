import os as _os

_os.environ.setdefault("COAX_SKIP_URL_CHECK", "1")

import json
import os
import tarfile
import tempfile
import unittest
from unittest import mock

from app import config as configmod
from app import auth
from app import snapshots
from app.guide import output


class StartNumberTests(unittest.TestCase):
    def test_lineup_numbers_from_start_in_order(self):
        cfg = {"server": {"base_url": "http://h:7780"},
               "channels": [{"id": 1, "uuid": "a", "name": "Zed", "number": "5", "enabled": True, "guide": {}},
                            {"id": 2, "uuid": "b", "name": "Alpha", "number": "9", "enabled": True, "guide": {}}],
               "lineups": [{"id": "m", "name": "M", "channels": [1, 2], "sort": "alpha", "start_number": 1000}]}
        text = output.m3u(cfg, "m")
        nums = [l.split('channel-number="')[1].split('"')[0] for l in text.splitlines() if l.startswith("#EXTINF")]
        names = [l.rsplit(",", 1)[1] for l in text.splitlines() if l.startswith("#EXTINF")]
        self.assertEqual(list(zip(names, nums)), [("Alpha", "1000"), ("Zed", "1001")])
        cfg["lineups"][0]["start_number"] = None
        text = output.m3u(cfg, "m")
        self.assertIn('channel-number="9"', text)


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = configmod.ConfigStore(os.path.join(self.dir, "config.json"))
        self.store.load()

    def test_create_list_restore_prune(self):
        self.store.update(lambda c: c["server"].update(base_url="http://one:7780"))
        first = snapshots.create(self.store, "manual")
        self.store.update(lambda c: c["server"].update(base_url="http://two:7780"))
        result = snapshots.restore(self.store, first["name"])
        self.assertEqual(self.store.get()["server"]["base_url"], "http://one:7780")
        kinds = [b["kind"] for b in snapshots.list_backups(self.store)]
        self.assertIn("pre-restore", kinds)
        pre = os.path.join(snapshots.folder(self.store), result["pre_restore"])
        self.assertEqual(snapshots._config_of(pre)["server"]["base_url"], "http://two:7780")
        for _ in range(5):
            snapshots.create(self.store, "auto")
        snapshots.prune(self.store, 2)
        self.assertEqual(sum(1 for b in snapshots.list_backups(self.store) if b["kind"] == "auto"), 2)
        self.assertEqual(oct(os.stat(pre).st_mode & 0o777), "0o600")

    def test_bad_names_rejected(self):
        with self.assertRaises(ValueError):
            snapshots.read(self.store, "../config.json")

    def test_region_and_backup_validation(self):
        def bad_region(c):
            c["gracenote"]["regions"] = [{"country": "US", "postal": ""}]
        with self.assertRaises(configmod.ConfigError):
            self.store.update(bad_region)

        def ok(c):
            c["gracenote"]["regions"] = [{"country": "USA", "postal": "10001"}]
            c["backups"]["time"] = "04:15"
        self.store.update(ok)
        self.assertEqual(self.store.get()["backups"]["time"], "04:15")


class FullBackupTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = configmod.ConfigStore(os.path.join(self.dir, "config.json"))
        self.store.load()

    def test_backup_includes_data_files_and_restores_them(self):
        os.makedirs(os.path.join(self.dir, "cache", "history"))
        open(os.path.join(self.dir, "cache", "feedhealth.json"), "w").write('{"feeds": {"a": 1}}')
        open(os.path.join(self.dir, "notifications.json"), "w").write('[{"id": "1"}]')
        open(os.path.join(self.dir, "cache", "history", "5.jsonl"), "w").write('{"t": 1}\n')
        open(os.path.join(self.dir, "dvr_collections.json"), "w").write('{"9": ["coax-1"]}')
        open(os.path.join(self.dir, "dvr-history.jsonl"), "w").write('{"key": "k1"}\n')
        open(os.path.join(self.dir, "sports-seeded.json"), "w").write('["t/arsenal"]')
        b = snapshots.create(self.store, "manual")
        self.assertTrue(b["name"].endswith(".tar.gz"))
        self.assertTrue(b["full"])
        open(os.path.join(self.dir, "cache", "feedhealth.json"), "w").write('{"feeds": {}}')
        os.remove(os.path.join(self.dir, "cache", "history", "5.jsonl"))
        os.remove(os.path.join(self.dir, "dvr-history.jsonl"))
        os.remove(os.path.join(self.dir, "sports-seeded.json"))
        called = []
        r = snapshots.restore(self.store, b["name"], on_data_restored=lambda: called.append(1))
        self.assertIn("history/5.jsonl", r["files"])
        self.assertEqual(json.load(open(os.path.join(self.dir, "cache", "feedhealth.json"))), {"feeds": {"a": 1}})
        self.assertTrue(os.path.exists(os.path.join(self.dir, "cache", "history", "5.jsonl")))
        self.assertIn("dvr_collections.json", r["files"])
        self.assertEqual(json.load(open(os.path.join(self.dir, "dvr_collections.json"))), {"9": ["coax-1"]})
        self.assertEqual(open(os.path.join(self.dir, "dvr-history.jsonl")).read(), '{"key": "k1"}\n')
        # the sports state too: without it a restore follows the teams the user unfollowed again
        self.assertEqual(json.load(open(os.path.join(self.dir, "sports-seeded.json"))), ["t/arsenal"])
        self.assertEqual(called, [1])

    def test_plex_watch_state_is_backed_up_and_restored(self):
        cache = os.path.join(self.dir, "cache")
        os.makedirs(cache)
        open(os.path.join(cache, "plex-viewstate.json"), "w").write('{"101": {"viewOffset": 60000}}')
        open(os.path.join(cache, "plex-client-id"), "w").write("coax-abc")
        open(os.path.join(cache, "vod-state.json"), "w").write('{"now": 1}')
        b = snapshots.create(self.store, "manual")
        open(os.path.join(cache, "plex-viewstate.json"), "w").write("{}")
        os.remove(os.path.join(cache, "plex-client-id"))
        open(os.path.join(cache, "vod-state.json"), "w").write('{"now": 2}')
        r = snapshots.restore(self.store, b["name"])
        self.assertIn("plex-viewstate.json", r["files"])
        self.assertEqual(json.load(open(os.path.join(cache, "plex-viewstate.json"))), {"101": {"viewOffset": 60000}})
        self.assertEqual(open(os.path.join(cache, "plex-client-id")).read(), "coax-abc")
        taken = []
        snapshots.restore(self.store, b["name"], writers={"plex-viewstate.json": taken.append})
        self.assertEqual(json.loads(taken[0]), {"101": {"viewOffset": 60000}})   # handed over, not written
        # what coax put into Channels DVR follows Channels DVR, never an older copy
        self.assertEqual(json.load(open(os.path.join(cache, "vod-state.json"))), {"now": 2})

    def test_old_json_backup_still_restores(self):
        self.store.update(lambda c: c["server"].update(base_url="http://old:7780"))
        os.makedirs(snapshots.folder(self.store), exist_ok=True)
        name = "config-20260101-000000-manual.json"
        open(os.path.join(snapshots.folder(self.store), name), "w").write(json.dumps(self.store.snapshot()))
        self.store.update(lambda c: c["server"].update(base_url="http://new:7780"))
        self.assertIn(name, [x["name"] for x in snapshots.list_backups(self.store)])
        snapshots.restore(self.store, name)
        self.assertEqual(self.store.get()["server"]["base_url"], "http://old:7780")


class UsersBackupTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = configmod.ConfigStore(os.path.join(self.dir, "config.json"))
        self.store.load()
        self.users = auth.Users(self.dir)
        self.path = os.path.join(self.dir, "users.json")

    def make(self, *names):
        self.users.default()
        for n in names:
            self.users.add(n, "s3cret-pass")

    def put(self, name, text):
        with open(os.path.join(self.dir, name), "w") as handle:
            handle.write(text)

    def test_backup_holds_users_but_no_sessions_or_devices(self):
        self.make("Keith")
        for name in ("sessions.json", "devices.json", "users.json.bak", "users-migrating.json"):
            self.put(name, "{}")
        b = snapshots.create(self.store)
        with tarfile.open(os.path.join(snapshots.folder(self.store), b["name"])) as tar:
            self.assertEqual(sorted(tar.getnames()), ["config.json", "users.json"])
            self.assertEqual(tar.getmember("users.json").mode, 0o600)
            with open(self.path, "rb") as handle:
                self.assertEqual(tar.extractfile("users.json").read(), handle.read())

    def test_restore_keeps_a_servers_own_users(self):
        self.make("Keith", "Dana")
        b = snapshots.create(self.store)
        self.users.delete("Dana")
        r = snapshots.restore(self.store, b["name"])
        self.assertEqual(self.users.list(), ["Keith"])
        self.assertNotIn("users.json", r["files"])
        self.assertNotIn("errors", r)

    def test_restore_onto_only_the_default_user_takes_the_backups(self):
        self.make("Dana")
        dana, default = self.users.id_of("Dana"), self.users.default()["id"]
        b = snapshots.create(self.store)
        os.remove(self.path)
        other = self.users.default()["id"]
        r = snapshots.restore(self.store, b["name"])
        self.assertIn("users.json", r["files"])
        self.assertEqual((self.users.id_of("Dana"), self.users.default()["id"]), (dana, default))
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        mapping = {}
        auth.reown_pending(self.dir, mapping.update)
        self.assertEqual(mapping, {other: default})   # what the old default user recorded moves to the new one
        auth.reown_later(self.dir, {"": "u_old"})
        auth.reown_later(self.dir, {"u_old": "u_new"})
        auth.reown_pending(self.dir, mapping.update)
        self.assertEqual(mapping[""], "u_new")   # still pending from before: not left on an id that is gone

    def test_restore_of_an_old_shape_is_migrated(self):
        self.put("users.json", json.dumps([{"name": "Dana", "hash": auth.hash_password("s3cret-pass")}]))
        b = snapshots.create(self.store)
        os.remove(self.path)
        snapshots.restore(self.store, b["name"])
        detail = self.users.detail()
        self.assertEqual([(u["name"], u["default"], u["role"]) for u in detail],
                         [("default", True, "admin"), ("Dana", False, "admin")])
        self.assertTrue(all(u["id"].startswith("u_") for u in detail))

    def test_restore_leaves_an_unreadable_users_file(self):
        self.make("Dana")
        b = snapshots.create(self.store)
        self.put("users.json", "not json")
        snapshots.restore(self.store, b["name"])
        with open(self.path) as handle:
            self.assertEqual(handle.read(), "not json")

    def test_restore_skips_a_users_file_it_cannot_parse(self):
        self.users.default()
        with open(self.path, "rb") as handle:
            mine = handle.read()
        for bad in ("not json", "{}", "[1]", '[{"name": "x"}]'):
            self.put("users.json", bad)
            b = snapshots.create(self.store)
            with open(self.path, "wb") as handle:
                handle.write(mine)
            r = snapshots.restore(self.store, b["name"])
            self.assertIn("users.json", r["errors"], bad)
            with open(self.path, "rb") as handle:
                self.assertEqual(handle.read(), mine, bad)

    def test_restore_keeps_a_block_made_after_the_backup(self):
        self.make("Keith", "Dana")
        b = snapshots.create(self.store)
        self.users.update("Dana", blocked=True)
        snapshots.restore(self.store, b["name"])
        self.assertTrue(self.users.get("Dana")["blocked"])
        self.assertIsNone(self.users.check("Dana", "s3cret-pass"))

    def data_files(self):
        out = {}
        for name in os.listdir(self.dir):
            if name.startswith(("users", "devices", "sessions")):
                with open(os.path.join(self.dir, name), "rb") as handle:
                    out[name] = handle.read()
        return out

    def failed_restore(self, blob, server_files):
        self.put("users.json", blob)
        b = snapshots.create(self.store)
        os.remove(self.path)
        for name, text in server_files.items():
            self.put(name, text)
        before = self.data_files()
        r = snapshots.restore(self.store, b["name"])
        self.assertIn("users.json", r["errors"])
        self.assertNotIn("users.json", r["files"])
        self.assertEqual(self.data_files(), before)

    def test_a_users_file_that_fails_to_migrate_changes_nothing(self):
        default = '[{"name": "default", "default": true, "id": "u_mine"}]'
        self.failed_restore('[{"name": 5, "hash": "x"}]', {"users.json": default})
        self.failed_restore('[{"name": "x", "hash": "h", "profiles": 5}]', {"users.json": default})
        self.failed_restore('[{"name": "x", "hash": "h", "profiles": 5}]', {})   # no file before: none after

    def test_a_migration_that_fails_midway_changes_nothing(self):
        save = auth._save

        def fail(path, data):   # devices, sessions and the marker are written by then
            if path.endswith("users.json"):
                raise OSError("disk")
            save(path, data)

        devices = {"k": {"id": "d", "user": "u_mine", "name": "TV", "kind": "tv", "cap": "viewer"}}
        with mock.patch.object(auth, "_save", fail):
            self.failed_restore('[{"name": "Dana", "hash": "h"}]', {
                "users.json": '[{"name": "default", "default": true, "id": "u_mine"}]',
                "devices.json": json.dumps(devices), "sessions.json": '{"s": {"user": "u_mine"}}'})

    def test_restore_of_a_backup_without_users_leaves_them(self):
        b = snapshots.create(self.store)
        self.make("Dana")
        r = snapshots.restore(self.store, b["name"])
        self.assertEqual(self.users.list(), ["Dana"])
        self.assertEqual(r["files"], ["config.json"])


if __name__ == "__main__":
    unittest.main()
