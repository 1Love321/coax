"""The captions of what coax's own apps play (POST /client/v1/captions), kept to build the search for ads on: a protected
channel's video never passes through coax, so only the player can read them.

Taken only while an admin has Settings > Access > Collect captions on. No name, device or address is kept.
"""
import json
import logging
import math
import os
import re
import threading
import time

from app import playing

EVERY = 5                    # seconds between an app's batches, in capabilities
LINES = 200                  # captions of one batch
LETTERS = 1000               # of one caption
DAY_MOST = 10 * 1024 * 1024  # bytes of a day: about 70 hours of captions
DAYS = 14
STATES = ("playing", "paused", "stalled")
CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")
_lock = threading.Lock()
_said = [None]               # the last error of a write: said once, not for each batch
log = logging.getLogger("coax.captionlog")


def seconds(value, most=playing.MOST):
    if type(value) not in (int, float) or not abs(value) <= most or not math.isfinite(value):
        raise ValueError("times must be plain numbers of seconds")
    return round(value, 3)


def read(body):
    """One batch as it is kept. ValueError when it cannot be used."""
    play, lines = body.get("play"), body.get("lines")
    if not isinstance(play, str) or not playing.PLAY_ID.fullmatch(play):
        raise ValueError("play must be the play's own id, 8 to 64 letters, digits and dashes")
    if body.get("stream") not in playing.STREAMS:
        raise ValueError("stream must be one of " + ", ".join(playing.STREAMS))
    if body.get("state") not in STATES:
        raise ValueError("state must be one of " + ", ".join(STATES))
    if type(body.get("track")) is not bool:
        raise ValueError("track must be true or false")
    if not isinstance(lines, list) or len(lines) > LINES:
        raise ValueError("lines must be a list of at most %d" % LINES)
    kept = []
    for line in lines:
        if not isinstance(line, list) or len(line) != 3 or not isinstance(line[2], str):
            raise ValueError("a line is [start, end or null, text]")
        start, end, text = line
        text = CONTROL.sub("", text.encode("utf-8", "replace").decode())[:LETTERS]
        kept.append([seconds(start), None if end is None else seconds(end), text])
    return {"play": play, "stream": body["stream"], "state": body["state"], "track": body["track"],
            "at": seconds(body.get("at")), "lines": kept}


def old(data_dir, now):
    """The days that are over their time, for the daily cleanup: they go also when nobody sends anything any more."""
    path, oldest = os.path.join(data_dir, "captions"), time.strftime("%Y%m%d.jsonl", time.gmtime(now - DAYS * 86400))
    names = os.listdir(path) if os.path.isdir(path) else ()
    return [os.path.join(path, name) for name in names if re.fullmatch(r"\d{8}\.jsonl", name) and name <= oldest]


def keep(data_dir, uid, batch):
    """Add a batch to the day's file. A full day takes no more."""
    now, path = time.time(), os.path.join(data_dir, "captions")
    name = time.strftime("%Y%m%d.jsonl", time.gmtime(now))
    line = (json.dumps(dict(batch, uid=uid, time=round(now, 3)), ensure_ascii=False) + "\n").encode()
    with _lock:
        try:
            os.makedirs(path, exist_ok=True)
            file = os.path.join(path, name)
            size = os.path.getsize(file) if os.path.exists(file) else 0
            if size + len(line) <= DAY_MOST:
                with open(file, "ab") as out:
                    out.write(line)
            _said[0] = None
        except OSError as exc:      # a full or read-only folder: the app sends a batch every 5 s
            if _said[0] != str(exc):
                _said[0] = str(exc)
                log.error("captions not kept: %s", exc)
