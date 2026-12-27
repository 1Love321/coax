"""Which of the user's own channels has each game in its guide, so a game channel plays those first. The matcher
cannot prove a tuner stream, and its answer says nothing of the user's channel numbers."""

import logging

from app import channels_dvr
from app.guide import airings, dvrguide, events, output, xmltv
from app.providers import catalog, is_enabled, tuners

from . import match

log = logging.getLogger("coax.sports.airs")

LIMIT = 200    # one game can be on many of the user's channels, each in two Channels DVR sources
_failing = set()    # guide sources that failed at the last plan, so a failure is logged once per streak


def channels(config, games):
    """{game key: [channel dict]} of the listed channels whose guide has the game, lowest number first. The Channels
    DVR guide first; a channel's XMLTV listing too, unless its id is only a hint and Channels DVR lists another
    program. Never raises: a guide that cannot be read gives nothing, the others still count."""
    try:
        return _channels(config, games)
    except Exception:  # noqa: BLE001 - the games keep their matched streams
        log.exception("own channels of the games not read from the guide")
        return {}


def _channels(config, games):
    own = [ch for ch in config.get("channels") or []
           if ch.get("enabled", True) and not output.source_only(config, ch)]
    if not own or not games:
        return {}
    providers = {str(p.get("id")): p for p in config.get("providers") or []}
    sources = [channels_dvr.device_id(line.get("id"), part)
               for line in config.get("lineups") or [] for part in ("ts", "hls")]
    dvr_keys, xmltv_keys = {}, {}    # guide channel key -> channel ids; provider id -> the same
    hinted = set()    # channel ids whose XMLTV id is no guide of theirs, only a hint
    for ch in own:
        cid = str(ch.get("id"))
        keys = ["%s/coax-%s" % (device, cid) for device in sources]
        # a dvrhdhr stream id is its guide key; a tuner's own stream has it through its Channels DVR path
        keys += [str(s.get("stream_id")) for s in [*(ch.get("streams") or []), *tuners.route(config, ch.get("streams"))]
                 if not s.get("disabled") and (providers.get(str(s.get("provider"))) or {}).get("type") == "dvrhdhr"]
        for key in keys:
            dvr_keys.setdefault(key, set()).add(cid)
        xid = ((ch.get("guide") or {}).get("xmltv_id") or "").strip()
        pid = xmltv._channel_provider(ch)
        if xid and pid:
            if not any(events.guide_source(line.get("guide") or "per-channel", ch.get("guide") or {}) == "xmltv"
                       for line in config.get("lineups") or [] if cid in map(str, line.get("channels") or [])):
                hinted.add(cid)
            xmltv_keys.setdefault(pid, {}).setdefault(xid, set()).add(cid)

    found = {}    # game key -> channel ids
    other = set()    # (game key, channel id): Channels DVR lists another program then, which beats a hint
    for source, keys, need_id in [(dvrguide.SOURCE, dvr_keys, True)] + [("xmltv-%s" % p, k, False) for p, k in xmltv_keys.items()]:
        try:
            reader = airings._open(config, source)
            hits, shown = {}, set()    # merged only once the whole source was read: a damaged one gives nothing
            if reader is not None:    # None: missing or damaged at open, which ends a failure streak
                with reader:
                    for game in games:
                        for prog in match.programs_of(reader, list(keys), game, LIMIT):
                            if prog.program_id or not need_id:
                                hits.setdefault(game["key"], set()).update(keys[prog.channel])
                        if need_id:
                            on = game["start"] + int(match.common.CLOCK_NEAR.total_seconds())
                            shown.update((game["key"], cid) for key, progs in reader.programs(list(keys), on, on + 1).items()
                                         if any(p.program_id for p in progs) for cid in keys[key] & hinted)
                        if reader.damaged:
                            raise OSError("guide %s is damaged" % source)
            _failing.discard(source)
            other |= {(key, c) for key, c in shown if c not in hits.get(key, ())}
            for key, cids in hits.items():
                found.setdefault(key, set()).update(c for c in cids if need_id or (key, c) not in other)
        except Exception:  # noqa: BLE001 - the other guides still count
            if source not in _failing:
                _failing.add(source)
                log.exception("guide %s not read for the games' own channels", source)
    if not any(found.values()):
        return {}    # numbering can ask Channels DVR for a TV lineup: only when something matched

    numbers = {}    # channel id -> (lowest number over the lineups, channel)
    provided = None
    for line in config.get("lineups") or []:
        cfg = config
        if line.get("sort") == "provider":    # the numbers its playlist shows
            provided = cfg = provided or output.with_provider_numbers(config)
        for ch, number, _name in output.numbered(cfg, line.get("id")):
            if output.is_game(ch):
                continue
            try:
                num = float(number)
            except ValueError:
                continue    # "" or not a number
            cid = str(ch.get("id"))
            if cid not in numbers or num < numbers[cid][0]:
                numbers[cid] = (num, ch)
    out = {}
    for key, cids in found.items():
        hits = sorted((numbers[c] for c in cids if c in numbers), key=lambda hit: (hit[0], str(hit[1].get("id"))))
        if hits:
            out[key] = [ch for _num, ch in hits]
    return out


def first(config, chans):
    """[stream ref] of these channels, in their order: the enabled non-UHD streams of providers switched on."""
    on = {str(p.get("id")) for p in config.get("providers") or [] if is_enabled(p)}
    refs = []
    for ch in chans:
        for s in tuners.route(config, ch.get("streams")):
            pid, sid = str(s.get("provider")), s.get("stream_id")
            if s.get("disabled") or pid not in on or sid in (None, ""):
                continue
            # a config ref may have no name or group: the catalog's say too
            if not (match.is_uhd(s) or match.is_uhd(catalog.find_stream(pid, sid) or {})):
                refs.append({"provider": s.get("provider"), "stream_id": str(sid)})
    return refs
