"""What a user and profile may list and play: pure functions over the config and the dicts of auth.Users.get and
.profile. Channel ids are compared as str. Game channels are not config channels, so the caller decides those."""
from app.auth import lower_role, role_at_least


def _manager(user, profile):
    ceiling = (profile or {}).get("role")
    return role_at_least(lower_role(user["role"], ceiling) if ceiling else user["role"], "manager")


def unfiltered(user, profile):
    """True when nothing is held back: no profile cut, and a manager or admin (on a profile that does not lower
    that) or all lineups with nothing cut."""
    if (profile or {}).get("cut"):
        return False
    return _manager(user, profile) or (user["grants"]["lineups"] == "all" and not user["grants"]["cut"])


def _only_cuts(user, profile):
    """True when a profile's cuts are taken from every channel, not from granted lineups."""
    return bool((profile or {}).get("cut")) and (_manager(user, profile) or user["grants"]["lineups"] == "all")


def _permitted(cfg, user, profile):
    """(granted switched-on lineups, the other switched-on ones, permitted ids of added channels, cut ids)."""
    grants = user["grants"]
    wanted = grants["lineups"]
    granted, others = [], []
    for lineup in cfg.get("lineups") or []:
        if lineup.get("enabled", True) is not False:
            (granted if wanted == "all" or lineup.get("id") in wanted else others).append(lineup)
    cut = {str(c) for c in grants["cut"] + list((profile or {}).get("cut") or [])}
    return granted, others, {str(c) for c in grants["add"]} - cut, cut


def _ids(lineup):
    return {str(c) for c in lineup.get("channels") or []}


def channels(cfg, user, profile):
    """The set of channel ids this user and profile may play, or None for no filter."""
    if unfiltered(user, profile):
        return None
    if _only_cuts(user, profile):
        cut = {str(c) for c in profile["cut"]}
        if not _manager(user, profile):
            cut |= {str(c) for c in user["grants"]["cut"]}
        return {str(c["id"]) for c in cfg.get("channels") or []} - cut
    granted, others, added, cut = _permitted(cfg, user, profile)
    out = set().union(*map(_ids, granted)) - cut
    return out | (added & set().union(*map(_ids, granted + others)))


def may_play(cfg, user, profile, channel_id):
    allowed = channels(cfg, user, profile)
    return allowed is None or str(channel_id) in allowed


def lineup_ids(cfg, user, profile):
    """The ids of the lineups to list, or None for no filter. An added channel brings in another lineup only when no
    granted one lists it: the first that does."""
    if unfiltered(user, profile):
        return None
    if _only_cuts(user, profile):   # "all" or a manager: granted is every switched-on lineup
        allowed = channels(cfg, user, profile)
        return {lineup.get("id") for lineup in cfg.get("lineups") or []
                if lineup.get("enabled", True) is not False and _ids(lineup) & allowed}
    granted, others, added, cut = _permitted(cfg, user, profile)
    out = {lineup.get("id") for lineup in granted if _ids(lineup) - cut}
    added -= set().union(*map(_ids, granted))
    for lineup in others:
        if added & _ids(lineup):
            out.add(lineup.get("id"))
            added -= _ids(lineup)
    return out


def role(user, profile, cap, lifted, top):
    """What a device may do: the lowest of the user's role, the profile's role when set, and the device's cap (its top,
    or admin, while the PIN is lifted)."""
    out = lower_role(user["role"], (top or "admin") if lifted else cap)
    ceiling = (profile or {}).get("role")
    return lower_role(out, ceiling) if ceiling else out
