"""Recordings on disk: one folder per recording with recording.json, one <track>.jsonl of segment rows per track, the
segment files and positions.json."""
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid

from app.config import _fsync_dir, atomic_write

log = logging.getLogger("coax.recordings")

_PRUNE = threading.Lock()   # only one retention scan at a time

FLOOR = 5 << 30   # bytes free below which nothing new is written
PLAYBACK_GRACE = 4 * 3600  # seconds after a media request during which cleanup leaves the recording alone
ONE_PLAY = 120    # seconds in which a user's refused licenses are one play: it asks for a key per track, and again

# Ids and names arrive from URLs: always fullmatch, "$" would let a trailing newline through.
_ID = re.compile(r"[0-9a-f]{32}")
_TRACK = re.compile(r"[a-z0-9-]+")
_NAME = re.compile(r"[a-z0-9-]{1,64}\.(mp4|m4s|ts|aac)")


class Full(Exception):
    """The recordings disk is at its floor."""


def _read_json(path):
    """None only for a file that is not there: an unreadable or corrupt one raises, it was not deleted."""
    try:
        with open(path, "rb") as handle:
            return json.load(handle)
    except (FileNotFoundError, NotADirectoryError):
        return None


def _write_json(path, value):
    atomic_write(path, json.dumps(value).encode("utf-8"))


