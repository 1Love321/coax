"""One path to each antenna tuner (app/providers/tuners.py), and what is built on it."""

import copy
import datetime
import logging
import tempfile
import unittest
from unittest import mock

from app import channels_dvr, feedhealth, guide, hdhr, server, xcapi
from app.guide import browse, events, output
from app.providers import catalog, net, tuners
from app.sports import airs, channels, match

DVR_PID, DEV = "dvr-hdhr", "107AD491"
DVR_URL = "http://dvr:8089/devices/107AD491/channels/11.1/stream.mpg"
DIRECT, THROUGH = ("p5", "11.1"), (DVR_PID, DEV + "/11.1")


def ref(pid, sid, **extra):
    return dict({"provider": pid, "stream_id": sid}, **extra)


def refs(streams):
    return [(s["provider"], s["stream_id"]) for s in streams]


def config(streams, dvr=True, transcode="off"):
    return {"transcode": transcode, "server": {"base_url": "http://coax:7780"},
            "channels_dvr": {"url": "http://dvr:8089", "enabled": dvr},
            "providers": [{"id": "p5", "name": "Antenna", "type": "hdhomerun", "server": "http://192.168.1.50"},
                          {"id": DVR_PID, "name": "Channels DVR tuners", "type": "dvrhdhr", "server": "http://dvr:8089"},
                          {"id": "ip", "name": "IPTV", "type": "xtream", "server": "http://panel"}],
            "channels": [{"id": 1, "uuid": "u1", "name": "WNBC", "number": "4", "enabled": True,
                          "streams": [ref(*s) for s in streams]}],
            "lineups": [{"id": "l1", "guide": "xmltv", "channels": [1]}]}


