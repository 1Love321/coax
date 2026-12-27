"""The message a viewer sees when a channel has no video: a still picture with silent sound, made by ffmpeg in the format
the player already has (codec, size, frame rate, sound), so a player that set its decoders up for the stream takes it.

The hub sends it in place of the engine's null packets while the engine keeps trying (Session.iter_bytes)."""

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import threading
from http import HTTPStatus

log = logging.getLogger("coax.screen")

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"     # in the image, checked by its build
WRAP = 1 << 33
VIDEO = {"h264": ["libx264", "-preset", "ultrafast"], "hevc": ["libx265", "-preset", "ultrafast", "-x265-params", "log-level=error:bframes=0:pools=2:frame-threads=1"],
         "mpeg2video": ["mpeg2video", "-b:v", "2M"]}
AUDIO = {"aac": "aac", "ac3": "ac3", "eac3": "eac3", "mp2": "mp2", "mp3": "libmp3lame", "dts": "dca", "aac_latm": "aac"}
DEFAULT = {"codec": "h264", "size": "1920x1080", "rate": "30000/1001", "pix": "yuv420p", "audio": [("aac", 48000, 2)]}

# What an engine's log line says of a failure, most telling first. Fixed sentences only: the line can hold an address.
# Only lines about the stream: the engines also log errors of Channels DVR's and coax's own API.
_STREAM = re.compile(r"(?:^|\] )(?:playlist error|playlist stale|stream error|segment \d|feed unreachable|no new video|HTTP \d|"
                     r"stream is DRM|this feed needs|provider is serving|AV1 video is)")
_HTTP = re.compile(r"\bHTTP (?:Error )?([45]\d\d)\b|\b([45]\d\d) (?:Client|Server) Error")
_REASONS = ((3, re.compile(r"DRM-protected|needs a DRM license"), "The stream is DRM-protected and coax cannot play it."),
            (3, re.compile(r"AV1 video is not supported"), "AV1 video is not supported."),
            (3, re.compile(r"offline placeholder", re.I), "The source shows this channel as off the air."),
            (2, re.compile(r"unreachable|timed out|Connection|Max retries"), "The source is not answering."),
            (1, re.compile(r"no new video|playlist stale"), "The source stopped sending video."))


def reason(line):
    """(how telling, sentence) for an engine log line, or None."""
    if not _STREAM.search(line):
        return None
    m = _HTTP.search(line)
    if m:
        code = int(m.group(1) or m.group(2))
        try:
            return 3, "The source answered HTTP %d (%s)." % (code, HTTPStatus(code).phrase)
        except ValueError:
            return 3, "The source answered HTTP %d." % code
    return next(((rank, text) for rank, pattern, text in _REASONS if pattern.search(line)), None)


def last_pts(data):
    """The newest video or audio timestamp in some MPEG-TS bytes, in seconds, or None."""
    i, newest = 0, None
    while i + 188 <= len(data):
        if data[i] != 0x47 or (i + 188 < len(data) and data[i + 188] != 0x47):
            i += 1
            continue
        p = data[i:i + 188]
        i += 188
        if not p[1] & 0x40 or not p[3] & 0x10:
            continue
        o = 4 + (1 + p[4] if p[3] & 0x20 else 0)
        if o + 14 > 188 or p[o:o + 3] != b"\0\0\1" or not (0xC0 <= p[o + 3] <= 0xEF or p[o + 3] in (0xBD, 0xFD)) or not p[o + 7] & 0x80:
            continue
        b = p[o + 9:o + 14]
        pts = (b[0] >> 1 & 7) << 30 | b[1] << 22 | (b[2] >> 1) << 15 | b[3] << 7 | b[4] >> 1
        if newest is None or 0 < (pts - newest) % WRAP < WRAP // 2:
            newest = pts
    return None if newest is None else newest / 90000.0


def format_of(data):
    """The format of a stream from its first bytes; DEFAULT for what cannot be read."""
    fmt = dict(DEFAULT)
    if not data:
        return fmt
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-f", "mpegts", "-show_streams", "-of", "json", "-i", "pipe:0"],
                             input=bytes(data), capture_output=True, timeout=2).stdout
        streams = json.loads(out).get("streams") or []
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log.warning("the format of the stream could not be read: %s", type(exc).__name__)
        return fmt
    videos = [s for s in streams if s.get("codec_type") == "video"]
    video = next((s for s in videos if s.get("width")), videos[0] if videos else None)
    if video:
        fmt["codec"] = video.get("codec_name")
        if video.get("width"):
            fmt["size"] = "%dx%d" % (video["width"], video["height"])
        elif fmt["codec"] == "hevc":
            fmt["codec"] = "hevc of unknown size"   # no keyframe in the sample: it can be 4K, see Screen
        if re.fullmatch(r"[1-9]\d*/[1-9]\d*", video.get("avg_frame_rate") or ""):
            fmt["rate"] = video["avg_frame_rate"]
        if video.get("pix_fmt") in ("yuv420p", "yuv420p10le", "yuv422p"):
            fmt["pix"] = video["pix_fmt"]
    audio = [(s.get("codec_name"), int(s.get("sample_rate") or 0) or 48000, int(s.get("channels") or 2))
             for s in streams if s.get("codec_type") == "audio"]
    if audio:
        fmt["audio"] = [(c, r, n if n in (1, 2, 6) else 2) for c, r, n in audio]
    return fmt


