"""Text for a public GitHub issue (the Report a problem button): the log and the screenshot's words with nothing that
says which IPTV service is used. FastChannels and HDHomeRun are the user's own boxes and are named; every other
provider is only "IPTV". hub._redact hides logins; this also hides names, addresses and IPs."""
import re
import urllib.parse

from app.hub import _learn_secrets, _redact

NAMED = {"fastchannels": "FastChannels", "hdhomerun": "HDHomeRun", "dvrhdhr": "HDHomeRun"}
# Any address at all: CDN and redirect hosts are in no setting, so none can be trusted.
_URL = re.compile(r"\b([a-z][a-z0-9+.-]{1,9})://[^\s'\"<>)\]]+", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_IPV6 = re.compile(r"(?<![\w:])(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}(?![\w:])", re.I)   # a clock has only two colons
# A bare host name (ffmpeg: "Failed to resolve hostname x.y.tv"; requests: "host='x.y.tv'"). A last label that is a
# file type, or mixed case (requests.exceptions.ConnectionError), is not one.
_HOST = re.compile(r"(?<![\w./-])(?:[\w-]+\.)+([A-Za-z]{2,}|xn--[\w-]+)(?![\w-]|\.\w)")
_NOT_TLD = {"py", "js", "ts", "so", "json", "log", "txt", "xml", "html", "css", "md", "yml", "yaml", "tmp", "png", "jpg",
            "svg", "gz", "db", "jsonl", "exceptions", "error"}
_OWN = ("coax.", "app.", "urllib3.", "requests.")   # logger and module names


def _host(match):
    text, tld = match.group(0), match.group(1)
    if text.startswith(_OWN) or tld.lower() in _NOT_TLD or (tld != tld.lower() and tld != tld.upper()):
        return text
    return "<host>"


def providers_line(cfg):
    kinds = [p.get("type") for p in cfg.get("providers") or [] if p.get("enabled", True)]
    named = sorted({NAMED[k] for k in kinds if k in NAMED})
    others = sum(1 for k in kinds if k not in NAMED)
    return ", ".join(named + (["IPTV x%d (not named)" % others] if others else [])) or "none"


def _terms(cfg, accounts):
    """Configured words that name a service or a person, longest first so a part never survives its whole."""
    found = {str(a) for a in accounts}
    for p in cfg.get("providers") or []:
        if p.get("type") not in NAMED:
            found.add(str(p.get("name") or ""))
        for key in ("server", "m3u_url", "xmltv_url"):
            url = str(p.get(key) or "")
            found.add(urllib.parse.urlsplit(url if "//" in url else "//" + url).hostname or "")
        for line in p.get("lines") or []:
            found.update(str(line.get(k) or "") for k in ("name", "username", "password"))
    for source in cfg.get("xmltv_sources") or []:
        found.add(str(source.get("name") or ""))
        url = str(source.get("url") or "")
        found.add(urllib.parse.urlsplit(url).hostname or "")
    for lineup in cfg.get("lineups") or []:   # people name a lineup after the service
        name = str(lineup.get("name") or "")
        found.add(name)
        found.update(w for p in cfg.get("providers") or [] if p.get("type") not in NAMED
                     for w in str(p.get("name") or "").split() if len(w) >= 4 and w.lower() in name.lower())
    skip = {"", "line 1", "line 2", "line 3", "main", "default"} | {v.lower() for v in NAMED.values()}
    return sorted((t for t in found if len(t) >= 3 and t.lower() not in skip), key=len, reverse=True)


def scrubber(cfg, accounts=()):
    """A function that cleans one string."""
    _learn_secrets(cfg)
    terms = _terms(cfg, accounts)
    words = re.compile(r"(?<![A-Za-z0-9])(?:%s)(?![A-Za-z0-9])" % "|".join(map(re.escape, terms)), re.I) if terms else None

    def scrub(text):
        text = _redact(str(text))
        text = _URL.sub(r"\1://<address>", text)
        if words:
            text = words.sub("<private>", text)
        text = _EMAIL.sub("<email>", text)
        text = _IPV4.sub("<ip>", text)
        text = _IPV6.sub(lambda m: "<ip>" if "::" in m.group(0) or m.group(0).count(":") > 3 else m.group(0), text)
        return _HOST.sub(_host, text)
    return scrub
