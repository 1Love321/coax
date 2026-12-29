"""Cloudflare API: the tunnel's account mode, Test (read-only) and Connect, and the DNS records of https at home.

Connect creates or reuses a tunnel named coax-<hostname with dots as dashes>, points the hostname at coax's tunnel
port, and adds a proxied CNAME to <tunnel id>.cfargotunnel.com when the token may edit DNS. A record already there
that points elsewhere is never changed. point_home, forget_home and txt_record are https at home's (app/homehttps.py): the
A record of the name at home and the certificate's TXT record. Permissions: Account > Cloudflare Tunnel > Edit and Zone > DNS > Edit.
"""
import contextlib
import json
import logging
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("coax.cloudflare")

API = "https://api.cloudflare.com/client/v4"
TIMEOUT = 15
SERVICE = "http://127.0.0.1:7781"


class CloudflareError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: this credentialed client should never follow one to another origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)
_READ_LIMIT = 2 * 1024 * 1024


def _read_capped(resp):
    data = resp.read(_READ_LIMIT + 1)
    if len(data) > _READ_LIMIT:
        raise CloudflareError("Cloudflare answer is larger than %d bytes" % _READ_LIMIT)
    return data


def _call(token, method, path, body=None, **params):
    """(HTTP status, parsed answer). Never raises for an HTTP error; raises CloudflareError when unreachable."""
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json", "User-Agent": "coax"})
    try:
        with _OPENER.open(req, timeout=TIMEOUT) as resp:
            return resp.status, json.loads(_read_capped(resp) or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(_read_capped(exc) or b"{}")
        except (ValueError, CloudflareError):
            return exc.code, {}
    except OSError as exc:
        raise CloudflareError("cannot reach Cloudflare: %s" % exc) from None
    except ValueError as exc:   # its text can hold the token (a line break inside it is an invalid header)
        raise CloudflareError("cannot reach Cloudflare: %s" % type(exc).__name__) from None


def _why(answer):
    errors = (answer or {}).get("errors") or []
    return "; ".join(str(e.get("message") or e) for e in errors if isinstance(e, dict)) or "no details"


def _ok(token, method, path, body=None, what="", **params):
    status, answer = _call(token, method, path, body, **params)
    if status >= 400 or not answer.get("success", False):
        raise CloudflareError("%s: Cloudflare said %s (%s)" % (what or path, _why(answer), status))
    return answer.get("result")


def _zone(token, hostname):
    """The zone holding hostname (its longest matching suffix), or raise."""
    labels = hostname.split(".")
    for i in range(len(labels) - 1):
        name = ".".join(labels[i:])
        found = _ok(token, "GET", "/zones", what="Looking up the domain", name=name)
        if found:
            return found[0]
    raise CloudflareError("no domain of %s is in this Cloudflare account (or the token cannot see it)"
                          % ".".join(labels[-2:]))


def tunnel_name(hostname):
    # Dashes doubled, then dots as dashes: a.b.example.com and a-b.example.com must never share a tunnel.
    return "coax-" + hostname.replace("-", "--").replace(".", "-")


def target(tunnel_id):
    return tunnel_id + ".cfargotunnel.com"


def test(token, hostname):
    """Check the token and hostname without changing anything."""
    try:
        zone = _zone(token, hostname)
        acc = zone["account"]["id"]
        verify = ("/accounts/%s/tokens/verify" % acc) if token.startswith("cfat_") else "/user/tokens/verify"
        state = (_ok(token, "GET", verify, what="Checking the token") or {}).get("status")
        tunnels = _call(token, "GET", "/accounts/%s/cfd_tunnel" % acc, per_page=1)[0] < 400
        status, answer = _call(token, "GET", "/zones/%s/dns_records" % zone["id"], name=hostname)
        dns = status < 400
    except CloudflareError as exc:
        return {"ok": False, "message": str(exc)}
    records = (answer.get("result") or []) if dns else []
    out = {"ok": state == "active" and tunnels, "zone": zone["name"], "account": zone["account"].get("name", ""),
           "tunnels": tunnels, "dns": dns}
    notes = ["Token %s" % (state or "unknown"), "domain %s" % zone["name"]]
    # Listing proves Read only; Edit shows at Connect.
    notes.append("can see tunnels (Connect also needs Account > Cloudflare Tunnel > Edit)" if tunnels
                 else "cannot read tunnels (needs Account > Cloudflare Tunnel > Edit)")
    notes.append("can read DNS" if dns else "cannot read DNS, so the record will be shown to add by hand")
    if records and not any(r.get("type") == "CNAME" and str(r.get("content", "")).endswith(".cfargotunnel.com")
                           for r in records):
        notes.append("%s already has a %s record (%s) that Connect will not change"
                     % (hostname, records[0].get("type"), records[0].get("content")))
    out["message"] = "; ".join(notes) + "."
    return out


def connect(token, hostname, saved):
    """Create or reuse the tunnel and its DNS record. Returns what to store, plus dns, record and message."""
    try:
        zone = _zone(token, hostname)
        acc, zid = zone["account"]["id"], zone["id"]
    except CloudflareError:
        # A token with tunnel rights but none on the domain: the tunnel still works, the record is added by hand.
        accounts = _ok(token, "GET", "/accounts", what="Looking up the account") or []
        if len(accounts) != 1:
            raise
        acc, zid = accounts[0]["id"], ""
    base = "/accounts/%s/cfd_tunnel" % acc
    tid = None
    if saved.get("tunnel_id") and saved.get("account_id") == acc:
        status, answer = _call(token, "GET", "%s/%s" % (base, saved["tunnel_id"]))
        if status < 400 and not (answer.get("result") or {}).get("deleted_at"):
            tid = saved["tunnel_id"]
    if tid is None:
        found = _ok(token, "GET", base, what="Listing tunnels", name=tunnel_name(hostname), is_deleted="false")
        if found:
            tid = found[0]["id"]
    if tid is None:
        tid = _ok(token, "POST", base, {"name": tunnel_name(hostname), "config_src": "cloudflare"},
                  what="Creating the tunnel")["id"]
    secret = _ok(token, "GET", "%s/%s/token" % (base, tid), what="Reading the tunnel token")
    _ok(token, "PUT", "%s/%s/configurations" % (base, tid), {"config": {"ingress": [
        {"hostname": hostname, "service": SERVICE, "originRequest": {}},
        {"service": "http_status:404"}]}}, what="Pointing the tunnel at coax")
    record = {"type": "CNAME", "name": hostname, "content": target(tid), "proxied": True}
    out = {"account_id": acc, "zone_id": zid, "tunnel_id": tid, "tunnel_token": secret, "dns_record_id": "",
           "record": record}
    status, answer = _call(token, "GET", "/zones/%s/dns_records" % zid, name=hostname) if zid else (403, {})
    if status >= 400:
        return dict(out, dns="manual", message="The tunnel is ready, but this token cannot edit DNS. Add this record "
                    "in Cloudflare: CNAME %s to %s, proxied." % (hostname, target(tid)))
    existing = answer.get("result") or []
    mine = [r for r in existing if r.get("type") == "CNAME" and r.get("content") == target(tid)]
    if mine:
        return dict(out, dns="exists", dns_record_id=mine[0].get("id", ""), message="Tunnel set up. The DNS record "
                    "was already in place.")
    ours = [r for r in existing if saved.get("dns_record_id") and r.get("id") == saved["dns_record_id"]
            and r.get("type") == "CNAME" and str(r.get("content", "")).endswith(".cfargotunnel.com")]
    if ours:   # coax's own record, still naming a tunnel that was replaced
        status, answer = _call(token, "PATCH", "/zones/%s/dns_records/%s" % (zid, ours[0]["id"]), {"content": target(tid)})
        if status < 400 and answer.get("success", False):
            return dict(out, dns="updated", dns_record_id=ours[0]["id"], message="Tunnel set up. coax's DNS record "
                        "now points at the new tunnel.")
    if existing:
        other = existing[0]
        return dict(out, dns="conflict", message="The tunnel is ready, but %s already has a %s record (%s). coax "
                    "never changes it: delete it in Cloudflare or pick another hostname, then Connect again."
                    % (hostname, other.get("type"), other.get("content")))
    status, answer = _call(token, "POST", "/zones/%s/dns_records" % zid, record)
    if status >= 400 or not answer.get("success", False):
        return dict(out, dns="manual", message="The tunnel is ready, but the DNS record could not be added (%s). "
                    "Add it in Cloudflare: CNAME %s to %s, proxied." % (_why(answer), hostname, target(tid)))
    return dict(out, dns="created", dns_record_id=(answer.get("result") or {}).get("id", ""),
                message="Tunnel set up. DNS record added.")


# -- https at home (app/homehttps.py): the name that points at coax's address on the LAN

RECORD_NOTE = "Added by coax for https at home"   # the record's comment at Cloudflare: known again if its id got lost


def _dns(token, method, path, body=None, what="", **params):
    status, answer = _call(token, method, path, body, **params)
    if status >= 400 or not answer.get("success", False):
        hint = ". The API token needs Zone > DNS > Edit for this domain" if status in (401, 403) else ""
        raise CloudflareError("%s: Cloudflare said %s (%s)%s" % (what, _why(answer), status, hint))
    return answer.get("result") or {}


def point_home(token, hostname, address, saved):
    """Make hostname an A record of address, not proxied, so the video never leaves the LAN. saved: {"zone_id",
    "record_id", "record_address"} of the record coax made before. Returns the same for now; without an id, the record
    is somebody else's and already right. A record coax did not make, or that was changed by hand, is never changed."""
    zid = _zone(token, hostname)["id"]
    path = "/zones/%s/dns_records" % zid
    found = [r for r in _dns(token, "GET", path, what="Reading the DNS records", name=hostname)
             if r.get("type") in ("A", "AAAA", "CNAME")]
    right = [r for r in found if r.get("type") == "A" and r.get("content") == address and not r.get("proxied")]
    mine = [r for r in found if saved.get("record_id") and r.get("id") == saved["record_id"]
            and r.get("content") in (address, saved.get("record_address")) and not r.get("proxied")] \
        or [r for r in right if r.get("comment") == RECORD_NOTE]
    other = [r for r in found if r not in mine and r not in right]
    if other:
        raise CloudflareError("%s already has a %s record (%s). coax never changes a record it did not make: delete it in "
                              "Cloudflare or pick another name" % (hostname, other[0].get("type"), other[0].get("content")))
    if mine and mine[0]["content"] != address:
        _dns(token, "PATCH", "%s/%s" % (path, mine[0]["id"]), {"content": address}, "Changing the DNS record")
    if mine or found:
        return {"zone_id": zid, "record_id": mine[0]["id"] if mine else "", "record_address": address if mine else ""}
    made = _dns(token, "POST", path, {"type": "A", "name": hostname, "content": address, "proxied": False,
                                      "comment": RECORD_NOTE}, "Adding the DNS record")
    return {"zone_id": zid, "record_id": made["id"], "record_address": address}


def forget_home(token, saved):
    """Delete the A record coax made, unless it is gone or was changed by hand. False when the token may not."""
    path = "/zones/%s/dns_records/%s" % (saved["zone_id"], saved["record_id"])
    status, answer = _call(token, "GET", path)
    record = answer.get("result") or {}
    if status < 400 and not record.get("proxied") and [record.get(k) for k in ("type", "name", "content")] == \
            ["A", saved["record_name"], saved["record_address"]]:
        status, answer = _call(token, "DELETE", path)
    if status in (401, 403):
        return False
    if status >= 400 and status != 404:
        raise CloudflareError("Removing the DNS record: Cloudflare said %s (%s)" % (_why(answer), status))
    return True


@contextlib.contextmanager
def txt_record(token, zone_id, name, value):
    """A TXT record of its own for as long as the block runs. Others of that name stay."""
    path = "/zones/%s/dns_records" % zone_id
    # One left by a try that was cut off: Let's Encrypt asks for the same value again, and Cloudflare refuses a second
    # record like it. The value comes from coax's own account key, so nobody else's can be equal.
    left = [r["id"] for r in _dns(token, "GET", path, what="Reading the DNS records", name=name)
            if r.get("type") == "TXT" and str(r.get("content")).strip('"') == value]
    rid = left[0] if left else _dns(token, "POST", path, {"type": "TXT", "name": name, "content": '"%s"' % value, "ttl": 60},
                                    "Adding the DNS record for the certificate")["id"]
    try:
        yield
    finally:
        try:
            _dns(token, "DELETE", "%s/%s" % (path, rid), what="Removing the certificate's DNS record")
        except CloudflareError as exc:   # it proves nothing any more, and must not hide what happened in the block
            log.warning("home https: %s", exc)
