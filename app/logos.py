"""Channel logos kept on disk, so a page or an app loads them from coax and not one by one from wherever each is.

A logo is fetched once into <data>/cache/logos (the file is named by the hash of its address) and fetched again when
it is a week old; the old one stays when that fails. A channel without a logo of its own has its Gracenote
station's (of). The logo of a channel that can be rewound has a mark in its corner (badged): the picture is made
once by ffmpeg and kept beside the logo, and its address differs, so an app that kept the plain one asks again.
Only an address coax knows as a logo is ever fetched: a channel's
(its own or its station's), or one coax itself gave out (link, note). A copy that could not be renewed counts as
renewed, so the daily cleanup, which removes files not renewed for 30 days, takes only those nobody asks for.
"""

import hashlib
import logging
import os
import subprocess
import threading
import time
import urllib.parse
import weakref

from app import USER_AGENT
from app import guide

log = logging.getLogger("coax.logos")

MAX = 2 * 1024 * 1024
RENEW = 7 * 24 * 3600
RETRY = 600            # a logo that did not come is not asked for again this long: dead logo hosts are common
# By its first bytes, never by what the host says it is (many say octet-stream). Never SVG: it can carry script.
_KINDS = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF8", "image/gif"))
# ffmpeg reads a logo as the kind its first bytes say, never as whatever else it could take the file for.
_READ_AS = {"image/png": "png_pipe", "image/jpeg": "jpeg_pipe", "image/gif": "gif", "image/webp": "webp_pipe"}

BADGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "rewind-badge.png")   # scripts/make_rewind_badge.py
# The logo fitted into a frame of its own, the mark in the frame's corner: a wide, short logo has no corner to spare.
_BADGED = ("[0:v]scale=360:270:force_original_aspect_ratio=decrease:flags=lanczos,format=rgba,"
           "pad=360:270:(ow-iw)/2:(oh-ih)/2:color=black@0[logo];[1:v]scale=80:80:flags=lanczos,format=rgba[mark];"
           "[logo][mark]overlay=W-w:0:format=auto")

_lock = threading.Lock()
_downloads = weakref.WeakValueDictionary()   # one lock per URL while requests for it are in flight
_renewing = set()       # at most four background renewals, one per address
_marking = threading.Lock()   # one ffmpeg at a time: a list of marked logos asks for them all at once, and /logo is open
_given = {}         # addresses link() gave out (a game channel's logo is in no config)
_failed = {}           # address -> when it may be asked for again


def _kind(body):
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "image/webp"
    return next((kind for magic, kind in _KINDS if body.startswith(magic)), "")


def _path(url):
    return os.path.join(guide.cache_dir(), "logos", hashlib.sha256(url.encode("utf-8", "replace")).hexdigest())


def link(base, url, rewind=False):
    """coax's own address for a logo, "" for none. `rewind`: of a channel that can be rewound, with the mark on it."""
    if not url:
        return ""
    note(url)
    return "%s/logo?u=%s%s" % (base.rstrip("/"), urllib.parse.quote(url, safe=""), "&b=rewind" if rewind else "")


def _marked_copy(path):
    """The bytes of the logo kept at `path` with the rewind mark on it, None when it cannot be made."""
    out = path + "-rewind"
    try:
        if os.path.getmtime(out) >= os.path.getmtime(path):     # made from this copy of the logo
            with open(out, "rb") as f:
                return f.read()
    except OSError:
        pass


def badged(path):
    copy = _marked_copy(path)
    if copy:
        return copy
    if not _marking.acquire(timeout=1):   # a busy encoder leaves the plain copy available
        return None
    try:
        return _marked_copy(path) or _badged(path, path + "-rewind")
    finally:
        _marking.release()


def _badged(path, out):
    with _lock:
        if _failed.get(out, 0) > time.time():   # a picture ffmpeg could not read is not tried at every request
            return None
    tmp = "%s.%d.tmp" % (out, threading.get_ident())
    try:
        with open(path, "rb") as f:
            original = os.fstat(f.fileno())
            kind = _READ_AS[_kind(f.read(12))]
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", kind, "-i", path, "-i", BADGE, "-filter_complex", _BADGED,
                        "-frames:v", "1", "-f", "image2", "-c:v", "png", tmp],
                       check=True, timeout=20, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if not os.path.samestat(original, os.stat(path)):    # renewed while ffmpeg worked
            os.remove(tmp)
            return None
        os.utime(tmp, ns=(original.st_atime_ns, original.st_mtime_ns))
        os.replace(tmp, out)
        with open(out, "rb") as f:
            return f.read()
    except (OSError, KeyError, subprocess.SubprocessError) as exc:
        try:
            os.remove(tmp)
        except OSError:
            pass
        log.warning("could not put the rewind mark on a logo: %s",
                    (getattr(exc, "stderr", b"") or b"").decode("utf-8", "replace").strip()[-200:] or exc)
        with _lock:
            _failed[out] = time.time() + RETRY
        return None


