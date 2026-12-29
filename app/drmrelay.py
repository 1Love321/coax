"""The DRM relay (/client/v1/drm): a FastChannels channel's manifest address, certificate and keys, so an app plays the
source's own encrypted stream without reaching FastChannels, at home or away.

Addresses come only from the provider's server and what fastchannels.resolve stored for the channel, never from the
request, and no redirect is followed. The video goes from the source to the player: no engine and no line slot.

A source can tell the player to start a live stream in the past (EXT-X-START, Sling). AVPlayer obeys, so coax hands out
such a stream's playlists itself (/fairplay/live/), without that tag; the video still goes from the source to the player.

With a WARP endpoint a FairPlay channel has a second entry (/fairplay/warp/): the same encrypted stream, its playlists and
segments read by coax through the WARP endpoint, for a source that refuses the place the player is in.
"""
import base64
import logging
import re
import threading
import time
import xml.etree.ElementTree as ET
from urllib.parse import urljoin, urlsplit

import requests

from app import pvr, renditions
from app.guide import output

log = logging.getLogger("coax.server")

DEADLINE = 20
KEEPS = 600   # seconds of video in a live playlist from which its source is said to rewind (the short ones keep 5 minutes or less)
PROBE_DEADLINE = 3   # for each playlist read before a play starts: an app gives up on a start after 30 s
MAX_KEY_REQUEST = 128 << 10
MAX_ANSWER = 1 << 20
MAX_MANIFEST = 4 << 20   # an MPD with an ad period per break
CERTIFICATE_FOR = 3600
FRAMING = ("host", "content-length", "transfer-encoding", "connection")   # the request's own, never a stored one
SOURCE_FOR = 24 * 3600   # how long after its last question a play still has the stream it started with
PLAY_FOR = 120   # a play has no end coax can see: it leaves Status this long after its last manifest or license
# ... and counts toward its source's stream limit this long, unless its device plays something else before: players ask
# for their key once, at the start. Longer than a game, so a play still on is not forgotten.
HELD_FOR = 4 * 3600


# The playlist tags passed on by warp_playlist. Any other can name an address (a date range, a preload hint, a steering
# server) that the player would then ask itself, and none is needed to play.
# Not EXT-X-START: these are live channels, and one plays from live.
TAGS = (renditions.TAGS - {"EXT-X-START"}) | {"EXTINF", "EXT-X-STREAM-INF", "EXT-X-MEDIA", "EXT-X-I-FRAME-STREAM-INF", "EXT-X-I-FRAMES-ONLY",
                          "EXT-X-SESSION-KEY", "EXT-X-PROGRAM-DATE-TIME"}
LISTS = ("EXT-X-STREAM-INF", "EXT-X-MEDIA", "EXT-X-I-FRAME-STREAM-INF")   # what they name is a playlist


class RelayError(Exception):
    """What went wrong, naming the step. Never the upstream's answer or address. status is FastChannels' HTTP status when
    it is what went wrong, else 0."""

    def __init__(self, text, status=0):
        super().__init__(text)
        self.status = status


def _at_fastchannels(provider, address):
    """A stored address made absolute, or "" when it is not on the provider's own server."""
    from app.providers import fastchannels
    root = fastchannels.base(provider)
    try:
        address = fastchannels._abs_url(root, address)
        same = fastchannels.http_origin(urlsplit(address)) == fastchannels.http_origin(urlsplit(root))
    except ValueError:
        return ""
    return address if same else ""


def public(url):
    """Whether an address a source gave is one on the public internet."""
    from app.netguard import _local_host
    return url.isascii() and url.lower().startswith(("http://", "https://")) and not _local_host(url)


