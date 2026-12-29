"""Which encoder a transcode uses: one answer for both engines and browser playback, kept in a file they share.

A GPU, and one that disappeared, is checked again every RECHECK seconds, when a stream starts. A machine that never had
one is checked once, when coax starts (startup()).
"""
import contextlib
import fcntl
import json
import os
import subprocess
import time

CACHE = "/tmp/coax-gpu.json"   # survives a restart of the container, so a GPU lost across one is still looked for
RECHECK = 15 * 60
RENDER_NODE = "/dev/dri/renderD128"


def _read():
    try:
        with open(CACHE) as handle:
            state = json.load(handle)
        return {"hw": state["hw"], "had": bool(state["had"]), "at": float(state["at"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {"hw": None, "had": False, "at": 0.0}


def _write(state):
    tmp = "%s.%d" % (CACHE, os.getpid())
    try:
        with open(tmp, "w") as handle:
            json.dump(state, handle)
        os.replace(tmp, CACHE)
    except OSError:
        pass


@contextlib.contextmanager
def _locked():
    """One check at a time, over every engine and the server: a slow failed one never overwrites that there was a GPU."""
    try:
        handle = open(CACHE + ".lock", "w")
    except OSError:
        yield
        return
    with handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _test(ff):
    test = ["-f", "lavfi", "-i", "color=s=320x240:d=0.3", "-frames:v", "5", "-f", "null", "-"]
    base = [ff, "-hide_banner", "-loglevel", "error"]
    try:
        if os.path.exists(RENDER_NODE) and subprocess.run(
                base + ["-vaapi_device", RENDER_NODE] + test[:4] + ["-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi"]
                # A CQP-only driver can encode the probe without a bitrate but fails both engines.
                + ["-b:v", "2M", "-maxrate", "2M", "-bufsize", "4M", "-bf", "0"]
                + test[4:], capture_output=True, timeout=15).returncode == 0:
            return "vaapi"
        if subprocess.run(base + test[:4] + ["-c:v", "h264_nvenc"] + test[4:],
                          capture_output=True, timeout=15).returncode == 0:
            return "nvenc"
    except (OSError, subprocess.SubprocessError):
        pass
    return "cpu"


def _known(state):
    """The saved answer while it holds, else None."""
    if state["hw"] == "cpu" and not state["had"]:
        return "cpu"
    if state["hw"] in ("vaapi", "nvenc", "cpu") and 0 <= time.time() - state["at"] < RECHECK:
        return state["hw"]
    return None


def _check(ff, state):
    hw = _test(ff)
    _write({"hw": hw, "had": state["had"] or hw != "cpu", "at": time.time()})
    return hw


def detect(ff):
    """"vaapi", "nvenc" or "cpu"."""
    known = _known(_read())
    if known:
        return known
    with _locked():
        state = _read()
        return _known(state) or _check(ff, state)


def startup(ff):
    """coax started: check now, whatever was saved. That there was a GPU is remembered."""
    with _locked():
        _check(ff, _read())
