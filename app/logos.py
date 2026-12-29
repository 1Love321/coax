"""Channel logos kept on disk, so a page or an app loads them from coax and not one by one from wherever each is.

A logo is fetched once into <data>/cache/logos (the file is named by the hash of its address) and fetched again when
it is a week old; the old one stays when that fails. A channel without a logo of its own has its Gracenote
station's (of). Only an address coax knows as a logo is ever fetched: a channel's
in the config, or one coax itself gave out (link). The daily cleanup removes files not renewed for 30 days.
"""

import hashlib
import logging
import os
import threading
import time
import urllib.parse

from app import USER_AGENT
from app import guide

log = logging.getLogger("coax.logos")

MAX = 2 * 1024 * 1024
RENEW = 7 * 24 * 3600
RETRY = 600            # a logo that did not come is not asked for again this long: dead logo hosts are common
BROWSER = "public, max-age=%d" % RENEW
# By its first bytes, never by what the host says it is (many say octet-stream). Never SVG: it can carry script.
_KINDS = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF8", "image/gif"))

_lock = threading.Lock()
_given = set()         # addresses link() gave out (a game channel's logo is in no config)
_failed = {}           # address -> when it may be asked for again


def _kind(body):
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "image/webp"
    return next((kind for magic, kind in _KINDS if body.startswith(magic)), "")


def _path(url):
    return os.path.join(guide.cache_dir(), "logos", hashlib.sha256(url.encode("utf-8", "replace")).hexdigest())


def link(base, url):
    """coax's own address for a logo, "" for none."""
    if not url:
        return ""
    with _lock:
        _given.add(url)
    return "%s/logo?u=%s" % (base.rstrip("/"), urllib.parse.quote(url, safe=""))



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
    if url:
        with _lock:
            _given.add(url)     # in no config, so known here
    return url


def _known(cfg, url):
    with _lock:
        if url in _given:
            return True
    return any(ch.get("logo") == url for ch in cfg.get("channels") or [])


def _fetch(url):
    import requests
    body, end = b"", time.monotonic() + 15    # the whole image: the 5 s only bounds one read
    try:
        with requests.get(url, timeout=5, stream=True, headers={"User-Agent": USER_AGENT}) as resp:
            if resp.status_code != 200:
                return None
            for chunk in resp.iter_content(65536):
                body += chunk
                if len(body) > MAX or time.monotonic() > end:
                    return None
    except (requests.RequestException, ValueError):
        return None
    return body if _kind(body) else None


def get(cfg, url, now=None):
    """(content type, bytes) of a logo, None when there is none to give."""
    if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
        return None
    now = time.time() if now is None else now
    path = _path(url)
    try:
        with open(path, "rb") as f:
            body = f.read()
        age = now - os.path.getmtime(path)
    except OSError:
        body, age = b"", RENEW
    with _lock:
        wait = _failed.get(url, 0) > now
    if age >= RENEW and not wait and _known(cfg, url):
        fresh = _fetch(url)
        with _lock:
            _failed.pop(url, None)
            if not fresh:
                for old in [k for k, v in _failed.items() if v <= now]:
                    del _failed[old]
                _failed[url] = now + RETRY
        if fresh:
            body = fresh
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tmp = "%s.%d.tmp" % (path, threading.get_ident())
                with open(tmp, "wb") as f:
                    f.write(body)
                os.replace(tmp, path)
            except OSError as exc:
                log.warning("could not keep a logo: %s", exc)
    return (_kind(body), body) if _kind(body) else None