class Catalogs(unittest.TestCase):
    """The saved catalogs: the tuner's 2.1, 11.1 and 50.1, of which Channels DVR has 2.1 and 11.1."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for patch in (mock.patch.object(catalog, "DATA_DIR", tmp.name),
                      mock.patch.object(net, "get", side_effect=AssertionError("no network"))):
            patch.start()
            self.addCleanup(patch.stop)
        self.tmp = tmp.name
        self.save("p5", ["2.1", "11.1", "50.1"], device_id=DEV)
        self.save(DVR_PID, [DEV + "/2.1", DEV + "/11.1"])

    def save(self, pid, ids, **extra):
        catalog.atomic_write_json(catalog.cache_path(pid), dict(
            {"streams": [{"stream_id": i, "name": i} for i in ids]}, **extra))


class RouteTests(Catalogs):
    def test_the_pair_is_one_ref_through_channels_dvr(self):
        cfg = config([DIRECT, THROUGH, ("ip", "7")])
        before = copy.deepcopy(cfg)
        self.assertEqual(refs(tuners.route(cfg, cfg["channels"][0]["streams"])), [THROUGH, ("ip", "7")])
        self.assertEqual(cfg, before)

    def test_a_tuner_at_a_new_address_is_not_taken_for_the_old_one(self):
        self.save("p5", ["11.1"], device_id=DEV, tuner_server="http://192.168.1.99")
        self.assertEqual(refs(tuners.route(config([]), [ref(*DIRECT)])), [DIRECT])
        self.save("p5", ["11.1"], device_id=DEV, tuner_server="http://192.168.1.50")
        self.assertEqual(refs(tuners.route(config([]), [ref(*DIRECT)])), [THROUGH])

    def test_two_tuners_on_one_path_provider_keep_their_saved_priority(self):
        cfg = config([DIRECT, ("p6", "2.1")])
        cfg["providers"].append({"id": "p6", "name": "Attic", "type": "hdhomerun", "server": "http://192.168.1.51"})
        self.save("p6", ["2.1"], device_id="OTHER")
        self.save(DVR_PID, [DEV + "/11.1", "OTHER/2.1"])
        old, new = THROUGH, (DVR_PID, "OTHER/2.1")

        class Store:
            def get(self):
                return cfg

            def update(self, fn):
                return fn(cfg)
        with tempfile.TemporaryDirectory() as d:
            h = feedhealth.FeedHealth(Store(), d)
            h.problem(1, old, "dead", now=1000)
            h.switched(1, old, new, now=1010)
            h.good(1, new, 10, now=1610)
            self.assertEqual(refs(cfg["channels"][0]["streams"]), [DIRECT, ("p6", "2.1")])
            h.problem(1, old, "placeholder", now=1700)
            self.assertEqual(refs(cfg["channels"][0]["streams"]), [DIRECT, ("p6", "2.1")])

    def test_the_guide_plays_a_dvr_ref_through_the_direct_tuner(self):
        cfg = config([THROUGH])
        cfg["providers"][1]["enabled"] = False
        self.assertTrue(browse._Views(cfg)._plays(mock.Mock(kind="coax", channel_id=1)))
        cfg["providers"][0]["enabled"] = False
        self.assertFalse(browse._Views(cfg)._plays(mock.Mock(kind="coax", channel_id=1)))

    def test_the_direct_ref_alone_goes_through_channels_dvr(self):
        self.assertEqual(tuners.route(config([]), [ref(*DIRECT, disabled=True)]), [ref(*THROUGH, disabled=True)])

    def test_direct_when_channels_dvr_cannot_play_it(self):
        off = config([DIRECT, THROUGH], dvr=False)
        provider_off = config([DIRECT, THROUGH])
        provider_off["providers"][1]["enabled"] = False
        for cfg in (off, provider_off):
            self.assertEqual(refs(tuners.route(cfg, cfg["channels"][0]["streams"])), [DIRECT])
            self.assertEqual(refs(tuners.route(cfg, [ref(*THROUGH)])), [DIRECT])
        self.save("p5", ["11.1"], device_id="OTHER")
        self.assertEqual(refs(tuners.route(config([]), [ref(*DIRECT)])), [DIRECT])
        self.save("p5", ["11.1", "50.1"], device_id=DEV)
        self.assertEqual(refs(tuners.route(config([]), [ref("p5", "50.1")])), [("p5", "50.1")])   # not the DVR's

    def test_a_tuner_switched_off_stays_off(self):
        cfg = config([])
        cfg["providers"][0]["enabled"] = False
        self.assertEqual(refs(tuners.route(cfg, [ref(*DIRECT)])), [DIRECT])

    def test_a_pair_is_disabled_only_when_every_saved_ref_is(self):
        off = ref(*DIRECT, disabled=True)
        for pair in ([ref(*THROUGH), off], [off, ref(*THROUGH)]):
            self.assertEqual(tuners.route(config([]), pair), [ref(*THROUGH)])
        self.assertTrue(tuners.route(config([]), [off, ref(*THROUGH, disabled=True)])[0]["disabled"])
        self.assertTrue(off["disabled"])   # the saved ref is not touched

    def test_via_dvr(self):
        self.assertEqual(tuners.via_dvr(config([])), {"p5": (DVR_PID, DEV)})
        self.assertEqual(tuners.via_dvr(config([], dvr=False)), {})

    def test_unique_keeps_refs_as_given_one_per_path(self):
        cfg = config([])
        self.assertEqual(refs(tuners.unique(cfg, [ref(*DIRECT), ref(*THROUGH), ref("ip", "7")])), [DIRECT, ("ip", "7")])
        self.assertEqual(refs(tuners.unique(cfg, [ref(*THROUGH)], {THROUGH})), [])


class PlaylistTests(Catalogs):
    def game(self, cfg):
        return dict(cfg["channels"][0], game_number=6000)

    def test_channels_dvr_plays_its_own_tuner_whatever_transcode_says(self):
        for transcode in ("off", "1080p60"):
            for streams in ([DIRECT], [THROUGH], [DIRECT, ("ip", "7")]):
                cfg = config(streams, transcode=transcode)
                self.assertEqual(output.direct_url(cfg, cfg["channels"][0]), DVR_URL)
                self.assertEqual(output.direct_url(cfg, self.game(cfg)), DVR_URL)
            self.assertIn("\n" + DVR_URL + "\n", output.m3u(config([DIRECT], transcode=transcode), "l1"))

    def test_coax_address_with_channels_dvr_off_or_another_stream_first(self):
        for cfg in (config([DIRECT], dvr=False), config([THROUGH], dvr=False), config([("p5", "50.1"), DIRECT]),
                    config([("p5", "50.1")])):
            self.assertEqual(output.direct_url(cfg, cfg["channels"][0]), "")
        cfg = config([("ip", "7")])
        cfg["channels"][0]["streams"].insert(0, ref(*DIRECT, disabled=True))
        self.assertEqual(output.direct_url(cfg, cfg["channels"][0]), "")

    def test_the_stream_the_hub_would_tune_decides_whatever_the_saved_order(self):
        for first in ("fc", "ip"):
            cfg = config([(first, "7"), DIRECT])
            cfg["providers"].append({"id": "fc", "name": "FC", "type": "fastchannels", "server": "http://fc"})
            self.assertEqual(output.direct_url(cfg, cfg["channels"][0]), DVR_URL)
            before = output.m3u(cfg, "l1")
            cfg["channels"][0]["streams"].reverse()                     # a promotion
            self.assertEqual(output.m3u(cfg, "l1"), before)
            game = dict(cfg["channels"][0], game={"key": "g"}, streams=[ref(first, "7"), ref(*DIRECT)])
            self.assertEqual(output.direct_url(cfg, game), "")          # a game keeps its stored order

    def test_a_channel_the_dvr_plays_itself_is_not_served_as_hls(self):
        cfg = config([("fc", "7"), DIRECT])
        cfg["providers"].append({"id": "fc", "name": "FC", "type": "fastchannels", "server": "http://fc"})
        cfg["channels"][0]["streams"][0].update(format="hls", url="http://fc/play/7/index.m3u8")
        cfg["lineups"][0]["direct_hls"] = True
        self.assertFalse(output.lineup_direct_hls(cfg, "l1"))
        self.assertIn("\n" + DVR_URL + "\n", output.m3u(cfg, "l1"))

    def test_other_outputs_keep_coax_and_numbers_do_not_move(self):
        cfg = config([DIRECT])
        cfg["lineups"][0]["number_lineup"] = "X"
        self.assertNotIn("dvr:8089", output.m3u(cfg, "l1", livetv=True))
        self.assertIn("/live/u/p/1.ts", xcapi.m3u_plus(cfg, "http://coax:7780", "u", "p"))
        providers = {p["id"]: p for p in cfg["providers"]}
        self.assertEqual(output._tuner_number(providers, cfg["channels"][0]), "11.1")
        on = output.m3u(cfg, "l1")
        cfg["channels_dvr"]["enabled"] = False
        self.assertEqual(on.replace(DVR_URL, "http://coax:7780/stream/u1.ts"), output.m3u(cfg, "l1"))

    def test_a_250_channel_playlist_stays_quick(self):
        cfg = config([DIRECT])
        cfg["channels"] = [dict(cfg["channels"][0], id=n, uuid="u%d" % n) for n in range(250)]
        cfg["lineups"][0]["channels"] = list(range(250))
        with mock.patch.object(catalog.json, "load", side_effect=catalog.json.load) as parsed:
            self.assertEqual(output.m3u(cfg, "l1").count(DVR_URL), 250)
        self.assertLessEqual(parsed.call_count, 2)


class DeviceIdTests(Catalogs):
    def test_the_dvr_sync_sees_the_addresses_change_when_the_device_id_arrives(self):
        cfg = config([DIRECT])
        cfg["lineups"][0]["dvr"] = {"source_name": "coax"}
        self.save("p5", ["11.1"])
        before = channels_dvr._snapshot(cfg, "l1", output.m3u)["m3u"]
        self.save("p5", ["11.1"], device_id=DEV)
        self.assertNotEqual(channels_dvr._snapshot(cfg, "l1", output.m3u)["m3u"], before)


class StatusTests(Catalogs):
    def test_the_dvr_plays_a_game_channel_itself_so_its_viewers_stay_off_the_coax_row(self):
        cfg = config([DIRECT])
        cfg["channels"] = []
        game = {"id": "g1", "game": {"key": "g1"}, "game_number": 6000, "streams": [ref(*DIRECT)]}
        session = {"channel_id": "g1", "clients": [{"ip": "192.168.1.55"}]}
        with mock.patch.object(channels, "find", return_value=game), \
                mock.patch.object(hdhr, "_from_dvr", return_value=False):
            self.assertTrue(server.Handler._dvr_plays_itself(None, cfg, session))


    def test_the_monitor_learns_which_playlist_channels_the_dvr_feeds_itself(self):
        from app import main
        cfg = config([DIRECT])
        cid = cfg["channels"][0]["id"]
        game = {"id": "g1", "game": {"key": "g1"}, "game_number": 6000, "streams": [ref(*DIRECT)]}
        with mock.patch.object(channels, "find", side_effect=lambda *_a, uuid=None, **_k: game if uuid == "game-6000" else None):
            for name in ("coax-%s" % cid, "coax-game-6000"):
                self.assertEqual(main.dvr_tuner_of(cfg, name), DEV + "/11.1", name)
            for name in ("coax-999", "coax-game-6001", "espn.us", str(cid), "fc-%s" % cid):
                self.assertEqual(main.dvr_tuner_of(cfg, name), "", name)
            cfg["channels_dvr"] = {"url": ""}
            self.assertEqual(main.dvr_tuner_of(cfg, "coax-%s" % cid), "")


class GuidePlayerTests(Catalogs):
    def test_the_guide_player_offers_the_antenna_once(self):
        cfg = config([DIRECT, THROUGH])
        row = mock.Mock(kind="coax", channel_id=1, dvr_copies=[])
        feeds = browse._feeds(cfg, row, guide.Logins(cfg))
        self.assertEqual([(f["provider"], f["stream_id"]) for f in feeds], [THROUGH])


class SavedRefTests(Catalogs):
    """A ref saved on one path, its provider off, is still the channel's stream on the other."""

    def dvr_provider_off(self):
        cfg = config([THROUGH])
        cfg["providers"][1]["enabled"] = False
        return cfg

    def test_listed_and_played_direct_when_the_dvr_provider_is_off(self):
        cfg = self.dvr_provider_off()
        ch = cfg["channels"][0]
        self.assertTrue(output.listed(cfg, ch, output.off_providers(cfg)))
        self.assertFalse(server.switched_off(cfg, ch, output.off_providers(cfg)))
        self.assertIn("/stream/u1.ts", output.m3u(cfg, "l1"))
        self.assertEqual(refs(airs.first(cfg, [ch])), [DIRECT])

    def test_the_match_leaves_out_an_antenna_disabled_on_its_other_path(self):
        cfg = config([])
        cfg["channels"][0]["streams"] = [ref(*DIRECT, disabled=True)]
        cats = {DVR_PID: {"streams": [{"stream_id": DEV + "/11.1", "name": "WNBC"},
                                      {"stream_id": DEV + "/2.1", "name": "WCBS"}]},
                "p5": {"streams": [{"stream_id": "11.1", "name": "WNBC"}]}}
        now = datetime.datetime(2026, 12, 13, tzinfo=datetime.timezone.utc)
        found = match._Streams(cfg, cats, now.tzinfo, now)
        self.assertEqual({r["stream_id"] for v in found.by_channel.values() for r in v}, {DEV + "/2.1"})

    def test_group_tags_are_read_from_the_saved_ref_when_it_plays_through_the_dvr(self):
        catalog.atomic_write_json(catalog.cache_path("p5"), {"device_id": DEV, "streams": [
            {"stream_id": "11.1", "name": "WNBC", "group": "G"}]})
        cfg = config([DIRECT])
        cfg["providers"][0]["tv_only_groups"] = ["G"]
        self.assertTrue(output.in_tv_only_group(cfg, cfg["channels"][0]))

    def test_the_main_ref_of_a_channel_on_through_the_tuner_is_the_saved_one(self):
        cfg = self.dvr_provider_off()
        self.assertEqual(events.main_ref(cfg, cfg["channels"][0]), ref(*THROUGH))

    def test_game_streams_hold_the_antenna_once_and_not_when_disabled(self):
        sources = [dict(ref(*DIRECT)), dict(ref(*THROUGH)), dict(ref("ip", "7"))]
        self.assertEqual(refs(channels._streams([{"sources": sources}], config([]))), [DIRECT, ("ip", "7")])
        cfg = config([])
        cfg["channels"][0]["streams"] = [ref(*DIRECT, disabled=True)]
        self.assertEqual(refs(channels._streams([{"sources": [ref(*THROUGH)]}], cfg, lead=[ref(*THROUGH)])), [])

    def test_an_older_player_link_names_the_other_path(self):
        cfg = config([DIRECT])
        row = mock.Mock(kind="coax", channel_id=1, dvr_copies=[])
        browser = mock.Mock(**{"row.return_value": row, "_get_config.return_value": cfg})
        found = browse.Browser.watch_target(browser, "c:1", ident={"provider": "p5", "stream_id": "11.1"})
        self.assertEqual((found["provider"], found["stream_id"]), THROUGH)

    def test_fallback_addresses_hold_the_antenna_once(self):
        cfg = config([DIRECT, THROUGH])
        for p in cfg["providers"]:
            p["lines"] = [{"id": "l1", "username": "u", "password": "p"}]
        self.assertEqual(server.fallback_stream_urls(cfg, cfg["channels"][0]), [DVR_URL])


