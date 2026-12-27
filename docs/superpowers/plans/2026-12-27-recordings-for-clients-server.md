# Recordings for client apps: server contract Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `/client/v1/recordings` what client apps need: household-wide recordings with program data, one recording per program on one reader per channel, a stop call and a play answer.

**Architecture:** Each recording keeps its own folder, rows and `recording.json` as today. The reader changes from one per recording to one per recorded stream, feeding every recording of that stream; a segment is written once and hard-linked into the other recordings' folders. Visibility, the new fields and the play answer are changes to `app/server.py` and `app/clientapi.py` only.

**Tech Stack:** Python standard library, `unittest`. Run tests with `~/src/coax/.venv/bin/python -m unittest <module>` from the repo root.

**Spec:** the clients design of Dec 27, 2026 (private clients repo, `docs/superpowers/specs/2026-12-27-recordings-all-clients-design.md`, section "The server contract"; local copy at `~/src/coax-clients-wt/recordings-design/`). Everything the server needs from it is restated in the tasks below. The recorder's own design is `docs/superpowers/specs/2026-12-25-drm-recordings-design.md`.

## Global Constraints

- coax never decrypts and never stores a key or a license.
- Never a second stream on a source for a stream that is already being recorded.
- A recording made before this change (no `title`, `program`, `duration`, `rotating`) still lists, plays and deletes. Two are on production and one is needed for a test a week from Dec 27.
- A profile's cut channels stay hidden (`_cut_from_profile`), for every caller.
- Unknown fields in a request body are ignored, never a 400.
- No real source bytes, hosts, tokens or logins in tests or fixtures. Channel names are made up (Raccoon Network HD).
- Engine and recorder log wording is read by the hub: grep `PROBLEMS` and the timeline patterns before adding or rewording a log line.
- Every change to an answer is made in `docs/client-api/openapi.yaml` and `tests/fixtures/clientapi/` in the same task.
- One fix per commit. American English, no em dashes. Commit messages end with the project's attribution line.
- Nothing in this repo names or describes a closed client.

## Review Focus

- A recording joins a reader after a restart: both recordings of one stream must come back on one reader, not two.
- The recordings folder is on a filesystem without hard links: the segment must still be saved for every recording.
- The first of two back-to-back recordings ends while the second goes on: the first must end `done` on time with an end mark in its playlists, and the reader must not stop.
- Deleting one of two recordings that share a reader while a segment is being written: the other must lose nothing and the deleted one must not come back.
- A viewer (not a recorder) plays with a `t=` minted for them: master, tracks, files and license all answer.

---

### Task 1: Recordings are household-wide

**Files:**
- Modify: `app/server.py` (the `ROUTES` rows for recordings, `_own_recording`, `_played_recording`, `h_client_recordings`, `h_client_recordings_position`, `h_client_recordings_master`, `_recording_source`, `_recording`)
- Modify: `app/clientapi.py:118` (`recording`)
- Modify: `docs/client-api/openapi.yaml`, `tests/fixtures/clientapi/recording.json`, `recordings.json`
- Test: `tests/test_recordings_api.py`, `tests/test_recordings_playback.py`

**Interfaces:**
- Produces: `clientapi.recording(rec, store, user, owner=None) -> dict`; `owner` is the owner's display name and is put in the answer as `"owner"` only when not None. `Handler._any_recording(rec_id)` is what play, position, certificate and license use; `Handler._own_recording(rec_id)` is what delete (and Task 4's stop) use.

Role table: list, master, track, file, position, certificate, license need `viewer`; start, delete need `recorder`; delete is for the owner or an admin.

- [ ] **Step 1: Write the failing tests** in `tests/test_recordings_api.py`, following the file's existing helpers:

