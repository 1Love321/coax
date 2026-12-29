"""Probe a stream's format before a Switch with transcoding off: would the switch break the player?

With transcoding off the provider's stream reaches Channels DVR untouched, and a player sets its decoders up
for the first stream it receives. Another stream with a different video codec, resolution, frame rate or audio
format freezes the picture on the switch until the channel is retuned. Switch probes the other stream first (one
HLS segment, or a few seconds of MPEG-TS, described by the engines' own fmtprobe) and compares it with the
stream playing now."""

import re
import shutil
import time
import urllib.parse

from app import USER_AGENT

SAMPLE_TIMEOUT = (3, 4)         # connect, read while a sample is fetched (as the engines' backup probe)
SAMPLE_BYTES = 2 * 1024 * 1024
SAMPLE_SECONDS = 7.0            # the whole sample, start to finish: the Switch button is waiting for it
PLAYLIST_MAX_BYTES = 1024 * 1024
CHECK_SECONDS = 10.0            # delivers(), ffprobe included
CHECK_FETCH = 6.0               # of them, for the downloads: a read begun before this can outlast it by its timeout
WHOLE_BYTES = 32 * 1024 * 1024  # an encrypted segment has to arrive whole
_HSX = re.compile(r"(/live/[^/?]+/[^/?]+/[0-9]+)(?:\.ts)?(?=$|\?)")


class ProbeError(Exception):
    """The stream's format could not be read (no answer, HTTP error, no video or audio in the sample)."""


def _ffmpeg():
    return shutil.which("ffmpeg") or "/usr/local/bin/ffmpeg"


def _short(exc):
    # whole, never cut: a requests error carries the address, and the hub can only mask a login it sees complete
    return str(exc) or type(exc).__name__


def _get(session, url, proxies, deadline, limit, whole=False, span=None):
    """(first bytes, final URL) of one address, up to limit bytes or the deadline.

    read1 hands back what has arrived instead of waiting for a whole chunk, so a source that trickles a few bytes
    a second cannot hold the probe past its deadline (a read timeout only bounds one silent read). The bytes are
    asked for and taken as sent: decoding a compressed answer makes read1 read again until it has decoded bytes,
    which a trickled gzip header never gives. An older urllib3 without read1 falls back to a plain read, which
    blocks at most one read timeout at a time. whole: a ProbeError unless all of it arrived.
    span: (length, offset) of the part of the file to ask for."""
    left = max(deadline - time.monotonic(), 0.5)
    timeout = (min(SAMPLE_TIMEOUT[0], left), min(SAMPLE_TIMEOUT[1], left))
    headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
    if span:
        headers["Range"] = "bytes=%d-%d" % (span[1], span[1] + span[0] - 1)
    resp = session.get(url, timeout=timeout, stream=True, proxies=proxies, headers=headers)
    try:
        if resp.status_code not in ((200, 206) if span else (200,)):
            raise ProbeError("HTTP %d" % resp.status_code)
        raw = getattr(resp, "raw", None)
        read1 = getattr(raw, "read1", None)
        data, ended = bytearray(), False
        while len(data) < limit and time.monotonic() < deadline:
            chunk = read1(64 * 1024, decode_content=False) if read1 else raw.read(64 * 1024, decode_content=False)
            if not chunk:
                ended = True
                break
            data += chunk
        if whole and (not ended or len(data) < int((getattr(resp, "headers", None) or {}).get("Content-Length") or 0)):
            raise ProbeError("its segment did not arrive whole")
        return bytes(data), resp.url
    finally:
        resp.close()


def _variant(text):
    """(bandwidth, URI) of the highest-bandwidth variant in a master playlist, as hlsloop plays it."""
    variants, bandwidth = [], None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXT-X-STREAM-INF"):
            m = re.search(r"[:,]BANDWIDTH=(\d+)", line)
            bandwidth = int(m.group(1)) if m else 0
        elif line and not line.startswith("#") and bandwidth is not None:
            variants.append((bandwidth, line))
            bandwidth = None
    return max(variants, key=lambda v: v[0]) if variants else None


def _segments(text, final):
    """[(duration, absolute URL)] of a media playlist."""
    segments, duration = [], None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF:"):
            try:
                duration = float(line[8:].split(",")[0])
            except ValueError:
                duration = None
        elif line and not line.startswith("#") and duration:
            segments.append((duration, urllib.parse.urljoin(final, line)))
            duration = None
    return segments


def _hls(session, url, proxies, deadline):
    """(bytes of one segment, its duration) of an HLS stream; a provider with no HLS form answers with the
    stream itself, which is read as MPEG-TS."""
    u = _HSX.sub(r"\1.m3u8", url or "", count=1)
    text, final, body = _playlist(session, u, proxies, deadline)
    if text is None:
        return body, 0.0
    segments = _segments(text, final)
    if not segments:
        raise ProbeError("its playlist has no segments yet")
    # The newest segment can still be growing at the CDN (as the engines' own probes take one back from it).
    dur, seg = segments[-2] if len(segments) > 1 else segments[-1]
    data, _ = _get(session, seg, proxies, deadline, SAMPLE_BYTES)
    return data, dur


