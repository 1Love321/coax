"""Where the ads are in what one of coax's own apps plays (POST /client/v1/ads), when the video never passes through coax:
a protected channel's goes from the source to the player, so no picture of it can be marked (app/engine/admarks.py).

The playlist of such a stream is not encrypted, and most sources announce their ads in it: coax reads the one the player
was sent to and answers with the ads on the player's own clock. The player says what time of day it is showing, since the
two share no other clock. Where nothing is announced, the captions the player reads tell, by their silence
(app/engine/captions.py). Nothing here is written down.
"""
import logging
import os
import re
import sys
import threading
import time
from urllib.parse import urljoin

import requests

from app import renditions

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "engine"))
import admarks    # noqa: E402 - the engines run as scripts of their own, so these name each other without the package
import captions   # noqa: E402

log = logging.getLogger("coax.server")

EVERY = 5            # seconds between an app's questions, in capabilities
DEADLINE = 4         # for a playlist, so that an answer is there before the next question
MOST = 4 << 20       # bytes of a playlist: Fubo lists four hours of video
KEEP = 15 * 60       # seconds without a question after which a play is over
SOURCE_FOR = 24 * 3600   # as drmrelay.SOURCE_FOR: a play still has the stream it started with
AHEAD = 1000         # of those lines
MOVED = 15.0         # seconds a play gets ahead of the time that went by only when its viewer moves it
LATEST = 1e11        # of a time of day: an app that sends milliseconds is told so
AWAY = 4 * EVERY     # seconds without a question after which nobody knows what was said meanwhile
NEAR = 600.0         # seconds around what is on the screen that an answer covers


def _joined(spans):
    """Ads that follow at once are one break."""
    out = []
    for start, end in sorted(spans, key=lambda s: s[0]):
        if out and (out[-1][1] is None or start <= out[-1][1] + 1):
            out[-1][1] = None if end is None or out[-1][1] is None else max(end, out[-1][1])
        else:
            out.append([start, end])
    return out


def of_hls(marks, text, before=()):
    """[[start, end or None]] of the ads in a media playlist, as times of day. marks: of the readings before, and before:
    what they gave. What has left the playlist stays for NEAR: a paused player still shows it."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    first = next((int(line[22:]) for line in lines if re.fullmatch(r"#EXT-X-MEDIA-SEQUENCE:\d+", line)), 0)
    segs, dates, date, length = [], [], None, 0.0
    for line in lines:
        if line.startswith("#EXTINF:"):
            length = admarks._number(line[8:].partition(",")[0]) or 0.0
        elif line.startswith("#EXT-X-PROGRAM-DATE-TIME:"):
            try:
                date = admarks._date(line[25:])
            except ValueError:
                pass
        elif not line.startswith("#"):
            segs.append({"n": first + len(segs), "d": length})
            dates.append(date)
            date = None if date is None else date + length
    if marks.last is not None and first > marks.last + 1:
        marks.open = None       # its end may have been in what was not read
    marks.playlist(lines, segs)
    since = next((date for date in dates[:1] if date is not None), None)
    spans = [] if since is None else [[start, since if end is None else min(end, since)] for start, end in before
                                      if start < since and (end is None or end > since - NEAR)]
    for seg, date in zip(segs, dates):
        for start, left, *_ in marks.of.get(seg["n"], ()) if date is not None else ():
            end = seg["d"] if left is None else min(left, seg["d"])
            if end > max(start, 0.0):
                spans.append([date + max(start, 0.0), date + end])
                if seg is segs[-1] and (left is None or left > end):    # it goes on past what is listed
                    spans[-1][1] = None if left is None else date + left
    return _joined(spans)


class Talk(captions.Quiet):
    """The silence of the captions, told from the lines a player reads instead of from the pictures."""

    def __init__(self):
        super().__init__()
        self.line, self.asked = "", None
        self.ahead = []         # lines a player has already, of what is not on the screen yet

    def hear(self, at, lines, clock):
        """at: the player's position now. lines: [start, end or None, text], new since the last call."""
        if self.asked and (clock - self.asked > AWAY or not -1 <= at - self.now <= clock - self.asked + MOVED):
            self.__init__()         # what was said there says nothing of here
        self.now, self.asked = at, clock
        lines = sorted(self.ahead + [tuple(line) for line in lines], key=lambda line: line[0])
        self.ahead = [line for line in lines if line[0] > at][:AHEAD]
        for start, end, text in lines:
            if start > at:
                break
            if not text.strip():
                continue
            silence = 0.0 if self.last is None else start - self.last
            if silence > captions.HINTED:
                self.text, self.line = "", ""       # what led to that break leads to no other
            if silence > captions.MOST:
                self.count = 0
            new = text[len(self.line):] if self.line and text.startswith(self.line) else " " + text    # live ones come again as they grow
            self.line, self.text, self.count = text, (self.text + new)[-200:], self.count + len(new)
            self.last = max(self.last or 0.0, max(start, at) if end is None else end)

    def silent(self):
        """The position since which the captions have been silent for so long that it is ads, or None."""
        if self.last is None or self.count < captions.TALK:
            return None
        after = captions.HINTED if captions.HINT.search(" ".join(self.text.upper().split())) else captions.QUIET
        return self.last + after if after < self.now - self.last < captions.MOST else None


