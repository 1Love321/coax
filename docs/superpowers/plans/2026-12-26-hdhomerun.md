# Full HDHomeRun Support Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Channels DVR plays the antenna from its own tuner, everything else plays it through coax with failover, coax shows signal, and games start on the user's own channels.

**Architecture:** One function maps a saved tuner stream to the path in use (through Channels DVR or direct); the hub and the playlist both call it. A session that starts transcoded stays transcoded. Signal is read from Channels DVR's activity or the tuner's `/status.json` and, on errors, asks the hub to switch.

**Tech Stack:** Python 3.13 standard library and `requests`, plain JavaScript modules, `unittest`, ffmpeg.

**Spec:** `docs/superpowers/specs/2026-12-26-hdhomerun-design.md`

## Global Constraints

- Work in this worktree. Python is `/Users/hermes/src/coax/.venv/bin/python`. No new dependency.
- One commit per task, one pull request for all. Commit messages end with the session's `Co-Authored-By` line.
- Read `CLAUDE.md` sections 1, 4 and 5 first. Grep `PROBLEMS` in `app/hub.py` before adding or rewording a log line.
- UI and README text: plain American English, no em dashes. Check every UI change at phone and desktop width.
- Errors decide, strength and quality are only shown. A tuner is never tuned just to measure it.
- `DeviceAuth` never reaches a log, the API or the UI.
- No deploy, no coax restart and no write to the live Channels DVR without the maintainer's OK at that time.
- Never edit saved channels to change a path: turning Channels DVR off must bring the direct path back.
- Tests: run the named modules while working. The full suite runs once, in Task 8, split into parallel parts.

## Review Focus

1. Channels DVR is on but not answering when coax starts: the last saved catalog still decides the path (Task 3).
2. The tuner is replaced or gets a new device id: its channels go back to the direct path, not to a dead address (Task 3).
3. All tuners are busy: a coax app gets the next stream, and the antenna is not charged as dead (Task 4).
4. A game's guide listing arrives or changes after the game started: its first stream does not move (Task 2).
5. Two people watch one antenna channel, one through a coax app: two viewers, not three (Task 6).

---

### Task 1: Commit the Status fixes and the documents

**Files:** `app/hub.py`, `app/viewers.py`, `app/web/pages/status.js`, `tests/test_viewers.py`, `docs/superpowers/`

- [ ] **Step 1:** Run `python -m unittest tests.test_viewers tests.test_dvrmon_server tests.test_ui_pages tests.test_hub`. Expected: OK.
- [ ] **Step 2:** Add to `tests/test_ui_pages.py` a `cardInner` test: `provider_type: "fastchannels"`, `line: "Default"`, a playing feed with `group: "NFL"` gives `FastChannels · NFL`; `line: "Default"` on an Xtream provider shows no line name.
- [ ] **Step 3:** Commit the code (`Status: match Channels DVR viewers of game channels, name the FastChannels source`), then the documents.

### Task 2: Games start on the user's own channels

**Files:**
- Create: `app/sports/airs.py`, `tests/test_sports_airs.py`
- Modify: `app/sports/channels.py` (`_streams`, `_plan`), `app/hub.py` (four `_provider_rank` sorts: `tune`, `_failover_plan` twice, the one near line 2726)
- Test: `tests/test_sports_channels.py`, `tests/test_hub.py`

**Interfaces:**
- Produces: `airs.channels(config, games) -> {game key: [channel dict]}`, lowest number first. `airs.first(config, chans) -> [stream ref]`. `hub._stream_rank(channel_cfg, provider) -> int`: 0 for every stream of a game channel, else `_provider_rank(provider)`.

A channel airs a game when a program in its guide names both teams and starts within 1800 s:
- the `dvr` index (`guide.airings._open(config, "dvr")`, programs with a `program_id` only), under `<device>/coax-<channel id>` for each of coax's sources, or `<tuner>/<number>` for a tuner stream on the channel;
- else the index `xmltv-<xmltv._channel_provider(ch)>` under the channel's `xmltv_id`.

Reuse the team matching in `match._guide` by moving its search and comparison into `match.programs_of(reader, channels, game) -> [Program]`, called from both places. Skip channels that are off, unlisted, `output.source_only`, or without a number. The number is the lowest `output.numbered` gives over the lineups.

