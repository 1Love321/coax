# Full HDHomeRun support: design

Dec 26, 2026. Status: approved by the maintainer and built (Dec 26). Tested offline, except the Channels DVR check in part 2, which passed live.

## Why

An antenna is the best source for local channels, but coax treats it as one more stream address. It lists the same
tuner twice when Channels DVR has it too, never shows signal, and cannot leave a failing tuner while transcoding is off.

## What the maintainer decided

- With Channels DVR, antenna video always goes through Channels DVR's own tuner and never through coax, games
  included. A coax restart then never touches it. No failover there, and that is accepted.
- Everywhere else (coax's own apps, Kodi, Plex, Xtream apps) an antenna channel goes through coax and can fail over.
- Antenna video through coax is transcoded from MPEG-2 to H.264.
- coax shows signal strength and quality, and uses signal trouble to choose a backup.
- A game starts with the user's own channels whose guide lists it, lowest number first. Everything else is a backup.
- Two channels stay two cards on Status. Everything about one channel is on one card.

## What we know

Read from the maintainer's QUATRO (HDHR5-4US) and Channels DVR on Dec 26, 2026:

- The tuner's `/lineup.json` gives `SignalStrength` and `SignalQuality` per channel, also when idle. Channels it has no
  reading for leave them out. `/status.json` lists each tuner; idle ones show only their name.
- Channels DVR's `/devices` gives each tuner's id, address and channels.
- **Low quality is not trouble.** One channel ran at 63 to 81% signal quality in five sessions, all with 100% symbol
  quality (no errors). Another averaged 99% symbol quality once, with a moment at 0%.
- 12 of the 14 channels led by the antenna have only that tuner twice (`hdhomerun` and `dvrhdhr`): no real backup.
- Channels DVR reads `/output/m3u/<lineup>.m3u`. `/livetv` and the Xtream output write coax's own addresses only.
- Both tuner catalogs have an empty `tvg_id`, so the sports matcher can never prove a tuner stream by a guide listing.

Seen while playing (Dec 26, 40 seconds: 11.1 through Channels DVR and 2.1 straight from the tuner, one tuner each, both
closed cleanly):

- The tuner's `/status.json` names the channel (`VctNumber`) and gives `SignalStrengthPercent`, `SignalQualityPercent`,
  `SymbolQualityPercent`, `NetworkRate` and `TargetIP`. 11.1 read 100, 73 to 76 and 100; 2.1 read 100 for all three.
- `/dvr/activity` gives the same through Channels DVR, already added up, in `tuner.signal`: last, mean, min and max of
  `strength`, `quality` and `symbol`, plus `signal_err_pct`, `net_err_pct`, `drop_pct`, `recent_signal_err_pct`,
  `recent_net_err_pct` and `stream_timeouts`. Its admin page calls a recent error of 20 or more bad.
- A play of `stream.mpg` is listed there as a live viewer named by its IP address, with the key
  `6-stream-<tuner>-<channel>-<ip>`. coax playing the antenna for an app will look like one more viewer.
- Both channels are MPEG-2 with AC-3: 11.1 is 1080i, 2.1 is 720p60.

Not seen yet: any of these figures during real signal trouble. `/dvr/activity` for Channels DVR playing its own
address from a playlist is in part 2.

## Approaches

1. **Direct for Channels DVR, through coax for the rest (picked).** Survives a restart, even one of coax alone during a
   recording. Channels DVR gets no failover.
2. **coax picks the source at each tune and redirects to the tuner.** A bad antenna is avoided at the next tune, but a
   tune then needs coax up. Dropped: more parts for a case the maintainer accepts losing.
3. **Everything through coax.** Failover everywhere, but a coax restart cuts every antenna viewer and recording.

## Design

### 1. One path to each tuner

- A tuner Channels DVR has is used through Channels DVR (`dvrhdhr`) while Channels DVR is on. The direct provider
  (`hdhomerun`) is used when Channels DVR is off or does not have that tuner. They are matched by device id
  (`/discover.json` against `/devices`).
- This is decided when the playback candidates and addresses are built, in one shared function, so line slots, Smart
  Standby, Switch and the playing mark all use the same stream key. Config is not edited, so switching Channels DVR off
  brings the direct path back. Channel numbers never go through it: `_tuner_number` keeps reading the saved stream. A
  channel with only the direct stream plays the same channel number through Channels DVR.
- The Providers page marks the unused direct provider *Used through Channels DVR*. A channel lists the antenna once.
- A pair is disabled only when every saved ref of it is.
- Auto-match counts the pair as one feed, so antenna channels get real FastChannels or IPTV backups.

### 2. Who goes where

- `output.direct_url` gives Channels DVR its own address for the channel
  (`/devices/<tuner>/channels/<number>/stream.mpg`) when the stream the hub would tune (enabled, by provider type then stored order, a game
  channel by stored order alone, blocks ignored) is a tuner Channels DVR has. This
  holds for game channels, and whatever Transcode says: Channels DVR handles MPEG-2 itself.
- With Channels DVR off, `/output/m3u` gives coax's address. Today it gives the tuner's.
- Every other output keeps coax's address. Another player given `/output/m3u` by hand gets the Channels DVR address, as
  it gets the tuner's today; the page that shows that address says it is for Channels DVR and points to `/livetv`.
- In a lineup split into HLS and MPEG-TS sources, antenna channels are in the MPEG-TS one, as now.

**Checked live on Dec 26, 2026:** a temporary one-channel M3U source at Channels DVR's own `stream.mpg` played for 60 s (first
byte after 0.5 s, 1080i MPEG-2 with its AC-3 sound) and recorded for 60 s (59.7 s, complete). `/dvr/activity` lists two
connections: the viewer or the recording on the playlist channel, without signal figures, and Channels DVR's own connection to
the tuner channel, from its Docker gateway, with them. coax leaves the second one out of the viewers and the history and shows its signal
on the first (`dvrmon._drop_own`).

