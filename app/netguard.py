"""Fetching only from public addresses: no address on this network, and no name that changes its answer (DNS rebinding)."""

import ipaddress
import requests
import requests.adapters
import socket
import urllib.parse
import urllib3
import urllib3.connection
import urllib3.connectionpool

def _plain_url(url):
    """True when urllib and urllib3 (what requests connects with) read the same host from an address: no user part,
    no backslash, nothing else they read differently."""
    if not isinstance(url, str) or "\\" in url or any(ord(c) < 33 for c in url):
        return False
    try:
        mine = urllib.parse.urlsplit(url)
        theirs = urllib3.util.parse_url(url)
    except (ValueError, urllib3.exceptions.LocationParseError):
        return False
    if "@" in (mine.netloc or "") or theirs.auth:
        return False
    return (mine.hostname or "").lower() == (theirs.host or "").lower().strip("[]") and \
        (mine.port or None) == (theirs.port or None)


def _public_ip(text):
    """True for an address on the public internet. is_global alone lets multicast through, and 6to4 and Teredo
    addresses carry another address inside."""
    address = ipaddress.ip_address(text.split("%")[0])
    return address.is_global and not (address.is_multicast or address.is_reserved or
                                      getattr(address, "sixtofour", None) or getattr(address, "teredo", None))


def _public_addresses(host):
    """The addresses a name resolves to, or [] when it does not resolve or any of them is not public."""
    try:
        found = list(dict.fromkeys(info[4][0] for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)))
    except (OSError, UnicodeError):
        return []
    return found if all(_public_ip(address) for address in found) else []


def _local_host(url):
    """True when an artwork address does not point at the public internet (never fetched for an app), or cannot be
    read the same way by every parser (then it is treated as local: never fetched)."""
    if not _plain_url(url):
        return True
    host = urllib.parse.urlsplit(url).hostname or ""
    if host.lower() in ("localhost", "") or host.lower().endswith(".local"):
        return True
    return not _public_addresses(host)


class _PublicOnly:
    """A connection that resolves its host once, checks the answer and connects to exactly the address it checked: a
    name that answers differently the second time (DNS rebinding) cannot lead it to this network. The certificate is
    still checked against the name."""

    def _new_conn(self):
        addresses = _public_addresses(self.host)
        if not addresses:
            raise urllib3.exceptions.NewConnectionError(self, "not a public address")
        error = None
        for address in addresses:
            try:
                return urllib3.util.connection.create_connection(
                    (address, self.port), self.timeout, source_address=self.source_address,
                    socket_options=self.socket_options)
            except OSError as exc:
                error = exc
        raise urllib3.exceptions.NewConnectionError(self, "no public address answered (%s)" % error.__class__.__name__)


class _PublicHTTPConnection(_PublicOnly, urllib3.connection.HTTPConnection):
    pass


class _PublicHTTPSConnection(_PublicOnly, urllib3.connection.HTTPSConnection):
    pass


class _PublicHTTPPool(urllib3.connectionpool.HTTPConnectionPool):
    ConnectionCls = _PublicHTTPConnection


class _PublicHTTPSPool(urllib3.connectionpool.HTTPSConnectionPool):
    ConnectionCls = _PublicHTTPSConnection


class _PublicAdapter(requests.adapters.HTTPAdapter):
    """Sends a requests session through the connections above: what artwork is fetched with."""

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _PublicHTTPPool, "https": _PublicHTTPSPool}
