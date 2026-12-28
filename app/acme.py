"""A small ACME client (RFC 8555): one certificate for one name, proven with a DNS record (dns-01).

Written here because coax already has requests and cryptography, and needs one path through the protocol only."""
import base64
import hashlib
import json
import time

import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

DIRECTORY = "https://acme-v02.api.letsencrypt.org/directory"
TIMEOUT = 30
DNS_WAIT = 10        # seconds for a new record to reach Cloudflare's name servers (certbot's default for Cloudflare)
POLL = 3
POLL_LIMIT = 180     # seconds for a check, and for the certificate
BAD_NONCE = "urn:ietf:params:acme:error:badNonce"


class AcmeError(Exception):
    pass


def new_key():
    """A new private key, as PEM."""
    return ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _why(resp):
    """What the server said is wrong, its answers for single names included."""
    try:
        problem = resp.json()
    except ValueError:
        problem = {}
    if not isinstance(problem, dict):
        problem = {}
    parts = [problem.get("detail")] + [p.get("detail") for p in problem.get("subproblems") or [] if isinstance(p, dict)]
    return "; ".join(str(p) for p in parts if p) or "HTTP %s" % resp.status_code


def _json(resp):
    """The answer's object. One that is none, a maintenance page say, is an error of the server's."""
    try:
        data = resp.json()
    except ValueError:
        data = None
    if resp.status_code >= 400 or not isinstance(data, dict):
        raise AcmeError("Let's Encrypt: " + _why(resp))
    return data


class Client:
    def __init__(self, account_pem, directory=DIRECTORY, verify=True):
        self.key = serialization.load_pem_private_key(account_pem, None)
        self.http = requests.Session()
        self.http.verify = verify
        self.http.headers["User-Agent"] = "coax"
        pub = self.key.public_key().public_numbers()
        self.jwk = {"crv": "P-256", "kty": "EC", "x": _b64(pub.x.to_bytes(32, "big")), "y": _b64(pub.y.to_bytes(32, "big"))}
        self.kid = self.nonce = None
        self.urls = _json(self._send("GET", directory))

    def _send(self, method, url, **kwargs):
        try:
            resp = self.http.request(method, url, timeout=TIMEOUT, allow_redirects=False, **kwargs)
        except requests.RequestException as exc:
            raise AcmeError("Let's Encrypt cannot be reached (%s)" % type(exc).__name__) from None
        self.nonce = resp.headers.get("Replay-Nonce") or self.nonce
        return resp

    def _post(self, url, payload=None):
        """A signed request. No payload reads the address (POST-as-GET)."""
        for attempt in range(5):
            if not self.nonce:
                self._send("HEAD", self.urls["newNonce"])
            head = dict({"alg": "ES256", "nonce": self.nonce, "url": url},
                        **({"kid": self.kid} if self.kid else {"jwk": self.jwk}))
            self.nonce = None   # each is good once
            protected = _b64(json.dumps(head).encode())
            body = "" if payload is None else _b64(json.dumps(payload).encode())
            r, s = decode_dss_signature(self.key.sign(("%s.%s" % (protected, body)).encode(), ec.ECDSA(hashes.SHA256())))
            resp = self._send("POST", url, headers={"Content-Type": "application/jose+json"}, data=json.dumps(
                {"protected": protected, "payload": body, "signature": _b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))}))
            if resp.status_code < 400:
                return resp
            if BAD_NONCE not in resp.text or attempt == 4:
                raise AcmeError("Let's Encrypt: " + _why(resp))

    def _wait(self, url, until, what):
        """Read url until its status is one of `until`."""
        deadline = time.monotonic() + POLL_LIMIT
        while True:
            state = _json(self._post(url))
            if state.get("status") in until:
                return state
            if state.get("status") not in ("pending", "processing", "ready"):
                errors = [c.get("error") or {} for c in state.get("challenges") or []] + [state.get("error") or {}]
                raise AcmeError("Let's Encrypt refused %s: %s" % (
                    what, "; ".join(str(e["detail"]) for e in errors if e.get("detail")) or state.get("status")))
            if time.monotonic() > deadline:
                raise AcmeError("Let's Encrypt did not finish %s in time" % what)
            time.sleep(POLL)

    def certificate(self, hostname, publish):
        """(certificate chain, private key) as PEM. publish(name, value) is a context manager that keeps a TXT record
        there while the server checks it."""
        account = self._post(self.urls["newAccount"], {"termsOfServiceAgreed": True})   # an account this key has is answered as it is
        self.kid = account.headers["Location"]
        made = self._post(self.urls["newOrder"], {"identifiers": [{"type": "dns", "value": hostname}]})
        order, at = _json(made), made.headers["Location"]
        thumb = _b64(hashlib.sha256(json.dumps(self.jwk, sort_keys=True, separators=(",", ":")).encode()).digest())
        for url in order["authorizations"]:
            auth = _json(self._post(url))
            if auth.get("status") == "valid":   # proven a short while ago
                continue
            challenge = next((c for c in auth["challenges"] if c["type"] == "dns-01"), None)
            if challenge is None:
                raise AcmeError("Let's Encrypt offers no DNS check for %s" % hostname)
            proof = _b64(hashlib.sha256(("%s.%s" % (challenge["token"], thumb)).encode()).digest())
            with publish("_acme-challenge." + hostname, proof):
                time.sleep(DNS_WAIT)
                self._post(challenge["url"], {})
                self._wait(url, ("valid",), "the check of " + hostname)
        self._wait(at, ("ready", "valid"), "the order")
        key = new_key()
        csr = x509.CertificateSigningRequestBuilder().subject_name(x509.Name([])).add_extension(
            x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False).sign(
            serialization.load_pem_private_key(key, None), hashes.SHA256())
        self._post(order["finalize"], {"csr": _b64(csr.public_bytes(serialization.Encoding.DER))})
        done = self._wait(at, ("valid",), "the certificate")
        return self._post(done["certificate"]).content, key
