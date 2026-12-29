# Favorites and notifications: server implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** coax stores favorites per profile and serves one notification list per profile to every client.

**Architecture:** Favorites sit on the profile in `users.json`, changed by add and remove. The bell in `FeedHealth` (`notifications.json`) stays the one
store; a note gains an audience and per-profile read marks. The handler decides what a request may see and hands `FeedHealth` a filter, so
`FeedHealth` knows nothing of roles.

**Tech Stack:** Python standard library, `unittest`, plain browser JavaScript. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-28-favorites-notifications-design.md`

The four clients get a plan each, in their own repos, once this one's API is merged.

**Built Dec 28, 2026.** Reviews changed some details on the way. Where this plan and the design differ, the design is right.

## Global Constraints

- Limits: `MAX_IDS` favorites per profile; notes kept: 200 for managers, 50 messages, 50 per profile; a message is at most 280 characters and is gone after 7 days.
- `capabilities` gains `"favorites": true` and `"notifications": 30`. An older app sees no other change.
- `/api/notifications` routes keep their paths and the fields of their answers.
- Client text is plain, American English, no em dashes. README: plain English, no versions.
- Names in answers go through `_named`. No answer holds `to`, `read_by` or `gone_for`.
- Engine log wording is an API (`PROBLEMS`): reword none.
- One change per commit, each ending with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.
- Run tests from the worktree with `~/src/coax/.venv/bin/python -m unittest <module>` (`$PY -m unittest` below).

## Review Focus

1. The channel of a message is deleted, or not shared with the reader: the text is still shown, without *Watch* (Task 3).
2. `users.json` cannot be read when a recording ends: the recording ends all the same and the failure is logged (Task 4).
3. A message holds HTML: the web UI shows it as text (Task 5).
4. A `notifications.json` from before this: old notes reach managers only, and read ones stay read for everyone (Task 2).
5. The profile that started a recording is deleted before it ends: nobody gets the alert, and nothing fails (Task 4).

## Files

| File | Change |
|---|---|
| `app/auth.py` | favorites on a profile |
| `app/feedhealth.py` | audience, per-profile marks, limits per audience, messages |
| `app/recordings/recorder.py`, `store.py` | the profile on a recording, a call when one ends |
| `app/clientapi.py` | the client shape of a note, titles, capabilities |
| `app/server.py` | who a request is, routes, handlers, the recording alert |
| `app/web/app.js`, `api.js` | message form and *Delete for everyone* in the bell |
| `docs/client-api/openapi.yaml`, `tests/fixtures/clientapi/`, `AGENTS.md`, `README.md` | contract and docs |

---

### Task 1: Favorites

**Files:** Modify `app/auth.py` (beside `set_profile`), `app/server.py` (`ROUTES`, handlers beside `h_client_profiles`), `docs/client-api/openapi.yaml`.
Create `tests/fixtures/clientapi/favorites.json`. Test: `tests/test_users.py`, `tests/test_client_api.py`, `tests/test_roles.py` (`MATRIX`).

**Interfaces (produces):**
- `Users.favorites(key, pid) -> list[str]`
- `Users.change_favorites(key, pid, add, remove) -> list[str]`: the new list, through `_ids` and `_delta`, under `self.lock`
- `Handler._me() -> (user_id, profile_id)`: the request's account and profile; when `trusted`, the main profile of `_cookie_account()` if there is one, else of `users.default()`
  (503 as in `_recorder_user` when that raises). A profile without an id goes by its user's id. It changes neither `self.role` nor `self.account`.

- [ ] **Step 1: Failing tests**
  - `test_users.py`, `FavoriteTests`: `change_favorites(sam, None, ["1", "2"], [])` then `(..., ["3"], ["1"])` gives `["2", "3"]`; a second profile's list stays `[]`; a new
    `Users` on the folder reads the same; more than `MAX_IDS` raises `ValueError`; `detail()` has no `favorites`.
  - `test_client_api.py`, `FavoriteTests(ClientApiCase)`, with config channels 1 and 2:
    - `POST /favorites {"add": [1, 2]}` answers `(200, {"favorites": [1, 2]})` and `GET` the same; two tokens of one profile share it, another profile has `[]`.
    - `{"add": [1, 999, GAME_UID_BASE + 6000]}` answers `[1]`: unknown and game channels are skipped.
    - `{"remove": [999]}` answers 200: a star of a deleted channel can be taken off.
    - 400 for `[]`, `{"add": "1"}`, `{"add": [true]}`, `{"add": ["1"]}`.
    - At home without a token: works, and is stored on `users.default()`'s main profile. With Keith's cookie at home: stored on Keith's.
    - Away without a sign-in: 401. A TV linked with cap `viewer`: 200.
  - `MATRIX["viewer"]` gains both routes.
- [ ] **Step 2:** `$PY -m unittest tests.test_users tests.test_client_api tests.test_roles`: the new ones fail (no such method; 404).
- [ ] **Step 3: Implement** the two `Users` methods, `_me`, routes `("GET"|"POST", r"/client/v1/favorites", "h_client_favorites"|"h_client_favorites_change", "viewer")`. The handler takes
  integers only, turns them to strings, and keeps an added one only when it is the id of a channel in the config. Answers are integers.
- [ ] **Step 4:** Describe both in `openapi.yaml`: only changes are sent, what is skipped, and to use them only when `capabilities.favorites` is there.
- [ ] **Step 5:** The same command passes, `test_the_openapi_file_has_every_route` included.
- [ ] **Step 6:** Commit "Client API: favorites of a profile".

### Task 2: A note has an audience and is read per profile

**Files:** Modify `app/feedhealth.py:592-630`, `app/server.py` (`h_notes*`). Test: `tests/test_feedhealth.py`, `tests/test_client_api.py`.

**Interfaces**
- Consumes: `Handler._me()`.
- Produces, on `FeedHealth`:
  - `note(kind, name, text, now=None, to="managers", popup=False, uid=None) -> str` (the id). The sports call stays as it is.
  - `list(me="", keep=None, now=None) -> {"items", "unread"}`: without those `me` dismissed, those `keep(note)` refuses, and messages older than `MESSAGE_FOR = 7 * DAY`. `read` is
    worked out for `me`. `to` is left out of the copies, as are `read_by` and `gone_for`.
  - `mark_read(me="", keep=None, ids=None)`, `dismiss(nid, me="", keep=None)`, `clear(me="", keep=None)`: answer `list(me, keep)`. `dismiss` raises `KeyError` for a note `me` cannot see.
  - `remove(nid)`: for everyone, `KeyError` unless its kind is `"message"`.
  - Stored: `to` is `"managers"`, `"all"` or `{"profile": id}`; missing means managers.
- Produces, on `Handler`: `_note_keep() -> callable(note) -> bool`: managers' notes by `role_at_least(self.role, "manager")`; `"all"` always; a profile's when it is `_me()[1]` and the note's
  `uid` is not in that profile's `cut`. Any other `to` is refused.

- [ ] **Step 1: Failing tests** in `test_feedhealth.py`, `AudienceTests`:
  - One note, profiles a and b: `mark_read("a")` gives `unread` 0 for a and 1 for b; `dismiss(id, "a")` and `clear("a")` leave it for b; all of it after a new `FeedHealth` too.
  - `mark_read("a", ids=[first])` leaves the second unread; an unknown id is ignored.
  - A file with `[{"id": "1", "t": 1, "kind": "blocked", "text": "x", "read": true}]`: read for a and for b, and `keep` gets a note without `to`.
  - 210 managers' notes after one message and one `{"profile": "a"}` note: 200 managers' notes are left, and both others. 51 messages: 50. 51 for a, 1 for b: 50 and 1.
  - A message at `now - 7 * DAY - 1` is not listed. A managers' note that old is.
  - `remove` of a blocked note raises `KeyError`.
  - No item has `to`, `read_by` or `gone_for`.
- [ ] **Step 2: Failing tests** in `test_client_api.py` over `/api/notifications`: at home, browsers with Keith's and a second manager's cookies each have their own unread count; a clear by one leaves the other's.
- [ ] **Step 3:** `$PY -m unittest tests.test_feedhealth tests.test_client_api`: the new ones fail.
- [ ] **Step 4: Implement.** Replace `del self.notes[MAX_NOTES:]` by a count per audience, newest first. `h_notes`, `h_notes_read`, `h_notes_clear` and `h_note_dismiss` pass `_me()[1]` and `_note_keep()`. Undo stays one for all.
- [ ] **Step 5:** The same command and `$PY -m unittest tests.test_sports_channels tests.test_regions_backups` pass. No existing bell test is changed.
- [ ] **Step 6:** Commit "Bell: each profile reads and dismisses for itself".

### Task 3: Notifications for the client apps, and messages

**Files:** Modify `app/clientapi.py`, `app/server.py`, `docs/client-api/openapi.yaml`, `tests/fixtures/clientapi/capabilities.json`. Create
`tests/fixtures/clientapi/notifications.json`. Test: `tests/test_client_api.py`, `tests/test_roles.py`.

**Interfaces**
- Consumes: Task 2's methods, `_me()`, `_note_keep()`.
- Produces: `clientapi.NOTES_EVERY = 30`; `clientapi.notification(note, undo, watch) -> dict` with exactly `id, t, kind, title, text, popup, read, undone, actions`. `undo` is whether the caller may
  undo; `watch` is the channel's name, or None for no button. `t` is an integer.
- Titles: blocked *Stream blocked*, promoted *New main stream*, reordered *Streams reordered*, overflow *Over the game channel limit*, message *Message*, recording_stopped *Recording incomplete*,
  recording_done *Recording finished*, anything else *Notification*. The stream kinds add `": " + channel` when there is one.

- [ ] **Step 1: Failing tests**, `NotificationTests(ClientApiCase)`, with `self.app.health = FeedHealth(...)`:
  - A viewer's token gets a message and no managers' note; an admin's phone gets both; the same admin's TV linked as a viewer gets only the message.
  - Undo is in `actions` only for a note with `undo` that is not undone, for a manager or above. `POST /notifications/{id}/undo` is 403 for a viewer, 404 for an unknown id, and 409 with the reason when the
    streams have changed since.
  - `POST /api/notifications {"text": "Raccoons at 8", "channel": 1}` as admin answers 200, writes `message_sent` to the audit log, and is listed with `popup: true` and
    `{"type": "channel", "label": "Watch <name>", "uid": 1}`.
  - That button is gone for a profile with channel 1 cut, and for everyone once channel 1 is deleted; the text stays.
  - 400: empty or blank text, 281 characters, a control character other than a line break, an unknown channel, a game channel's uid. 280 characters are taken.
  - `DELETE /api/notifications/{id}`: gone for every profile; 404 for a managers' note.
  - `POST /notifications/read {"ids": [id]}`, `/dismiss` and `/clear` act for one profile only. `{"ids": "x"}` is 400.
  - With `health` None: 503. The capabilities fixture gains both keys. `assertAnswer` covers the list.
  - `MATRIX`: viewer gets the list, read, dismiss and clear; manager the client undo; admin `POST /api/notifications` and `DELETE /api/notifications/1`.
- [ ] **Step 2:** `$PY -m unittest tests.test_client_api tests.test_roles`: the new ones fail.
- [ ] **Step 3: Implement** the routes of the spec's table. The channel button's test is `pvr.listed_channel` plus, for a filtered request, `_may_play`. Send with `note("message", "", text, to="all", popup=True, uid=...)`.
- [ ] **Step 4:** Describe the routes in `openapi.yaml`, with the rules a client needs: when to ask, one pop-up for several, never popping up an id twice, ignoring an unknown action type, and that the order of ids says nothing.
- [ ] **Step 5:** The same command passes.
- [ ] **Step 6:** Commit "Client API: notifications, and messages to everyone".

### Task 4: Recordings tell the profile that started them

**Files:** Modify `app/recordings/store.py:70` (`create`), `app/recordings/recorder.py` (`start`, `_join`, `_create`, `_finish`), `app/server.py:335` and `h_client_recordings_start`.
Test: `tests/test_recordings_recorder.py`, `tests/test_recordings_api.py`.

**Interfaces**
- Consumes: `FeedHealth.note`.
- Produces: `Store.create(..., profile=None)` and `Recorders.start(..., profile=None)`, stored as `profile`. `Recorders.ended = None`: called as `ended(rec)` with the stored recording after `_lock` is released,
  only by the `_finish` that ended it and not for a stop by hand (`cut`, or `"stopped"` without a reason).
- `App._recording_ended(rec)`: writes the note.

- [ ] **Step 1: Failing tests**
  - `EndTests`: `ended` runs once for a recording that reaches its end, for a full disk, and for an unreadable stream. It does not run for `stop(id)`, `stop(id, "done")` or a delete. It can take `recorders._lock`. When it
    raises, the recording still has its state and the error is logged. `ResumeTests`: it runs for one whose end passed while coax was off.
  - `test_recordings_api.py`, `AlertTests`: Sam's second profile records. Its list has the alert; Sam's main profile, and Keith, do not.
    - State `done`, 600 s long: saved 540 s gives `recording_done` and `popup` false; 539 s gives `recording_stopped` and `popup` true, text *Only 8 of 10 minutes of <title> on <channel> were saved.*
    - A full disk: *<title> on <channel> stopped early: the recordings disk is full.* Finished: *<title> on <channel> is ready.* Without a program the text has the channel's name alone.
    - A stored recording without `profile` goes to its owner's main profile. With an unknown owner, a deleted profile, `health` None or an unreadable `users.json` nothing fails, and the recording is ended.
    - A start at home without a sign-in stores the default user's main profile, with Keith's cookie Keith's (`_me`). The owner is the default user either way (`_recorder_user`).
    - A profile that has the channel cut afterwards no longer lists the alert.
- [ ] **Step 2:** `$PY -m unittest tests.test_recordings_recorder tests.test_recordings_api`: the new ones fail.
- [ ] **Step 3: Implement.** Minutes are rounded down. A recording without a stored `duration` counts as whole: its length is not known. `recording()` in `clientapi` does not get the new field.
- [ ] **Step 4:** The same command and `$PY -m unittest tests.test_recordings_store tests.test_recordings_playback` pass.
- [ ] **Step 5:** Commit "Recordings: the profile that started one is told how it ended".

### Task 5: Send a message from the bell

**Files:** Modify `app/web/app.js:106-171`, `app/web/api.js:415`. Test: create `tests/test_bell_page.py`, in the manner of `tests/test_users_page.py`.

**Interfaces**
- Consumes: `POST /api/notifications {text, channel?}` and `DELETE /api/notifications/{id}`, both answering the list.
- Produces: `api.notificationSend(body)`, `api.notificationDelete(id)`.

- [ ] **Step 1: Failing tests** on the real `notesHtml()`:
  - A message with the text `<b>x</b>` is shown escaped.
  - *Send a message* and *Delete for everyone* are there for an admin and not for a manager. *Delete for everyone* is on messages only.
  - The new kinds have the titles of Task 3.
- [ ] **Step 2:** `$PY -m unittest tests.test_bell_page`: fails.
- [ ] **Step 3: Implement** in the bell's dialog: a text field with a counter to 280 and an optional channel from `/api/channels`. A failed send keeps the text and says why.
- [ ] **Step 4:** The test passes. Render the dialog at phone and desktop width against a real server with scratch data (AGENTS.md, "Layout checks") and look at the pictures, with an empty bell too.
- [ ] **Step 5:** Commit "Bell: an admin sends a message to everyone".

### Task 6: Docs and the whole suite

**Files:** Modify `AGENTS.md` (the bell under Smart Standby and web UI, `users.json`, the client API), `README.md` ("Client apps" and the bell), `CLAUDE.md` (Open items).

- [ ] **Step 1:** AGENTS.md: audiences, marks per profile, the limits, `_me`, `Recorders.ended`. README: what favorites and notifications do, for a user. CLAUDE.md: what was not run, and the spec's limits.
- [ ] **Step 2:** `$PY -m unittest discover tests`: all pass. Then `$PY -m pyflakes` on the changed Python files if it is installed; if not, say so.
- [ ] **Step 3:** Commit "Docs: favorites and notifications".
