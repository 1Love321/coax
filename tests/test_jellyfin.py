"""Jellyfin on demand: the .strm files in Movies and TV Shows, the libraries made and removed through a fake Jellyfin,
the scan."""

import json
import os
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from app import jellyfin as jf

KEY = "secret-key"

class FakeJellyfin:
    """Jellyfin's library calls, enough to follow what coax asks of it."""

    def __init__(self):
        self.libraries = [{"Name": "Movies", "Locations": ["/media/movies"], "CollectionType": "movies"}]
        self.tuners = []          # livetv TunerHosts (dicts as Jellyfin stores them)
        self.providers = []       # livetv ListingProviders
        self.programmes = False   # GET /LiveTv/Channels answers with programmes?
        self.xml_ready = True     # False: listing-provider POSTs answer 400 (guide not ready yet)
        self.tuner_fail_once = False  # append the tuner, then answer 500 once (lost-answer hazard)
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
                with fake.lock:
                    fake.calls.append((self.command, url.path, query, body))
                    # Jellyfin 12 reads only the Authorization header's Token (X-Emby-Token alone answers 401)
                    if 'Token="%s"' % KEY not in (self.headers.get("Authorization") or ""):
                        return self._send(401)
                    if (self.command, url.path) == ("GET", "/System/Info"):
                        return self._send(200, {"ServerName": "Den", "Version": "10.10.7"})
                    if (self.command, url.path) == ("GET", "/Library/VirtualFolders"):
                        return self._send(200, fake.libraries)
                    if (self.command, url.path) == ("POST", "/Library/VirtualFolders"):
                        fake.libraries.append({"Name": query["name"], "Locations": [query["paths"]],
                                               "CollectionType": query["collectionType"]})
                        return self._send(204)
                    if (self.command, url.path) == ("POST", "/Library/VirtualFolders/Name"):
                        for lib in fake.libraries:
                            if lib["Name"] == query["name"]:
                                lib["Name"] = query["newName"]
                        return self._send(204)
                    if (self.command, url.path) == ("DELETE", "/Library/VirtualFolders"):
                        fake.libraries = [l for l in fake.libraries if l["Name"] != query["name"]]
                        return self._send(204)
                    if (self.command, url.path) == ("POST", "/Library/VirtualFolders/Paths"):
                        for lib in fake.libraries:
                            if lib["Name"] == body["Name"]:
                                lib["Locations"].append(body["PathInfo"]["Path"])
                        return self._send(204)
                    if (self.command, url.path) == ("DELETE", "/Library/VirtualFolders/Paths"):
                        for lib in fake.libraries:
                            if lib["Name"] == query["name"]:
                                lib["Locations"].remove(query["path"])
                        return self._send(204)
                    if (self.command, url.path) == ("POST", "/Library/Refresh"):
                        return self._send(204)
                    if (self.command, url.path) == ("GET", "/System/Configuration/livetv"):
                        return self._send(200, {"TunerHosts": fake.tuners, "ListingProviders": fake.providers})
                    if (self.command, url.path) == ("POST", "/LiveTv/TunerHosts"):
                        if body.get("Id"):
                            fake.tuners = [body if t.get("Id") == body["Id"] else t for t in fake.tuners]
                            return self._send(200, body)
                        fake.next_tuner = getattr(fake, "next_tuner", 0) + 1
                        new = dict(body, Id="tuner-%d" % fake.next_tuner)   # monotonic: a recreated tuner gets a new Id
                        fake.tuners.append(new)
                        if fake.tuner_fail_once:
                            fake.tuner_fail_once = False
                            return self._send(500, {"error": "boom"})
                        return self._send(204)   # Jellyfin creation answers no body: coax must read the Id back
                    if (self.command, url.path) == ("POST", "/LiveTv/ListingProviders"):
                        if not fake.xml_ready:
                            return self._send(400, {"error": "guide not ready"})
                        if body.get("Id"):
                            fake.providers = [body if p.get("Id") == body["Id"] else p for p in fake.providers]
                            return self._send(200, body)
                        fake.next_guide = getattr(fake, "next_guide", 0) + 1
                        new = dict(body, Id="guide-%d" % fake.next_guide)   # monotonic: a recreated guide gets a new Id
                        fake.providers.append(new)
                        return self._send(204)
                    # Jellyfin/Emby delete live-TV records with DELETE <collection>?id=<Id>:
                    # the Id-suffixed path form 404s (and must not be accepted by the fake).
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
                    if (self.command, url.path) == ("GET", "/LiveTv/Channels"):
                        return self._send(200, [{"Id": "c1", "Name": "One"}] if fake.programmes else [])
                    if (self.command, url.path) == ("GET", "/LiveTv/GuideInfo"):
                        return self._send(200, {"StartDate": "2026-12-14T00:00:00Z",
                                                 "EndDate": "2026-12-17T00:00:00Z"} if fake.programmes else {})
                return self._send(404)

            do_GET = do_POST = do_DELETE = _handle

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def made(self):
        return [(c[2]["name"], c[2]["collectionType"], c[2]["paths"]) for c in self.calls
                if c[:2] == ("POST", "/Library/VirtualFolders")]

    def removed(self):
        return [c[2]["name"] for c in self.calls if c[:2] == ("DELETE", "/Library/VirtualFolders")]

    def scans(self):
        return sum(1 for c in self.calls if c[:2] == ("POST", "/Library/Refresh"))


