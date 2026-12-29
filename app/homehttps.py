"""https at home (Settings > Access > Secure address at home): a second name on the user's own Cloudflare domain that
points at coax's LAN address, a Let's Encrypt certificate for it, and coax's TLS port that serves the same app.

One thread does it all: the DNS record, the certificate, the port, and all of it again in good time. What fails is
tried again later, and a certificate that still counts stays in use meanwhile. The running port takes a new
certificate for the connections that come after it, so a renewal cuts no stream."""
import ipaddress
import json
import logging
import os
import socket
import ssl
import threading
import time
import urllib.parse

from cryptography import x509

from app import acme, cloudflare
from app import config as configmod

log = logging.getLogger("coax.homehttps")

CHECK = 12 * 3600          # between looks at the DNS record and the certificate's age
RETRY_FIRST, RETRY_MAX = 3600, 12 * 3600   # Let's Encrypt allows five failed checks of a name an hour
RENEW_AT = 2 / 3           # of its life, as Let's Encrypt asks: 90 days now, 64 from February 2027, 45 from 2028
PRIVATE = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")]


class Problem(Exception):
    pass


def lan_address(base_url):
    """The IPv4 address the name has to point at, from the Base URL: inside a container coax cannot see it by itself."""
    host = urllib.parse.urlsplit(base_url or "").hostname
    if not host:
        raise Problem("Set the Base URL under General first: it says at which address your network reaches coax")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        try:
            address = ipaddress.ip_address(socket.gethostbyname(host))
        except (OSError, ValueError):
            raise Problem("coax cannot find the address of %s. Put coax's IP address in the Base URL under General, like "
                          "http://192.168.1.50:7780" % host) from None
    if address.version != 4 or not any(address in net for net in PRIVATE):
        raise Problem("The Base URL under General leads to %s, which is not an IPv4 address on a home network" % address)
    return str(address)


def certificate_times(path, hostname):
    """(valid from, until) of the saved certificate, as time stamps, or None when there is none for hostname."""
    try:
        with open(path, "rb") as handle:
            cert = x509.load_pem_x509_certificate(handle.read())
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
    except (OSError, ValueError, x509.ExtensionNotFound):
        return None
    if hostname not in names:
        return None
    return cert.not_valid_before_utc.timestamp(), cert.not_valid_after_utc.timestamp()


def _wanted(cfg):
    cfg = cfg or {}
    return ((cfg.get("home_https") or {}).get("hostname"), (cfg.get("tunnel") or {}).get("api_token"),
            (cfg.get("server") or {}).get("base_url"))