class Store:
    def __init__(self, root: str):
        self.root = root
        self._lock = threading.RLock()
        self._playing = {}   # last media request, monotonic seconds
        self._marked = {}   # monotonic time of the last playback marker write
        self._unreadable = set()   # ids all() has already warned about

    def usable(self) -> bool:
        return os.path.isdir(self.root) and os.access(self.root, os.W_OK)

    def full(self) -> bool:
        return shutil.disk_usage(self.root).free < FLOOR

    def _folder(self, rec_id):
        if not isinstance(rec_id, str) or not _ID.fullmatch(rec_id):
            return None
        folder = os.path.join(self.root, rec_id)
        if os.path.islink(folder):
            raise ValueError("a recording folder cannot be a symbolic link")
        try:
            os.stat(os.path.join(folder, "recording.json"))   # isfile() would call an unreadable folder missing
        except (FileNotFoundError, NotADirectoryError):
            return None
        return folder

    def _require(self, rec_id):
        # atomic_write makes missing folders, so without this a late write would bring a deleted recording back.
        folder = self._folder(rec_id)
        if folder is None:
            raise KeyError(rec_id)
        return folder

    def create(self, owner: str, channel: dict, provider_id: str, stream_id: str, start: float, end: float,
               copy: str, program: dict = None, tracks: list = (), profile: str = None) -> dict:
        recording = {"id": uuid.uuid4().hex, "owner": owner, "profiles": [profile] if profile else [],
                     "channel": {"uid": channel["uid"], "name": channel["name"]},
                     "provider": provider_id, "stream": stream_id, "start": start, "end": end, "copy": copy,
                     "systems": [], "key_ids": [], "state": "recording", "reason": "", "refused": [],
                     "tracks": list(tracks), "program": program}
        folder = os.path.join(self.root, recording["id"])
        os.mkdir(folder)   # not makedirs: a root that is not mounted must fail, not be created
        _write_json(os.path.join(folder, "recording.json"), recording)
        return recording

    def get(self, rec_id: str):
        folder = self._folder(rec_id)
        return _read_json(os.path.join(folder, "recording.json")) if folder else None

    def all(self) -> list:
        try:
            names = os.listdir(self.root)
        except FileNotFoundError:
            return []
        found = []
        for name in names:
            try:
                recording = self.get(name)
                # Retention acts on this id. A copied or damaged record must never select another folder.
                if recording is not None and (not isinstance(recording, dict) or recording.get("id") != name):
                    raise ValueError("recording id does not match its folder")
                if recording is not None and (recording.get("state") not in ("recording", "done", "stopped")
                                              or not all(type(recording.get(k)) in (int, float) for k in ("start", "end"))):
                    raise ValueError("invalid recording state or dates")
            except (OSError, ValueError) as error:
                if name not in self._unreadable:
                    self._unreadable.add(name)
                    log.warning("cannot read recording %s: %s", name, type(error).__name__)
                continue
            if recording:
                found.append(recording)
        return sorted(found, key=lambda recording: recording["start"], reverse=True)

    def update(self, rec_id: str, **fields) -> dict:
        with self._lock:
            path = os.path.join(self._require(rec_id), "recording.json")
            recording = _read_json(path)
            if recording is None:
                raise KeyError(rec_id)
            recording.update(fields)
            _write_json(path, recording)
            return recording

    def reown(self, mapping: dict) -> int:
        """Moves owners and resume points from account names (casefolded keys, "" for no sign-in) to user ids. The
        number of recordings that changed owner. OSError, after trying all of them, when one could not be moved."""
        changed, failed = 0, 0
        for rec_id in os.listdir(self.root):   # not all(): it passes over what it cannot read
            try:
                with self._lock:   # per recording: a recorder is writing beside this
                    recording = self.get(rec_id)
                    if recording is None:
                        continue
                    owner = recording.get("owner") if isinstance(recording, dict) else None
                    if not isinstance(owner, str):   # not counted: it would keep the others' names waiting for good
                        log.warning("recording %s names no owner", rec_id)
                        continue
                    folder = self._require(rec_id)
                    positions = self._positions(folder)
                    positions = positions if isinstance(positions, dict) else {}
                    moved = {mapping.get(user.casefold(), user): at for user, at in positions.items()}
                    if moved != positions:
                        _write_json(os.path.join(folder, "positions.json"), moved)
                    if owner.casefold() in mapping:
                        self.update(rec_id, owner=mapping[owner.casefold()])
                        changed += 1
            except (OSError, ValueError) as error:
                failed += 1
                log.warning("cannot change the owner of recording %s: %s", rec_id, type(error).__name__)
        if failed:
            raise OSError("%d recordings keep their old owner until the next start" % failed)
        return changed

    def refuse(self, rec_id: str, user: str, now: float):
        """Notes that the source gave no key for a play."""
        with self._lock:
            recording = self.get(rec_id)
            if recording is None:
                raise KeyError(rec_id)
            refused = recording["refused"]
            if not refused or refused[-1]["user"] != user or now - refused[-1]["time"] > ONE_PLAY:
                self.update(rec_id, refused=refused + [{"time": now, "user": user}])

    def delete(self, rec_id: str):
        with self._lock:
            folder = self._folder(rec_id)
            if not folder:
                return
            # recording.json goes last, so a delete cut short is still listed and can be run again.
            for entry in list(os.scandir(folder)):
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.path)
                elif entry.name != "recording.json":
                    os.remove(entry.path)
            os.remove(os.path.join(folder, "recording.json"))
            os.rmdir(folder)
            self._playing.pop(rec_id, None)
            self._marked.pop(rec_id, None)

    def _size(self, rec_id: str, seen: set) -> int:
        """Bytes of a recording's files not yet in seen: one file can be in two recordings (link)."""
        total = 0
        for folder, _dirs, files in os.walk(os.path.join(self.root, rec_id)):
            for name in files:
                try:
                    info = os.stat(os.path.join(folder, name))
                except OSError:   # deleted meanwhile
                    continue
                if (info.st_dev, info.st_ino) not in seen:
                    seen.add((info.st_dev, info.st_ino))
                    total += info.st_size
        return total

    def playing(self, rec_id):
        """Each media or position request protects a paused player for four hours, as for a live DRM play."""
        with self._lock:
            now = self._playing[rec_id] = time.monotonic()
            if rec_id not in self._marked or now - self._marked[rec_id] >= 60:
                self._marked[rec_id] = now
                try:
                    folder = self._folder(rec_id)
                    if folder:
                        # Keep protection across a restart without writing on every segment.
                        fd = os.open(os.path.join(folder, ".played"), os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
                        try:
                            os.utime(fd)
                        finally:
                            os.close(fd)
                except (OSError, ValueError) as exc:
                    log.warning("could not save playback time for %s (%s)", rec_id, type(exc).__name__)

    def prune(self, keep_days: float, max_gb: float, now: float) -> list:
        """Deletes the recordings that ended more than keep_days ago, then the oldest ones until all of them
        together are at most max_gb. 0 is no limit. Never one still recording. Returns what was deleted."""
        if not (keep_days or max_gb):
            return []
        with _PRUNE:
            return self._prune(keep_days, max_gb, now)

    def _prune(self, keep_days, max_gb, now):
        removed, kept = [], []
        with self._lock:
            cutoff = time.monotonic() - PLAYBACK_GRACE
            self._playing = {k: v for k, v in self._playing.items() if v >= cutoff}
        failed = set()

        def remove(rec):
            try:
                with self._lock:
                    if rec["id"] in self._playing:
                        return False
                    if rec["id"] not in self._marked:
                        marker = os.path.join(self.root, rec["id"], ".played")
                        try:
                            age = time.time() - os.stat(marker, follow_symlinks=False).st_mtime
                        except FileNotFoundError:
                            pass
                        else:
                            if age < PLAYBACK_GRACE + 60:
                                return False
                    self.delete(rec["id"])
            except (OSError, ValueError) as error:
                log.warning("cannot delete recording %s: %s", rec["id"], type(error).__name__)
                failed.add(rec["id"])
                return False
            removed.append(rec)
            return True

        for rec in sorted(self.all(), key=lambda r: r["end"]):
            if keep_days and rec["state"] != "recording" and rec["end"] < now - keep_days * 86400:
                if remove(rec):
                    continue
            kept.append(rec)

        # Count a shared file against the last copy we could delete. Recount only after a
        # failed delete: it may have removed some files and left links to others.
        while max_gb:
            seen = set()
            candidates = [r for r in kept if r["state"] != "recording" and r["id"] not in failed]
            total = sum(self._size(r["id"], seen) for r in kept if r["state"] == "recording" or r["id"] in failed)
            sizes = {r["id"]: self._size(r["id"], seen) for r in reversed(candidates)}
            total += sum(sizes.values())
            for rec in candidates:
                if total <= max_gb * (1 << 30):
                    return removed
                if not remove(rec):
                    # Playback is temporary. Wait for the next scan rather than erase newer recordings.
                    if rec["id"] not in failed:
                        return removed
                    deleted = {r["id"] for r in removed}
                    kept = [r for r in kept if r["id"] not in deleted]
                    break
                total -= sizes[rec["id"]]
            else:
                break
        return removed

    def add_track(self, rec_id: str, track: dict):
        stored = {key: track[key] for key in ("id", "kind", "line")}
        # A source address is never written to disk. "" says the rendition has no playlist of its own.
        if track.get("url") == "":
            stored["url"] = ""
        with self._lock:
            recording = self.get(rec_id)
            if recording is None:
                raise KeyError(rec_id)
            self.update(rec_id, tracks=recording["tracks"] + [stored])

    def set_target(self, rec_id: str, track_id: str, target: int):
        """Keeps a track's target duration, the first one given: it may not change under a player."""
        with self._lock:
            recording = self.get(rec_id)
            if recording is None:
                raise KeyError(rec_id)
            tracks = [dict(track, target=target) if track["id"] == track_id and not track.get("target") else track
                      for track in recording["tracks"]]
            if tracks != recording["tracks"]:
                self.update(rec_id, tracks=tracks)

    def append(self, rec_id: str, track_id: str, row: dict):
        if not _TRACK.fullmatch(track_id):
            raise ValueError("bad track id %r" % track_id)
        line = json.dumps(row).encode("utf-8") + b"\n"
        with self._lock:
            with open(os.path.join(self._require(rec_id), track_id + ".jsonl"), "a+b") as handle:
                if handle.tell():
                    handle.seek(-1, os.SEEK_END)
                    if handle.read(1) != b"\n":   # a crash tore the last row: do not glue this one onto it
                        line = b"\n" + line
                handle.write(line)

    def rows(self, rec_id: str, track_id: str) -> list:
        folder = self._folder(rec_id)
        if not folder or not _TRACK.fullmatch(track_id):
            return []
        try:
            with open(os.path.join(folder, track_id + ".jsonl"), "rb") as handle:
                lines = handle.read().splitlines()
        except FileNotFoundError:
            return []
        found = []
        for line in lines:
            try:
                found.append(json.loads(line))
            except ValueError:
                log.warning("skipping a torn row in %s/%s.jsonl", rec_id, track_id)
        return found

    def has_rows(self, rec_id: str, track_id: str) -> bool:
        """Whether a segment of this track is saved, without reading hours of rows."""
        folder = self._folder(rec_id)
        if not folder or not _TRACK.fullmatch(track_id):
            return False
        try:
            with open(os.path.join(folder, track_id + ".jsonl"), "rb") as handle:
                return handle.readline().endswith(b"\n")
        except FileNotFoundError:
            return False

    def path(self, rec_id: str, name: str):
        """Where a media file of this recording is, or would be; None for any other name."""
        folder = self._folder(rec_id)
        if not folder or not _NAME.fullmatch(name):
            return None
        path = os.path.realpath(os.path.join(folder, name))
        return path if os.path.dirname(path) == os.path.realpath(folder) else None

    def write(self, rec_id: str, name: str, body: bytes):
        with self._lock:
            self._require(rec_id)
            path = self.path(rec_id, name)
            if path is None:
                raise ValueError("bad file name %r" % name)
            if self.full():
                raise Full()
            atomic_write(path, body)

    def link(self, from_id: str, to_id: str, name: str):
        """The file of one recording in another one too: the same file, or a copy where that cannot be."""
        with self._lock:
            self._require(from_id)
            self._require(to_id)
            source, path = self.path(from_id, name), self.path(to_id, name)
            if source is None or path is None:
                raise ValueError("bad file name %r" % name)
            if self.full():
                raise Full()
            try:
                os.link(source, path)
            except OSError:   # no hard links on this disk, or the name is there already
                with open(source, "rb") as handle:
                    atomic_write(path, handle.read())
            else:
                _fsync_dir(os.path.dirname(path))

    def _positions(self, folder) -> dict:
        try:
            return _read_json(os.path.join(folder, "positions.json")) or {}
        except ValueError:   # a lost resume point, not a reason to stop saving them
            log.warning("positions of recording %s are corrupt, starting over", os.path.basename(folder))
            return {}

    def position(self, rec_id: str, user: str) -> float:
        folder = self._folder(rec_id)
        positions = folder and self._positions(folder)
        return float((positions or {}).get(user, 0.0))

    def set_position(self, rec_id: str, user: str, seconds: float):
        with self._lock:
            folder = self._require(rec_id)
            positions = self._positions(folder)
            positions[user] = float(seconds)
            _write_json(os.path.join(folder, "positions.json"), positions)