class Screen:
    """The message as an MPEG-TS stream that starts at `start` seconds on the output's clock."""

    def __init__(self, title, text, start, fmt):
        self.dir = tempfile.mkdtemp(prefix="coax-screen-")
        self.rest = b""
        self.proc = None
        self.lock = threading.Lock()    # say() and stop() come from different threads
        try:
            sound = {codec for codec, _rate, _channels in fmt["audio"]}
            # ffmpeg writes all AAC of a file as LATM or none of it.
            if fmt["codec"] not in VIDEO or sound - AUDIO.keys() or sound >= {"aac", "aac_latm"}:
                raise ValueError("no encoder for this stream's format, and another one can freeze the player")
            if fmt["codec"] == "hevc" and int(fmt["size"].split("x")[0]) > 1920:
                raise ValueError("4K HEVC takes too much CPU to make")
            self._write("title", title)
            self.say(text)
            with open(os.path.join(self.dir, "log"), "wb") as errors:
                self.proc = subprocess.Popen(self._command(start, fmt), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                             stderr=errors, bufsize=0)
            self.fd = self.proc.stdout.fileno()
            os.set_blocking(self.fd, False)
        except Exception:
            self.stop()
            raise

    def _write(self, name, text):
        path = os.path.join(self.dir, name)
        with open(path + ".tmp", "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(path + ".tmp", path)     # ffmpeg reads it again for each picture

    def say(self, text):
        with self.lock:
            if os.path.isdir(self.dir):
                self._write("text", "\n\n".join(textwrap.fill(part, 52) for part in text.split("\n")))

    def _command(self, start, fmt):
        draw = "drawtext=fontfile=%s:expansion=none:textfile=%s:reload=1:fontcolor=%s:fontsize=h/%d:line_spacing=%d:x=w/12:y=%s"
        gap = int(fmt["size"].split("x")[1]) // 90
        look = ",".join((draw % (FONT, os.path.join(self.dir, "title"), "white", 14, gap, "h/4"),
                         draw % (FONT, os.path.join(self.dir, "text"), "0xc8d0dc", 24, gap, "h/4+h/8"), "format=" + fmt["pix"]))
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-re", "-f", "lavfi", "-i", "color=c=0x10151d:s=%s:r=%s" % (fmt["size"], fmt["rate"])]
        maps = ["-map", "0:v"]
        for i, (codec, rate, channels) in enumerate(fmt["audio"]):
            layout = {1: "mono", 2: "stereo", 6: "5.1"}[channels]
            cmd += ["-re", "-f", "lavfi", "-i", "anullsrc=r=%d:cl=%s" % (rate, layout)]
            maps += ["-map", "%d:a" % (i + 1), "-c:a:%d" % i, AUDIO[codec], "-b:a:%d" % i, "768k" if codec == "dts" else "192k"]
        num, den = map(int, fmt["rate"].split("/"))
        return cmd + maps + ["-vf", look, "-c:v"] + VIDEO[fmt["codec"]] + [
            "-threads", "2", "-bf", "0", "-g", str(max(1, round(num / den))), "-output_ts_offset", "%.3f" % start,
            "-muxdelay", "0", "-muxpreload", "0", "-flush_packets", "1", "-strict", "-2",      # ffmpeg calls its DTS encoder experimental
            "-mpegts_flags", "+latm" if any(codec == "aac_latm" for codec, _rate, _channels in fmt["audio"]) else "0",
            "-f", "mpegts", "pipe:1"]

    def read(self):
        """What it has sent since, in whole packets; None once it has ended."""
        try:
            data = os.read(self.fd, 65536)
        except BlockingIOError:
            return b""
        if not data:
            try:
                with open(os.path.join(self.dir, "log"), encoding="utf-8", errors="replace") as errors:
                    log.warning("the message's ffmpeg ended: %s", errors.read(300).strip().replace("\n", "; "))
            except OSError:
                pass            # stopped by the hub, which removed the files
            return None
        data = self.rest + data
        cut = len(data) - len(data) % 188
        self.rest = data[cut:]
        return data[:cut]

    def stop(self):
        """Stops ffmpeg and removes the files. Leaves the pipe to whoever reads it."""
        if self.proc is not None:
            self.proc.kill()
            self.proc.wait()
        with self.lock:
            shutil.rmtree(self.dir, ignore_errors=True)