```python
def test_a_viewer_lists_and_plays_another_users_recording(self): ...
    # GET /client/v1/recordings as a viewer -> 200, the recording is there, "mine" False, no "owner" key
    # GET .../<id>/widevine/master.m3u8 as that viewer -> 200; PUT .../position -> 204; POST .../license -> not 403
def test_a_manager_and_an_admin_see_the_owner(self): ...
    # "owner" is the owner's name for role manager and for admin; absent for recorder and viewer
def test_only_the_owner_or_an_admin_deletes(self): ...
    # another recorder -> 403, a manager who is not the owner -> 403, the owner -> 204, an admin -> 204
def test_a_viewer_cannot_start(self): ...   # POST -> 403
def test_a_cut_channel_stays_hidden_from_a_viewer(self): ...   # list omits it, play answers 404
```

- [ ] **Step 2: Run them, expect failures** (403 where 200 is asserted, missing `owner`).
- [ ] **Step 3: Implement.** Change the role column of the routes; use `_any_recording` where a caller only plays; in `_played_recording` the role floor for a `t=` becomes `viewer`; `h_client_recordings` lists everything not cut; `_recording` passes `owner` (through the same naming `_named` uses) when `authmod.role_at_least(self.role, "manager")`.
- [ ] **Step 4: Run** `tests.test_recordings_api tests.test_recordings_playback tests.test_client_api`, expect OK.
- [ ] **Step 5: Commit** `Recordings: every user sees and plays them, managers see the owner`.

### Task 2: A recording carries its program

**Files:**
- Modify: `app/recordings/store.py:70` (`create`), `app/clientapi.py` (`recording`), `app/server.py` (`h_client_recordings_start`)
- Modify: `app/recordings/recorder.py` (`Recorders.start` passes `program` through, `_finish` stores `duration`)
- Modify: `docs/client-api/openapi.yaml`, fixtures
- Test: `tests/test_recordings_api.py`, `tests/test_recordings_store.py`

**Interfaces:**
- Produces: `Store.create(owner, channel, provider_id, stream_id, start, end, copy, program=None)`; `recording.json` gains `"program"` (the EPG row of `/client/v1/lineups/<id>/epg` as it is, or None) and, once it ends, `"duration"` (seconds, the summed row durations of its first video track).
- Produces: `Recorders.start(owner, channel, provider, entry, stream_id, end, program=None)`.
- The answer gains `title` (the program's title, else the channel's name), `program`, `duration`, `rotating` (False until Task 3), `timer` (always None). `duration` of one in progress is `now - start`; of an ended one the stored value, or `end - start` for a recording from before this change.

Start body is `{channel, end?}`. Without `end`: the end of the program now on the channel plus `cfg["recorder"]["pad"]["post"]`; with no program known, 400 `"end is needed: the guide has no program on this channel now"`. The program is looked up through `self.app.browser.programmes(<a lineup listing the channel>, now, now + 1)` filtered to the channel's uid; a guide that cannot be read is "no program", never an error.

- [ ] **Step 1: Failing tests:**

```python
def test_start_copies_the_program_on_now(self): ...      # title == "News", program["epg_uid"] set, timer is None
def test_start_without_end_ends_at_the_programs_end_plus_the_pad(self): ...   # end == program end + 120
def test_start_without_end_and_without_a_program_is_400(self): ...
def test_no_program_gives_the_channels_name_as_title(self): ...
def test_a_recording_from_before_has_a_title_and_a_duration(self): ...   # recording.json without the new keys
def test_duration_is_what_was_saved_once_it_ended(self): ...   # tests/test_recordings_recorder.py: _finish stores it
```

- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the recordings test modules and `tests.test_client_api`, expect OK.
- [ ] **Step 5: Commit** `Recordings: the program, its title and the length`.

### Task 3: One reader per recorded stream

**Files:**
- Modify: `app/recordings/recorder.py` (`_Reader`, `Recorders`), `app/recordings/store.py` (new `link`)
- Modify: `app/server.py` (`h_client_recordings_start` answers 200 for a joined recording), `docs/client-api/openapi.yaml`
- Modify: `AGENTS.md` (the recorder paragraph)
- Test: `tests/test_recordings_recorder.py`, `tests/test_recordings_store.py`, `tests/test_recordings_api.py`

