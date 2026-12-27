"""Emby on demand: the Jellyfin writer serving Emby (app/emby.py) against a fake Emby, its config block and the
destination model."""

import json
import os
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from app import config as configmod
from app import emby as embymod
from tests.test_jellyfin import Store

KEY = "emby-key"


class FakeEmby:
    """Emby's library calls. It reads the key from X-Emby-Token. With `json_only`, a new library must come as a JSON
    body (the query form answers 400). Libraries are renamed by Guid and removed by ItemId, as Emby 4.10 does."""

    def __init__(self, json_only=False):
        self.libraries = []
        self.add({"Name": "Movies", "Locations": ["/media/movies"], "CollectionType": "movies"})
        self.tuners = []
        self.providers = []
        self.programmes = False
        self.types_offered = True        # False: /LiveTv/TunerHosts/Types answers 404 (undiscoverable)
        self.manage_refused = False      # True: livetv POSTs answer 403 ManageLiveTv while /System/Info stays 200
        self.mappings = []               # ChannelMappingOptions audit answer
        self.calls = []
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status, body=None):
                data = json.dumps(body).encode() if body is not None else b""
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _handle(self):
                url = urlsplit(self.path)
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"null") if length else None
                route = (self.command, url.path)
                with fake.lock:
                    fake.calls.append((self.command, url.path, query, body))
                    if self.headers.get("X-Emby-Token") != KEY:
                        return self._send(401)
                    if route == ("GET", "/System/Info"):
                        return self._send(200, {"ServerName": "Attic", "Version": "4.8.10.0"})
                    if route == ("GET", "/Library/VirtualFolders"):
                        return self._send(200, fake.libraries)
                    if route == ("POST", "/Library/VirtualFolders"):
                        if json_only:
                            if "name" in query:
                                return self._send(400, {"error": "Name is required"})
                            fake.add({"Name": body["Name"], "Locations": list(body["Paths"]),
                                      "CollectionType": body["CollectionType"]})
                        else:
                            fake.add({"Name": query["name"], "Locations": [query["paths"]],
                                      "CollectionType": query["collectionType"]})
                        return self._send(204)
                    # Like Emby 4.10: rename by Guid and remove by ItemId; by name both answer 500.
                    if route == ("POST", "/Library/VirtualFolders/Name"):
                        hit = [l for l in fake.libraries if l.get("Guid") == query.get("id")]
                        if not hit:
                            return self._send(500, {"error": "Unrecognized Guid format."})
                        hit[0]["Name"] = query["newName"]
                        return self._send(204)
                    if route == ("DELETE", "/Library/VirtualFolders"):
                        hit = [l for l in fake.libraries if l.get("ItemId") == query.get("id")]
                        if not hit:
                            return self._send(500, {"error": "Object reference not set to an instance of an object."})
                        fake.libraries.remove(hit[0])
                        return self._send(204)
                    if route == ("POST", "/Library/Refresh"):
                        return self._send(204)
                    if route == ("GET", "/System/Configuration/livetv"):
                        return self._send(200, {"TunerHosts": fake.tuners, "ListingProviders": fake.providers})
                    if route == ("GET", "/LiveTv/TunerHosts/Types"):
                        if not fake.types_offered:
                            return self._send(404)
                        return self._send(200, [{"Type": "m3u-it-works", "Name": "M3U"}])   # deliberately not "m3u"
                    if route == ("POST", "/LiveTv/TunerHosts"):
                        if fake.manage_refused:
                            return self._send(403, {"error": "SecurityException: ManageLiveTv"})
                        if body.get("Id"):
                            fake.tuners = [body if t.get("Id") == body["Id"] else t for t in fake.tuners]
                            return self._send(200, body)
                        fake.next_tuner = getattr(fake, "next_tuner", 0) + 1
                        new = dict(body, Id="tuner-%d" % fake.next_tuner)   # monotonic: a recreated tuner gets a new Id
                        fake.tuners.append(new)
                        return self._send(204)
                    if route == ("POST", "/LiveTv/ListingProviders"):
                        if fake.manage_refused:
                            return self._send(403, {"error": "SecurityException: ManageLiveTv"})
                        if body.get("Id"):
                            fake.providers = [body if p.get("Id") == body["Id"] else p for p in fake.providers]
                            return self._send(200, body)
                        fake.next_guide = getattr(fake, "next_guide", 0) + 1
                        new = dict(body, Id="guide-%d" % fake.next_guide)   # monotonic: a recreated guide gets a new Id
                        fake.providers.append(new)
                        return self._send(204)
                    # LiveTV records are removed by query parameter (DELETE <collection>?id=…),
                    # exactly as Jellyfin/Emby's controllers route it; a path Id 404s.
                    if (self.command, url.path) == ("DELETE", "/LiveTv/TunerHosts"):
                        tid = query.get("id")
                        if tid not in [t.get("Id") for t in fake.tuners]:
                            return self._send(404)
                        fake.tuners = [t for t in fake.tuners if t.get("Id") != tid]
                        return self._send(204)
                    if (self.command, url.path) == ("DELETE", "/LiveTv/ListingProviders"):
                        gid = query.get("id")
                        if gid not in [p.get("Id") for p in fake.providers]:
                            return self._send(404)
                        fake.providers = [p for p in fake.providers if p.get("Id") != gid]
                        return self._send(204)
                    if route == ("GET", "/LiveTv/Channels"):
                        return self._send(200, [{"Id": "c1", "Name": "One"}] if fake.programmes else [])
                    if route == ("GET", "/LiveTv/GuideInfo"):
                        return self._send(200, {"StartDate": "2026-12-14T00:00:00Z",
                                                 "EndDate": "2026-12-17T00:00:00Z"} if fake.programmes else {})
                    if route == ("GET", "/LiveTv/ChannelMappingOptions"):
                        return self._send(200, {"TunerChannels": fake.mappings})
                    if route == ("GET", "/Environment/DirectoryContents"):
                        return self._send(200, [{"Name": n, "Path": query["path"] + "/" + n}
                                                for n in sorted(os.listdir(fake.listing))])
                return self._send(404)

            do_GET = do_POST = do_DELETE = _handle

        self.listing = None
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def add(self, lib):
        self.next_id = getattr(self, "next_id", 100) + 1
        lib.update(ItemId=str(self.next_id), Id=str(self.next_id), Guid="%032x" % self.next_id)
        self.libraries.append(lib)

    def names(self):
        return sorted(l["Name"] for l in self.libraries)

    def scans(self):
        return sum(1 for c in self.calls if c[:2] == ("POST", "/Library/Refresh"))


