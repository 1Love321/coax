"""Problem reports an app sent (/client/v1/report), kept in <data>/reports until a manager marks them posted or an admin discards them.
Nothing here goes anywhere by itself. Everything textual is cleaned (app.report) before it is stored."""
import base64
import binascii
import json
import os
import re
import threading
import time
import uuid

from app.config import atomic_write

KEEP, PER_ACCOUNT, KEEP_SECONDS = 20, 5, 30 * 86400
LOG_CHARS, SHOT_CHARS = 1_000_000, 3_000_000
BODY_BYTES = 6 * 1024 * 1024
_ID = re.compile(r"[0-9a-f]{32}")
_LOCK = threading.Lock()


class Full(Exception):
    pass


def string(body, key):
    """body[key] as a string; ValueError when it is something else."""
    value = body.get(key) or ""
    if not isinstance(value, str):
        raise ValueError("%s must be a string" % key)
    return value


def text(body, key, limit):
    """A log: its newest limit characters, from a whole line on."""
    value = string(body, key)
    if len(value) <= limit:
        return value
    return value[-limit:].partition("\n")[2]   # a half line can carry half of a secret past the cleaner


def picture(body):
    """The PNG as base64, "" for none; ValueError when it is not a PNG or too large."""
    shot = string(body, "screenshot")
    if not shot:
        return ""
    try:
        if len(shot) > SHOT_CHARS or not base64.b64decode(shot, validate=True).startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError
    except (binascii.Error, ValueError):
        raise ValueError("screenshot must be a PNG of up to 2 MB, in base64") from None
    return shot


def _all(folder, now):
    """Every stored report, oldest first. Old and unreadable ones are removed."""
    found = []
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return found
    for name in names:
        path = os.path.join(folder, name)
        try:
            with open(path, encoding="utf-8") as handle:
                report = json.load(handle)
            if not _ID.fullmatch(report["id"]) or now - report["t"] > KEEP_SECONDS:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            _remove(path)
            continue
        found.append(report)
    return sorted(found, key=lambda r: r["t"])


def _remove(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def save(folder, report, account, now=None):
    now = time.time() if now is None else now
    with _LOCK:
        kept = _all(folder, now)
        if sum(1 for r in kept if r["account"] == account and not r.get("posted")) >= PER_ACCOUNT:
            raise Full("%d reports are already waiting. Post one on coax's web page first." % PER_ACCOUNT)
        by_need = sorted(kept, key=lambda r: not r.get("posted"))   # posted ones make room first
        for old in by_need[:max(0, len(kept) - KEEP + 1)]:
            _remove(os.path.join(folder, old["id"] + ".json"))
        report = dict(report, id=uuid.uuid4().hex, t=now, account=account)
        atomic_write(os.path.join(folder, report["id"] + ".json"), json.dumps(report).encode("ascii"))
    return report["id"]


def listing(folder, now=None):
    """Those still waiting, newest first, without the logs and pictures."""
    with _LOCK:
        kept = _all(folder, time.time() if now is None else now)
    return [{k: r.get(k) for k in ("id", "t", "account", "app", "app_version", "device", "what")} for r in reversed(kept) if not r.get("posted")]


def get(folder, report_id):
    with _LOCK:
        return next((r for r in _all(folder, time.time()) if r["id"] == report_id), None)


def posted(folder, report_id):
    """A manager says it is on GitHub: it waits no longer. False for no such report."""
    with _LOCK:
        report = next((r for r in _all(folder, time.time()) if r["id"] == report_id), None)
        if report is None:
            return False
        atomic_write(os.path.join(folder, report_id + ".json"), json.dumps(dict(report, posted=True)).encode("ascii"))
    return True


def delete(folder, report_id):
    if _ID.fullmatch(report_id):
        with _LOCK:
            _remove(os.path.join(folder, report_id + ".json"))