class HomeHTTPS:
    def __init__(self, store, make_server, port, directory=acme.DIRECTORY, verify=True):
        """make_server(context) binds the TLS port."""
        self.store, self.make_server, self.port = store, make_server, port
        self.directory, self.verify = directory, verify
        self.dir = os.path.join(store.data_dir, "https")
        self._server = self._thread = None
        self._serving = ""                # the name the open port has a certificate for
        self._lock = threading.Lock()     # around opening and closing the port. Never read the store while holding it
        self._tries = None                # (failures in a row, time of the next try), once read
        self._wake, self._stop, self._again = threading.Event(), threading.Event(), threading.Event()
        self._status = {"error": "", "note": "", "address": "", "until": 0}

    # -- control
    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True, name="home-https")
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(5)
        self._close()

    def on_config(self, old_cfg, new_cfg):
        if _wanted(old_cfg) != _wanted(new_cfg):
            if self._serving and _wanted(new_cfg)[0] != self._serving:
                self._close()   # now: the thread may be busy with Let's Encrypt for minutes
            self.again()

    def again(self):
        """Look at everything now, whatever the retry time."""
        self._again.set()   # the thread clears the retry time itself: a try that runs now may be about to write one
        self._wake.set()

    def status(self):
        conf = self.store.get()["home_https"]
        host, error = conf["hostname"], self._status["error"]
        if host:
            state = "on" if self._serving == host else "error" if error else "starting"
        else:
            state = "stopping" if conf["record_id"] and not error else "off"
        return dict(self._status, state=state, url="https://%s:%d" % (host, self.port) if host else "")

    # -- the thread
    def _run(self):
        while not self._stop.is_set():
            self._wake.clear()
            if self._again.is_set():
                self._again.clear()
                self._save_retry(0, 0)
                self._status.update(error="", note="")
            wait = CHECK
            try:
                self._serve_saved()       # first, and whatever the retry time: a restart needs nobody else
                failures, at = self._retry()
                wait = at - time.time()
                if wait <= 0:
                    self._pass()
                    self._save_retry(0, 0)
                    self._status["error"] = ""
                    wait = CHECK
            except Exception as exc:  # noqa: BLE001 - the thread outlives whatever goes wrong
                expected = isinstance(exc, (Problem, acme.AcmeError, cloudflare.CloudflareError))
                self._status["error"] = str(exc) if expected else "Something went wrong (%s, see Logs)" % type(exc).__name__
                log.warning("home https: %s", exc, exc_info=not expected)
                failures = self._retry()[0]
                wait = min(RETRY_FIRST * 2 ** failures, RETRY_MAX)
                self._save_retry(failures + 1, time.time() + wait, self._status["error"])
            self._wake.wait(max(1, min(wait, CHECK)))

    def _pass(self):
        cfg = self.store.get()
        conf, token = cfg["home_https"], cfg["tunnel"].get("api_token")
        host = conf["hostname"]
        if self._serving != host:
            self._close()   # opened again for the old name while it was being changed
        if conf["record_id"] and conf["record_name"] != host:   # switched off, or another name
            if not token or not cloudflare.forget_home(token, conf):
                self._status["note"] = ("coax may not remove the DNS record of %s any more (another API token, or none). "
                                        "Delete it in Cloudflare yourself." % conf["record_name"])
                log.warning("home https: %s", self._status["note"])
            self._save_record({"zone_id": "", "record_id": "", "record_address": ""}, "")
            conf = self.store.get()["home_https"]
        if not host:
            return
        if not token:
            raise Problem("coax has no Cloudflare API token any more: add it under Tunnel")
        address = lan_address(cfg["server"].get("base_url"))
        record = cloudflare.point_home(token, host, address, conf)
        self._status["address"] = address
        if any(record[k] != conf[k] for k in record) or conf["record_name"] != host:
            self._save_record(record, host)
        times = self._saved(host)[0]
        if not times or time.time() >= times[0] + (times[1] - times[0]) * RENEW_AT:
            chain, key = acme.Client(self._account(), self.directory, self.verify).certificate(
                host, lambda name, value: cloudflare.txt_record(token, record["zone_id"], name, value))
            self._save_certificate(host, chain + b"\n" + key)   # one file, so the two always belong together
            log.info("home https: new certificate for %s", host)
            self._serve_saved()

    def _save_certificate(self, host, pem):
        """Tried before it takes the place of the one in use, which may be good for weeks."""
        path = self._file(host)
        fresh = path + ".new"
        try:
            configmod.atomic_write(fresh, pem)
            times = certificate_times(fresh, host)
            if not times or times[1] <= time.time():
                raise ValueError("not a certificate for %s that counts now" % host)
            ssl.create_default_context(ssl.Purpose.CLIENT_AUTH).load_cert_chain(fresh)   # the whole chain, and its own key
            os.replace(fresh, path)
        except (ValueError, ssl.SSLError) as exc:
            log.warning("home https: the new certificate is of no use (%s)", exc)
            raise Problem("Let's Encrypt sent a certificate that coax cannot use") from None
        except OSError as exc:
            raise Problem("coax cannot save the new certificate (%s)" % (exc.strerror or exc)) from None
        finally:
            if os.path.exists(fresh):
                os.remove(fresh)

    def _save_record(self, record, name):
        def mutate(cfg):
            cfg["home_https"].update(record, record_name=name)
        self.store.update(mutate)

    # -- files
    def _file(self, host):
        return os.path.join(self.dir, host + ".pem")

    def _account(self):
        path = os.path.join(self.dir, "account.pem")
        try:
            with open(path, "rb") as handle:
                return handle.read()
        except FileNotFoundError:
            key = acme.new_key()
            configmod.atomic_write(path, key)
            return key

    def _retry(self):
        """(failures in a row, time of the next try): kept over restarts, so those never add up to a ban."""
        if self._tries is None:
            self._tries = self._read_retry()
        return self._tries

    def _read_retry(self):
        try:
            with open(os.path.join(self.dir, "retry.json"), encoding="utf-8") as handle:
                saved = json.load(handle)
            failures, at = int(saved["failures"]), float(saved["at"])
            if at > time.time():
                self._status["error"] = str(saved.get("error") or "")
            return failures, min(at, time.time() + RETRY_MAX)   # a clock that was wrong
        except (OSError, ValueError, KeyError, TypeError):
            return 0, 0

    def _save_retry(self, failures, at, error=""):
        self._tries = failures, at
        path = os.path.join(self.dir, "retry.json")
        try:
            if failures:
                configmod.atomic_write(path, json.dumps({"failures": failures, "at": at, "error": error}).encode())
            elif os.path.exists(path):
                os.remove(path)
        except OSError as exc:   # a full disk must not end the thread
            log.warning("home https: cannot write %s (%s)", path, exc)

    # -- the port
    def _saved(self, host):
        """The times of the saved certificate and a TLS context with it. (None, None) without one that works: a new one is due."""
        times = certificate_times(self._file(host), host) if host else None
        if not times:
            return None, None
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        try:
            context.load_cert_chain(self._file(host))
        except OSError as exc:   # ssl.SSLError too
            log.warning("home https: the saved certificate is of no use (%s)", exc)
            return None, None
        return times, context

    def _serve_saved(self):
        """Serve with the saved certificate, or not at all."""
        host = self.store.get()["home_https"]["hostname"]
        times, context = self._saved(host)
        if not times and host and self._serving == host and self._status["until"] > time.time():
            return   # the open port has a good one in memory, and _pass replaces the file
        self._status["until"] = int(times[1]) if times else 0
        if not times or times[1] <= time.time():
            return self._close()
        with self._lock:
            if self._stop.is_set():   # the certificate came after stop() had given up waiting for it
                return
            if self._server is not None:
                self._server.use_tls(context)   # for new connections; the open ones go on
            else:
                try:
                    self._server = self.make_server(context)
                except OSError as exc:
                    raise Problem("coax cannot open port %d (%s)" % (self.port, exc.strerror or exc)) from None
                threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True,
                                 name="https-port").start()
                log.info("home https: listening on port %d", self.port)
            self._serving = host

    def _close(self):
        with self._lock:
            server, self._server, self._serving = self._server, None, ""
            if server is not None:
                server.shutdown()        # takes no new ones; streams that play go on
                server.server_close()
