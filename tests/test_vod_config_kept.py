"""Video on demand is removed for now: its stored settings must survive every save, so it can come back."""
import copy
from unittest import mock

from app import config as configmod
from app import jellyfin
from tests.test_server_api import ApiTestCase

NONE = {"movies": [], "series": []}
ONE = {"movies": ["Action"], "series": ["Drama"]}
VOD = {"movies": ["Action"], "series": ["Drama"], "library": ONE, "all": ONE, "picks": {"movies": ["1"], "series": ["s1"]},
       "plex_all": ONE, "plex_picks": NONE, "jellyfin_all": ONE, "jellyfin_picks": NONE, "emby_all": ONE, "emby_picks": NONE}
BLOCKS = {
    "plex": {"enabled": True, "port": 32499, "identity_dir": "/x", "identity_url": "http://identity:32400",
             "live_enabled": True, "convert": False, "convert_heavy": True, "convert_old_formats": True},
    "jellyfin": {"enabled": True, "url": "http://jf:8096", "api_key": "jf-key", "token": "jf-token", "user": "dave",
                 "folder": "/jf", "jellyfin_folder": "/media/jf", "live_enabled": False},
    "emby": {"enabled": True, "url": "http://em:8096", "api_key": "em-key", "folder": "/em",
             "emby_folder": "/media/em", "live_enabled": False},
}
LINEUP_PLEX = {"tuner_key": "1", "dvr_key": "2"}


class StoredVodSettingsTest(ApiTestCase):
    def stored(self):
        """The blocks as a restart would read them."""
        cfg = configmod.ConfigStore(self.store.path).load()
        return {"vod": cfg["providers"][0]["vod"], "lineup": cfg["lineups"][0].get("plex"),
                **{k: cfg[k] for k in BLOCKS}}

    def test_every_save_keeps_them(self):
        self.refreshed_provider()

        def seed(cfg):
            cfg["providers"][0]["vod"] = copy.deepcopy(VOD)
            cfg["lineups"][0]["plex"] = dict(LINEUP_PLEX)
            cfg["server"]["base_url"] = "http://127.0.0.1:%d" % self.port
            for key, block in BLOCKS.items():
                cfg[key] = dict(block)
        self.store.update(seed)
        want = self.stored()
        self.assertEqual(want["vod"], VOD)
        self.assertEqual(want["lineup"], LINEUP_PLEX)

        def save(path, body, method="PUT"):
            status, answer, _ = self.request(method, path, body)
            self.assertEqual(status, 200, answer)
            self.assertEqual(self.stored(), want, "%s %s" % (method, path))

        save("/api/providers/p1", {"name": "Renamed"})
        body = self.request("GET", "/api/config")[1]
        for provider in body["providers"]:
            provider.pop("vod", None)
        for lineup in body["lineups"]:
            lineup.pop("plex", None)
        body.pop("plex", None)
        for dest in ("jellyfin", "emby"):
            for key in ("enabled", "folder", dest + "_folder"):
                body[dest].pop(key, None)
        save("/api/config", body)
        with mock.patch("app.server.Handler.is_admin", new_callable=mock.PropertyMock, return_value=False):
            save("/api/config", body)   # a manager's save takes _keep_for_admin first
        save("/api/providers/p1/groups", {"groups": ["US| NEWS"]})
        save("/api/lineups/%s" % body["lineups"][0]["id"], {"name": "Main too"})

        self.app.jellyfin = jellyfin.Jellyfin(self.store, self.dir)
        self.app.jellyfin._logout = lambda url, token: None   # nothing leaves the machine
        status, answer, _ = self.request("POST", "/api/jellyfin/disconnect")
        self.assertEqual(status, 200, answer)
        want["jellyfin"] = dict(want["jellyfin"], token="", user="")   # only the session is forgotten
        self.assertEqual(self.stored(), want)

        self.assertEqual(self.request("GET", "/vod/p1/m/1.mkv")[0], 404)
