"""One path to each antenna tuner: through Channels DVR while it is on and has the channel, else straight from it.

The same channel can be saved as the tuner's own stream ("p5/11.1") and as Channels DVR's ("dvr-hdhr/107AD491/11.1").
Both are routed here to one ref when candidates and addresses are built, so slots, health and Switch share one key.
Config is never edited.
"""

import logging

from app import channels_dvr

from . import catalog, dvrhdhr, is_enabled

log = logging.getLogger("coax.providers.tuners")

TYPES = ("hdhomerun", "dvrhdhr")
_warned = set()   # provider ids with no usable address, logged once: Status asks on every poll


def rank(provider):
    """Feed preference by provider type: HDHomeRun tuners first, then FastChannels (the DRM
    bridge path — most reliable and the only one carrying subtitle renditions), then IPTV
    (Xtream/M3U). Call sites sort blocked streams and just-failed streams ahead of this;
    within a type the channel's stored stream order decides."""
    t = str((provider or {}).get("type") or "").lower()
    if t in TYPES:
        return 0
    if t == "fastchannels":
        return 1
    return 2


def stream_rank(channel_cfg, provider):
    """rank, except that a game channel plays its streams in their stored order (sports.channels)."""
    return 0 if channel_cfg.get("game") is not None else rank(provider)


def device_id(provider):
    """The device id of a direct tuner, or None. A catalog read at another address says nothing of the tuner set now
    (until the next refresh)."""
    cached = catalog.load(provider.get("id")) or {}
    if cached.get("tuner_server", provider.get("server")) == provider.get("server"):
        return cached.get("device_id")
    return None


def _direct(config):
    """{provider id: device id} of the direct tuners switched on whose device id is known."""
    out = {}
    for p in config.get("providers") or []:
        if p.get("type") == "hdhomerun" and is_enabled(p):
            device = device_id(p)
            if device:
                out[str(p.get("id"))] = device
    return out


def _dvr(config):
    """The ids of the Channels DVR tuner providers in use."""
    if not channels_dvr.is_on(config):
        return []
    return [str(p.get("id")) for p in config.get("providers") or [] if p.get("type") == "dvrhdhr" and is_enabled(p)]


def via_dvr(config):
    """{direct provider id: (dvrhdhr provider id, device id)}: the tuners used through Channels DVR."""
    out = {}
    dvrs = _dvr(config)
    for pid, device in _direct(config).items() if dvrs else ():
        for d in dvrs:
            if any(str(s.get("stream_id")).startswith(device + "/")
                   for s in (catalog.load(d) or {}).get("streams") or []):
                out[pid] = (d, device)
                break
    return out


def keyer(config):
    """key(ref) -> (provider id, stream id) of the path in use for one ref; any other stream keeps its own."""
    kinds = {str(p.get("id")): p.get("type") for p in config.get("providers") or [] if p.get("type") in TYPES}
    state = []   # read at the first tuner ref only

    def key(ref):
        pid, sid = str(ref.get("provider")), str(ref.get("stream_id"))
        if pid not in kinds:
            return pid, sid
        if not state:
            state.extend((_direct(config), _dvr(config)))
        direct, dvrs = state
        if kinds[pid] == "dvrhdhr":
            device, number = dvrhdhr.parse_stream_id(sid)
        else:
            device, number = direct.get(pid), sid
        if not device or not number:
            return pid, sid
        through = dvrhdhr.stream_id(device, number)
        for d in dvrs:
            if catalog.find_stream(d, through):
                return d, through
        for p, dev in direct.items():
            if dev == device and catalog.find_stream(p, number):
                return p, number
        return pid, sid
    key.kinds = kinds
    return key


def route(config, streams):
    """The stream refs on the path in use, a tuner channel once, in order, other fields kept (those of the ref that
    leads), disabled only when every saved ref of it is. Returns copies of the refs it changes; never edits the given
    ones."""
    key = keyer(config)
    out, at = [], {}    # path: its place in out
    for ref in streams or []:
        if str(ref.get("provider")) in key.kinds:
            pid, sid = k = key(ref)
            if k in at:
                if not ref.get("disabled") and out[at[k]].get("disabled"):
                    out[at[k]] = {f: v for f, v in out[at[k]].items() if f != "disabled"}
                continue
            at[k] = len(out)
            if k != (str(ref.get("provider")), str(ref.get("stream_id"))):
                ref = dict(ref, provider=pid, stream_id=sid)
        out.append(ref)
    return out


def all_off(config, streams, off):
    """Whether there are streams and every one, on the path in use, is on a provider in off (the ids switched off)."""
    refs = route(config, streams)
    return bool(refs) and all(str(r.get("provider")) in off for r in refs)


def unique(config, refs, skip=()):
    """The refs as given, one per path, without those whose path is in skip."""
    key = keyer(config)
    seen, out = set(skip), []
    for ref in refs:
        k = key(ref)
        if k not in seen:
            seen.add(k)
            out.append(ref)
    return out


def dvr_url(config, ref):
    """The address Channels DVR plays itself for a routed ref of a tuner it has, "" for every other ref. The one
    place that chooses it."""
    if not channels_dvr.is_on(config):
        return ""
    provider = next((p for p in config.get("providers") or []
                     if str(p.get("id")) == str(ref.get("provider")) and p.get("type") == "dvrhdhr"), None)
    if provider is None:
        return ""
    try:
        url = dvrhdhr.stream_url(provider, ref.get("stream_id"))
        _warned.discard(str(ref.get("provider")))
        return url
    except Exception as exc:  # noqa: BLE001 - no address: coax's own stream URL instead
        if str(ref.get("provider")) in _warned:
            return ""
        _warned.add(str(ref.get("provider")))
        log.warning("no Channels DVR address for a tuner stream on provider %s (%s); it plays through coax",
                    ref.get("provider"), exc)
        return ""