- [ ] **Step 1: Failing tests** in `tests/test_sports_airs.py`, with small real indexes written by `index.Writer`:
  - `test_own_channels_whose_guide_lists_the_game_lowest_number_first`: channels 1215 (FastChannels) and 502 (tuner `107AD491/2.1`, listed only under the tuner's key) both list "Washington Commanders at Minnesota Vikings"; result ids are `[502's, 1215's]`.
  - `test_another_game_on_the_station_does_not_count`: the program names another matchup; result is `{}`.
  - `test_replay_or_other_time_does_not_count`: same teams 3 hours later; `{}`.
  - `test_without_a_channels_dvr_guide_the_xmltv_listing_counts`.
- [ ] **Step 2: Failing tests** in `tests/test_sports_channels.py`:
  - `test_streams_of_airing_channels_lead`: stored streams are channel 502's enabled streams, 1215's, then the matched sources, each once; a disabled one and a UHD one stay out.
  - `test_first_stream_is_kept_once_the_game_is_on`: plan at start - 1 h gives A first; plan at start + 10 min with a listing for B keeps A first; if A is no longer playable, B leads.
- [ ] **Step 3: Failing test** in `tests/test_hub.py`, `test_a_game_channel_plays_in_its_own_order`: a game channel with `[fastchannels, hdhomerun]` tunes and fails over in that order; the same streams on an ordinary channel tune the tuner first; a blocked first stream still goes last.
- [ ] **Step 4:** Run the three modules. Expected: the new tests fail.
- [ ] **Step 5:** Implement. In `_failover_plan` a game channel also keeps its order over the health score and the same-group rule. An error while reading a guide logs once and gives `{}`.
- [ ] **Step 6:** Run them with `tests.test_sports_match tests.test_sports_index`. Expected: OK. Commit.

### Task 3: One path to each tuner

**Files:**
- Create: `app/providers/tuners.py`, `tests/test_tuners.py`
- Modify: `app/providers/hdhomerun.py` (catalog), `app/guide/output.py` (`direct_url`), `app/hub.py` (`channel_of`), `app/server.py` (Status feeds, stream edits, provider list, the `fill_iptv` call near 7390), `app/web/pages/providers.js`, `app/web/pages/lineups.js:404`, `app/web/pages/settings.js` (`hasHdhr` warning, 638)
- Test: `tests/test_hdhomerun.py`, `tests/test_hub.py`, `tests/test_guide_livetv.py`

**Interfaces:**
- Produces in `tuners.py`:
  - `via_dvr(config) -> {direct provider id: (dvrhdhr provider id, device id)}`: `channels_dvr.is_on(config)`, the `dvrhdhr` provider is enabled, and its saved catalog has streams of that device.
  - `route(config, streams) -> [stream ref]`: each ref on the path in use, once, keeping order and other fields. A pair is disabled only when the ref that leads is.
  - `saved(config, channel, provider_id, stream_id) -> (provider id, stream id)`: the ref as saved, for edits made on a routed one.
- The direct catalog gains `"device_id"`, from the `/discover.json` answer `_tuners` already reads.

- [ ] **Step 1: Failing tests** in `tests/test_tuners.py`: `p5/11.1` and `dvr-hdhr/107AD491/11.1` give one ref, the second; `p5/11.1` alone gives `dvr-hdhr/107AD491/11.1`; Channels DVR off, its provider off, or another device id gives the direct ref; a channel number the DVR's catalog lacks stays direct; a saved catalog is enough (no network call); `saved` turns the routed ref back into `p5/11.1`.
- [ ] **Step 2: Failing tests** for the playlist: with Channels DVR on, `direct_url` is `http://dvr:8089/devices/107AD491/channels/11.1/stream.mpg` for an ordinary and a game channel, with `transcode` `off` and `1080p60`; off, it is `""`; `m3u(livetv=True)` and the Xtream playlist keep coax's address. Rewrite the `DirectUrlTests` cases this reverses. Channel numbers are the same before and after (`_tuner_number` still reads the saved streams).
- [ ] **Step 3: Failing test** in `tests/test_hub.py`: a channel saved with both refs tunes `dvr-hdhr`, and its failover plan holds the antenna once.
- [ ] **Step 4:** Implement. Keep the address choice in one function, `tuners.dvr_url(config, ref)`, so the tuner's own address can take its place if the live check fails. `hub.channel_of` returns the channel with `route`d streams. Status feeds use the same list; Switch, Disable and reorder go through `saved`.
- [ ] **Step 5:** Auto-match: pass `fill_iptv` the routed providers in `have`, so the pair counts as one feed. Test: an antenna channel with both refs still gets one IPTV suggestion.
- [ ] **Step 6:** UI: the Providers card of a direct tuner in `via_dvr` shows the badge *Used through Channels DVR*. Next to the `/output/m3u` address: "For Channels DVR. Other apps: use the `/livetv` address." The Settings transcode warning about tuners goes.
- [ ] **Step 7:** Run the touched modules plus `tests.test_dvrhdhr tests.test_client_outputs tests.test_pvr_api tests.test_backups tests.test_ui_pages`. Expected: OK. Commit.
- [ ] **Step 8: Live check, only with the maintainer's OK and nobody watching.** Add a temporary M3U source with one channel at the DVR's own `stream.mpg`, play it for 60 s, record it for 60 s, note what `/dvr/activity` lists, then remove the source and the recording. If it does not play or record, `dvr_url` returns the tuner's `:5004/auto/v<number>` address. Write the result into the spec.

### Task 4: Antenna through coax stays transcoded

**Files:**
- Modify: `app/hub.py` (`_tc_preset`, spawn near 456, `passthrough_locked`, `_failover_plan`), `app/web/pages/providers.js:305` (no *Transcode on input* for tuner types)
- Test: `tests/test_hub.py`

**Interfaces:**
- `_tc_preset` returns `"1080p60"` with Transcode off for provider types `hdhomerun` and `dvrhdhr`, whatever `transcode_input` says.
- `Session.tc_preset` is the one flag: at a spawn, once `had_video`, an empty new decision keeps the previous preset. `passthrough_locked` and `_failover_plan` test `not tc_preset` in place of `not encoder`.

- [ ] **Step 1: Failing tests**, Transcode off: a tuner session's engine gets `COAX_TRANSCODE=1080p60`; after a switch to FastChannels it still does; its failover plan holds the backups before the engine has named its encoder; a FastChannels session that never transcoded stays passthrough with only its own stream after the first video; a tuner answering 503 (all busy) before any video moves to the next stream, and `feedhealth` has no `dead` for the antenna.
- [ ] **Step 2:** Implement. Check that the engine's line for a 503 is one the hub reads as busy; if not, treat it like the provider's busy answer.
- [ ] **Step 3: Real engine check**, offline, under a minute: ffmpeg makes 20 s of 1080i MPEG-2 with AC-3 served as MPEG-TS and an H.264 HLS feed; kill the first and confirm the output stays H.264 at one size with continuous timestamps. Use the fixtures the existing engine tests use.
- [ ] **Step 4:** Run `tests.test_hub tests.test_hub_watch tests.test_ui_pages`. Expected: OK. Commit.

### Task 5: Read signal

**Files:**
- Create: `app/tunersignal.py`, `tests/test_tunersignal.py`
- Modify: `app/dvrmon.py` (`_enrich`, `_playing`, `snapshot`), `app/main.py` (start and stop), `app/server.py` (Status and provider answers)

**Interfaces:**
- A reading is `{"strength": int, "quality": int, "symbol": int, "recent_err": int or None, "at": float}`.
- `parse_dvr(stream) -> reading or None` from `tuner.signal` (`last` values, `recent_signal_err_pct`). `parse_status(answer) -> {channel number: reading}` from `/status.json`.
- `class Signals(config, dvr_activity, get, clock)`: `.poll()`, `.live(device_id, number) -> reading or None`, `.idle(device_id) -> {number: {"strength", "quality"}}`, `.history(device_id, number) -> {"low": int, "avg": int, "errors_pct": float}` over 7 days.
- Session status gains `"signal"`; each `now_playing` entry of a tuner channel gains `"signal"`.

- [ ] **Step 1: Failing tests** with the answers seen on Dec 26: 11.1 through the DVR reads 100, 73, 100, recent error 0; the tuner's idle entries (`{"Resource": "tuner2"}`) are skipped; missing or non-numeric fields give `None`; a tuner that does not answer keeps `live` at `None` after 20 s and raises nothing; `/status.json` is asked every 5 s only while a tuner session plays, and `/lineup.json` every 15 minutes; 22.1, without figures in `/lineup.json`, is left out; history drops days older than 7 and is written at most once a minute; no `DeviceAuth` in any answer or log.
- [ ] **Step 2:** Implement. The history file is `/data/cache/tuner-signal.json`, one low, sum, count and error count per channel and day. While coax plays the antenna through Channels DVR, activity is read every 5 s; `dvrmon.POLL` stays 10 s otherwise.
- [ ] **Step 3:** Run with `tests.test_dvrmon tests.test_dvrmon_server`. Expected: OK. Commit.

### Task 6: Show signal and share antenna cards

**Files:**
- Modify: `app/web/pages/status.js` (`joinPlays`, `countViewers`, `drawSessions`, `dvrInner`, `cardInner`), `app/web/pages/providers.js`, `app/web/app.css`, `app/server.py` (`h_dvrmon_get`)
- Test: `tests/test_ui_pages.py`, `tests/test_dvrmon_server.py`

- [ ] **Step 1: Failing tests:** two live plays with the same `device_id` and `channel` and no `coax_id` make one card with two viewer rows and count 2; plays of two channels make two cards; `h_dvrmon_get` leaves out an entry whose key is `6-stream-<tuner>-<number>-<ip>` when the ip is coax's own or the DVR's; one Channels viewer and one coax app on 11.1 count 2.
- [ ] **Step 2: Failing tests** for the text: `Signal 100% · Quality 73% · No errors` as a plain badge; at `symbol` under 90 or `recent_err` of 20 or more, a warning badge `Signal errors`; on a Channels DVR card its title says "Channels DVR plays this antenna channel itself, so coax cannot switch it."; no reading shows nothing.
- [ ] **Step 3:** Implement. The Providers page lists each antenna channel with strength, quality and its 7-day lowest and average.
- [ ] **Step 4:** Render Status and Providers at 1440 px and iPhone 13 with mocked answers and look at the screenshots. Run the two modules. Commit.

### Task 7: Switch on signal errors

**Files:**
- Modify: `app/tunersignal.py`, `app/hub.py`
- Test: `tests/test_tunersignal.py`, `tests/test_hub.py`

**Interfaces:**
- `tunersignal.bad(readings) -> bool`: the last 3 have `symbol < 90`, or the last 2 have `symbol == 0`, or the last 2 have `recent_err >= 20`.
- `Hub.signal_bad(session, expect_cur) -> bool`: switches to the first usable stream after the playing one in `_failover_plan`, through `switch(..., session=session, expect_cur=expect_cur)`, on the thread guard `_engine_stuck` uses. Then `_health("problem", ..., "dead")` and `_health("switched", ...)`, so the existing rule blocks it at the 3rd takeover in 6 hours.

- [ ] **Step 1: Failing tests** for `bad`: ten readings of quality 63 to 81 with symbol 100 are fine; one symbol 0 between 100s is fine; 85, 80, 88 is bad; 0, 0 is bad; recent error 25, 30 is bad; 25, 5 is fine.
- [ ] **Step 2: Failing tests** for the hub: a tuner session moves to the next stream even when the same engine could play it; with no usable backup nothing happens and nothing is charged; a hand Switch landing first wins; the stream just left is not chosen again within its bad time; a Channels DVR viewer never causes a call.
- [ ] **Step 3:** Implement. The Status timeline line is "The antenna signal had errors; switched to <name>". Readings start over after every switch.
- [ ] **Step 4:** Run `tests.test_tunersignal tests.test_hub tests.test_feedhealth`. Expected: OK. Commit.

### Task 8: Documents and the whole branch

- [ ] **Step 1:** README: rewrite the HDHomeRun section, the Status rows and step 1706 (who plays the antenna where, what a restart does, signal, switching, game order). AGENTS.md: layout lines for `tuners.py`, `tunersignal.py`, `airs.py`, and the changed rules. CLAUDE.md section 4: the three decisions the spec lists, and section 8: what was not tested.
- [ ] **Step 2:** Run the full suite in parallel parts, no more than 4 at once, and `pyflakes` on every changed Python file. Expected: OK.
- [ ] **Step 3:** Commit, then ask the maintainer before pushing, opening the pull request or deploying.
