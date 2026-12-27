# One connection per game: join a stream that is already playing

Status: Part 2 live. Part 1 built Dec 27, run offline only. Part 3 open.

## Why

On Dec 26 NFL Network and the game channel for the game it was airing played the same source stream on two connections
for hours. One was wasted. Goal: one provider connection per game, however people get to it.

Asked for: two channels on the same source stream, the same game on different source streams (NFL Network and a local
station), and streams opened by client apps or Plex.

## Approaches

1. **Share inside coax (picked).** One engine feeds several viewers. Every MPEG-TS play (Channels DVR, Plex, Xtream,
   apps) already goes through `h_stream` and `Session.iter_bytes`, so there is one place to do it.
2. **Read the stream back from Channels DVR's shared tuner.** Smaller, but cannot share what an app or Plex opened.

This reverses the settled decision "no fan-out", for Channels DVR too. CLAUDE.md and AGENTS.md change with the code.

## Part 1: share a stream

As built (`app/share.py`, `Hub.view`, AGENTS.md "The hub"). What the draft had differently:

- A tune joins only the stream it would have picked itself, not any stream of the channel: a backup can be a lower quality,
  or for a game channel a network-name guess showing another game. A game channel joins any stream known to have the game.
- The channel a stream was opened for can go away while others watch: its viewers leave, or a game channel ends. The next
  viewer's channel takes the session over, and the stream moves back to one that channel has.
- Recordings are looked up in Channels DVR's schedule (`/dvr/jobs`) at the tune, which does not depend on what its
  activity shows yet. A recording that starts later on a channel already sharing is extended by the shared engine.
- A recording shares when no line is free: worse than its own stream, better than none.
- A quality limit belongs to the viewer: a limited one shares like anyone, and an engine of their own encodes the shared
  stream again for them (AGENTS.md "The hub").
- Not built: an MPEG-TS viewer joining a direct HLS session by reading its segments. Both Dec 26 plays were MPEG-TS.

## Part 2: a game channel is your own channel

Built Dec 26, on the owner's rule: "always use my lineup channels for games if they exist there".

- When Channels DVR's guide says a lineup channel airs the game (it names both teams), the game channel plays that
  channel's streams only. Both then play the same source stream, and Part 1 makes them one connection.
- A station whose guide shows something else is no source for the game.
- With Part 1: of several lineup channels airing one game, the game channel takes the one already playing.

## Part 3: two of your own channels airing one game (open)

NFL Network and a local station, each picked by hand. Sharing them means one viewer gets the other network's announcers
and has to be moved back when the guide entry ends, on the same connection with the clock continuing. Decide after
Part 1 has run.

## Recordings

A recording that tunes gets its own stream while a line is free: it should hold what the guide says, whatever others switch
to. Others can join it afterwards, or it can start on a channel that is already shared; a Switch then moves it too.

## Not covered

- Protected (DRM) plays in the apps: each player reads and decrypts the source itself.
- HLS and MPEG-TS viewers of one stream: two connections.
- Two tunes in the same instant.
- Choosing the other network's announcers while the game is shared.

## To prove

- On a real Channels DVR: a join, a recording on a channel that could have shared, and an Apple TV through a join and the
  first viewer leaving.

## Order

Part 2, then Part 1. Together they cover Dec 26. Part 3 needs Part 1.
