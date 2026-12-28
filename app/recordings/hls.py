"""HLS playlists of protected channels: what a source playlist lists, and coax's own playlist for one key system.
Nothing here reads or writes anything, and no segment is decrypted."""
import contextlib
import re
from datetime import datetime, timezone
from urllib.parse import urljoin

FAIRPLAY = "fairplay"
WIDEVINE = "widevine"
KEYFORMATS = {"com.apple.streamingkeydelivery": FAIRPLAY,
              "urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed": WIDEVINE}

_ATTR = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')
_NO_KEY = "#EXT-X-KEY:METHOD=NONE"
_TIME = "#EXT-X-PROGRAM-DATE-TIME:"


def _attrs(line: str) -> dict:
    return {name: value.strip('"') for name, value in _ATTR.findall(line.partition(":")[2])}


def _lines(text: str) -> list:
    return [line.strip() for line in text.splitlines() if line.strip()]


def tracks(master_text: str, base: str) -> list:
    """The video variants and audio renditions of a master playlist. A media playlist is its own one video track."""
    found, count, variant = [], {"video": 0, "audio": 0}, None

    def add(kind, line, url):
        found.append({"id": "%s%d" % (kind[0], count[kind]), "kind": kind, "line": line,
                      "url": urljoin(base, url) if url else ""})
        count[kind] += 1

    lines = _lines(master_text)
    for line in lines:
        if line.startswith("#EXT-X-STREAM-INF:"):
            variant = line
        elif line.startswith("#EXT-X-MEDIA:"):
            attrs = _attrs(line)
            if attrs.get("TYPE") == "AUDIO":
                # No URI means the sound is inside the video segments; the group still has to be defined.
                add("audio", re.sub(r',URI="[^"]*"|URI="[^"]*",', "", line), attrs.get("URI", ""))
        elif variant and not line.startswith("#"):
            add("video", variant, line)
            variant = None
    if not found and any(line.startswith("#EXTINF:") for line in lines):
        add("video", "", base)
    return found


def segments(media_text: str, base: str) -> list:
    """The segments of a media playlist, each with the key lines and init segment in force for it, and "at", when it
    starts, once the source has said so."""
    found, keys, init, duration, discontinuity, at = [], {}, "", None, False, None
    for line in _lines(media_text):
        if line.startswith("#EXT-X-KEY:"):
            # A key line replaces only the one of its own KEYFORMAT; METHOD=NONE ends them all. So does a change
            # between whole-segment AES-128 and the rest, which cannot be one key for one segment.
            attrs = _attrs(line)
            aes = attrs.get("METHOD") == "AES-128"
            if attrs.get("METHOD") == "NONE" or None in keys or any(
                    (_attrs(held).get("METHOD") == "AES-128") != aes for held in keys.values()):
                keys = {}
            keys[None if attrs.get("METHOD") == "NONE" else attrs.get("KEYFORMAT", "identity")] = line
        elif line.startswith("#EXT-X-BYTERANGE:") or (line.startswith("#EXT-X-MAP:") and "BYTERANGE" in _attrs(line)):
            # Reading the whole file for each range would record the wrong bytes.
            raise ValueError("byte-range playlists are not supported")
        elif line.startswith("#EXT-X-MAP:"):
            uri = _attrs(line).get("URI")
            if not uri:
                raise ValueError("EXT-X-MAP has no URI")
            init = urljoin(base, uri)
        elif line.startswith("#EXTINF:"):
            duration = float(line[len("#EXTINF:"):].split(",")[0])
        elif line == "#EXT-X-DISCONTINUITY":
            discontinuity = True
        elif line.startswith(_TIME):
            with contextlib.suppress(ValueError, OverflowError):   # one that cannot be read is as good as none
                time = datetime.fromisoformat(line[len(_TIME):].strip())
                at = (time if time.tzinfo else time.replace(tzinfo=timezone.utc)).timestamp()
        elif not line.startswith("#") and duration is not None:
            found.append({"url": urljoin(base, line), "duration": duration, "keys": tuple(keys.values()), "map": init,
                          "discontinuity": discontinuity, **({} if at is None else {"at": at})})
            at = None if at is None else at + duration
            duration, discontinuity = None, False
    return found


