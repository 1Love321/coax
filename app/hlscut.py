"""Any playing stream as HLS: a Cut is one more viewer of the shared stream (app/share.py), whose bytes it cuts at keyframes
into a short window of MPEG-TS segments in memory. Nothing is encoded again, and no other connection to the provider is made.

One Cut serves every HLS player of its channel, begins when the first asks, and leaves the stream when none has asked for
IDLE seconds. It is for a player that takes nothing else, such as AirPlay from Safari."""

import collections
import logging
import re
import threading
import time

from app import adbreaks, share
from app.engine import quality

log = logging.getLogger("coax.hub")

SEGMENT = 2.0            # a segment ends at the first keyframe after this long. A player asks again only that often, and waits for some
FIRST = 1.0              # the first ones sooner, so a player can start
LONGEST = 12.0           # ends one without a keyframe: some sources mark none
JUMP = 30.0              # a step of the video's clock that is no segment but another clock
WINDOW = 60.0            # seconds a playlist reaches back
MAX_BYTES = 64 << 20     # what it holds at most, but never less than LEAST segments
LEAST = 4
READY = 2                # segments before a player gets its first playlist, or a long one: keyframes can be 10 s apart
WAIT = 20.0              # how long that is waited for
IDLE = 30.0              # nobody asked for this long: it leaves the stream
H264 = 0x1B              # the one picture every HLS player takes in MPEG-TS
SPS = re.compile(rb"\x00\x00\x01[\x27\x47\x67](.+?)\x00\x00[\x00\x01]", re.S)

Segment = collections.namedtuple("Segment", "seq seconds data breaks")