def addresses(provider, entry, system):
    """{"manifest", "license", and for FairPlay "certificate" (an address or "") and "inline" (base64 or "")}: what the
    relay asks for one channel and key system, or None when the stored fields do not name them. "headers" are those
    FastChannels names for a license request: they go there with it, and nowhere else.

    A source with both systems has its Widevine stream, license included, under "widevine". Without that the one stored
    address counts only as FairPlay's, and only when its path says so: Widevine has none then."""
    from app.providers import fastchannels
    if entry.get("widevine"):
        entry = entry["widevine"] if system == "widevine" else {k: v for k, v in entry.items() if k != "widevine"}
    found = pvr.relay_drm(provider, entry)
    dash = entry.get("manifest_kind") == "dash"
    # A DASH manifest FastChannels serves itself can be passed on (manifest()); an HLS one's playlists stay with it.
    if system not in found or (entry.get("manifest_own") and not dash) or (system == "fairplay" and dash):
        return None
    stored = found[system][1]["license_url"]
    if len(found) > 1 and (system != "fairplay" or "/fairplay/" not in stored.partition("?")[0]):
        return None
    block = fastchannels._catalog_drm(fastchannels.base(provider), entry)
    out = {"manifest": block["manifest_url"], "license": _at_fastchannels(provider, stored),
           "headers": {k: v for k, v in block.get("license_headers", {}).items() if k.strip().lower() not in FRAMING}}
    if system == "fairplay":
        out["certificate"] = _at_fastchannels(provider, entry.get("server_certificate_url") or "")
        out["inline"] = entry.get("server_certificate") or ""
        if not (out["certificate"] or out["inline"]):
            return None
    return out if out["license"] else None


def _listed(segments):
    """True for a SegmentList that names every file itself: one without an address is a range of the base address."""
    if segments is None:
        return False
    named = {"SegmentURL": "media", "Initialization": "sourceURL"}
    files = [(child.tag.rpartition("}")[2], child) for child in segments]
    files = [(name, child) for name, child in files if name in named]
    return any(name == "SegmentURL" for name, _ in files) and all(child.get(named[name]) for name, child in files)


def _stands_alone(provider, body):
    """True for a DASH manifest that means the same served from coax: every address in it is complete, on the public
    internet and not FastChannels'."""
    from app.netguard import _local_host
    from app.providers import fastchannels
    try:
        root = ET.fromstring(body)
    except (ET.ParseError, ValueError, LookupError):
        return False
    if root.tag.rpartition("}")[2] != "MPD":
        return False
    home = fastchannels.http_origin(urlsplit(fastchannels.base(provider)))
    here = "http://manifest.invalid/"   # stands for the manifest's own address: nothing may resolve onto it
    hosts = {}

    def public(address):
        parts = urlsplit(address)
        if parts.scheme not in ("http", "https") or parts.netloc == "manifest.invalid":
            return False
        if parts.netloc not in hosts:
            hosts[parts.netloc] = fastchannels.http_origin(parts) != home and not _local_host(address)
        return hosts[parts.netloc]

    def walk(element, base, templated):
        name = element.tag.rpartition("}")[2]
        children = {child.tag.rpartition("}")[2]: child for child in element}
        if "BaseURL" in children:
            base = urljoin(base, (children["BaseURL"].text or "").strip())
        template = children.get("SegmentTemplate")
        templated = templated or (template is not None and template.get("media") is not None) \
            or _listed(children.get("SegmentList"))
        # A Representation with no template and no list is itself a file under the base address.
        if name == "Representation" and not templated and not public(base):
            return False
        if name in ("BaseURL", "Location", "PatchLocation") and not public(urljoin(base, (element.text or "").strip())):
            return False
        for key, value in element.attrib.items():
            if key.rpartition("}")[2] in ("media", "initialization", "sourceURL", "index", "href") \
                    and not public(urljoin(base, value)):
                return False
        # A clock the player asks over HTTP ("direct" holds the time itself, "ntp" names no web address).
        if name == "UTCTiming" and (element.get("schemeIdUri") or "").startswith("urn:mpeg:dash:utc:http-") \
                and not all(public(urljoin(base, value)) for value in (element.get("value") or "").split()):
            return False
        return all(walk(child, base, templated) for child in element)

    try:
        return walk(root, here, False)
    except (ValueError, RecursionError):
        return False