class Ads:
    def __init__(self):
        self._lock = threading.Lock()
        self._sources = {}      # drmrelay.Relay.viewer() -> what its player was sent to, below
        self._plays = {}        # (viewer, the app's id of the play) -> [last asked, Talk]

    def sent(self, viewer, uid, provider, url, proxies=None):
        """The viewer's player was sent to this manifest (bytes: DASH, which coax passes on). A device plays one channel at
        a time."""
        now = time.monotonic()
        with self._lock:
            self._sources = {k: s for k, s in self._sources.items() if s["at"] + SOURCE_FOR > now}
            self._sources.pop(viewer, None)
            if not isinstance(url, str):
                return
            self._sources[viewer] = {"at": now, "uid": uid, "provider": provider, "url": url, "proxies": proxies, "media": None,
                                     "marks": admarks.Marks(), "read": 0.0, "spans": [], "lock": threading.Lock(),
                                     "cookies": requests.cookies.RequestsCookieJar(), "failed": False}

    def _announced(self, source):
        """[[start, end or None]], as times of day."""
        with source["lock"]:
            if time.monotonic() - source["read"] < EVERY - 1:
                return source["spans"]
            end = time.monotonic() + DEADLINE
            try:
                for _ in range(2):      # the master playlist, once, and a version of it
                    _code, body, at, _part = renditions.read(source["provider"], source["media"] or source["url"], source["url"], MOST,
                                                             proxies=source["proxies"], cookies=source["cookies"], seconds=max(end - time.monotonic(), 0.5))
                    text = body.decode("utf-8-sig", "replace")
                    lines = [line.strip() for line in text.splitlines()]
                    version = next((after for tag, after in zip(lines, lines[1:]) if tag.startswith("#EXT-X-STREAM-INF:")), None)
                    if not version:
                        break
                    source["media"] = urljoin(at, version)
                if "<MPD" in text[:4096]:
                    # shortcut: no DASH. Its cues were 12 s off the same channel's HLS (Peacock, Dec 28, 2026); see why first.
                    source["uid"] = None
                    return []
                if not text.lstrip().startswith("#EXTM3U"):
                    raise ValueError("no playlist")
                source["spans"], source["failed"] = of_hls(source["marks"], text, source["spans"]), False
            except (renditions.RenditionError, ValueError) as exc:
                if not source["failed"]:
                    log.info("could not look for ads in a protected stream's playlist: %s",
                             exc if isinstance(exc, renditions.RenditionError) else "it cannot be read")
                else:
                    source["spans"] = [s for s in source["spans"] if s[1] is not None]      # nobody would see it end
                    source["marks"] = admarks.Marks()       # the next address can count its segments from elsewhere
                source["media"] = None      # that address can have run out
                source["failed"] = True
            source["read"] = time.monotonic()
            return source["spans"]

    def during(self, viewer, uid, batch, date):
        """[{"start", "end" (None: not known), "by"}] of the ads near what the player shows, on its own clock. batch: of
        captionlog.read. date: the time of day of the picture on the screen, or None."""
        if batch["stream"] not in ("fairplay", "widevine"):
            return []       # coax marks the ads of the others in their pictures
        now, at = time.monotonic(), batch["at"]
        with self._lock:
            self._plays = {k: p for k, p in self._plays.items() if p[0] + KEEP > now}
            play = self._plays.setdefault((viewer, batch["play"]), [now, Talk()])
            play[0], talk = now, play[1]
            source = self._sources.get(viewer)
        out = []
        if date is not None and source and source["uid"] == uid:
            out = [{"start": round(at + start - date, 3), "end": None if end is None else round(at + end - date, 3), "by": "source"}
                   for start, end in self._announced(source) if start < date + NEAR and (date < start + admarks.MOST if end is None     # else the playlist stands still
                                             else end > date - NEAR)]
        with self._lock:
            talk.hear(at, batch["lines"], now)
            if any(ad["start"] <= at and (ad["end"] is None or at < ad["end"]) for ad in out):
                talk.announced()        # the source's word goes before what the captions suggest
            since = talk.silent()
        if since is not None:
            out.append({"start": round(since, 3), "end": None, "by": "captions"})
        return out
