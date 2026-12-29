"""Invite links: one use, a few days, kept in /data/invites.json (0600) by the SHA-256 of the code, never the code.

Not in backups: a restore must not bring back a revoked link.
"""
import hashlib
import hmac
import os
import secrets
import threading
import time

from app import auth

INVITE_DAYS = 7
MAX_INVITES = 50
CODE_SECONDS = 600   # a mailed six-digit code
CODE_TRIES = 5
CODE_SENDS = 3   # in an hour, per invite
FIELDS = {"id", "name_hint", "email", "role", "grants", "made_by", "created", "expires"}   # of a stored invite


class WrongCode(ValueError):
    """The mailed code is not right."""


def _key(code):
    return hashlib.sha256(code.encode("utf-8", "replace")).hexdigest() if isinstance(code, str) else ""


class Invites:
    def __init__(self, data_dir):
        self.path = os.path.join(data_dir, "invites.json")
        self.lock = threading.Lock()
        self.codes = {}   # invite id -> the mailed code; only in memory
        self.codes_lock = threading.Lock()   # its own: check_email_code runs inside take(), which holds lock

    def email_code(self, invite_id, now=None, send=None):
        """A new six-digit code, replacing the last once send(code) has mailed it: a send that fails leaves the code
        the person already has. It counts toward the hour whether or not the mail goes."""
        now = time.time() if now is None else now
        with self.codes_lock:
            held = self.codes.get(invite_id) or {"code": "", "until": 0, "wrong": 0}
            sent = [t for t in held.get("sent", ()) if now - t < 3600]
            if len(sent) >= CODE_SENDS:
                raise ValueError("Too many codes were sent. Try again in an hour.")
            self.codes[invite_id] = dict(held, sent=sent + [now])
        code = "%06d" % secrets.randbelow(10 ** 6)
        if send:
            send(code)   # no lock held while mail goes
        with self.codes_lock:
            held = self.codes.get(invite_id)
            if held:   # an invite dropped meanwhile gets no code
                held.update(code=code, until=now + CODE_SECONDS, wrong=0)
        return code

    def check_email_code(self, invite_id, code, now=None):
        """Only wrong tries count: a right code stays good when the name or password is then refused."""
        now = time.time() if now is None else now
        with self.codes_lock:
            held = self.codes.get(invite_id)
            if not held or now >= held["until"] or held["wrong"] >= CODE_TRIES:
                return False
            if isinstance(code, str) and hmac.compare_digest(code.encode("utf-8", "replace"), held["code"].encode()):
                return True
            held["wrong"] += 1
        return False

    def _forget(self, rows):
        """Drops the mailed codes of invites that are gone."""
        with self.codes_lock:
            for row in rows:
                self.codes.pop(row["id"], None)

    def _rows(self, now):
        """{key: row} without the expired ones, and whether any was dropped. Call under the lock."""
        now = time.time() if now is None else now
        held = auth._load(self.path, {})
        if not isinstance(held, dict):
            held = {}   # as an unreadable file
        # A damaged row (a hand edit) is dropped like an expired one: it would fail every invites call.
        whole = {k: v for k, v in held.items() if isinstance(v, dict) and FIELDS <= v.keys()
                 and isinstance(v["expires"], (int, float)) and isinstance(v["created"], (int, float))}
        rows = {k: v for k, v in whole.items() if now < v["expires"]}
        self._forget(v for k, v in whole.items() if k not in rows)
        return rows, len(rows) != len(held)

    def make(self, made_by, name_hint="", email="", role="viewer", grants=None, now=None):
        """(row, code). The code is only ever here: the file has its hash."""
        if role not in auth.ROLES:
            raise ValueError("That is not a role.")
        if not isinstance(name_hint, str) or len(name_hint) > 64:
            raise ValueError("A name is at most 64 characters.")
        email = auth.Users._check_email(email)
        now = time.time() if now is None else now
        code = secrets.token_urlsafe(32)
        row = {"id": secrets.token_hex(6), "name_hint": name_hint, "email": email, "role": role, "grants": grants,
               "made_by": made_by, "created": now, "expires": now + INVITE_DAYS * 86400}
        with self.lock:
            rows, _ = self._rows(now)
            if len(rows) >= MAX_INVITES:
                raise ValueError("There are already %d invites waiting. Revoke one first." % MAX_INVITES)
            rows[_key(code)] = row
            auth._save(self.path, rows)
        return dict(row), code

    def list(self, now=None):
        with self.lock:
            rows, dropped = self._rows(now)
            if dropped:
                auth._save(self.path, rows)
        return sorted(rows.values(), key=lambda row: row["created"])

    def look(self, code, now=None):
        with self.lock:
            return self._rows(now)[0].get(_key(code))

    def take(self, code, use, now=None):
        """use(row) for the one caller who gets the invite; None when there is none. It is deleted before use runs,
        and put back when use raises, so use must raise only while what it does is not yet written. use must not call
        anything here that takes self.lock: it is held."""
        with self.lock:
            rows, _ = self._rows(now)
            key = _key(code)
            row = rows.pop(key, None)
            if row is None:
                return None
            auth._save(self.path, rows)
            try:
                made = use(dict(row))
            except BaseException:
                rows[key] = row
                auth._save(self.path, rows)
                raise
            self._forget([row])
            return made

    def revoke(self, invite_id):
        with self.lock:
            rows, _ = self._rows(None)
            kept = {k: v for k, v in rows.items() if v["id"] != invite_id}
            if len(kept) == len(rows):
                return False
            auth._save(self.path, kept)
            self._forget(v for k, v in rows.items() if k not in kept)
        return True

    def recode(self, invite_id, send):
        """A new code for a waiting invite, stored only once send(row, code) returned; the old one works until then.
        The lock is not held while sending: a slow mail server must not stall accepts."""
        code = secrets.token_urlsafe(32)
        with self.lock:
            row = next((v for v in self._rows(None)[0].values() if v["id"] == invite_id), None)
        if row is not None:
            send(dict(row), code)
        with self.lock:   # read again: it may have been used or revoked while the mail went out
            rows, _ = self._rows(None)
            old = next((k for k, v in rows.items() if v["id"] == invite_id), None)
            if old is None:
                raise ValueError("That invite is gone.")
            row = rows[_key(code)] = rows.pop(old)
            auth._save(self.path, rows)
        return row

    def drop_maker(self, user_id):
        """Ends the invites user_id made, and says how many."""
        with self.lock:
            rows, _ = self._rows(None)
            kept = {k: v for k, v in rows.items() if v["made_by"] != user_id}
            if len(kept) != len(rows):
                auth._save(self.path, kept)
                self._forget(v for k, v in rows.items() if k not in kept)
        return len(rows) - len(kept)

    def drop_lineup(self, lineup_id):
        """As auth.Users.drop_lineup: a later lineup of the same id must not be the invited person's."""
        with self.lock:
            rows, _ = self._rows(None)
            changed = False
            for row in rows.values():
                lineups = (row["grants"] or {}).get("lineups")
                if isinstance(lineups, list) and lineup_id in lineups:
                    row["grants"]["lineups"] = [i for i in lineups if i != lineup_id]
                    changed = True
            if changed:
                auth._save(self.path, rows)
