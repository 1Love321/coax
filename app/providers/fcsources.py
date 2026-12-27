"""The FastChannels sources that need a subscription: how each signs in, and how many streams coax takes from it.

FastChannels does not say which of its sources need a sign-in, so they are listed here. A stream's source is its group:
FastChannels' display name, or its short name when /api/sources could not be read (fastchannels.fetch_catalog).
"""
import re

from . import catalog

DIRECT, TVE = "direct", "tve"   # signed in at the service itself / with a TV provider's login (TV Everywhere)
# Streams at once from one source of each kind until the Limits page says otherwise. Direct: what each service allows away
# from its home network, or less.
LIMITS = {DIRECT: 2, TVE: 4}
FILL = ("sling", "directv", "fubo")   # these three carry the same channels: used in this order until changed

# FastChannels' short name: (display name, kind). A source not listed is TVE when its name says so, else free: no limit.
_SOURCES = {
    "sling": ("Sling Freestream", DIRECT), "directv": ("DirecTV Stream", DIRECT), "fubo": ("Fubo TV", DIRECT),
    "youtubetv": ("YouTube TV", DIRECT), "hulu_live": ("Hulu + Live TV", DIRECT), "philo": ("Philo", DIRECT),
    "frndlytv": ("Frndly TV", DIRECT), "spectrum": ("Spectrum", DIRECT), "peacock": ("Peacock", DIRECT),
    "paramount": ("Paramount+", DIRECT), "hbomax": ("HBO Max", DIRECT), "b1g_plus": ("B1G+", DIRECT),
    "mlb": ("MLB", DIRECT),
    "cbs_sports": ("CBS", TVE), "espn": ("ESPN", TVE), "fox_one": ("FOX One", TVE), "nfl": ("NFL", TVE),
    "bein_connect": ("beIN SPORTS CONNECT", TVE), "dazn_tve": ("DAZN", TVE), "reelz_tve": ("REELZ", TVE),
    "sundance_tve": ("SundanceTV (AMC Networks)", TVE),
}
_BY_GROUP = {name.casefold(): (key, kind) for key, (display, kind) in _SOURCES.items() for name in (key, display)}

# Sling Orange plays these on one device at a time, so coax never plays them from Sling.
_NOT_ON_SLING = re.compile(
    r"espn ?(2|u|news|ews)?|disney (channel|jr|junior|xd)|freeform|discovery turbo"
    r"|sec ?(network ?)?\+|sec network( plus)?|acc network( extra)?|accnx?|secn\+?")
_QUALITY = re.compile(r"( (hd|fhd|uhd|4k|east|west))+$")


def key(group):
    """A source's name in the settings, the same for its short and its display name. "" without a group. A free source can
    have a TVE twin (C-SPAN, C-SPAN TVE): two sources."""
    name = str(group or "").strip().casefold()
    return _BY_GROUP[name][0] if name in _BY_GROUP else re.sub(r"_tve$", " tve", name)


def default_kind(group):
    """DIRECT, TVE or "" (free) for a source nobody changed on the Limits page."""
    name = str(group or "").strip().casefold()
    return _BY_GROUP[name][1] if name in _BY_GROUP else TVE if name.endswith((" tve", "_tve")) else ""


def settings(provider, group):
    """(key, kind, limit) of a group of this provider, as saved on the Limits page (the provider's "sources"), else the
    defaults. limit: streams at once, 0 for no limit. ("", "", 0) when it is no FastChannels source."""
    if (provider or {}).get("type") != "fastchannels" or not key(group):
        return "", "", 0
    saved = (provider.get("sources") or {}).get(key(group)) or {}
    kind = saved.get("kind", default_kind(group))
    return key(group), kind, saved.get("limit", LIMITS.get(kind, 0))


def fill_order(provider):
    """FILL in the order saved on the Limits page."""
    saved = [name for name in provider.get("source_order") or [] if name in FILL]
    return list(dict.fromkeys(saved + list(FILL)))


def _field(provider, ref, field):
    return ref.get(field) or (catalog.find_stream(provider.get("id"), ref.get("stream_id")) or {}).get(field) or ""


def of(provider, ref):
    """settings() of the source a stream ref plays from."""
    if (provider or {}).get("type") != "fastchannels":
        return "", "", 0
    return settings(provider, _field(provider, ref, "group"))


def refused(provider, ref):
    """Whether coax never plays this stream: a channel Sling allows on one device at a time."""
    if of(provider, ref)[0] != "sling":
        return False
    name = re.sub(r"[^a-z0-9+]+", " ", str(_field(provider, ref, "name")).casefold()).strip()
    return bool(_NOT_ON_SLING.fullmatch(_QUALITY.sub("", name)))


def marks(provider, stream):
    """What the pages show and sort by: "sign_in" (kind), and where they apply "never" (refused) and "fill", its place
    in fill_order. {} for a free source and for any other provider."""
    name, kind, _limit = of(provider, stream)
    return {**({"sign_in": kind} if kind else {}),
            **({"never": True} if refused(provider, stream) else {}),
            **({"fill": fill_order(provider).index(name)} if name in FILL else {})}


def in_order(cands):
    """(ref, provider) pairs with the FILL sources' streams in the saved order. They trade places among themselves only."""
    cands = list(cands)
    spots = [(i, fill_order(provider).index(name)) for i, (ref, provider) in enumerate(cands)
             if (name := of(provider, ref)[0]) in FILL]
    out = list(cands)
    for (i, _), (j, _) in zip(spots, sorted(spots, key=lambda spot: spot[1])):
        out[i] = cands[j]
    return out