def _ask(step, method, provider, url, data=None, headers=None, deadline=None):
    """FastChannels' answer: the body, or for the manifest the address it redirects to (the body, as bytes, when it
    serves the manifest itself)."""
    import urllib3
    from app.providers import net
    end = time.monotonic() + DEADLINE
    if deadline is not None:
        end = min(end, deadline)
    resp = None
    try:
        resp = net.send(method, url, provider, label=step, deadline=end, data=data, follow=False, stream=True,
                        headers=None if data is None else dict({"Content-Type": "application/octet-stream"}, **headers))
        if step == "manifest" and resp.is_redirect:
            return urljoin(url, resp.headers["Location"])
        if resp.status_code != 200:
            raise RelayError("%s: FastChannels answered HTTP %d" % (step, resp.status_code), resp.status_code)
        body = net.read_body(resp, end, step, MAX_MANIFEST if step == "manifest" else MAX_ANSWER)
    except (net.ProviderError, urllib3.exceptions.HTTPError, OSError, ValueError):
        raise RelayError("%s: FastChannels did not answer" % step) from None
    finally:
        if resp is not None:
            resp.close()
    if not body:
        raise RelayError("%s: FastChannels sent an empty answer" % step)
    return body


def starts_early(provider, url, kept=None):
    """Whether the live stream at url tells a player to start somewhere else than live. False whenever that cannot be
    told, so the player is sent to the source as before; also for a source that sets a cookie, which only the player that
    reads the playlist itself would get. kept: a list that gets the seconds of video the live playlist holds."""
    jar = requests.cookies.RequestsCookieJar()

    def read(address):
        _code, body, at, _part = renditions.read(provider, address, url, renditions.MAX_PLAYLIST, cookies=jar,
                                                 seconds=PROBE_DEADLINE)
        return body.decode("utf-8-sig", "replace"), at

    try:
        text, at = read(url)
        lines = [line.strip() for line in text.splitlines()]
        version = next((after for tag, after in zip(lines, lines[1:]) if tag.startswith("#EXT-X-STREAM-INF:")), None)
        if version:
            text += "\n" + read(urljoin(at, version))[0]   # either can carry the tag, or what coax cannot pass on
    except (renditions.RenditionError, ValueError) as exc:
        log.info("could not see where a FairPlay stream starts, so it is played at the source: %s",
                 exc if isinstance(exc, renditions.RenditionError) else "a broken address")
        return False
    if "#EXT-X-ENDLIST" in text:
        return False
    if kept is not None:
        kept.append(sum(float(n) for n in re.findall(r"(?m)^#EXTINF:\s*(\d+(?:\.\d+)?)", text)))
    if not re.search(r"(?m)^#EXT-X-START:.*TIME-OFFSET=\d", text):
        return False
    if jar or "#EXT-X-DEFINE" in text:
        log.info("a FairPlay stream that starts in the past is played at the source: it needs %s",
                 "its own cookie" if jar else "playlist variables")
        return False
    return True