### 3. Failover for antenna streams through coax

- Antenna video through coax is always transcoded from MPEG-2 to H.264: at the preset in Settings, or `1080p60` when
  Transcode is off. Many apps cannot play MPEG-2, and coax never switches a passthrough stream once it plays. *Transcode
  on input* goes away for tuner providers. A host too slow to transcode cannot play the antenna through coax.
- A session that started transcoded stays transcoded after an automatic switch. Today the next engine goes back to the
  raw stream, a format change that can freeze a player. A hand Switch keeps it too. One flag on the session says so, and
  the failover plan, `passthrough_locked` and `switch` all read it. Today two read `encoder` and one `tc_preset`, so
  backups could disappear while a new engine starts.

### 4. Signal

- A tuner used through Channels DVR is read from `tuner.signal` in `/dvr/activity`, which `tunersignal` reads itself. A direct tuner is
  read from its own `/status.json`. Both every 5 seconds while an antenna channel plays through coax. The idle
  per-channel figures come from a directly added tuner's `/lineup.json` every 15 minutes. A source
  that does not answer shows nothing and never affects playback.
- Shown on the Status card (strength, quality, errors), on the Providers page per channel, and as a 7-day history per
  channel (lowest and average, share of time with errors), kept as JSON in `/data/cache`.
- Errors decide; strength and quality are only shown. For a session through coax:
  - symbol quality under 90% for 3 readings in a row, or no lock for 2, switches to the next working stream;
  - readings belong to a session by tuner and channel number (through Channels DVR the tuner's client is the DVR);
  - through Channels DVR, `recent_signal_err_pct` at 20 or more, twice in a row, counts the same.
- For Smart Standby a signal switch counts as dead plus switched, so the existing rule holds: the 3rd time in 6
  hours blocks the antenna for 12 hours, with the usual bell entry. The backup is checked to send video first; there is
  no switch when none does. A stream picked with Switch is not left, and nothing is judged before the stream has sent
  video.
- The numbers are starting values. No real signal trouble has been seen with them yet.
- A Channels DVR viewer with signal trouble gets a warning on the Status card. Nothing is switched.

### 5. Game channels

- A channel goes first when its own guide lists the game: both teams named, starting within 30 minutes. The guide is the
  one the Guide page shows for it (Channels DVR's, read by `guide/dvrguide.py`, or the channel's Gracenote or XMLTV
  listing), because the matcher cannot prove a tuner stream. Without Channels DVR a Gracenote channel has no listing coax
  keeps, so only XMLTV channels can lead there.
- `sports/channels._streams` puts those channels' enabled streams first, by the number Channels DVR shows, then every
  other source in today's order. UHD and disabled streams stay out. Without a listing yet, today's order holds.
  A game that is on keeps its first stream while that stream is still matched or listed, or is a tuner.
- With Channels DVR on, a new first stream changes the game's address in the playlist. It is settled before the game
  starts and not changed while it is on.
- For game channels this order also decides the tune and failover. Today `hub` sorts by provider type (tuner,
  FastChannels, IPTV). Blocked and just-failed streams still go last. Other channels are unchanged.
- A station matched only by its network name stays a backup: a local FOX may be showing another game.

### 6. Status page

- Channels DVR viewers of one channel that coax does not stream share one card, with its signal. Channels DVR's own and
  coax's connections (a `6-stream-` key from either address) are not viewers.
- Also in this branch: viewers of game channels are matched to their card, and FastChannels
  cards name the source playing.

## Must not happen

- A coax restart interrupting antenna video in Channels DVR.
- A switch because of low strength or quality while the picture is clean.
- coax tuning a channel only to measure it: that takes a tuner from a viewer.
- The tuner's `DeviceAuth` in a log, the API or the UI.

## Not in this design

Channel scans, firmware updates, finding tuners by itself, ATSC 3.0 with DRM, and HDHomeRun as HLS.

## Order of work

One pull request, one commit per change, in this order:

1. The Status fixes already in this branch.
2. Game order (part 5).
3. One path to each tuner, and who goes where (parts 1 and 2), after the Channels DVR check.
4. Antenna through coax: transcoding that survives a switch (part 3).
5. Signal, shown only, and the shared Status card. This collects real readings.
6. Switching on signal errors, with its numbers set from step 5.

## Testing

- Offline, with a fake tuner and a fake Channels DVR: each output's address with Channels DVR on, off and without the
  tuner; a real engine switching from MPEG-2 to H.264 and staying transcoded; each signal rule, with the 63 to 81% channel
  readings never switching.
- Live, only when nobody is watching: Channels DVR playing and recording its own address, a coax restart during both,
  and one coax app on an antenna channel.

## Settled decisions this changes

- "HDHomeRun as a provider: transcoding decides the route" (Dec 9): Channels DVR being on decides it now, and antenna
  video through coax is transcoded even with Transcode off.
- Provider type and Providers page order no longer lead for game channels.
- "Switching is a last resort" gains one trigger: signal errors.