class Cut:
    def __init__(self, name):
        self.name = name
        self.cond = threading.Condition()
        self.starting = threading.Lock()     # one tune at a time: the playlist can be asked for twice at once
        self.viewer = None
        self._reader = 0
        self.seen = {}                       # who asked -> when
        self.segments = collections.deque()
        self.ads = adbreaks.Clear()
        self.seq = self.first = int(time.time())     # goes on over a restart of coax too: at most one segment a second
        self.gone_breaks = 0                 # discontinuities that left the window
        self.target = int(SEGMENT)
        self.refused = False                 # the picture is not one for HLS
        self._refused_at = 0.0
        self._reset()

    def _reset(self):
        self._rest, self._data = b"", bytearray()
        self._pat = self._pmt = self._table = self._sps = b""
        self._partial, self._pmt_pid, self._video = [], None, None
        self._start = self._last = None      # the clock of the segment's first picture, and of the newest
        self._began = None                   # when the first picture came, which can be no keyframe
        self._made = 0                       # segments since the tune
        self._break = self._opens = False    # the next segment does not go on from the last one; this one did not

    # -- who reads it

    def touch(self, who):
        self.seen[who] = time.time()

    def idle(self):
        return time.time() - max(self.seen.values(), default=0.0)

    def only_for(self, who):
        """Whether nobody but this one has asked lately."""
        now = time.time()
        return {w for w, at in list(self.seen.items()) if now - at <= IDLE} <= {who}

    def stands(self):
        """Whether its refusal is still the answer: a player that asks again within IDLE seconds gets it without a tune."""
        return self.refused and time.time() - self._refused_at <= IDLE

    def run(self, viewer):
        """Read this viewer's stream from here on, in a thread of its own."""
        with self.cond:
            self._reset()
            self._break = self.seq > self.first
            self._reader += 1
            reader = self._reader
            self.viewer, self.refused = viewer, False
            self.cond.notify_all()
        viewer.cut = self
        viewer.client_gone = lambda: self.refused or self.idle() > IDLE
        threading.Thread(target=self._read, args=(viewer, reader), daemon=True, name="coax-cut-%s" % viewer.channel_id).start()

    def _read(self, viewer, reader):
        try:
            for data in viewer.iter_bytes():
                if self.idle() > IDLE:
                    break
                self.feed(data)
                if self.refused:     # no player can have it: the line is not held for one that asks again
                    break
        except Exception:  # noqa: BLE001 - a background thread never takes coax down; the next request starts it again
            log.exception("[%s] cutting the stream for HLS failed", self.name)
        finally:
            with self.cond:
                if self.viewer is viewer:
                    self.viewer = None
                self.cond.notify_all()
            viewer.close()
        # A player goes on with the segments it was told of while its next request tunes again. Then none stays in memory.
        with self.cond:
            # A quick retune can end between two idle checks. Only its reader should wait.
            while self._reader == reader and self.idle() <= IDLE:
                self.cond.wait(1)
            if self._reader == reader:
                self.gone_breaks += sum(s.breaks for s in self.segments)
                self.segments.clear()
                self._reset()

    # -- cutting

    def feed(self, data):
        data = self._rest + data
        whole = len(data) // 188 * 188
        self._rest = data[whole:]
        for i in range(0, whole, 188):
            pkt = data[i:i + 188]
            pid = (pkt[1] & 0x1F) << 8 | pkt[2]
            if pkt[0] != 0x47 or pid == 0x1FFF:      # null packets keep a connection open; a segment needs none
                continue
            begins = pkt[1] & 0x40
            if pid == self._video:
                if begins:
                    self._picture(pkt, data[i:i + 188 * 4])
            elif pid == 0 and begins:
                self._pmt_pid, self._pat = share.pmt_pid(pkt) or self._pmt_pid, pkt
            elif pid == self._pmt_pid and (begins or self._partial):
                self._tables(pkt, begins)
            if self._start is not None:
                self._data += pkt
                if len(self._data) > MAX_BYTES:      # the sound goes on and no picture comes to end it
                    self._start = self._began = None
                    self._data, self._break = bytearray(), True

    def _tables(self, pkt, begins):
        self._partial = [pkt] if begins else self._partial + [pkt]
        table = share._section(self._partial)
        if len(table) < 16:
            return
        streams = table[10:-4]
        if self._table and streams != self._table:
            self._break = True
        self._table, self._pmt, self._partial = streams, b"".join(self._partial), []
        kind, self._video = share._video(table)
        if kind != H264:
            if not self.refused:
                log.info("[%s] not cut for HLS: its picture is not H.264", self.name)
            self._start = None
        with self.cond:
            self.refused = kind != H264
            self._refused_at = time.time()
            self.cond.notify_all()

    def _picture(self, pkt, ahead):
        at = quality.last_time(pkt, 0)
        if at is None or self.refused or not self._pmt:
            return
        key = pkt[3] & 0x20 and pkt[4] and pkt[5] & 0x40
        if self._start is None:
            if key or time.monotonic() - (self._began or time.monotonic()) > LONGEST:
                self._begin(at, ahead)
            self._began = self._began or time.monotonic()
            return
        length = (at - self._start) % quality.WR
        jumped = length > JUMP
        if key:
            sps = _sps(ahead)
            self._break = self._break or jumped or bool(sps and self._sps and sps != self._sps)
        if key and (self._break or length >= (SEGMENT if self._made >= LEAST else FIRST) - 0.1) or length >= LONGEST:
            self._end((self._last - self._start) % quality.WR if jumped else length)
            self._break = self._break or jumped
            self._begin(at, ahead if key else b"")
        self._last = at

    def _begin(self, at, ahead):
        self._start, self._last, self._sps = at, at, _sps(ahead) or self._sps
        self._opens = self._break
        self._break = False
        self._data = bytearray(self._pat + self._pmt)

    def _end(self, seconds):
        seconds = max(seconds, 0.1)
        with self.cond:
            self.seq += 1
            # Use the playlist's breaks. The engine may still send buffered pictures after a switch.
            run = self.gone_breaks + sum(s.breaks for s in self.segments)
            self.ads.window([(self.seq, seconds, int(self._opens))], run)
            self.segments.append(Segment(self.seq, seconds, bytes(self._data), int(self._opens)))
            # shortcut: a playlist's target should never change, but the source's longest keyframe distance is not known at
            # its start; announce LONGEST from the start if a player ever stumbles over that (it then asks far less often).
            self.target = max(self.target, int(seconds + 0.5))
            self._made += 1
            while len(self.segments) > LEAST and (sum(s.seconds for s in self.segments) > WINDOW
                                                  or sum(len(s.data) for s in self.segments) > MAX_BYTES):
                self.gone_breaks += self.segments.popleft().breaks
            self.cond.notify_all()

    # -- serving

    def _ready(self):
        return self._made >= READY or self._made and self.segments[-1].seconds > READY * SEGMENT

    def playlist(self, query=""):
        """The media playlist, or None when the stream gave none in WAIT seconds or is not one for HLS (refused)."""
        with self.cond:
            self.cond.wait_for(lambda: self.refused or self._ready() or self.viewer is None, WAIT)
            if self.refused or not self._ready():
                return None
            lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:%d" % self.target,
                     "#EXT-X-MEDIA-SEQUENCE:%d" % self.segments[0].seq,
                     "#EXT-X-DISCONTINUITY-SEQUENCE:%d" % self.gone_breaks]
            dates = self.ads.dates_for(self.segments) if "ads=1" in query.lstrip("?").split("&") else {}
            for s in self.segments:
                lines += ["#EXT-X-DISCONTINUITY"] * s.breaks
                if s.seq in dates:
                    lines.append("#EXT-X-PROGRAM-DATE-TIME:" + dates[s.seq])
                lines += ["#EXTINF:%.3f," % s.seconds, "live/%d.ts%s" % (s.seq, query)]
        return "\n".join(lines) + "\n"

    def segment(self, seq):
        with self.cond:
            data = next((s.data for s in self.segments if s.seq == seq), None)
        return data


def _sps(packets):
    """The picture's own description (size, profile) at the start of a keyframe, or b""."""
    first = (packets[1] & 0x1F) << 8 | packets[2] if packets else 0
    data = b"".join(share._payload(p) for i in range(0, len(packets) - 187, 188)
                    if (p := packets[i:i + 188]) and (p[1] & 0x1F) << 8 | p[2] == first)
    found = SPS.search(data)
    return found.group(1) if found else b""