def warp_playlist(text, url, name, limit=None):
    """(text, whether it is a master playlist) of an HLS playlist read from url, with name(address, ending) in place of
    each web address. A key's own (skd://) stays: the player asks for it at coax's license address. limit: (max height,
    max kbps), 0 for none; versions above it are left out of a master playlist."""
    text = text.lstrip("\ufeff")
    if not text.startswith("#EXTM3U"):
        raise RelayError("playlist: the source sent no playlist")
    if "#EXT-X-DEFINE" in text:
        raise RelayError("playlist: the source's addresses hold variables")

    def own(address, ending=None):
        try:
            address = urljoin(url, address)
        except ValueError:   # its text can hold the address
            raise RelayError("playlist: the source names a broken address") from None
        return name(address, ending) if address.lower().startswith(("http://", "https://")) else address

    def over(attrs):
        height = attrs.get("RESOLUTION", ("",))[0].lower().partition("x")[2]
        rate = attrs.get("BANDWIDTH", ("",))[0]
        return any(most and (not value.isdigit() or int(value) > most)
                   for most, value in ((limit[0], height), (limit[1] * 1000, rate)))

    out, version, left, master = [], None, 0, False   # version: whether the next address is a version to keep
    for line in map(str.strip, text.splitlines()):
        tag, _, rest = line[1:].partition(":")
        if not line.startswith("#"):
            if line and version is not False:
                out.append(own(line, "m3u8" if version else None))
            version = None if line else version
        elif tag in TAGS:
            attrs = output._hls_attr_spans(rest) if tag in LISTS or tag in ("EXT-X-KEY", "EXT-X-SESSION-KEY", "EXT-X-MAP") else {}
            if tag in ("EXT-X-STREAM-INF", "EXT-X-I-FRAME-STREAM-INF"):
                keep = not (limit and over(attrs))
                if tag == "EXT-X-STREAM-INF":
                    master, version, left = True, keep, left + keep
                if not keep:
                    continue
            if "URI" in attrs:
                address, start, end = attrs["URI"]
                rest = rest[:start] + own(address, "m3u8" if tag in LISTS else None) + rest[end:]
                line = "#%s:%s" % (tag, rest)
            out.append(line)
    if master and not left:
        raise RelayError("playlist: every version is above the quality limit")
    return "\n".join(out) + "\n", master