**Interfaces:**
- Produces: `Store.link(from_id: str, to_id: str, name: str)`: the file `name` of recording `from_id` also in `to_id`, by `os.link`, and by copying the bytes when the link is refused (`OSError`). Raises `Full` like `write`.
- Produces: `Recorders.start(...) -> (rec, created: bool)`. `DUPLICATE` is removed.
- `_Reader` holds `members` (recording ids) instead of one `id`; `Recorders._running` is keyed by `(provider id, stream id)`.

Rules:
1. `start` for a stream with no reader: as today, one recording, one reader.
2. `start` while a recording of the same program is in progress on that stream (equal `program["start"]`, or both without a program): no new recording. Its `end` becomes the later of the two, the owner stays, and `created` is False (the route answers 200, else 201).
3. `start` while a recording of another program is in progress on that stream: a new recording is created and added to the running reader's members. No source request is made (`shared_copy` is not called). It gets the reader's `tracks` list and target durations, the init segment of each track linked in, and every segment saved from then on.
4. Each segment is written once, to the first member, then `Store.link`ed to the others; its row is appended to every member. A member whose own `end` has passed gets no more rows and is finished `done` while the reader goes on. The reader ends with its last member.
5. `stop(rec_id)` and a delete take one member out. The thread stops only when no member is left. A member that is deleted mid-write (`KeyError` from the store) is dropped; the others are not disturbed.
6. `Full` and `_Unreadable` end every member, with today's reasons.
7. `resume_all` makes one reader per `(provider, stream)` for the recordings still in progress, with each track's place taken from the member that has its newest segment.
8. `rotating`: a recording's `recording.json` gets `"rotating": true` the first time a saved segment's `keys` differ from the keys of the segment saved before it on the same track for that member.
9. `_starting` guards a stream, not an owner: two starts at once for one stream never read the source twice.

- [ ] **Step 1: Failing tests** in `tests/test_recordings_recorder.py`, with the file's fake source:

```python
def test_the_same_program_twice_is_one_recording_with_the_later_end(self): ...   # created False, source read once
def test_another_program_joins_the_reader_without_a_source_request(self): ...   # fetch count of the master unchanged
def test_a_joined_recording_starts_at_its_own_first_segment(self): ...   # its rows hold only segments after the join
def test_a_segment_is_one_file_in_both_recordings(self): ...   # os.stat(...).st_ino equal
def test_without_hard_links_the_segment_is_copied(self): ...   # os.link patched to raise OSError; both files exist
def test_the_first_ends_on_time_and_the_second_goes_on(self): ...   # first "done", second still "recording", thread alive
def test_stopping_one_keeps_the_other_recording(self): ...
def test_deleting_one_mid_poll_keeps_the_other_whole(self): ...
def test_a_restart_puts_both_back_on_one_reader(self): ...   # len(recorders._running) == 1
def test_a_key_change_marks_it_rotating(self): ...
def test_two_starts_at_once_read_the_source_once(self): ...   # threading.Barrier(2)
```

- [ ] **Step 2: Run, expect failures.** Also run the existing recorder tests first and note the count: they all must still pass after Step 3.
- [ ] **Step 3: Implement,** keeping `_Track` state on the reader and the per-recording writes behind a loop over `members`. Keep `_side_by_side`, `WORKERS`, `HOLD` and the once-only warnings as they are.
- [ ] **Step 4: Run** all five `tests.test_recordings_*` modules, expect OK; then `~/src/coax/.venv/bin/python -m pyflakes app/recordings app/server.py`.
- [ ] **Step 5: Commit** `Recordings: one reader per stream, one recording per program`.

### Task 4: Stop keeps what is saved

**Files:**
- Modify: `app/server.py` (a route and `h_client_recordings_stop`), `app/recordings/recorder.py` (`Recorders.stop`)
- Modify: `docs/client-api/openapi.yaml`
- Test: `tests/test_recordings_api.py`, `tests/test_recordings_recorder.py`

**Interfaces:**
- Produces: `POST /client/v1/recordings/<id>/stop`, role `recorder`, the owner or an admin (`_own_recording`). Answers 200 with the recording: `state` `done`, `end` the time of the stop. For a recording that is already over: 200 with it unchanged.
- Produces: `Recorders.stop(rec_id, state="stopped")`; the route passes `"done"` and the delete path keeps the default.

