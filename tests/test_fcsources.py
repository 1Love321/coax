"""Subscription sources of FastChannels: two streams each, Sling then DirecTV then Fubo, and what Sling never plays."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from app import hub as hubmod, pvr
from app.guide import output
from app.providers import catalog, fastchannels, fcsources
from tests.fixtures.hub.support import EngineCommand, channel, config, fake_stream_url, provider

S, D, F, E, FREE = "Sling Freestream", "DirecTV Stream", "Fubo TV", "ESPN", "Local Now"
UI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "web", "pages", "lineupview.js")


class SourceTests(unittest.TestCase):
    def test_what_each_source_is(self):
        fc = {"type": "fastchannels"}
        for group, want in ((S, ("sling", "direct", 2)), ("sling", ("sling", "direct", 2)), ("HBO Max", ("hbomax", "direct", 2)),
                            ("CBS", ("cbs_sports", "tve", 4)), ("ESPN", ("espn", "tve", 4)), ("FOX One", ("fox_one", "tve", 4)),
                            ("NFL", ("nfl", "tve", 4)), ("CNN TVE", ("cnn tve", "tve", 4)), ("cnn_tve", ("cnn tve", "tve", 4)), ("CNN", ("cnn", "", 0)),
                            ("Plex", ("plex", "", 0)), ("", ("", "", 0)), (None, ("", "", 0))):
            self.assertEqual(fcsources.settings(fc, group), want, group)
        self.assertEqual(fcsources.settings({"type": "m3u"}, "ESPN"), ("", "", 0))   # another provider's group of that name
        fc["sources"] = {"sling": {"limit": 0}, "plex": {"kind": "tve"}, "espn": {"kind": ""}, "cnn tve": {"limit": 1}}
        self.assertEqual([fcsources.settings(fc, g)[1:] for g in (S, "Plex", "ESPN", "CNN TVE")],
                         [("direct", 0), ("tve", 4), ("", 0), ("tve", 1)])

    def test_the_channels_sling_plays_one_at_a_time(self):
        fc = {"id": "p9", "type": "fastchannels"}
        never = ("ESPN", "ESPN 4K", "ESPN2", "ESPN 2 HD", "ESPNEWS", "ESPN News", "ESPNU", "Disney Channel", "Disney Jr.",
                 "Disney Junior", "Disney XD", "Freeform", "Discovery Turbo", "SEC Network", "SEC+", "SEC Network+",
                 "ACC Network", "ACC Network Extra")
        for name in never:
            self.assertTrue(fcsources.refused(fc, {"group": S, "name": name, "stream_id": "1"}), name)
            self.assertFalse(fcsources.refused(fc, {"group": D, "name": name, "stream_id": "1"}), name)
        for name in ("CNN", "Discovery", "Big Ten Network", "ESPN Deportes", "FX", "Sports Orange Multiview"):
            self.assertFalse(fcsources.refused(fc, {"group": S, "name": name, "stream_id": "1"}), name)


class HubSourceTests(unittest.TestCase):
    def setUp(self):
        self.fc = dict(provider("p9", 0), type="fastchannels")
        self.iptv = provider("p1", 0)
        self.streams = {}
        find = lambda pid, sid: self.streams.get(str(sid)) if str(pid) == "p9" else None
        for patch in (mock.patch.object(catalog, "find_stream", side_effect=find),
                      mock.patch.object(fastchannels, "bridged", side_effect=lambda p: self.routes)):
            patch.start()
            self.addCleanup(patch.stop)
        self.routes = {}

    def add(self, sid, group, name="CNN"):
        self.streams[sid] = {"stream_id": sid, "group": group, "name": name, "format": "hls"}
        return "p9", sid

    def hub(self, *channels):
        self.cfg = config([self.fc, self.iptv], list(channels))
        return hubmod.Hub(lambda: self.cfg, stream_url=fake_stream_url, engine_command=EngineCommand())

    def tune(self, h, n):
        s, full = h.tune("uuid-%d" % n, "ip", "ua")
        if s is not None:
            self.addCleanup(s.close)
        return s.cur_key[1] if s else full

    def everywhere(self, n, *more):
        """A channel saved as Fubo, DirecTV, Sling."""
        return channel(n, [self.add("%s%d" % (g[0], n), g) for g in (F, D, S)] + list(more))

    def test_sling_fills_first_then_directv_then_fubo_then_iptv(self):
        h = self.hub(*[self.everywhere(n, ("p1", "i%d" % n)) for n in range(1, 8)])
        self.assertEqual([self.tune(h, n) for n in range(1, 8)], ["S1", "S2", "D3", "D4", "F5", "F6", "i7"])

    def test_the_saved_limits_and_order_are_used(self):
        h = self.hub(*[self.everywhere(n) for n in range(1, 6)])
        self.fc.update(sources={"directv": {"limit": 1}, "fubo": {"limit": 0}}, source_order=["directv", "fubo", "sling"])
        self.assertEqual([self.tune(h, n) for n in range(1, 6)], ["D1", "F2", "F3", "F4", "F5"])
        self.assertEqual(h.on_source(self.fc, "directv"), ["Channel 1"])

    def test_all_full_is_the_stream_limit_and_a_closed_stream_gives_its_place_back(self):
        h = self.hub(*[self.everywhere(n) for n in range(1, 8)])
        first = h.open("uuid-1", "ip", "ua")
        for n in range(2, 7):
            self.tune(h, n)
        self.assertIs(self.tune(h, 7), True)
        first.close()
        self.assertEqual(self.tune(h, 7), "S7")

    def test_a_player_that_hung_up_gives_its_place_on_a_full_source_back(self):
        self.fc["sources"] = {"sling": {"limit": 1}}
        h = self.hub(channel(1, [self.add("s1", S)]), channel(2, [self.add("s2", S)]), channel(3, [self.add("e", E)]))
        old, other = (h.view("uuid-%d" % n, "ip", "ua")[0] for n in (1, 3))
        self.assertIs(self.tune(h, 2), True)
        other.client_gone = lambda: True        # on another source: ending it frees nothing here
        self.assertIs(self.tune(h, 2), True)
        self.assertFalse(other.session.closed)
        old.client_gone = lambda: True
        self.assertEqual(self.tune(h, 2), "s2")
        self.assertTrue(old.session.closed)
        other.close()

    def test_other_sources_keep_their_place_and_a_free_one_has_no_limit(self):
        h = self.hub(channel(1, [self.add("e", E), self.add("f", F), self.add("s", S)]),
                     *[channel(n, [self.add("x%d" % n, FREE)]) for n in range(2, 6)])
        self.assertEqual([self.tune(h, n) for n in range(1, 6)], ["e", "x2", "x3", "x4", "x5"])

    def test_a_stream_on_a_bridge_counts_with_the_plain_ones(self):
        self.fc["lines"].append({"id": "bridge", "name": "DRM bridge", "max_streams": 8})
        self.routes = fastchannels.BridgeRoutes({"a": "u"}, {"a": "bridge"})
        h = self.hub(channel(1, [self.add("a", D)]), channel(2, [self.add("b", D)]), channel(3, [self.add("c", D)]))
        self.assertEqual([self.tune(h, n) for n in (1, 2, 3)], ["a", "b", True])

    def test_a_channel_sling_plays_one_at_a_time_never_plays_from_it(self):
        only = channel(2, [self.add("s2", S, "ESPNEWS")])
        h = self.hub(channel(1, [self.add("s", S, "ESPN"), self.add("d", D, "ESPN HD")]), only)
        self.assertEqual((self.tune(h, 1), self.tune(h, 2)), ("d", False))
        self.assertEqual(h.backup_urls(1), ["fake://p9/l1/d"])
        with self.assertRaisesRegex(ValueError, "one device at a time"):
            h.switch(1, 0, "p9", "s")
        self.assertIsNone(h.open_watch("p9", "s", "ESPN", "ip", "ua"))
        self.assertEqual([r["stream_id"] for r in pvr._refs(self.cfg, self.cfg["channels"][0])[0]], ["d"])

    def test_a_failover_skips_a_full_source_and_keeps_the_playing_stream(self):
        h = self.hub(channel(1, [self.add("d1", D)]), channel(2, [self.add("d2", D), self.add("d2b", D), self.add("f2", F)]),
                     channel(3, [self.add("f3", F), self.add("e3", E), self.add("d3", D)]))
        self.tune(h, 1)
        self.tune(h, 2)
        self.assertEqual(h.backup_urls(2), ["fake://p9/l1/" + s for s in ("d2", "d2b", "f2")])   # its own place on DirecTV
        self.streams["d3"]["group"], self.streams["f3"]["group"] = D, E     # tuned on ESPN; DirecTV is full
        self.assertEqual(self.tune(h, 3), "f3")
        self.assertEqual(h.backup_urls(3), ["fake://p9/l1/f3", "fake://p9/l1/e3"])

    def test_an_engine_that_left_a_source_does_not_go_back_once_it_is_full(self):
        h = self.hub(self.everywhere(1), self.everywhere(2), self.everywhere(3))
        self.assertEqual(self.tune(h, 1), "S1")
        self.assertFalse(h.home_full(1))
        s = h._sessions[0]
        h.backup_urls(1)
        h._follow(s, hubmod.hashlib.md5(b"fake://p9/l1/D1").hexdigest()[:8])     # its engine failed over to DirecTV
        self.assertEqual(s.cur_key, ("p9", "D1"))
        self.assertEqual(self.tune(h, 2), "S2")
        self.assertFalse(h.home_full(1))        # one place left on Sling: it may go back
        self.assertEqual(self.tune(h, 3), "S3")
        self.assertTrue(h.home_full(1))
        with mock.patch.dict(h._refs, clear=True):      # forgotten after thousands of addresses
            self.assertTrue(h.home_full(1))
        self.assertEqual(h.backup_urls(1), ["fake://p9/l1/D1", "fake://p9/l1/F1"])

    def test_a_full_source_lets_a_viewer_join_the_stream_the_tune_would_get_to(self):
        h = self.hub(*[self.everywhere(n) for n in (1, 2, 3)], channel(4, [self.add("S4", S), ("p9", "D3")]))
        self.assertEqual([self.tune(h, n) for n in (1, 2, 3)], ["S1", "S2", "D3"])
        cands = list(h._candidates(self.cfg["channels"][3], h._providers(self.cfg)))
        with mock.patch.object(h, "_takes", return_value=True):
            self.assertEqual(h._playing_for(self.cfg["channels"][3], cands)[1], ("p9", "D3"))
            h._sessions[0].close()      # Sling has a place again: the tune would play S4
            self.assertIsNone(h._playing_for(self.cfg["channels"][3], cands))

    def test_the_engine_of_a_channel_another_took_over_is_asked_by_its_own_name(self):
        h = self.hub(self.everywhere(1), self.everywhere(2), self.everywhere(3))
        self.tune(h, 1)
        s = h._sessions[0]
        h.backup_urls(1)
        h._follow(s, hubmod.hashlib.md5(b"fake://p9/l1/D1").hexdigest()[:8])
        self.tune(h, 2)
        self.tune(h, 3)
        s.engine_was, s.channel_id = (1, 0), 9
        self.assertTrue(h.home_full(1, 0))
        self.assertFalse(h.home_full(9, 0))

    def test_the_message_on_screen_looks_for_no_backup_on_a_full_source(self):
        h = self.hub(channel(1, [self.add("S1", S), self.add("S1b", S), self.add("D1", D)]), *[self.everywhere(n) for n in (2, 3, 4)])
        self.assertEqual([self.tune(h, n) for n in (1, 2)], ["S1", "S2"])
        s = h._sessions[0]
        s.had_video, s.screen, s.tc_preset, asked = True, mock.Mock(), None, []
        with mock.patch.object(h, "_check_backup", side_effect=lambda s, c, p, sid, idle: asked.append(sid) or (False, None)):
            self.assertEqual([r["stream_id"] for r, _p in h._others(s)], ["S1b", "D1"])     # its own place on Sling
            self.assertIsNone(h._any_backup(s))
            self.assertEqual(asked, ["D1"])
            h._bad.clear()
            self.assertEqual([self.tune(h, n) for n in (3, 4)], ["D3", "D4"])
            self.assertEqual([r["stream_id"] for r, _p in h._others(s)], ["S1b"])

    def test_what_plays_without_a_session_counts(self):
        h = self.hub(*[self.everywhere(n) for n in range(1, 4)])
        self.add("S9", S)
        h.outside = lambda: [(("Sam", "tv"), "CNN", "p9", "S9"), (("recording", "r1"), "FX", "p9", "S9")]
        self.assertEqual(h.on_source(self.fc, "sling"), ["CNN (coax app)", "FX (recording)"])
        took = []
        self.assertFalse(h.claim(self.fc, "S1", lambda: took.append(1)))
        self.assertTrue(h.claim(self.fc, "S1", lambda: took.append(2), ("Sam", "tv")))     # its own play makes room
        self.assertEqual(took, [2])
        self.assertEqual(self.tune(h, 1), "D1")
        h.outside = lambda: []
        self.assertEqual(self.tune(h, 2), "S2")

    def test_a_disabled_stream_gives_way_to_one_whose_source_has_room(self):
        h = self.hub(channel(1, [self.add("d1", D)]), channel(2, [self.add("d2", D)]),
                     channel(3, [self.add("e3", E), self.add("d3", D), self.add("f3", F)]))
        self.assertEqual([self.tune(h, n) for n in (1, 2, 3)], ["d1", "d2", "e3"])
        self.cfg["channels"][2]["streams"][0]["disabled"] = True
        h.feed_disabled(3, "p9", "e3")
        self.assertEqual(h._sessions[2].cur_key, ("p9", "f3"))

    def test_what_plays_outside_takes_the_place_of_a_watch(self):
        h = self.hub(channel(1, [self.add("s1", S)]))
        self.add("w", S)
        self.tune(h, 1)
        watch = h.open_watch("p9", "w", "W", "ip", "ua")
        self.assertEqual(h.refusal("p9", "s1"), "full")
        self.assertFalse(h.claim(self.fc, "s1", lambda: None))
        self.assertTrue(h.make_room(self.fc, "s1", "App"))
        self.assertTrue(watch.closed)
        self.assertTrue(h.claim(self.fc, "s1", lambda: None))
        self.tune(h, 1)
        self.assertFalse(h.make_room(self.fc, "s1", "App"))     # never a stream

    def test_what_plays_outside_takes_the_place_of_a_player_that_hung_up(self):
        self.fc["sources"] = {"sling": {"limit": 1}}
        h = self.hub(channel(1, [self.add("s1", S)]), channel(2, [self.add("e", E)]))
        self.add("s2", S)
        self.add("w", S)
        old, other = (h.view("uuid-%d" % n, "ip", "ua")[0] for n in (1, 2))
        self.addCleanup(other.close)
        next(old.iter_bytes())
        engine = old.session.proc
        old.client_gone = other.client_gone = lambda: True
        self.assertFalse(h.claim(self.fc, "s2", lambda: None))
        self.assertTrue(h.make_room(self.fc, "s2", "App"))
        self.assertIsNotNone(engine.poll())                     # dead before its place is taken
        self.assertTrue(h.claim(self.fc, "s2", lambda: None))
        self.assertFalse(other.session.closed)                  # on another source: ending it frees nothing here
        watch = h.open_watch("p9", "w", "W", "ip", "ua")        # nothing of make_room keeps a watch off the line
        self.assertIsNotNone(watch)
        watch.close()

    def test_what_plays_outside_ends_no_stream_with_a_viewer_left(self):
        self.fc["sources"] = {"sling": {"limit": 1}}
        h = self.hub(channel(1, [self.add("s1", S)]))
        self.add("s2", S)
        gone = h.view("uuid-1", "ip", "ua")[0]
        self.addCleanup(gone.close)
        next(gone.iter_bytes())
        stays = h.view("uuid-1", "ip2", "ua")[0]
        self.addCleanup(stays.close)
        self.assertIs(stays.session, gone.session)
        gone.client_gone = lambda: True
        self.assertFalse(h.make_room(self.fc, "s2", "App"))
        self.assertFalse(stays.over())
        self.assertIsNone(stays.session.proc.poll())

    def test_a_watch_plays_on_when_a_player_that_hung_up_made_the_room(self):
        h = self.hub(channel(1, [self.add("s1", S)]))
        self.add("s2", S)
        self.add("w", S)
        old = h.view("uuid-1", "ip", "ua")[0]
        watch = h.open_watch("p9", "w", "W", "ip", "ua")
        self.addCleanup(watch.close)
        old.client_gone = lambda: True
        self.assertTrue(h.make_room(self.fc, "s2", "App"))
        self.assertTrue(old.session.closed)
        self.assertFalse(watch.closed)

    def test_a_move_to_a_bridge_does_not_count_the_session_itself(self):
        self.fc["lines"].append({"id": "bridge", "name": "DRM bridge", "max_streams": 1})
        self.fc["sources"] = {"directv": {"limit": 1}}
        h = self.hub(channel(1, [self.add("d1", D)]))
        self.add("w", E)
        self.tune(h, 1)
        self.routes = fastchannels.BridgeRoutes({"d1": "u", "w": "u"}, {"d1": "bridge", "w": "bridge"})
        watch = h.open_watch("p9", "w", "W", "ip", "ua")
        self.assertEqual(watch.line_id, "bridge")
        self.assertTrue(h._move_line(h._sessions[0]))
        self.assertTrue(watch.closed)

    def test_abandoned_hls_sessions_give_their_places_to_a_tune(self):
        h = self.hub(*[channel(n, [self.add("s%d" % n, S)]) for n in (1, 2, 3)], channel(4, [self.add("e4", E)]))
        self.tune(h, 1)
        self.tune(h, 2)
        now = hubmod.time.time()
        with mock.patch.object(h, "_hls_servable", return_value=True), mock.patch.object(h, "_ensure_started"):
            h._sessions[0].hls_last_seen, h._sessions[1].hls_last_seen = now - 5, now
            self.assertEqual(h._hls_tune("uuid-3", "ip", "ua"), (None, True))
            h._sessions[0].hls_last_seen = now - 16
            other = h.tune("uuid-4", "ip", "ua")[0]
            self.addCleanup(other.close)
            other.hls_last_seen = now - 16      # on a source with room: left alone
            session, _full = h._hls_tune("uuid-3", "ip", "ua")
        self.addCleanup(session.close)
        self.assertEqual([s.cur_key[1] for s in h._sessions], ["s2", "e4", "s3"])

    def test_abandoned_hls_sessions_give_their_places_to_any_play(self):
        h = self.hub(*[channel(n, [self.add("s%d" % n, S)]) for n in (1, 2, 3)])
        self.tune(h, 1)
        self.tune(h, 2)
        h._sessions[0].hls_last_seen = hubmod.time.time() - 16
        self.assertFalse(h.claim(self.fc, "s3", lambda: None))
        self.assertTrue(h.make_room(self.fc, "s3", "App"))
        self.assertTrue(h.claim(self.fc, "s3", lambda: None))
        self.tune(h, 1)
        h._sessions[1].hls_last_seen = hubmod.time.time() - 16
        self.assertEqual(self.tune(h, 3), "s3")     # as MPEG-TS
        self.assertEqual([s.cur_key[1] for s in h._sessions], ["s2", "s3"])

    def test_an_abandoned_hls_session_on_another_full_source_stays(self):
        self.fc["sources"] = {"espn": {"limit": 1}}
        h = self.hub(channel(1, [self.add("e1", E)]), *[channel(n, [self.add("s%d" % n, S)]) for n in (2, 3, 4)])
        for n in (1, 2, 3):
            self.tune(h, n)
        h._sessions[0].hls_last_seen = hubmod.time.time() - 16
        self.assertEqual(self.tune(h, 4), True)
        self.assertFalse(h.make_room(self.fc, "s4", "App"))
        self.assertEqual([s.cur_key[1] for s in h._sessions], ["e1", "s2", "s3"])

    def test_the_marks_the_pages_show(self):
        self.add("s", S, "ESPN")
        self.assertEqual([fcsources.marks(self.fc, {"stream_id": i, "group": g, "name": n}) for i, g, n in (("s", S, "ESPN"), ("e", E, "ESPN"))],
                         [{"sign_in": "direct", "never": True, "fill": 0}, {"sign_in": "tve"}])

    def test_the_main_stream_is_the_one_the_hub_plays(self):
        h = self.hub(self.everywhere(1), channel(2, [self.add("e", S, "ESPN"), self.add("d", D, "ESPN")]),
                     channel(3, [self.add("x", S, "ESPN")]))
        self.assertEqual([(output.main_ref(self.cfg, c)[0] or {}).get("stream_id") for c in self.cfg["channels"]], ["S1", "d", None])
        self.assertEqual([self.tune(h, n) for n in (1, 2)], ["S1", "d"])
        self.assertEqual(pvr.stream_descs(self.cfg, "x", self.cfg["channels"][2], "http://c", output=output), [])

    def test_a_switch_to_a_full_source_is_refused_and_no_fault_of_the_stream(self):
        h = self.hub(channel(1, [self.add("s1", S)]), channel(2, [self.add("s2", S)]),
                     channel(3, [self.add("e3", E), self.add("s3", S)]))
        for n in (1, 2, 3):
            self.tune(h, n)
        with self.assertRaisesRegex(ValueError, "no free line: that service has all 2"):     # the words _engine_stuck reads
            h.switch(3, 0, "p9", "s3")

    def test_a_tune_during_a_switch_keeps_the_place_it_took(self):
        h = self.hub(channel(1, [self.add("s1", S)]), channel(2, [self.add("s2", S)]),
                     channel(3, [self.add("e3", E), self.add("s3", S)]))
        self.tune(h, 1)
        self.tune(h, 3)
        with mock.patch.object(h, "_path", side_effect=lambda _key: self.tune(h, 2)), \
                self.assertRaisesRegex(ValueError, "no free line: that service has all 2"):
            h.switch(3, 0, "p9", "s3")
        self.assertEqual([s.cur_key[1] for s in h._sessions], ["s1", "e3", "s2"])

    def test_a_tune_takes_the_place_of_a_watch_on_that_source_only(self):
        h = self.hub(channel(1, [self.add("d1", D)]), channel(2, [self.add("d2", D)]))
        self.add("free", FREE)
        self.add("dw", D)
        free = h.open_watch("p9", "free", "Free", "ip", "ua")
        watch = h.open_watch("p9", "dw", "DirecTV", "ip", "ua")
        self.addCleanup(free.close)
        self.addCleanup(watch.close)
        self.assertEqual([self.tune(h, 1), self.tune(h, 2)], ["d1", "d2"])
        self.assertEqual((free.closed, watch.closed), (False, True))
        self.assertIsNone(h.open_watch("p9", "dw", "DirecTV", "ip", "ua"))

    def test_a_blocked_stream_stays_last_and_a_game_keeps_its_order(self):
        h = self.hub(self.everywhere(1), dict(self.everywhere(2), game={"start": 0}))
        h.health = mock.Mock()
        h.health.is_blocked.side_effect = lambda cid, key: key[1] == "S1"
        self.assertEqual((self.tune(h, 1), self.tune(h, 2)), ("D1", "F2"))


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class PageTests(unittest.TestCase):
    def test_the_page_names_the_stream_the_hub_plays_first(self):
        with open(UI, encoding="utf-8") as f:
            source = f.read()
        names = ("isPlayable", "providerRank", "effectiveFirst")
        code = "\n".join(re.search(r"^export (function %s\(.*?^})" % n, source, re.M | re.S).group(1) for n in names)
        code += """
const P = [{ id: "p9", type: "fastchannels" }, { id: "p1", type: "xtream" }];
const s = (stream_id, more = {}) => ({ provider: "p9", stream_id, ...more });
const first = (...list) => effectiveFirst(list, P).stream_id;
console.log([first(s("f", { fill: 2 }), s("d", { fill: 1 }), s("s", { fill: 0 })),
  first(s("f", { fill: 2 }), s("s", { fill: 0, never: true }), s("d", { fill: 1 })),
  first(s("e"), s("s", { fill: 0 })), first({ provider: "p1", stream_id: "i" }, s("f", { fill: 2 }))].join());"""
        with tempfile.NamedTemporaryFile("w", suffix=".mjs", delete=False) as f:
            f.write(code)
        self.addCleanup(os.remove, f.name)
        out = subprocess.run(["node", f.name], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.stdout.strip(), "s,d,e,f", out.stderr)


if __name__ == "__main__":
    unittest.main()