def note(url):
    """`url`, now known as a logo: one that is in no config (a Channels DVR channel's on the Guide page)."""
    if url:
        with _lock:
            _given.pop(url, None)
            _given[url] = time.monotonic() + RENEW
            if len(_given) > 16384:
                del _given[next(iter(_given))]
    return url


def of(cfg, ch):
    """A channel's logo: its own, else its Gracenote station's from the index on disk ("" for none)."""
    if ch.get("logo"):
        return ch["logo"]
    g = ch.get("guide") if isinstance(ch.get("guide"), dict) else {}
    if g.get("mode") != "gracenote" or not g.get("station_id"):
        return ""
    from app.guide import gracenote
    matcher = gracenote.cached_matcher(gracenote.regions_of(cfg))
    url = ((matcher.by_id.get(str(g["station_id"])) if matcher else None) or {}).get("logo") or ""
    return url


def known(cfg, url):
    """True for an address coax knows as a logo: the only kind it fetches, or sends a player on to."""
    from app.guide import xmltv
    if not url or xmltv._icon_url(url) != url:
        return False
    with _lock:
        if _given.get(url, 0) > time.monotonic():
            return True
    # Asked again here, so an address given out before a restart is still known after it.
    return any(xmltv._icon_url(of(cfg, ch)) == url for ch in cfg.get("channels") or [])


def _fetch(url):
    import requests
    import urllib3
    body, end = bytearray(), time.monotonic() + 15    # the whole image: the 5 s only bounds one read
    try:
        with requests.get(url, allow_redirects=False, timeout=5, stream=True, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}) as resp:
            if resp.status_code != 200:
                return None
            # read1 yields after one socket read, even when a slow host never fills a chunk.
            read = getattr(resp.raw, "read1", None)
            chunks = iter(lambda: read(65536, decode_content=True), b"") if read else resp.iter_content(1024)
            for chunk in chunks:
                body += chunk
                if len(body) > MAX or time.monotonic() > end:
                    return None
    except (requests.RequestException, urllib3.exceptions.HTTPError, ValueError):
        return None
    return bytes(body) if _kind(body) else None


def get(cfg, url, now=None, rewind=False):
    """(content type, bytes, cache seconds) of a logo, None when there is none to give. `rewind`: with the mark, the plain logo when
    that cannot be made."""
    if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
        return None
    now = time.time() if now is None else now
    path = _path(url)
    body, age = _read(path, now)
    if not body:
        with _lock:
            gate = _downloads.setdefault(url, threading.Lock())
        with gate:
            body, age = _read(path, now)
            if not body and known(cfg, url):
                body, saved = _download(url, path, now)
                if body and not saved:
                    return _kind(body), body, RETRY
    elif age >= RENEW and known(cfg, url):
        _renew(url, path, now)
    if not body:
        return None
    ttl = RETRY if age >= RENEW else RENEW
    if rewind:
        marked = badged(path)
        if marked:
            return "image/png", marked, ttl
        ttl = RETRY
    return _kind(body), body, ttl


def _read(path, now):
    try:
        with open(path, "rb") as f:
            body = f.read()
            age = now - os.fstat(f.fileno()).st_mtime
        return (body, age) if _kind(body) else (None, 0)
    except OSError:
        return None, 0


def _renew(url, path, now):
    """Give the caller the old copy immediately. Busy workers leave the next request to try again."""
    with _lock:
        if url in _renewing or len(_renewing) >= 4 or _failed.get(url, 0) > now:
            return
        _renewing.add(url)

    def run():
        try:
            _download(url, path, now)
        finally:
            with _lock:
                _renewing.discard(url)

    try:
        threading.Thread(target=run, daemon=True, name="logo-renew").start()
    except RuntimeError:
        with _lock:
            _renewing.discard(url)


def _download(url, path, now):
    with _lock:
        if _failed.get(url, 0) > now:
            return None, False
    fresh = _fetch(url)
    if fresh:
        tmp = "%s.%d.tmp" % (path, threading.get_ident())
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "wb") as f:
                f.write(fresh)
            os.replace(tmp, path)
            return fresh, True
        except OSError as exc:
            log.warning("could not keep a logo: %s", exc)
            try:
                os.remove(tmp)
            except OSError:
                pass
    else:
        try:
            marked = _marked_copy(path)
            os.utime(path, (now, now))      # still asked for: the cleanup leaves it, and a week passes before the next try
            if marked:
                os.utime(path + "-rewind", (now, now))
        except OSError:
            pass
    with _lock:
        for old in [k for k, v in _failed.items() if v <= now]:
            del _failed[old]
        _failed[url] = now + RETRY
    return fresh, False
