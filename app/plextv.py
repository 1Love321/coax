"""The plex.tv sign-in: the PIN flow Plex's own apps use.

1. coax asks plex.tv for a PIN (POST /api/v2/pins) under its own client identifier (a random id kept in
   <data>/cache/plex-client-id, so plex.tv lists one "coax" device however often Connect is pressed) and hands the
   browser app.plex.tv's sign-in page for it.
2. The page polls; once the user signs in, the PIN carries the user's token, and `finish(token)` takes it.

The token is never logged or returned. Error messages name what failed, never an address that could carry a code.
"""

import logging
import os
import threading
import time
import urllib.parse
import uuid

import requests

log = logging.getLogger("coax.plex")

PLEX_TV = "https://plex.tv"
AUTH_PAGE = "https://app.plex.tv/auth#?"
PRODUCT = "coax"
TIMEOUT = 15
PIN_LIFETIME = 30 * 60        # plex.tv's PINs live about this long; older ones are forgotten


SUPERSEDED = "This sign-in was superseded by Disconnect. Press Connect again."


class ConnectError(Exception):
    pass


def client_id(data_dir):
    """coax's stable client identifier for plex.tv, made once."""
    path = os.path.join(data_dir, "cache", "plex-client-id")
    try:
        with open(path) as handle:
            value = handle.read().strip()
        if value and all(32 <= ord(ch) <= 126 for ch in value):
            return value
        # Anything else (CR/LF inside, controls, non-ASCII) would break every header:
        # fall through and regenerate/overwrite instead of returning it forever.
    except (OSError, UnicodeDecodeError):
        pass   # a corrupt client-id file regenerates below instead of 500ing every Connect call
    value = "coax-" + uuid.uuid4().hex
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as handle:
        handle.write(value + "\n")
    os.replace(tmp, path)
    return value