class EmbyConfigTests(unittest.TestCase):
    def test_an_older_config_gets_emby_switched_off(self):
        cfg = configmod.default_config()
        cfg.pop("emby")
        configmod.fill_defaults(cfg)
        self.assertEqual(cfg["emby"],
                         {"enabled": False, "url": "", "api_key": "", "folder": "/emby", "emby_folder": "/media/coax",
                      "live_enabled": False})
        configmod.validate(cfg)

    def test_validation(self):
        cfg = configmod.default_config()
        cfg["emby"].update(enabled=True)   # a stored on demand switch needs nothing now
        configmod.validate(cfg)
        cfg["emby"].update(live_enabled=True, url="http://emby:8096")
        with self.assertRaisesRegex(configmod.ConfigError, "Emby API key"):
            configmod.validate(cfg)
        cfg["emby"]["api_key"] = "k"
        configmod.validate(cfg)

    def test_the_key_is_masked_and_kept(self):
        cfg = configmod.default_config()
        cfg["emby"]["api_key"] = "k-123"
        shown = configmod.mask(cfg)
        self.assertEqual(shown["emby"]["api_key"], configmod.MASK)
        configmod.unmask(shown, cfg)
        self.assertEqual(shown["emby"]["api_key"], "k-123")




class EmbyLiveTests(unittest.TestCase):
    """Emby live connector: Type discovery, ValidateListings, ManageLiveTV classification, audit (plan Task 2)."""

    def setUp(self):
        from app import jellyfin as jfmod
        self.jfmod = jfmod
        self.tmp = tempfile.mkdtemp()
        self.fake = FakeEmby()
        self.cfg = {
            "server": {"base_url": "http://coax:7780"},
            "emby": {"enabled": True, "live_enabled": True, "url": self.fake.url, "api_key": KEY,
                     "folder": "/emby", "emby_folder": "/media/coax"},
            "lineups": [{"id": "main", "name": "Main", "channels": [1]}],
            "channels": [],
        }
        self.store = Store(self.cfg)
        self.sync = embymod.Emby(self.store, self.tmp)
        jfmod.GUIDE_POLL_DELAY = 0

    def tearDown(self):
        self.fake.close()
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.jfmod.GUIDE_POLL_DELAY = 1.0

    def test_state_keys_this_module_does_not_use_survive_a_save(self):
        kept = {"libraries": {"Movies": "id1"}, "folders": ["/x"], "owner": "coax"}
        path = self.sync.state_path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(kept, handle)
        sync = embymod.Emby(self.store, self.tmp)
        sync.provision("main")
        sync.remove("main")
        with open(path, encoding="utf-8") as handle:
            saved = json.load(handle)
        self.assertEqual({k: saved.get(k) for k in kept}, kept)

    def test_discovered_tuner_type_and_validate_listing(self):
        self.sync.provision("main")
        self.assertEqual(self.fake.tuners[0]["Type"], "m3u-it-works")   # discovered, not assumed
        posts = [c for c in self.fake.calls if c[:2] == ("POST", "/LiveTv/ListingProviders")]
        self.assertEqual(posts[0][2].get("ValidateListings"), "true")
        self.assertEqual(self.fake.providers[0]["Type"], "xmltv")       # guide Types undiscoverable -> fallback

    def test_undiscoverable_types_fall_back_to_m3u(self):
        self.fake.types_offered = False
        self.sync.provision("main")
        self.assertEqual(self.fake.tuners[0]["Type"], "m3u")

    def test_manage_refused_is_not_a_bad_key_message(self):
        self.fake.manage_refused = True
        with self.assertRaises(embymod.JellyfinError) as cm:
            self.sync.provision("main")
        self.assertIn("ManageLiveTV", str(cm.exception))
        self.assertNotIn("refused the API key", str(cm.exception))
        self.assertEqual(cm.exception.status, 403)

    def test_bad_key_keeps_refused_message(self):
        self.cfg["emby"]["api_key"] = "wrong-key"
        with self.assertRaises(embymod.JellyfinError) as cm:
            self.sync.provision("main")
        self.assertIn("refused the API key", str(cm.exception))

    def test_mapping_audit_recorded_never_written(self):
        self.fake.mappings = [{"Id": "1", "Name": "One", "ProviderChannelId": "coax-1"},
                              {"Id": "2", "Name": "Two", "ProviderChannelId": ""}]
        self.sync.provision("main")
        audit = self.sync.state["livetv"]["main"]["mapping"]
        self.assertEqual(audit["unmapped"], ["Two"])
        writes = [c for c in self.fake.calls if c[0] in ("POST", "PUT", "DELETE") and "ChannelMapping" in c[1]
                  and "Options" not in c[1]]
        self.assertEqual(writes, [])

    def test_no_calls_outside_whitelist(self):
        self.sync.provision("main")
        allowed = ("/System/Configuration/livetv", "/System/Info")
        for _m, path, _q, _b in self.fake.calls:
            self.assertTrue(path.startswith(("/LiveTv/TunerHosts", "/LiveTv/ListingProviders",
                                             "/LiveTv/Channels", "/LiveTv/GuideInfo",
                                             "/LiveTv/ChannelMappingOptions")) or path in allowed, path)

    def test_reprovision_after_tuner_deleted_server_side_creates_real_tuner(self):
        # I1 parity: the inherited _provision must not re-send a phantom recorded Id.
        self.sync.provision("main")
        self.fake.tuners.clear()
        self.sync.provision("main")
        self.assertEqual(len(self.fake.tuners), 1)
        posts = [c[3] for c in self.fake.calls if c[:2] == ("POST", "/LiveTv/TunerHosts")]
        self.assertEqual(posts[-1].get("Id", ""), "")
        self.assertEqual(self.cfg["lineups"][0]["emby"]["tuner_id"], self.fake.tuners[0]["Id"])

    def test_manage_refusal_probe_has_a_bounded_timeout(self):
        # J4: the /System/Info classification probe after a 401/403 must be time-bounded
        # (10s), not the 30s default, so it cannot hold the live request for 60s total.
        seen = []
        original_call = embymod.jellyfinmod.Jellyfin._call

        def recording_call(self, settings, method, path, params=None, body=None, timeout=None):
            seen.append((method, path, timeout))
            return original_call(self, settings, method, path, params=params, body=body,
                                 timeout=timeout if timeout is not None else embymod.jellyfinmod.TIMEOUT)
        self.fake.manage_refused = True
        try:
            embymod.jellyfinmod.Jellyfin._call = recording_call   # both _live_call paths funnel here
            with self.assertRaises(embymod.JellyfinError):
                self.sync.provision("main")
        finally:
            embymod.jellyfinmod.Jellyfin._call = original_call
        probes = [t for m, p, t in seen if (m, p) == ("GET", "/System/Info")]
        self.assertEqual(probes, [10])

    def test_duplicate_avoidance_and_remove_parity(self):
        self.sync.provision("main")
        self.sync.provision("main")
        self.assertEqual(len(self.fake.tuners), 1)
        result = self.sync.remove("main")
        self.assertTrue(result["cleared"])
        self.assertEqual(self.fake.tuners, [])
        self.assertNotIn("emby", self.cfg["lineups"][0])


if __name__ == "__main__":
    unittest.main()