def _playlist(session, url, proxies, deadline):
    """(playlist text, final URL, body) after one master-playlist hop to its highest-bandwidth variant (as
    hlsloop plays it); text is None when the address answers with video instead of a playlist."""
    final = url
    for _ in range(2):
        body, final = _get(session, url, proxies, deadline, PLAYLIST_MAX_BYTES)
        text = body.decode("utf-8", "replace")
        if not text.lstrip("\ufeff \r\n\t").startswith("#EXTM3U"):
            return None, final, body
        if "#EXT-X-STREAM-INF" not in text:
            return text, final, body
        variant = _variant(text)
        if variant is None:
            raise ProbeError("its master playlist lists no variants")
        url = urllib.parse.urljoin(final, variant[1])
    raise ProbeError("its playlist nests more than one master playlist")


def describe(fmt, url, socks=""):
    """{"video": ..., "audio": ...} of the stream at `url`, read from one sample fetched through `socks`
    ("" = direct). Raises ProbeError when no sample can be read or it holds no video or audio."""
    import requests

    from app import egress as egressmod
    from app.engine import fmtprobe

    deadline = time.monotonic() + SAMPLE_SECONDS
    session = requests.Session()
    proxies = egressmod.proxies_of(socks) or {"http": None, "https": None, "all": None}
    try:
        if str(fmt or "").lower() == "ts":
            data, _ = _get(session, url, proxies, deadline, SAMPLE_BYTES)
            dur = 0.0
        else:
            data, dur = _hls(session, url, proxies, deadline)
    except ProbeError:
        raise
    except Exception as exc:  # noqa: BLE001 - any failed fetch is the probe's answer
        raise ProbeError(_short(exc)) from None
    finally:
        session.close()
    if not data:
        raise ProbeError("it sent no data")
    try:
        out = fmtprobe.describe(_ffmpeg(), data, dur or 0.0, timeout=max(deadline - time.monotonic(), 0.5))
    except Exception as exc:  # noqa: BLE001 - a sample ffprobe cannot read is the probe's answer
        raise ProbeError("its sample could not be read (%s)" % _short(exc)) from None
    if not out.get("video") and not out.get("audio"):
        raise ProbeError("its sample had no video or audio")
    return out


def _live(url):
    """The MPEG-TS engine's own test (tsloop.py): a redirect to black.* is the offline placeholder."""
    if url.rsplit("/", 1)[-1].lower().startswith("black."):
        raise ProbeError("it shows an offline placeholder")


def _drm(key):
    """hlsloop's drm(): a key other than AES-128 in the plain (identity) format needs a license."""
    return bool(key) and (key[0] != "AES-128" or key[1] not in ("", "identity"))


