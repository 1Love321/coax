"""Antenna signal figures: Channels DVR's activity for a tuner used through it, else the tuner's own /status.json.

Only this module's thread reads the network; every other call answers from memory.
"""

import collections
import json
import logging
import math
import os
import threading
import time

from app import channels_dvr
from app import config as configmod
from app.providers import catalog, dvrhdhr, hdhomerun, is_enabled, net, tuners

log = logging.getLogger("coax.tunersignal")

EVERY = 5.0              # seconds between reads while a tuner session plays
LINEUP_EVERY = 900.0     # the idle per-channel figures
STALE = 20.0             # a reading older than this is not shown
SAVE_EVERY = 60.0
TIMEOUT = 2.0
KEEP_DAYS = 7
KEEP_READINGS = 10


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return int(value)


def _reading(strength, quality, symbol, recent_err, at):
    out = {"strength": _num(strength), "quality": _num(quality), "symbol": _num(symbol)}
    if None in out.values():
        return None
    return dict(out, recent_err=_num(recent_err), at=time.time() if at is None else at)


def parse_dvr(stream, at=None):
    """A reading from one /dvr/activity stream's tuner.signal, or None."""
    try:
        sig = stream["tuner"]["signal"]
        parts = [sig[name] for name in ("strength", "quality", "symbol")]
        if any(part.get("count") == 0 for part in parts):   # not measured yet: its zeros are no reading
            return None
        figures = [part["last"] for part in parts]
        return _reading(*figures, sig.get("recent_signal_err_pct"), at)
    except (KeyError, TypeError, AttributeError):
        return None


def parse_status(answer, at=None):
    """{channel number: reading} from a tuner's /status.json; an idle tuner names only itself."""
    out = {}
    for t in answer if isinstance(answer, list) else []:
        if not isinstance(t, dict) or not t.get("VctNumber"):
            continue
        r = _reading(t.get("SignalStrengthPercent"), t.get("SignalQualityPercent"), t.get("SymbolQualityPercent"),
                     None, at)
        if r:
            out.setdefault(str(t["VctNumber"]), r)
    return out


def bad(readings):
    """Errors only: strength and quality never decide. The starting numbers of the spec."""
    def all_of(n, test):
        return len(readings) >= n and all(map(test, readings[-n:]))
    return (all_of(3, lambda r: r["symbol"] < 90) or all_of(2, lambda r: r["symbol"] == 0)
            or all_of(2, lambda r: (r["recent_err"] or 0) >= 20))


def http_get(url):
    """One try with an overall deadline: a retrying read would hold up the next one and fill the log."""
    import requests
    with requests.get(url, timeout=TIMEOUT, allow_redirects=False, stream=True) as resp:
        resp.raise_for_status()
        return json.loads(net.read_body(resp, time.monotonic() + 2 * TIMEOUT, "tuner signal", limit=1 << 20))