class DvrUrlTests(unittest.TestCase):
    def test_a_provider_with_no_address_is_warned_about_once_until_it_works(self):
        cfg = {"channels_dvr": {"url": "http://dvr:8089"}, "providers": [{"id": "warn1", "type": "dvrhdhr"}]}
        ref = {"provider": "warn1", "stream_id": "107AD491/11.1"}
        with mock.patch.object(tuners.log, "warning") as warned:
            for server_url, calls in (("", 1), ("", 1), ("http://dvr:8089", 1), ("", 2)):
                cfg["providers"][0]["server"] = server_url
                tuners.dvr_url(cfg, ref)
                self.assertEqual(warned.call_count, calls, server_url)


class Store:
    def __init__(self, cfg):
        self.cfg = cfg

    def get(self):
        return self.cfg

    def update(self, mutate):
        c = copy.deepcopy(self.cfg)
        r = mutate(c)
        self.cfg = c
        return r


class HealthTests(Catalogs):
    """Health is recorded under the path in use; the order it changes is the saved refs'."""

    def make(self, *streams, iptv_first=True):
        store = Store(config(streams))
        if iptv_first:    # else the antenna's provider outranks the IPTV one and stays main
            store.cfg["providers"].reverse()
        logging.getLogger("coax.health").disabled = True
        self.addCleanup(setattr, logging.getLogger("coax.health"), "disabled", False)
        return store, feedhealth.FeedHealth(store, self.tmp)

    def order(self, store):
        return refs(store.cfg["channels"][0]["streams"])

    def test_a_blocked_antenna_saved_as_the_tuner_moves_down_and_undo_restores_it(self):
        store, health = self.make(DIRECT, ("ip", "7"))
        health.good(1, ("ip", "7"), 30, now=500)
        health.problem(1, THROUGH, "placeholder", now=1000)
        self.assertEqual(self.order(store), [("ip", "7"), DIRECT])
        note = health.list()["items"][0]
        self.assertEqual((note["kind"], note["stream_id"]), ("promoted", THROUGH[1]))
        health.undo(note["id"])
        self.assertEqual(self.order(store), [DIRECT, ("ip", "7")])

    def test_an_antenna_ranked_first_where_it_is_saved_stays_main(self):
        store, health = self.make(DIRECT, ("ip", "7"), iptv_first=False)
        health.good(1, ("ip", "7"), 30, now=500)
        health.problem(1, THROUGH, "placeholder", now=1000)
        self.assertEqual(self.order(store), [DIRECT, ("ip", "7")])
        self.assertEqual([n["kind"] for n in health.list()["items"]], ["blocked"])

    def test_a_pair_is_one_stream_so_an_antenna_alone_is_never_blocked(self):
        _store, health = self.make(DIRECT, THROUGH)
        health.problem(1, THROUGH, "placeholder", now=1000)
        self.assertFalse(health.is_blocked(1, THROUGH, now=1000))

    def test_a_pair_moves_together(self):
        store, health = self.make(DIRECT, THROUGH, ("ip", "7"))
        health.good(1, ("ip", "7"), 30, now=500)
        health.problem(1, THROUGH, "placeholder", now=1000)
        self.assertEqual(self.order(store), [("ip", "7"), DIRECT, THROUGH])

    def test_a_proven_backup_is_promoted_over_a_tuner_saved_direct(self):
        store, health = self.make(DIRECT, ("ip", "7"))
        health.problem(1, THROUGH, "dead", now=1000)
        health.switched(1, THROUGH, ("ip", "7"), now=1030)
        health.good(1, ("ip", "7"), 30, now=1100)
        self.assertEqual(self.order(store), [("ip", "7"), DIRECT])
        self.assertEqual(health.list()["items"][0]["kind"], "promoted")


if __name__ == "__main__":
    unittest.main()