class Store:
    def __init__(self, cfg):
        self.cfg = cfg

    def get(self):
        return self.cfg

    def update(self, mutate):
        mutate(self.cfg)




class JellyfinLiveTests(unittest.TestCase):
    """Live TV provisioning: tuner/guide upserts with recorded-Id ownership (plan Task 1)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.fake = FakeJellyfin()
        self.cfg = {
            "server": {"base_url": "http://coax:7780"},
            "jellyfin": {"enabled": True, "live_enabled": True, "url": self.fake.url, "api_key": KEY,
                         "token": "", "user": "", "folder": "/jellyfin", "jellyfin_folder": "/media/coax"},
            "lineups": [{"id": "main", "name": "Main", "channels": [1]}],
            "channels": [],
        }
        self.store = Store(self.cfg)
        self.sync = jf.Jellyfin(self.store, self.tmp)
        jf.GUIDE_POLL_DELAY = 0

    def tearDown(self):
        self.fake.close()
        shutil.rmtree(self.tmp, ignore_errors=True)
        jf.GUIDE_POLL_DELAY = 1.0

    def tuner_posts(self):
        return [c[3] for c in self.fake.calls if c[:2] == ("POST", "/LiveTv/TunerHosts")]

    def test_state_keys_this_module_does_not_use_survive_a_save(self):
        kept = {"libraries": {"Movies": "id1"}, "folders": ["/x"], "owner": "coax"}
        path = self.sync.state_path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(kept, handle)
        sync = jf.Jellyfin(self.store, self.tmp)
        sync.provision("main")
        sync.remove("main")
        with open(path, encoding="utf-8") as handle:
            saved = json.load(handle)
        self.assertEqual({k: saved.get(k) for k in kept}, kept)

    def test_provision_creates_one_tuner_and_scoped_guide(self):
        self.fake.programmes = True
        result = self.sync.provision("main")
        self.assertEqual(len(self.fake.tuners), 1)
        tuner = self.fake.tuners[0]
        self.assertEqual(tuner["Type"], "m3u")
        self.assertEqual(tuner["Url"], "http://coax:7780/livetv/main.m3u")
        self.assertEqual(tuner["FriendlyName"], "coax Main")
        self.assertEqual(tuner["TunerCount"], 0)
        self.assertTrue(tuner["AllowStreamSharing"])
        self.assertEqual(len(self.fake.providers), 1)
        guide = self.fake.providers[0]
        self.assertEqual(guide["Type"], "xmltv")
        self.assertEqual(guide["Path"], "http://coax:7780/livetv/main.xml")
        self.assertFalse(guide["EnableAllTuners"])
        self.assertEqual(guide["EnabledTuners"], [tuner["Id"]])
        # Ids recorded in the lineup block and in state; result mirrors them.
        block = self.cfg["lineups"][0]["jellyfin"]
        self.assertEqual(block["tuner_id"], tuner["Id"])
        self.assertEqual(block["guide_id"], guide["Id"])
        self.assertEqual(result["tuner_id"], tuner["Id"])
        self.assertIsNotNone(result["programmes_at"])
        self.assertEqual(self.sync.state["livetv"]["main"]["tuner_id"], tuner["Id"])

    def test_second_provision_reuses_ids_no_blank_post(self):
        self.sync.provision("main")
        self.sync.provision("main")
        self.assertEqual(len(self.fake.tuners), 1)
        self.assertEqual(len(self.fake.providers), 1)
        posts = self.tuner_posts()
        self.assertEqual(posts[0].get("Id", ""), "")            # first: create
        self.assertEqual(posts[1]["Id"], self.fake.tuners[0]["Id"])  # second: update by recorded Id

    def test_lost_answer_adopts_by_url_not_duplicate(self):
        self.fake.tuner_fail_once = True
        with self.assertRaises(jf.JellyfinError):
            self.sync.provision("main")      # tuner appended, answer 500: error surfaces, no ids recorded
        block = self.cfg["lineups"][0].get("jellyfin") or {}
        self.assertFalse(block.get("tuner_id"))  # attempted Urls pre-saved for adoption; no id recorded yet
        self.sync.provision("main")          # retry adopts the appended tuner by Url
        self.assertEqual(len(self.fake.tuners), 1)
        self.assertEqual(self.cfg["lineups"][0]["jellyfin"]["tuner_id"], self.fake.tuners[0]["Id"])

    def test_guide_failure_keeps_tuner_recorded_and_retry_completes(self):
        self.fake.xml_ready = False
        with self.assertRaises(jf.JellyfinError):
            self.sync.provision("main")
        block = self.cfg["lineups"][0]["jellyfin"]
        self.assertEqual(block["tuner_id"], self.fake.tuners[0]["Id"])   # saved before the guide POST
        self.assertIn("guide not ready", self.sync.state["livetv"]["main"]["error"])
        self.fake.xml_ready = True
        self.sync.provision("main")
        self.assertEqual(len(self.fake.tuners), 1)
        self.assertEqual(len(self.fake.providers), 1)

    def test_poll_timeout_is_not_failure(self):
        result = self.sync.provision("main")   # fake.programmes False: poll exhausts, ids still saved
        self.assertIsNone(result["programmes_at"])
        self.assertEqual(self.cfg["lineups"][0]["jellyfin"]["tuner_id"], self.fake.tuners[0]["Id"])

    def test_remove_deletes_recorded_only(self):
        self.fake.providers.append({"Id": "user-guide", "Type": "xmltv", "Path": "http://user/guide.xml"})
        self.sync.provision("main")
        result = self.sync.remove("main")
        self.assertTrue(result["removed_tuner"] and result["removed_guide"])
        self.assertEqual(self.fake.tuners, [])
        self.assertEqual([p["Id"] for p in self.fake.providers], ["user-guide"])   # competitor untouched
        self.assertNotIn("jellyfin", self.cfg["lineups"][0])
        self.assertNotIn("main", self.sync.state.get("livetv", {}))
        calls = len(self.fake.calls)
        self.assertFalse(self.sync.remove("main")["cleared"])       # second remove: no calls at all
        self.assertEqual(len(self.fake.calls), calls)

    def test_reprovision_after_tuner_deleted_server_side_creates_real_tuner(self):
        # I1: recorded Id must not be re-sent when GET-first finds nothing by Id/Url/Name.
        self.sync.provision("main")
        self.fake.tuners.clear()                       # server-side deletion
        posts_before = len(self.tuner_posts())
        result = self.sync.provision("main")
        self.assertEqual(len(self.fake.tuners), 1)     # exactly one real tuner
        self.assertEqual(self.fake.tuners[0]["Url"], "http://coax:7780/livetv/main.m3u")
        posts = self.tuner_posts()
        self.assertEqual(len(posts), posts_before + 1)
        self.assertEqual(posts[-1].get("Id", ""), "")  # create, not the phantom recorded Id
        self.assertEqual(result["tuner_id"], self.fake.tuners[0]["Id"])
        self.assertEqual(self.cfg["lineups"][0]["jellyfin"]["tuner_id"], self.fake.tuners[0]["Id"])
        self.assertTrue(self.sync.live_status("main")["in_server"])

    def test_reprovision_after_guide_deleted_server_side_creates_real_guide(self):
        # I1 twin for the guide.
        self.sync.provision("main")
        self.fake.providers.clear()
        self.sync.provision("main")
        self.assertEqual(len(self.fake.providers), 1)
        self.assertEqual(self.fake.providers[0]["Path"], "http://coax:7780/livetv/main.xml")
        guide_posts = [c[3] for c in self.fake.calls if c[:2] == ("POST", "/LiveTv/ListingProviders")]
        self.assertEqual(guide_posts[-1].get("Id", ""), "")
        self.assertEqual(self.cfg["lineups"][0]["jellyfin"]["guide_id"], self.fake.providers[0]["Id"])
        self.assertEqual(self.fake.providers[0]["EnabledTuners"], [self.fake.tuners[0]["Id"]])

    def test_remove_empty_block_clears_without_deletes(self):
        # M3: a block with no recorded Ids still clears (zero DELETEs), cleared=True.
        self.cfg["lineups"][0]["jellyfin"] = {}
        self.sync.state["livetv"]["main"] = {"error": "leftover"}
        calls = len(self.fake.calls)
        result = self.sync.remove("main")
        self.assertEqual(result, {"removed_tuner": False, "removed_guide": False, "cleared": True})
        # A fresh unstamped {} opt-in authorizes no discovery read at all: nothing was
        # ever committed for it, and a same-Url object would not be ours to delete.
        new_calls = self.fake.calls[calls:]
        self.assertEqual(new_calls, [])
        self.assertNotIn("jellyfin", self.cfg["lineups"][0])
        self.assertNotIn("main", self.sync.state.get("livetv", {}))

    def test_name_only_adoption_requires_a_recorded_name(self):
        # M7: a user's tuner that merely shares the FriendlyName is not adopted (and never deleted).
        self.fake.tuners.append({"Id": "user-tuner", "Type": "m3u", "Url": "http://user/other.m3u",
                                 "FriendlyName": "coax Main"})
        self.sync.provision("main")
        self.assertEqual(len(self.fake.tuners), 2)
        self.assertEqual(self.cfg["lineups"][0]["jellyfin"]["tuner_id"], self.fake.tuners[1]["Id"])
        self.sync.remove("main")
        self.assertEqual([t["Id"] for t in self.fake.tuners], ["user-tuner"])

    def test_a_recorded_name_does_not_adopt_another_lineups_tuner(self):
        # Two lineups can both be named "News" (both "coax News"): a recorded name is not
        # proof of ownership, so provisioning creates a tuner instead of rewriting that one.
        self.fake.tuners.append({"Id": "other-tuner", "Type": "m3u", "Url": "http://coax:7780/livetv/other.m3u",
                                 "FriendlyName": "coax News"})
        self.cfg["lineups"][0]["jellyfin"] = {"name": "coax News"}
        result = self.sync.provision("main")
        self.assertEqual(len(self.fake.tuners), 2)
        self.assertNotEqual(result["tuner_id"], "other-tuner")
        self.assertEqual(self.fake.tuners[0]["Url"], "http://coax:7780/livetv/other.m3u")  # untouched
        self.sync.remove("main")
        self.assertEqual([t["Id"] for t in self.fake.tuners], ["other-tuner"])

    def test_recorded_ids_from_another_destination_url_are_not_ownership(self):
        # The Jellyfin URL changed: the old server's Ids may collide on the new server.
        self.fake.tuners.append({"Id": "tuner-9", "Type": "m3u", "Url": "http://elsewhere/gone.m3u",
                                 "FriendlyName": "Other"})
        self.cfg["lineups"][0]["jellyfin"] = {"tuner_id": "tuner-9", "dest_url": "http://old:8096"}
        self.sync.state["livetv"]["main"] = {"tuner_id": "tuner-9", "dest_url": "http://old:8096"}
        result = self.sync.provision("main")
        self.assertEqual(len(self.fake.tuners), 2)                 # created, not the colliding Id
        self.assertNotEqual(result["tuner_id"], "tuner-9")
        self.assertEqual(self.fake.tuners[0]["Id"], "tuner-9")      # never rewritten
        self.assertEqual(self.cfg["lineups"][0]["jellyfin"]["dest_url"], self.fake.url)
        self.sync.remove("main")                                    # deletes only the new one
        self.assertEqual([t["Id"] for t in self.fake.tuners], ["tuner-9"])

    def test_live_status_ignores_ids_from_another_destination_url(self):
        self.cfg["lineups"][0]["jellyfin"] = {"tuner_id": "tuner-9", "dest_url": "http://old:8096"}
        self.sync.state["livetv"]["main"] = {"tuner_id": "tuner-9", "dest_url": "http://old:8096"}
        status = self.sync.live_status("main")
        self.assertEqual((status["tuner_id"], status["guide_id"]), ("", ""))
        self.assertFalse(status["in_server"])

    def test_live_status_own_guide_with_unknown_id_does_not_shadow_and_persists(self):
        # M5: own guide (Path = recorded xmltv_url) with no recorded guide Id is not a shadower;
        # the shadowed flag is persisted to the state file for summary().
        self.sync.provision("main")
        del self.cfg["lineups"][0]["jellyfin"]["guide_id"]
        self.sync.state["livetv"]["main"].pop("guide_id", None)
        st = self.sync.live_status("main")
        self.assertFalse(st["shadowed"])

        def saved_shadowed():
            with open(self.sync.state_path, encoding="utf-8") as handle:
                return json.load(handle)["livetv"]["main"]["shadowed"]

        self.assertEqual(saved_shadowed(), False)
        self.fake.providers.append({"Id": "other", "Type": "xmltv", "EnableAllTuners": True})
        self.assertTrue(self.sync.live_status("main")["shadowed"])
        self.assertEqual(saved_shadowed(), True)

    def test_live_status_recreated_own_guide_with_new_id_does_not_shadow(self):
        # M5 residual: recorded guide_id is stale and our own guide was recreated server-side
        # under a new Id (same Path). The Path match alone proves it is coax's guide, so it
        # must not false-positive as a shadower just because its Id differs from the record.
        self.sync.provision("main")
        recreated = self.fake.providers[0]
        self.assertEqual(recreated["Path"], self.sync.state["livetv"]["main"]["xmltv_url"])
        recreated["Id"] = "recreated-guide-id"
        self.assertNotEqual(recreated["Id"], self.sync.state["livetv"]["main"]["guide_id"])
        self.assertFalse(self.sync.live_status("main")["shadowed"])
        # A different provider still shadows (the skip is the Path match, not a blanket pass).
        recreated["Path"] = "http://user/other.xml"
        self.assertTrue(self.sync.live_status("main")["shadowed"])

    def test_legacy_record_without_dest_url_is_distrusted_once_a_url_is_configured(self):
        # J1: a record made before dest_url was stamped carries no destination. With a URL
        # configured now it cannot prove ownership on the current server: remove sends no
        # DELETE for it there, and provision creates a fresh tuner rather than reusing it.
        self.fake.tuners.append({"Id": "tuner-9", "Type": "m3u", "Url": "http://elsewhere/gone.m3u",
                                 "FriendlyName": "Other"})
        self.cfg["lineups"][0]["jellyfin"] = {"tuner_id": "tuner-9", "guide_id": "guide-9"}
        self.sync.state["livetv"]["main"] = {"tuner_id": "tuner-9", "guide_id": "guide-9"}   # no dest_url
        result = self.sync.remove("main")
        self.assertEqual(result, {"removed_tuner": False, "removed_guide": False, "cleared": True})
        self.assertEqual([t["Id"] for t in self.fake.tuners], ["tuner-9"])   # untouched on this server
        self.assertFalse([c for c in self.fake.calls if c[0] == "DELETE"])
        # fresh provision on this server, unpolluted by the legacy record
        self.cfg["lineups"][0]["jellyfin"] = {"tuner_id": "tuner-9", "guide_id": "guide-9"}
        self.sync.state["livetv"]["main"] = {"tuner_id": "tuner-9", "guide_id": "guide-9"}
        provisioned = self.sync.provision("main")
        self.assertEqual(len(self.fake.tuners), 2)
        self.assertNotEqual(provisioned["tuner_id"], "tuner-9")
        self.assertEqual(self.fake.tuners[0]["Url"], "http://elsewhere/gone.m3u")   # never rewritten

    def test_recorded_prefers_the_state_record_of_the_current_destination(self):
        # The state save landed for the new destination but its config mirror failed:
        # the block still carries the previous destination's ids. The recorded pair is
        # the state record whole (ids + its dest_url), never the block's ids under it —
        # Remove must delete the tuner this server actually holds.
        self.cfg["lineups"][0]["jellyfin"] = {"tuner_id": "old-tuner", "guide_id": "old-guide",
                                              "dest_url": "http://elsewhere:8096"}
        self.sync.state["livetv"]["main"] = {"tuner_id": "new-tuner", "guide_id": "new-guide",
                                             "dest_url": self.fake.url}
        self.assertEqual(self.sync._live_recorded(self.cfg, "main"), ("new-tuner", "new-guide"))

    def test_legacy_record_is_trusted_while_no_url_is_configured(self):
        # J1's fresh-install guard: no URL configured (no identity) keeps the old trust.
        self.cfg["lineups"][0]["jellyfin"] = {"tuner_id": "tuner-9", "guide_id": "guide-9"}
        self.sync.state["livetv"]["main"] = {"tuner_id": "tuner-9", "guide_id": "guide-9"}
        cfg = dict(self.cfg, jellyfin=dict(self.cfg["jellyfin"], url=""))
        self.assertEqual(self.sync._live_recorded(cfg, "main"), ("tuner-9", "guide-9"))

    def test_mid_flight_url_change_records_under_the_captured_destination(self):
        # J2: settings captured A when the request started; the store moves to B mid-flight.
        # The saves must still stamp A, the server actually talked to.
        captured = self.fake.url
        original_save = self.sync._live_save
        flipped = []
        inner = self.cfg["jellyfin"]

        def flipped_save(lineup_id, **fields):
            if not flipped:
                flipped.append(True)
                self.cfg["jellyfin"] = dict(inner, url="http://moved:8096")   # B lands during the request
            return original_save(lineup_id, **fields)
        self.sync._live_save = flipped_save
        try:
            self.sync.provision("main")
        finally:
            self.sync._live_save = original_save
        for where in (self.cfg["lineups"][0]["jellyfin"], self.sync.state["livetv"]["main"]):
            self.assertEqual(where["dest_url"], captured)
            self.assertNotEqual(where["dest_url"], "http://moved:8096")

    def test_tuner_recreate_keeps_guide_id_until_the_guide_save_lands(self):
        # J3 revised: the tuner is deleted server-side and recreated with a new Id; the old
        # guide_id stays recorded until the guide save repopulates it — clearing it in the
        # tuner save would lose the only reference to the old guide if the guide update then
        # fails (retry adopts it by Id/path; Remove in the window can still delete it).
        self.sync.provision("main")
        old = dict(self.cfg["lineups"][0]["jellyfin"])
        clears = []
        original_save = self.sync._live_save

        def watching_save(lineup_id, **fields):
            clears.append(dict(fields))
            return original_save(lineup_id, **fields)
        self.fake.tuners.clear()                 # deleted server-side: recreated next provision
        self.fake.xml_ready = False              # and now the guide cannot be saved
        self.sync._live_save = watching_save
        try:
            with self.assertRaises(jf.JellyfinError):
                self.sync.provision("main")
        finally:
            self.sync._live_save = original_save
        self.assertNotEqual(self.fake.tuners[0]["Id"], old["tuner_id"])
        tuner_save = next(f for f in clears if f.get("tuner_id"))
        self.assertEqual(tuner_save.get("guide_id"), old["guide_id"])   # seeded retention until the guide save lands
        for where in (self.cfg["lineups"][0]["jellyfin"], self.sync.state["livetv"]["main"]):
            self.assertEqual(where["tuner_id"], self.fake.tuners[0]["Id"])
            self.assertEqual(where.get("guide_id"), old["guide_id"])   # still references the adoptable guide
        # the final guide save repopulates it once the guide can be saved
        self.fake.xml_ready = True
        result = self.sync.provision("main")
        self.assertEqual(result["guide_id"], self.fake.providers[0]["Id"])
        self.assertEqual(self.cfg["lineups"][0]["jellyfin"]["guide_id"], self.fake.providers[0]["Id"])

    def test_live_status_and_shadowed(self):
        self.assertFalse(self.sync.live_status("main")["in_server"])
        self.sync.provision("main")
        st = self.sync.live_status("main")
        self.assertTrue(st["in_server"])
        self.assertFalse(st["shadowed"])
        self.fake.providers.append({"Id": "other", "Type": "xmltv", "EnableAllTuners": True})
        self.assertTrue(self.sync.live_status("main")["shadowed"])

    def test_live_status_persists_shadowed_only_when_it_changes(self):
        # live_status runs on every Settings poll; rewriting the state file each time
        # for an unchanged flag is pure churn. Persist only on an actual change.
        self.sync.provision("main")
        self.assertFalse(self.sync.live_status("main")["shadowed"])   # settles the persisted flag
        saves = []
        orig_save = self.sync._save

        def counting_save():
            saves.append(1)
            orig_save()

        self.sync._save = counting_save
        try:
            self.assertFalse(self.sync.live_status("main")["shadowed"])
            self.assertFalse(self.sync.live_status("main")["shadowed"])
            self.assertEqual(saves, [])
            self.fake.providers.append({"Id": "other", "Type": "xmltv", "EnableAllTuners": True})
            self.assertTrue(self.sync.live_status("main")["shadowed"])
            self.assertEqual(len(saves), 1)
            self.assertTrue(self.sync.live_status("main")["shadowed"])
            self.assertEqual(len(saves), 1)                            # unchanged again: no rewrite
        finally:
            self.sync._save = orig_save

    def test_guards(self):
        self.cfg["jellyfin"]["live_enabled"] = False
        with self.assertRaises(jf.JellyfinError) as cm:
            self.sync.provision("main")
        self.assertEqual(cm.exception.status, 400)
        self.cfg["jellyfin"]["live_enabled"] = True
        with self.assertRaises(jf.JellyfinError) as cm:
            self.sync.provision("nope")
        self.assertEqual(cm.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
