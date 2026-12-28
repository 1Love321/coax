# Ad marks: design

Approved Dec 27, 2026.

## Goal

coax knows where the ads of a channel are, so that its own players can mute them or show another channel until they are over.
Channels DVR and recordings are not changed: no sound or picture is taken out of a stream.

## The mark

An H.264 SEI message, user data unregistered (type 5), UUID `d2c1a7e6-5b3f-4c8e-9a71-c63d85f4b92e`, then ASCII JSON:
`{"ad":"<id>","left":42.345}`. `left` is the seconds from this picture to the end of the ads: ads that follow each other within a second
are one break. It is left out when the end is not known.
Every keyframe of an ad has one, and so does the first picture of an HLS segment in an ad; a keyframe without one is in no ad that anybody announced. The DRM bridge writes the same message, and a picture that
has one is left as it is.

Approaches:
- **In the picture (picked).** It needs no clock shared with the player, survives `-c copy`, and other players ignore it.
- An address the player asks. It needs the player's place in the stream, which differs for each viewer of a shared stream.
- The SCTE 35 track passed on. Players on the web and on Apple do not hand it out, and HLS sources have none.

## Where the ads come from, in this order

1. What the channel announces (built): `EXT-X-CUE-OUT` and its kin, `EXT-X-DATERANGE` with `SCTE35-OUT` or
   Apple's interstitial class, the SCTE 35 track.
2. Captions together with black and silent moments (not built).
3. Transcription, only for channels with neither, if measuring shows it is needed (not built). It is heavy on the CPU.

## The players

During ads: mute (the default), switch channel, or nothing. A switch needs `left`: a provider line plays one stream, so nobody
watches the first channel for its ad's end. It is for a viewer at live only: behind live, what was not seen yet would be lost.
Without `left`, or when each chosen channel has ads too, the ad is muted. Whether
another channel has ads shows only once it plays.

## Limits

A transcode drops the marks. A channel tuned in the middle of a break whose cue has passed looks as if it had none. H.264 in MPEG-TS only. Details are under open items in CLAUDE.md.