- [ ] **Step 1: Failing tests:** `test_stop_ends_it_done_and_keeps_the_files`, `test_stop_sets_the_end_to_now`, `test_stop_of_an_ended_recording_changes_nothing`, `test_another_recorder_cannot_stop_it` (403), `test_its_playlists_have_an_end_mark_after_stop`.
- [ ] **Step 2: Run, expect failures (404 on the route).**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the recordings test modules, expect OK.
- [ ] **Step 5: Commit** `Recordings: a stop that keeps the recording`.

### Task 5: The play answer

**Files:**
- Modify: `app/server.py` (a route, `h_client_recordings_play`, `_recording_media`, `h_client_recordings_master`)
- Modify: `docs/client-api/openapi.yaml`; create `tests/fixtures/clientapi/recording-play.json`
- Test: `tests/test_recordings_playback.py`, `tests/test_client_api.py` (the fixture check)

**Interfaces:**
- Produces: `GET /client/v1/recordings/<id>/play`, role `viewer`:

```json
{"streams": [{"kind": "hls", "drm": {"type": "fairplay", "key_system": "com.apple.fps",
   "manifest_url": ".../recordings/<id>/fairplay/master.m3u8?t=...",
   "certificate_url": ".../recordings/<id>/fairplay/certificate",
   "license_url": ".../recordings/<id>/fairplay/license", "content_id": "..."}}],
 "position": 0.0, "duration": 600.0, "in_progress": false}
```

- One `streams` entry per key system `clientapi.playable` says yes to, FairPlay first. Addresses are absolute, built the way a channel's `drm` addresses are. `certificate_url` only for FairPlay. `content_id` only when FastChannels' entry has `fairplay_content_id` (the check `h_client_recordings_master` does today); the master keeps sending its header.
- `manifest_url` carries `?t=` (minted as the master does today, kind `clientapi.RECORDING`) when the caller has a device; none at home without one.
- The master route takes that `t=`: `_recording_media` also matches the master's path, the handler goes through `_played_recording`, and the addresses it writes reuse the `t=` it was asked with (else it mints one, as today).
- 404 with a reason when no key system is playable yet.

- [ ] **Step 1: Failing tests:**

```python
def test_play_names_each_playable_system_fairplay_first(self): ...
def test_the_manifest_address_plays_with_no_header(self): ...   # GET manifest_url with no Authorization -> 200,
    # and a track address inside it -> 200
def test_a_t_of_another_recording_is_refused_on_the_master(self): ...   # 401 or 403, as tracks do today
def test_at_home_without_a_device_there_is_no_t(self): ...
def test_play_gives_this_users_position_and_the_length(self): ...
def test_nothing_saved_yet_is_404(self): ...
def test_the_play_fixture_matches_the_contract(self): ...
```

- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests.test_recordings_playback tests.test_recordings_api tests.test_client_api`, expect OK.
- [ ] **Step 5: Commit** `Recordings: a play answer with the addresses a player needs`.

### Task 6: One run of the whole, and the notes

**Files:**
- Modify: `CLAUDE.md` (section 8, the recordings item: what changed, what was run offline, what was not run), `AGENTS.md` if Task 3 left anything out

- [ ] **Step 1: Offline end to end,** with the real `Recorders`, `Store` and server handlers against the tests' local fake source (no network): start a recording of program A, start program B on the same channel before A ends, let A end, stop B, ask `play` for both as a viewer, fetch each master and one segment by the `t=` address, delete A as its owner, confirm B still plays. Add it as one test, `tests/test_recordings_api.py::test_two_shows_back_to_back_from_start_to_delete`.
- [ ] **Step 2: Run the full suite** `~/src/coax/.venv/bin/python -m unittest discover -s tests`, expect OK.
- [ ] **Step 3: Write the CLAUDE.md lines.** State plainly: tested offline only; not run on production, with no client, and with no real source.
- [ ] **Step 4: Commit** `CLAUDE.md: recordings for client apps, what was run`.