def _keyed(text, final):
    """[(init URL or None, segment URL, (key method, key format, key URL, IV) or None, (length, offset) or None)] of a
    media playlist, each key chosen as hlsloop chooses it: of adjacent key lines of different formats, a plain AES-128
    one beats a DRM one. IV is the 16 bytes."""
    out = []
    key = init = span = None
    after_key = segment = False
    seq = 0
    ends = {}       # {segment URL: where its last part ended}
    for line in text.splitlines():
        line = line.strip()
        adjacent, after_key = after_key, line.startswith("#EXT-X-KEY:")
        attrs = {k: v.strip('"') for k, v in re.findall(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)', line.partition(":")[2])}
        if after_key:
            new = None if attrs.get("METHOD", "NONE") == "NONE" else (
                attrs["METHOD"], attrs.get("KEYFORMAT", "").lower(), urllib.parse.urljoin(final, attrs.get("URI", "")),
                attrs.get("IV"))
            if not (adjacent and key and new and (key[1] or "identity") != (new[1] or "identity")
                    and not _drm(key) and _drm(new)):
                key = new
        elif line.startswith("#EXT-X-MAP:") and attrs.get("URI"):
            init = urllib.parse.urljoin(final, attrs["URI"])
        elif line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            seq = int(line.partition(":")[2])
        elif line.startswith("#EXT-X-BYTERANGE:"):
            span = line.partition(":")[2]
        elif line.startswith("#EXTINF:"):
            segment = True
        elif segment and line and not line.startswith("#"):
            iv = int(key[3], 16) if key and key[3] else seq    # without one, the segment's number
            url = urllib.parse.urljoin(final, line)
            if span:
                size, _, at = span.partition("@")
                span = (int(size), int(at) if at else ends.get(url, 0))
                ends[url] = sum(span)
            out.append((init, url, key and (*key[:3], iv.to_bytes(16, "big")), span))
            seq, span = seq + 1, None
            segment = False
    return out


def delivers(fmt, url, socks=""):
    """True if the stream at `url` sends video now, within CHECK_SECONDS; else a ProbeError. For a switch coax makes
    by itself, so stricter than describe() (which the Switch button uses, and which stays as it was): an offline
    placeholder fails, a picture size must be read (a program table alone names a codec), and fMP4 and AES-128 HLS
    are understood (its key is fetched and its segment decrypted, as the engine does)."""
    import requests

    from app import egress as egressmod
    from app.engine import fmtprobe

    start = time.monotonic()
    fetch = start + CHECK_FETCH
    session = requests.Session()
    proxies = egressmod.proxies_of(socks) or {"http": None, "https": None, "all": None}
    try:
        if str(fmt or "").lower() == "ts":
            data, final = _get(session, url, proxies, fetch, SAMPLE_BYTES)
            _live(final)
        else:
            u = _HSX.sub(r"\1.m3u8", url or "", count=1)
            while True:
                text, final, _ = _playlist(session, u, proxies, fetch)
                if text is None:        # hlsloop reads only playlists: nothing hands a raw stream to the TS engine
                    _live(final)
                    raise ProbeError("its address is not a playlist")
                if "#EXT-X-ENDLIST" in text:
                    raise ProbeError("it shows an offline placeholder")
                segments = _keyed(text, final)
                if segments:
                    break
                if time.monotonic() + 1 >= fetch:
                    raise ProbeError("its playlist has no segments yet")
                time.sleep(1)           # a bridge answers an empty playlist while its tune starts
            # As the engine judges it: most of the playlist, so that a clear ad does not hide a DRM channel.
            if 2 * sum(_drm(k) for _, _, k, _ in segments) > len(segments):
                raise ProbeError("it needs a DRM license")
            init, segment, key, span = [s for s in segments if not _drm(s[2])][-1]
            if key:
                secret, _ = _get(session, key[2], proxies, fetch, 64, whole=True)
                data, _ = _get(session, segment, proxies, fetch, WHOLE_BYTES, whole=True, span=span)
                if not data or len(data) % 16 or len(secret) != 16:     # AES-CBC comes in whole blocks
                    raise ProbeError("its encrypted segment or key is not one")
                from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
                aes = Cipher(algorithms.AES(secret), modes.CBC(key[3])).decryptor()
                data = (aes.update(data) + aes.finalize())[:SAMPLE_BYTES]
            else:
                data, _ = _get(session, segment, proxies, fetch, SAMPLE_BYTES, span=span)
            if init:
                # The init segment alone states the picture size: the segment has to hold media itself.
                if b"moof" not in data or b"mdat" not in data:
                    raise ProbeError("its segment has no media")
                if init != segment or span:
                    data = _get(session, init, proxies, fetch, SAMPLE_BYTES)[0] + data
    except ProbeError:
        raise
    except Exception as exc:  # noqa: BLE001 - any failed fetch is the check's answer
        raise ProbeError(_short(exc)) from None
    finally:
        session.close()
    if not data:
        raise ProbeError("it sent no data")
    try:
        out = fmtprobe.describe(_ffmpeg(), data, 0.0, timeout=max(start + CHECK_SECONDS - time.monotonic(), 0.5))
    except Exception as exc:  # noqa: BLE001 - a sample ffprobe cannot read is the check's answer
        raise ProbeError("its sample could not be read (%s)" % _short(exc)) from None
    if not re.search(r"\d+x\d+", str(out.get("video") or "")):
        raise ProbeError("its sample had no picture")
    return True


def parts(fmt):
    """The decoder-relevant parts of a described format (codec, resolution, frame rate, audio format), without
    bitrates, which vary from second to second and from segment to segment."""
    out = {}
    for kind in ("video", "audio"):
        text = str((fmt or {}).get(kind) or "")
        out[kind] = tuple(p.strip() for p in text.split(" · ")
                          if p.strip() and not p.strip().endswith((" Mbps", " kbps")))
    return out


def _field(part):
    """Which field of fmtprobe.summarize this is."""
    if part.endswith(" fps"):
        return "fps"
    if " kHz " in part:
        return "rate"
    return "size" if re.fullmatch(r"\d+x\d+", part) else "codec"


def same(a, b):
    """True if a player set up for `a` can play `b` without a retune.

    A sample can describe fewer fields than the stream playing: a short one often lists the audio codec and no rate
    or layout, and `fmtprobe.summarize` leaves out what it could not read. Those fields are unknown, not different,
    so they are taken as agreeing and only what both describe is compared, each field with the other's of its kind:
    a frame rate read without a size is not a size. A stream with no video (or no audio) at all is a difference: the
    player would lose the picture (or the sound)."""
    pa, pb = parts(a), parts(b)
    for kind in ("video", "audio"):
        mine, other = pa[kind], pb[kind]
        if bool(mine) != bool(other):
            return False
        mine, other = ({_field(p): p for p in ps} for ps in (mine, other))
        if any(mine[k] != other[k] for k in mine.keys() & other.keys()):
            return False
    return True


def text(fmt):
    """One line for a message: the described format without bitrates ("H.264 · 1920x1080 · 59.94 fps, AAC-LC ...")."""
    p = parts(fmt)
    return ", ".join(" · ".join(p[k]) for k in ("video", "audio") if p[k]) or "an unknown format"
