"""Formats many players cannot decode, found in a stream's first bytes: with Transcode off the engine then starts again as
a transcoding one, before anything has reached the player (a change of format later can freeze it)."""
import os
import re
import sys

import aslots

# Stream types and registrations of the MPEG-TS program table. H.264, HEVC and MPEG-2 are not here: players and coax's apps
# take them.
VIDEO = {0xEA: "VC-1", 0x33: "VVC", b"VC-1": "VC-1", b"AV01": "AV1", b"VP09": "VP9", b"VVC ": "VVC"}
SOUND = {"dts": "DTS", "latm": "LATM"}
MP4_VIDEO = {b"vc-1": "VC-1", b"av01": "AV1", b"vp09": "VP9", b"vvc1": "VVC", b"vvi1": "VVC"}
MP4_SOUND = {b"dtsc": "DTS", b"dtse": "DTS", b"dtsh": "DTS", b"dtsl": "DTS"}
MP4A = re.compile(rb"esds.{4}\x03[\x80-\xff]{0,3}.{4}\x04[\x80-\xff]{0,3}.(.)", re.S)     # the object type of an mp4a track


def _verdict(video, sounds, plain):
    """video: an unusual codec or "". Sound counts only when there is no ordinary track beside it.
    AV1 stands alone, whatever its sound: converting it is too much work for the computer coax runs on."""
    if video == "AV1":
        return video
    return " and ".join(([video + " video"] if video else []) + ([sounds[0] + " sound"] if sounds and not plain else []))


def _streams(sec):
    j = 12 + ((sec[10] & 15) << 8 | sec[11])
    while j + 5 <= len(sec) - 4:
        n = (sec[j + 3] & 15) << 8 | sec[j + 4]
        yield sec[j], bytes(sec[j + 5:j + 5 + n])
        j += 5 + n


def _ac4(sec):
    """AC-4 by its registration or by DVB's extension descriptor."""
    return any(st == 6 and (desc[k] == 5 and desc[k + 2:k + 6] == b"AC-4" or desc[k] == 0x7F and desc[k + 2:k + 3] == b"\x15")
               for st, desc in _streams(sec) for k in _tags(desc))


def _table(sec):
    video, sounds, plain = "", [], False
    for st, desc in _streams(sec):
        fam = aslots.family(st, desc)
        reg = next((desc[k + 2:k + 6] for k in _tags(desc) if desc[k] == 5), b"")
        if fam in SOUND:
            sounds.append(SOUND[fam])
        elif fam:
            plain = True
        else:
            video = video or VIDEO.get(st) or (VIDEO.get(reg) if st in (6, 0xEA) else "") or ""
    return _verdict(video, sounds, plain)


def _tags(desc):
    k = 0
    while k + 2 <= len(desc):
        yield k
        k += 2 + desc[k + 1]


class Unsupported(ValueError):
    """The stream is in a format coax neither passes on nor converts: it failed."""


class Look:
    """Reads a stream's bytes until it knows. see() gives None (not known yet), "" (ordinary), "AV1" or what is unusual.
    ac4: the program table names an AC-4 track."""

    def __init__(self):
        self.pmt, self.parts, self.said, self.ac4 = None, {}, None, False

    def see(self, data):
        if self.said is None:
            ts = aslots.is_ts(data) if len(data) >= 564 else data[:1] == b"G"
            self.said = self._ts(data[aslots.sync(data) or 0:]) if ts else self._mp4(data)
        return self.said

    def _mp4(self, data):
        head = bytes(data[:65536])
        at = head.find(b"stsd")     # in the init segment, never in a media one
        if at < 0:
            return None
        head = head[at:]
        kinds = [k[0] for k in MP4A.findall(head)]      # DTS can be labeled mp4a too, with its own object type
        sounds = [name for tag, name in MP4_SOUND.items() if tag in head] + ["DTS" for k in kinds if 0xA9 <= k <= 0xAC]
        plain = b"ac-3" in head or b"ec-3" in head or any(not 0xA9 <= k <= 0xAC for k in kinds) or (b"mp4a" in head and not kinds)
        return _verdict(next((name for tag, name in MP4_VIDEO.items() if tag in head), ""), sounds, plain)

    def _ts(self, data):
        for i in range(0, len(data) - 187, 188):
            p = data[i:i + 188]
            pid = (p[1] & 31) << 8 | p[2]
            if p[0] != 0x47 or pid not in (0, self.pmt) or not p[3] & 0x10:
                continue
            o = 5 + p[4] if p[3] & 0x20 else 4
            if o >= 188:
                continue
            if p[1] & 0x40:
                self.parts[pid] = bytes(p[o + 1 + p[o]:])
            elif pid in self.parts:
                self.parts[pid] += bytes(p[o:])
            sec = self.parts.get(pid, b"")
            if len(sec) < 12 or len(sec) < 3 + ((sec[1] & 15) << 8 | sec[2]):
                continue
            sec = sec[:3 + ((sec[1] & 15) << 8 | sec[2])]
            if len(sec) < 12 or aslots._crc(sec):
                del self.parts[pid]     # damaged on the way: the table comes again
                continue
            if pid == 0 and sec[0] == 0:
                self.pmt = next(((sec[k + 2] & 31) << 8 | sec[k + 3] for k in range(8, len(sec) - 7, 4) if sec[k] or sec[k + 1]), None)
            elif pid and sec[0] == 2:
                self.ac4 = _ac4(sec)
                return _table(sec)
        return None


def restart(what, preset, log, procs, av1=(), route=None):
    """This engine again, on the same output, transcoding, from the state it just saved (after a failover that is the backup's).
    procs: its killed ffmpegs. av1: the streams found to be AV1. route: the SOCKS address the stream playing leaves by ("" direct), None for the one it began on."""
    log("this stream has %s, which many players cannot decode; starting again with transcoding" % what)
    for p in procs:
        try:
            p.wait(1)
        except Exception:  # noqa: BLE001 - only so that none stays a zombie
            pass
    env = dict(os.environ, COAX_TRANSCODE=preset, COAX_RESTART="1", COAX_AV1="\n".join(av1))
    for key in ("COAX_ADAPT", "COAX_NEWSTREAM"):
        env.pop(key, None)
    if route is not None:
        env.pop("COAX_PROXY", None)
        if route:
            env["COAX_PROXY"] = route
    os.execve(sys.executable, [sys.executable, "-u"] + sys.argv, env)