class Signals:
    """config() is the current config, dvr_activity() Channels DVR's /dvr/activity, get(url) a tuner's JSON answer,
    playing() the (provider id, stream id) pairs coax plays now, trouble(provider id, stream id) hears of one whose
    signal is bad."""

    def __init__(self, config, dvr_activity, get=http_get, clock=time.time, playing=lambda: [], path=None,
                 trouble=None):
        self.config, self.dvr_activity, self.get, self.clock, self.playing = config, dvr_activity, get, clock, playing
        self.trouble = trouble or (lambda provider_id, stream_id: None)
        self.path = path or os.path.join(configmod.DATA_DIR, "cache", "tuner-signal.json")
        self._lock = threading.Lock()
        self._halt = threading.Event()
        self._recent = {}    # (device, number) of a playing channel: readings, oldest first
        self._seen = {}      # (device, number): the DVR's last raw figures; the same again is no new reading
        self._of = {}        # (provider id, stream id) playing: (device, number)
        self._idle = {}      # device: {number: {"strength", "quality"}}
        self._due = {}       # direct provider id: next /lineup.json read
        self._failing = set()
        self._dirty, self._saved = False, float("-inf")
        self._saving = threading.Lock()
        self._days = self._load()   # "device/number": {day: [low, sum, count, errors]}, of the quality figure

    # ------------------------------------------------------------ reads of memory
    def recent(self, device_id, number):
        """The last readings of a playing channel, oldest first; [] once the newest is stale."""
        with self._lock:
            rows = list(self._recent.get((device_id, str(number))) or [])
        return rows if rows and self.clock() - rows[-1]["at"] < STALE else []

    def restart(self, device_id, number):
        """Forget one channel's recent readings (after a switch); its history stays."""
        with self._lock:
            self._recent.pop((device_id, str(number)), None)

    def restart_of(self, provider_id, stream_id):
        """restart() for the channel a playing stream is on."""
        key = self._of.get((str(provider_id), str(stream_id)))
        if key:
            self.restart(*key)

    def live(self, device_id, number):
        rows = self.recent(device_id, number)
        return rows[-1] if rows else None

    def of(self, provider_id, stream_id):
        """The live reading of a playing stream, or None."""
        key = self._of.get((str(provider_id), str(stream_id)))
        return self.live(*key) if key else None

    def idle(self, device_id):
        return dict(self._idle.get(device_id) or {})

    def history(self, device_id, number):
        first = self._first_day()
        with self._lock:
            days = [v for d, v in (self._days.get("%s/%s" % (device_id, number)) or {}).items() if d >= first]
        if not days:
            return None
        count = sum(d[2] for d in days)
        return {"low": min(d[0] for d in days), "avg": round(sum(d[1] for d in days) / count),
                "errors_pct": round(100.0 * sum(d[3] for d in days) / count, 1)}

    def provider(self, provider):
        """{stream id: idle strength and quality, plus 7-day low, avg and errors_pct} of one tuner provider."""
        cat, own = catalog.load(provider["id"]) or {}, tuners.device_id(provider)
        out = {}
        for s in cat.get("streams") or []:
            sid = str(s.get("stream_id"))
            device, number = dvrhdhr.parse_stream_id(sid)
            if not number:
                device, number = own, sid
            figures = dict((self._idle.get(device) or {}).get(number) or {}, **(self.history(device, number) or {}))
            if figures:
                out[sid] = dict(figures, name=s["name"]) if s.get("name") else figures
        return out

    # ------------------------------------------------------------ the thread
    def start(self):
        threading.Thread(target=self._run, name="tuner-signal", daemon=True).start()
        return self

    def stop(self):
        self._halt.set()
        self._save()

    def _run(self):
        while True:
            try:
                self.poll()
            except Exception:  # noqa: BLE001 - one bad pass must not end the readings
                log.exception("tuner signal: a pass failed")
            if self._halt.wait(EVERY):
                return

    def poll(self):
        """One pass: the tuners coax plays from, then any lineup that is due, then the history file."""
        now = self.clock()
        providers = {str(p.get("id")): p for p in self.config().get("providers") or []
                     if p.get("type") in ("hdhomerun", "dvrhdhr")}
        of = {}
        for pid, sid in self.playing() if providers else []:
            kind = (providers.get(str(pid)) or {}).get("type")
            if kind == "dvrhdhr":
                device, number = dvrhdhr.parse_stream_id(sid)
            elif kind == "hdhomerun":
                device, number = tuners.device_id(providers[str(pid)]), str(sid)
            else:
                continue
            if device and number:
                of[(str(pid), str(sid))] = (device, number)
        keys = set(of.values())
        with self._lock:
            self._of = of
            self._recent = {k: v for k, v in self._recent.items() if k in keys}
            self._seen = {k: v for k, v in self._seen.items() if k in keys}
        self._read_dvr({k for (pid, _), k in of.items() if providers[pid]["type"] == "dvrhdhr"}, now)
        # One reading per tuner channel per pass, the DVR's first (it has recent_err): two would count one moment twice.
        for pid in {pid for pid, _ in of if providers[pid]["type"] == "hdhomerun"}:
            answer = self._ask(("status", pid), lambda: self.get(hdhomerun.base(providers[pid]) + "/status.json"))
            found = parse_status(answer, now)
            for (p, _), key in of.items():
                rows = self._recent.get(key)
                if p == pid and key[1] in found and not (rows and rows[-1]["at"] == now):
                    self._add(key, found[key[1]])
        self._read_lineups(providers, now)
        for playing, key in of.items():
            rows = self.recent(*key)
            if rows and rows[-1]["at"] == now and bad(rows):   # only news decides: old zeros may be a tuner locking on
                try:
                    self.trouble(*playing)
                except Exception:  # noqa: BLE001 - the readings go on
                    log.exception("tuner signal: could not act on a bad signal")
        if now - self._saved >= SAVE_EVERY:
            self._save()

    def _read_dvr(self, keys, now):
        if not keys:
            return
        answer = self._ask("activity", self.dvr_activity)
        streams = answer.get("streams") if isinstance(answer, dict) else None
        for stream in streams or []:
            r = parse_dvr(stream, now)
            if r is None:
                continue
            tuner = stream["tuner"]
            key = (tuner.get("device_id"), str(tuner.get("channel")))
            if key in keys:
                keys.discard(key)   # several viewers of one tuner channel report the same signal
                if tuner["signal"] != self._seen.get(key):
                    self._seen[key] = tuner["signal"]
                    self._add(key, r)

    def _read_lineups(self, providers, now):
        for pid, p in providers.items():
            if p["type"] != "hdhomerun" or not is_enabled(p) or now < self._due.get(pid, now):
                continue
            device = tuners.device_id(p)
            if not device:
                continue
            self._due[pid] = now + LINEUP_EVERY
            answer = self._ask(("lineup", pid), lambda: self.get(hdhomerun.base(p) + "/lineup.json"))
            found = {}
            for ch in answer if isinstance(answer, list) else []:
                if not isinstance(ch, dict):
                    continue
                figures = {"strength": _num(ch.get("SignalStrength")), "quality": _num(ch.get("SignalQuality"))}
                if ch.get("GuideNumber") and None not in figures.values():
                    found[str(ch["GuideNumber"])] = figures
            if isinstance(answer, list):   # a failed read keeps what is held
                self._idle[device] = found

    def _ask(self, what, read):
        try:
            answer = read()
        except Exception as exc:  # noqa: BLE001 - a source that does not answer shows nothing
            if what not in self._failing:
                self._failing.add(what)
                # the type only: an error's text can carry an address with a token
                log.info("tuner signal: no answer from %s (%s)",
                         what if isinstance(what, str) else " ".join(what), type(exc).__name__)
            return None
        self._failing.discard(what)
        return answer

    # ------------------------------------------------------------ history
    def _first_day(self):
        return time.strftime("%Y-%m-%d", time.localtime(self.clock() - (KEEP_DAYS - 1) * 86400))

    def _add(self, key, r):
        day = time.strftime("%Y-%m-%d", time.localtime(r["at"]))
        error = int(r["symbol"] < 90 or (r["recent_err"] or 0) >= 20)
        with self._lock:
            rows = self._recent.get(key)
            if not rows or r["at"] - rows[-1]["at"] >= STALE:   # across an outage they are not consecutive
                rows = self._recent[key] = collections.deque(maxlen=KEEP_READINGS)
            rows.append(r)
            days = self._days.setdefault("%s/%s" % key, {})
            low, total, count, errors = days.get(day) or (r["quality"], 0, 0, 0)
            days[day] = [min(low, r["quality"]), total + r["quality"], count + 1, errors + error]
            self._dirty = True

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            for days in data.values():
                for row in days.values():
                    if len(row) != 4 or None in map(_num, row) or row[2] < 1:
                        raise ValueError("a damaged day")
            return data
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            log.info("tuner signal: history starts empty (%s)", type(exc).__name__)
            return {}

    def _save(self):
        with self._saving:      # stop() returns only once a save under way is on disk
            first = self._first_day()
            with self._lock:
                if not self._dirty:
                    return
                self._days = {k: kept for k, days in self._days.items()
                              if (kept := {d: v for d, v in days.items() if d >= first})}
                data = json.dumps(self._days).encode()
                self._dirty, self._saved = False, self.clock()
            try:
                configmod.atomic_write(self.path, data)
            except OSError as exc:
                self._dirty = True
                log.info("tuner signal: could not save the history (%s)", type(exc).__name__)


def start(store, playing, trouble=None):
    """The reader for the running server, on its own thread."""
    return Signals(store.get, lambda: channels_dvr._call(store.get(), "GET", "/dvr/activity", timeout=TIMEOUT),
                   playing=playing, trouble=trouble).start()