class SignIn:
    """The Connect button's server side. A subclass keeps the token (`finish`); `on_done()` runs after a successful
    sign-in."""

    def __init__(self, data_dir, session=None, plex_tv=PLEX_TV, on_done=None):
        self.data_dir = data_dir
        self.http = session or requests.Session()
        self.http.trust_env = False
        self.plex_tv = plex_tv.rstrip("/")
        self.on_done = on_done
        self._lock = threading.Lock()
        self._pins = {}   # pin id -> {"created", "state", "message", "busy"}
        self._gen = 0     # bumped by sign-out: an in-flight poll finishing after it is superseded

    def finish(self, token):
        """Keep the token and return a message for the page. Called with the lock held."""
        raise NotImplementedError

    def _headers(self):
        return {"Accept": "application/json", "X-Plex-Product": PRODUCT,
                "X-Plex-Client-Identifier": client_id(self.data_dir)}

    def start(self):
        """A new PIN: {"pin_id", "auth_url"}. Raises ConnectError."""
        with self._lock:
            gen0 = self._gen
        try:
            resp = self.http.post(self.plex_tv + "/api/v2/pins", params={"strong": "true"}, headers=self._headers(),
                                  timeout=TIMEOUT)
        except requests.RequestException as exc:
            raise ConnectError("plex.tv did not answer (%s)" % exc.__class__.__name__) from None
        if resp.status_code not in (200, 201):
            raise ConnectError("plex.tv answered %d to a sign-in request" % resp.status_code)
        try:
            pin = resp.json()
            _raw_id, _raw_code = pin["id"], pin["code"]
            if isinstance(_raw_id, bool) or isinstance(_raw_code, bool) \
                    or not isinstance(_raw_id, (str, int)) or not isinstance(_raw_code, (str, int)) \
                    or not str(_raw_id) or not str(_raw_code):
                raise ValueError("bad pin")
            pin_id, code = str(_raw_id), str(_raw_code)
        except (ValueError, KeyError, TypeError):
            raise ConnectError("plex.tv answered something that is not a sign-in code") from None
        try:
            pin_id.encode("utf-8")
            code.encode("utf-8")
        except UnicodeError:
            raise ConnectError("plex.tv answered something that is not a sign-in code") from None
        now = time.time()
        with self._lock:
            if self._gen != gen0:
                # Disconnect landed during the plex.tv round-trip: registering this pin
                # now would resurrect a superseded connect after its pin-clear.
                raise ConnectError(SUPERSEDED)
            for old in [k for k, v in self._pins.items() if now - v["created"] > PIN_LIFETIME]:
                del self._pins[old]
            self._pins[pin_id] = {"created": now, "state": "waiting", "message": "", "busy": False}
        query = urllib.parse.urlencode({"clientID": client_id(self.data_dir), "code": code,
                                        "context[device][product]": PRODUCT})
        return {"pin_id": pin_id, "auth_url": AUTH_PAGE + query}

    def poll(self, pin_id):
        """{"state": "waiting"|"done"|"error", "message"}. When the PIN carries the user's token, it is kept right
        here (one poll does it; polls meanwhile answer waiting)."""
        pin_id = str(pin_id)
        with self._lock:
            pin = self._pins.get(pin_id)
            if pin is None:
                return {"state": "error", "message": "This sign-in is unknown or expired. Press Connect again."}
            if pin["state"] != "waiting" or pin["busy"]:
                return {"state": pin["state"], "message": pin["message"]}
            if time.time() - pin["created"] > PIN_LIFETIME:
                pin.update(state="error", message="The sign-in expired. Press Connect again.")
                return {"state": "error", "message": pin["message"]}
            pin["busy"] = True
            gen0 = self._gen
        try:
            token = self._pin_token(pin_id)
            if not token:
                # A Disconnect may have landed during the token check: report it now
                # instead of a misleading waiting (the next poll would only say expired).
                with self._lock:
                    _gen_changed = self._gen != gen0
                    _pin_gone = pin_id not in self._pins
                if _gen_changed:
                    return {"state": "error", "message": SUPERSEDED}
                if _pin_gone:
                    return {"state": "error", "message": "This sign-in is unknown or expired. Press Connect again."}
                if time.time() - pin["created"] > PIN_LIFETIME:
                    # Lifetime crossed during the token check: expire now, not next poll.
                    pin.update(state="error", message="The sign-in expired. Press Connect again.")
                    return {"state": "error", "message": pin["message"]}
                return {"state": "waiting", "message": "Waiting for you to sign in to Plex."}
            with self._lock:   # one step with sign_out: a Disconnect that landed meanwhile wins
                if self._gen != gen0:
                    state, message = "error", SUPERSEDED
                elif pin_id not in self._pins:   # expiry cleanup removed the pin
                    state, message = "error", "This sign-in is unknown or expired. Press Connect again."
                else:
                    message, state = self.finish(token), "done"
        except ConnectError as exc:
            state, message = "error", str(exc)
        finally:
            with self._lock:
                pin["busy"] = False
        log.info("Plex: Connect %s: %s", "finished" if state == "done" else "failed", message)
        with self._lock:
            pin.update(state=state, message=message)
        if state == "done" and self.on_done is not None:
            try:
                self.on_done()
            except Exception:  # noqa: BLE001 - the connect itself worked
                log.exception("Plex: could not start the guide refresh after Connect")
        return {"state": state, "message": message}

    def _pin_token(self, pin_id):
        try:
            resp = self.http.get(self.plex_tv + "/api/v2/pins/" + urllib.parse.quote(pin_id, safe=""),
                                 headers=self._headers(), timeout=TIMEOUT)
        except requests.RequestException:
            return None   # a missed poll; the page asks again
        if resp.status_code == 404:
            raise ConnectError("The sign-in expired. Press Connect again.")
        if resp.status_code != 200:
            return None
        try:
            data = resp.json()
        except ValueError:
            return None
        if not isinstance(data, dict):
            raise ConnectError("plex.tv gave an unusable answer. Press Connect again.")
        token = data.get("authToken") or None
        if token:
            # Only a plain string/int token is usable: anything else (list/dict/bool/
            # float, or an unencodable string) would crash later requests (poll
            # 500, pin stuck, garbage kept): reject it here.
            if isinstance(token, bool) or not isinstance(token, (str, int)):
                raise ConnectError("plex.tv gave an unusable sign-in token. Press Connect again.")
            token = str(token)
            if not all(33 <= ord(ch) <= 126 for ch in token):
                # Printable non-space ASCII only: it travels in an Authorization header,
                # so CR/LF/control/space/non-ASCII would break (or inject) the header.
                raise ConnectError("plex.tv gave an unusable sign-in token. Press Connect again.")
        return token
