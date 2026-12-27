"""Formats many players cannot decode, found in a stream's first bytes: with Transcode off the engine then starts again as
a transcoding one, before anything has reached the player (a change of format later can freeze it)."""
import os
import sys

import aslots

# Stream types and registrations of the MPEG-TS program table. H.264, HEVC and MPEG-2 are not here: players and coax's apps
# take them.
VIDEO = {0xEA: "VC-1", 0x33: "VVC", b"VC-1": "VC-1", b"AV01": "AV1", b"VP09": "VP9", b"VVC ": "VVC"}
SOUND = {"dts": "DTS", "latm": "LATM"}
MP4_VIDEO = {b"vc-1": "VC-1", b"av01": "AV1", b"vp09": "VP9", b"vvc1": "VVC", b"vvi1": "VVC"}
MP4_SOUND = {b"dtsc": "DTS", b"dtse": "DTS", b"dtsh": "DTS", b"dtsl": "DTS"}
MP4_PLAIN = (b"mp4a", b"ac-3", b"ec-3")


def _verdict(video, sounds, plain):
    """video: an unusual codec or "". Sound counts only when there is no ordinary track beside it."""
    return " and ".join(([video + " video"] if video else []) + ([sounds[0] + " sound"] if sounds and not plain else []))


def _table(sec):
    video, sounds, plain = "", [], False
    j = 12 + ((sec[10] & 15) << 8 | sec[11])
    while j + 5 <= len(sec) - 4:
        st, n = sec[j], (sec[j + 3] & 15) << 8 | sec[j + 4]
        desc = bytes(sec[j + 5:j + 5 + n])
        fam = aslots.family(st, desc)
        reg = next((desc[k + 2:k + 6] for k in _tags(desc) if desc[k] == 5), b"")
        if fam in SOUND:
            sounds.append(SOUND[fam])
        elif fam:
            plain = True
        else:
            video = video or VIDEO.get(st) or (VIDEO.get(reg) if st in (6, 0xEA) else "") or ""
        j += 5 + n
    return _verdict(video, sounds, plain)


def _tags(desc):
    k = 0
    while k + 2 <= len(desc):
        yield k
        k += 2 + desc[k + 1]


class Look:
    """Reads a stream's bytes until it knows. see() gives None (not known yet), "" (ordinary) or what is unusual."""

    def __init__(self):
        self.pmt, self.parts, self.said = None, {}, None

    def see(self, data):
        if self.said is None:
            ts = aslots.is_ts(data) if len(data) >= 564 else data[:1] == b"G"
            self.said = self._ts(data[aslots.sync(data) or 0:]) if ts else self._mp4(data)
        return self.said

    def _mp4(self, data):
        head = bytes(data[:65536])
        at = head.find(b"stsd")
        if at < 0:
            return ""
        return _verdict(next((name for tag, name in MP4_VIDEO.items() if tag in head[at:]), ""),
                        [name for tag, name in MP4_SOUND.items() if tag in head[at:]], any(tag in head[at:] for tag in MP4_PLAIN))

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
            if pid == 0 and sec[0] == 0:
                self.pmt = next(((sec[k + 2] & 31) << 8 | sec[k + 3] for k in range(8, len(sec) - 7, 4) if sec[k] or sec[k + 1]), None)
            elif pid and sec[0] == 2:
                return _table(sec)
        return None


def restart(what, preset, log):
    """This engine again, on the same output, transcoding. Its connections and ffmpeg's input close with it."""
    log("this stream has %s, which many players cannot decode; starting again with transcoding" % what)
    env = dict(os.environ, COAX_TRANSCODE=preset)
    env.pop("COAX_ADAPT", None)
    os.execve(sys.executable, [sys.executable, "-u"] + sys.argv, env)