class Relay:
    def __init__(self):
        self._lock = threading.Lock()
        self._certificates = {}   # (provider id, server, source) -> (until, bytes)
        self._cookies = {}        # where a WARP play's stream is from -> [last used, its cookie jar]
        self._plays = {}          # viewer() -> the play
        self._left = {}           # viewer() -> when it last went on to something else (monotonic)
        self._sources = {}        # (user, device id or address, channel, system) -> (until, the stream it started with)
        self._failures = {}       # a line about a failure -> until when it is not logged again

    def source(self, play, sources, starts):
        """Which of the streams in `sources` a play gets: the first when it starts, then always the same. None when that
        one is gone: the app starts again."""
        now = time.monotonic()
        with self._lock:
            self._sources = {k: v for k, v in self._sources.items() if v[0] > now}
            kept = None if starts else self._sources.get(play)
            source = kept[1] if kept else next(iter(sources), None)
            if source not in sources:
                return None
            self._sources[play] = (now + SOURCE_FOR, source)
            return source

    def is_news(self, line):
        """Whether the log has not had this line in the last minute: a player asks again every few seconds."""
        now = time.monotonic()
        with self._lock:
            self._failures = {k: v for k, v in self._failures.items() if v > now}
            if line in self._failures:
                return False
            self._failures[line] = now + 60
            return True

    def manifest(self, provider, found, deadline=None):
        """The source's manifest address, to redirect the player to: only ever one on the public internet. Or the
        manifest itself (bytes) when FastChannels serves it and it can be passed on."""
        url = found["manifest"]
        if _at_fastchannels(provider, url):
            url = _ask("manifest", "GET", provider, url, deadline=deadline)
            if isinstance(url, bytes):
                if not _stands_alone(provider, url):
                    raise RelayError("manifest: FastChannels answered HTTP 200")
                return url
        if not public(url):
            raise RelayError("manifest: FastChannels gave no public address")
        return url

    def certificate(self, provider, entry, found):
        if not found["certificate"]:
            try:
                return base64.b64decode(found["inline"])
            except ValueError:
                raise RelayError("certificate: the stored certificate cannot be read") from None
        source = (entry.get("xmltv_id") or "").partition(".")[0] or found["certificate"]
        key, now = (provider["id"], provider.get("server"), source), time.monotonic()
        with self._lock:
            self._certificates = {k: v for k, v in self._certificates.items() if v[0] > now}
            if key in self._certificates:
                return self._certificates[key][1]
        body = _ask("certificate", "GET", provider, found["certificate"])
        with self._lock:
            self._certificates[key] = (now + CERTIFICATE_FOR, body)
        return body

    def license(self, provider, found, key_request):
        return _ask("license", "POST", provider, found["license"], key_request, found["headers"])

    def cookies(self, origin):
        """The cookies of one stream read through WARP, as a player keeps them: Fubo's CDN names its access token in one
        on the master playlist and refuses everything after it without."""
        now = time.monotonic()
        with self._lock:
            self._cookies = {k: v for k, v in self._cookies.items() if now - v[0] < renditions.KEEP}
            jar = self._cookies.setdefault(origin, [now, requests.cookies.RequestsCookieJar()])
            jar[0] = now
            return jar[1]

    def _drop_ended(self, now):
        self._plays = {k: p for k, p in self._plays.items() if p["seen"] + HELD_FOR > now}
        self._left = {k: at for k, at in self._left.items() if at + PLAY_FOR > now}   # no answer takes as long

    @staticmethod
    def viewer(user, device, ip):
        """Whose play it is: the device, whichever profile it is on, or without one the user at this address."""
        return (device["id"],) if device else (user, ip)

    def ended(self, user, device, ip, play=None):
        """The device plays something else now, or this play (from note) did not start: a later one stays."""
        key = self.viewer(user, device, ip)
        with self._lock:
            if play is None:
                self._left[key] = time.monotonic()
            if play is None or self._plays.get(key) is play:
                self._plays.pop(key, None)

    def held(self):
        """[(key, channel, provider id, stream id)] of the plays that count toward their source's limit (Hub.outside)."""
        with self._lock:
            self._drop_ended(time.monotonic())
            return [(k, p["channel"], *p["source"]) for k, p in self._plays.items() if p["source"]]

    def note(self, user, device, ip, uid, channel, system, source=None, asked=0):
        """A device starts a play of source (provider id, stream id), or got a manifest or a key. It plays one channel at
        a time, so another channel takes its row. asked: when this was asked for (monotonic); an answer to a player the
        device has left since is no play."""
        key, now = self.viewer(user, device, ip), time.monotonic()
        with self._lock:
            self._drop_ended(now)
            if self._left.get(key, 0) > asked > 0:
                return None
            play = self._plays.get(key)
            if play and play["uid"] != uid and play["started"] > asked > 0:
                return None     # the device plays another channel since
            if play is None or play["uid"] != uid or play["seen"] + PLAY_FOR <= now:
                play = self._plays[key] = {"uid": uid, "started": now}
            elif not asked:     # started once more: when the first start fails, this one stays (ended)
                play = self._plays[key] = dict(play, app_before=play.get("app"))
                play.pop("app", None)
            play.update(user=user, device=device["name"] if device else "", client_ip=ip, channel=channel,
                        system=system, source=source, seen=now)
            return play

    def reported(self, user, device, ip, uid, app_play, ended):
        """The device's app reports this play itself (app.playing): Status has its report in place of this row, and the
        play counts toward its source's limit until the app says it is over. app_play: the app's own id of it, so the
        late end of the play before does not end one started since."""
        key = self.viewer(user, device, ip)
        with self._lock:
            play = self._plays.get(key)
            if not play or play["uid"] != uid:
                return
            if not ended:
                play.update(app=app_play, app_before=None, seen=time.monotonic())   # the same play goes on
            elif play.get("app", app_play) == app_play != play.get("app_before"):
                self._left[key] = time.monotonic()
                self._plays.pop(key)

    def plays(self):
        """The rows of the Status page."""
        now = time.monotonic()
        with self._lock:
            self._drop_ended(now)
            return [{"key": "%s~%s" % (p["user"], k[-1]), "seconds": round(now - p["started"], 1),
                     **{f: v for f, v in p.items() if f not in ("started", "seen", "source", "app_before")}}
                    for k, p in self._plays.items() if p["seen"] + PLAY_FOR > now and "app" not in p]