def _system(line: str):
    return KEYFORMATS.get(_attrs(line).get("KEYFORMAT"))


def systems(keys: tuple, fmp4: bool) -> set:
    """The key systems that can play segments under these key lines."""
    found = {_system(line) for line in keys} - {None}
    # Widevine cannot play MPEG-TS SAMPLE-AES.
    return found if fmp4 else found - {WIDEVINE}


def protected(keys: tuple) -> bool:
    return any(_attrs(line).get("METHOD") != "NONE" for line in keys)


# What a recording is a copy for -> the key systems every protected segment of it plays with.
COPIES = {"shared": {FAIRPLAY, WIDEVINE}, FAIRPLAY: {FAIRPLAY}, WIDEVINE: {WIDEVINE}}


def plays(keys: tuple, fmp4: bool, copy: str) -> bool:
    """Whether segments under these key lines are clear, or play with every key system of this copy."""
    return not protected(keys) or systems(keys, fmp4) >= COPIES[copy]


def key_ids(init: bytes) -> list:
    """The default key id of an fMP4 init segment, from its tenc box."""
    at = init.find(b"tenc")
    kid = init[at + 12:at + 28]
    return [kid.hex()] if at >= 0 and len(kid) == 16 else []


def _without_groups(line: str) -> str:
    """A variant line without the subtitle and caption groups, which coax's master does not carry."""
    head, _, attrs = line.partition(":")
    return head + ":" + ",".join("%s=%s" % (name, value) for name, value in _ATTR.findall(attrs)
                                 if name not in ("SUBTITLES", "CLOSED-CAPTIONS") or not value.startswith('"'))


def master(track_rows: list, address) -> str:
    out = ["#EXTM3U", "#EXT-X-VERSION:6"]
    for track in track_rows:
        url = address(track["id"] + ".m3u8")
        if track.get("url") == "":
            out.append(track["line"])
        elif track["kind"] == "audio":
            out.append('%s,URI="%s"' % (track["line"], url))
        else:
            # A source with no master has no line, and a master needs one.
            out += [_without_groups(track["line"] or "#EXT-X-STREAM-INF:BANDWIDTH=1"), url]
    return "\n".join(out) + "\n"


def target(media_text: str) -> int:
    """A media playlist's EXT-X-TARGETDURATION, 0 when it states none."""
    found = re.search(r"^#EXT-X-TARGETDURATION:\s*(\d+)", media_text, re.MULTILINE)
    return int(found.group(1)) if found else 0


def media(rows: list, system: str, ended: bool, address, target: int = 0, timed: bool = False) -> str:
    """timed: say when the first segment starts. Tracks can start a segment apart, and players line them up by it. Only
    when every track has it: Kodi waited for good where just one did (see renditions.TAGS)."""
    # target is the source's own, which may not change while a player reloads the playlist.
    out = ["#EXTM3U", "#EXT-X-VERSION:6",
           "#EXT-X-TARGETDURATION:%d" % max([target or 1] + [int(row["duration"] + 0.5) for row in rows]),
           "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:EVENT"]
    if timed and rows:
        out.append(_TIME + datetime.fromtimestamp(rows[0]["at"], timezone.utc).isoformat(timespec="milliseconds"))
    keys, init = [], ""
    for row in rows:
        if row["discontinuity"]:
            out.append("#EXT-X-DISCONTINUITY")
        wanted = [line for line in row["keys"] if _system(line) == system]
        if not wanted and protected(row["keys"]):
            raise ValueError("part of this recording has no %s key" % system)
        if wanted != keys:
            # Clear segments after protected ones must say so, or the last key stays in force.
            out += wanted or [_NO_KEY]
            keys = wanted
        if row["map"] and row["map"] != init:
            init = row["map"]
            out.append('#EXT-X-MAP:URI="%s"' % address(init))
        out += ["#EXTINF:%.3f," % row["duration"], address(row["file"])]
    if ended:
        out.append("#EXT-X-ENDLIST")
    return "\n".join(out) + "\n"
