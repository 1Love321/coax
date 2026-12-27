# Users Groundwork Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the user a first-class record in coax: stable ids, profiles under users, a built-in default user for the
home network, per-user lineup and channel grants enforced on every signed-in path, and a top-level Users page.

**Architecture:** `users.json` stays the store and `auth.Users` stays its only reader; every user gains an id, grants
and a list of profiles. Devices, sessions and recordings refer to users by id. One pure module, `app/access.py`,
answers what a user and profile may list and play, and every `/client/v1` and Xtream Codes route asks it. In request
handlers `self.user` stays the user's name (audit rows and messages use it); two new attributes carry the records.

**Tech Stack:** Python stdlib (`http.server`, `json`, `unittest`), vanilla JS modules in `app/web`, jsdom and the cached
Playwright Chromium for UI checks. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-26-users-design.md` (Project 1 only). Read it and CLAUDE.md section 1 first.

## Global Constraints

- No database: JSON files and memory. Only `auth.Users`, `auth.Devices`, `auth.Sessions` open their files.
- `/client/v1` only adds fields. `docs/client-api/openapi.yaml` and `tests/fixtures/clientapi` change with a route.
- Server validation ignores unknown fields; saves send changed fields only.
- A refused play is 403 with words for the user, never 401 (401 means the token is gone).
- Channels DVR paths are not touched: `/stream/<uuid>.ts` without a token, `/output/...`, HDHomeRun.
- Grants bind `viewer` and `recorder`; `manager` and `admin` always have every channel.
- `grants.lineups == "all"` with empty `cut` means no filter at all.
- A migration test must fail on the old code. No new settings switch. American English, no em dashes.
- One change per commit. End every commit message with `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`.
- Tests: `python -m unittest tests.<module> -v` with the repo's venv; the whole suite once, at the end.
- Never run against the production server. Scratch data dirs only.

## Review Focus

1. A `users.json` written by today's code with an account that has no `role` and one with a PIN: after migration
   the first is an admin, the second's PIN opens its profile. (Task 2)
2. A migration interrupted after devices were rewritten but before users: the next start finishes it and no device
   points at nothing. (Task 2)
3. A device whose token is valid but whose user is blocked, or whose `profile` id was deleted: blocked is 401 like a
   gone account; a missing profile falls to the owner profile, never a crash. (Task 4)
4. A grant naming a lineup that was deleted or switched off, and a `cut` naming a deleted channel: ignored, kept in
   the file, and the user sees the rest. (Task 3)
5. A viewer with a media token minted before a cut: the next request with it is 403, at home too, not a fall
   through to the open home path. (Task 6)

## File Structure

| File | Responsibility |
| --- | --- |
| `app/auth.py` (modify) | user record shape, name-or-id lookup, default user, profiles, grants, blocked, `migrate()` |
| `app/access.py` (create) | pure permission functions over config, user and profile |
| `app/server.py` (modify) | identity (`self.account`, `self.profile`), profile routes, enforcement, `/api/users` |
| `app/xcapi.py` (modify) | lists take a set of permitted channel ids |
| `app/snapshots.py` (modify) | `users.json` in the archive; restore keeps a server's own users |
| `app/main.py` (modify) | call `auth.migrate` before the server listens |
| `app/web/pages/users.js` (create) | the Users page |
| `app/web/app.js`, `api.js`, `pages/settings.js` (modify) | sidebar entry, API calls, Accounts card removed |
| `tests/test_users.py`, `test_users_migration.py`, `test_access.py`, `test_users_server.py`, `tests/web/users.test.mjs` (create) | one per unit above |

---

### Task 1: The user record

**Files:** Modify `app/auth.py` (`Users`). Test `tests/test_users.py`. Keep `tests/test_auth.py` passing.

**Interfaces, produces:**

- Ids: `"u_" + secrets.token_hex(4)`, `"p_" + secrets.token_hex(4)`; never reused within the file.
- `Users._find(users, key)`: matches `id` exactly first, then `name` by casefold. Every public method that took a
  name now takes a name or an id. `add()` refuses a name equal to an existing id.
- `Users.get(key) -> dict | None`: `{id, name, role, email, default, blocked, app (bool), grants, profiles}` with each
  profile as `{id, name, owner, pin (bool), role, cut}`. Never a hash.
- `Users.detail() -> [get(...)]` for every user, the default user first. `Users.list()` keeps returning names of
  users that can sign in (no default user), so existing callers hold.
- `Users.id_of(key) -> str | None`, `Users.default() -> dict` (creates the default user with one owner profile named
  `default`, role `admin`, when missing; `none_made()`, `empty()` and `_keep_an_admin` ignore it).
- `Users.rename(key, name)`, `Users.set_grants(key, grants)`, `Users.set_blocked(key, blocked)`.
- `Users.add_profile(key, name) -> profile id`, `Users.set_profile(key, pid, **fields)` (`name`, `role`, `cut`),
  `Users.delete_profile(key, pid)`.
- `Users.set_pin(key, pin, profile=None)`, `clear_pin`, `check_pin`, `pin_mark`: same, `profile=None` means the owner
  profile. PINs are stored on the profile.
- `Users.profile(key, pid) -> dict | None`: the profile, or the owner profile when `pid` is unknown or None.
- Rules (ValueError with user wording): grants are `{"lineups": "all" | [str], "add": [str], "cut": [str]}`, anything
  else in the dict dropped; a profile `role` is None or strictly below the user's; the owner profile has no role
  and cannot be deleted; the default user cannot be deleted, blocked or given a password; a blocked user fails
  `check`, `check_app` and `login`; PIN length is at least `LONG_PIN` when the profile's effective role (its `role`,
  else the user's) is manager or admin.

- [ ] **Step 1: Write the failing tests** in `tests/test_users.py` (temp data dir per test):

```python
def test_add_gives_id_grants_and_owner_profile(self):
    self.users.add("Dana", "s3cret-pass", "viewer")   # after an admin exists
    u = self.users.get("dana")
    self.assertRegex(u["id"], r"^u_[0-9a-f]{8}$")
    self.assertEqual(u["grants"], {"lineups": "all", "add": [], "cut": []})
    self.assertEqual([(p["name"], p["owner"]) for p in u["profiles"]], [("Dana", True)])
    self.assertEqual(self.users.get(u["id"])["name"], "Dana")

def test_rename_keeps_id_and_password(self): ...        # id equal before and after; check("Dee", pw) is "Dee"
def test_default_user_is_made_once_and_cannot_sign_in(self): ...   # default() twice -> one; list() lacks it;
                                                                    # delete/set_blocked/set_password raise
def test_default_user_does_not_count_as_an_account(self): ...      # fresh dir: default(); empty() and none_made() True
def test_profile_role_must_be_below_the_users(self): ...            # recorder user: role "viewer" ok, "recorder" raises
def test_owner_profile_cannot_be_deleted_or_capped(self): ...
def test_pin_lives_on_the_profile(self): ...            # set_pin(u, "1234", pid); check_pin(u, "1234", pid) True,
                                                        # check_pin(u, "1234") False
def test_blocked_user_cannot_sign_in(self): ...         # check() and check_app() answer None
def test_grants_drop_unknown_keys_and_keep_unknown_ids(self): ...
```

- [ ] **Step 2: Run** `python -m unittest tests.test_users -v`. Expected: errors on `get`.
- [ ] **Step 3: Implement** in `auth.Users`. Records made by today's code (no `id`) are still read (Task 2 rewrites
  them), so `_all` accepts a record with `hash` or `default`.
- [ ] **Step 4: Run** `python -m unittest tests.test_users tests.test_auth -v`. Expected: PASS.
- [ ] **Step 5: Commit** `Users: ids, profiles, grants and the default user in users.json`.

### Task 2: Migration

**Files:** Modify `app/auth.py` (add `migrate`), `app/main.py` (call it before the server listens, after the
config store exists), `app/recordings/store.py` (add `Store.reown(mapping: dict) -> int`). Test
`tests/test_users_migration.py` with fixture files written in today's shapes.

**Interfaces:**

- Consumes: Task 1.
- Produces: `auth.migrate(data_dir, home_admin: bool, reown=None) -> bool` (True when it changed anything). `reown` is
  called with `{old owner name casefolded: user id, "": default user id}`.

Order, so a crash reruns cleanly: copy `users.json`, `devices.json`, `sessions.json` to `<name>.bak` (only when no
`.bak` exists); compute the name-to-id map and keep it in `users-migrating.json`; rewrite devices, sessions,
recordings; write `users.json`; remove `users-migrating.json`. A rerun reads the kept map instead of making new ids.
It runs when any user lacks `id` or `users-migrating.json` exists.

Rules from the spec: every account becomes a user with one owner profile of its name carrying `pin` and
`pin_digits`; the default user's role is `admin` when `home_admin` else `viewer`; a device's `user` and `linked_by`
become ids and it gets `profile` = that user's owner profile id; a device whose `user` differs from `linked_by` goes
to the `linked_by` user with `pin` and `top` cleared; a device or session whose account no longer exists is dropped.

- [ ] **Step 1: Write the failing tests:**

```python
OLD_USERS = [{"name": "Keith", "hash": H},                       # no role: an admin
             {"name": "Dana", "hash": H, "role": "viewer", "pin": P, "pin_digits": 4, "email": "d@example.com"}]
OLD_DEVICES = {"k1": {"id": "aa", "user": "Dana", "linked_by": "Dana", "name": "TV", "kind": "tv", "cap": "viewer",
                      "pin": None, "top": None, "created": 1, "used": NOW},
               "k2": {"id": "bb", "user": "Dana", "linked_by": "keith", "name": "Phone", "kind": "app", "cap": "admin",
                      "pin": "mark", "top": None, "created": 1, "used": NOW},
               "k3": {"id": "cc", "user": "Gone", "linked_by": "Gone", "name": "Old", "kind": "app", "cap": "viewer",
                      "created": 1, "used": NOW}}

def test_accounts_become_users_with_an_owner_profile(self):
    self.assertTrue(auth.migrate(self.dir, True))
    users = auth.Users(self.dir)
    self.assertEqual(users.get("Keith")["role"], "admin")
    dana = users.get("Dana")
    self.assertEqual(dana["email"], "d@example.com")
    self.assertTrue(dana["profiles"][0]["pin"])
    self.assertTrue(users.check_pin("Dana", "1234"))
    self.assertEqual(users.default()["role"], "admin")

def test_default_user_is_a_viewer_when_home_devices_were(self): ...   # migrate(dir, False)
def test_devices_move_to_ids_and_hopped_ones_go_home(self): ...        # aa: Dana id + her profile; bb: Keith id,
                                                                        # pin None; cc: gone
def test_recording_owners_are_mapped(self): ...   # reown called with {"keith": id, "dana": id, "": default id}
def test_second_run_changes_nothing(self): ...    # migrate() False, files byte-identical
def test_interrupted_run_finishes_with_the_same_ids(self): ...
    # patch auth._save to raise on users.json once; rerun; device aa's user equals users.get("Dana")["id"]
def test_backups_are_written_once(self): ...      # users.json.bak equals OLD_USERS after two runs
```

- [ ] **Step 2: Run** `python -m unittest tests.test_users_migration -v`. Expected: FAIL, no `migrate`.
- [ ] **Step 3: Implement** `migrate` and `Store.reown` (rewrites `owner` in each `recording.json` whose casefolded
  owner is in the mapping; add its own test in `tests/test_recordings_store.py`). Call from `main.py` with
  `home_admin=cfg["access"]["home_device_admin"]`, logging one line when it ran.
- [ ] **Step 4: Run** the three test modules. Expected: PASS.
- [ ] **Step 5: Commit** `Accounts become users with ids and an owner profile at startup`.

### Task 3: The permission check

**Files:** Create `app/access.py`. Test `tests/test_access.py`.

**Interfaces, produces** (`user` and `profile` are the dicts of `Users.get` and `Users.profile`; `profile` may be
None; channel ids are compared as `str`):

- `access.unfiltered(user, profile) -> bool`: manager or admin, or `lineups == "all"` with no user `cut` and no profile
  `cut`.
- `access.channels(cfg, user, profile) -> set[str] | None`: None when unfiltered; else channel ids of granted lineups
  that are switched on, plus `add` ids that some switched-on lineup lists, minus both cuts.
- `access.may_play(cfg, user, profile, channel_id) -> bool`.
- `access.lineup_ids(cfg, user, profile) -> set | None`: None when unfiltered; else ids of switched-on lineups holding
  at least one permitted channel. A granted lineup comes first; an `add` channel makes the first switched-on
  lineup that lists it appear.
- `access.role(user, profile, cap, lifted, top) -> str`: lowest of the user's role, the profile's `role` when set, and
  (`top or "admin"` when `lifted` else `cap`). Replaces the arithmetic inside `Handler._device_role`.

- [ ] **Step 1: Write the failing tests**, over a config of lineups A `[1, 2]`, B `[3]` (switched off), C `[2, 4]`:

```python
def test_all_lineups_is_no_filter(self):          # channels(...) is None, may_play(..., "999") True
def test_admin_ignores_grants(self):
def test_granted_lineup_minus_cut(self):          # lineups ["A"], cut ["2"] -> {"1"}
def test_add_needs_a_switched_on_lineup(self):    # lineups ["A"], add ["4", "3", "77"] -> {"1", "2", "4"}
def test_profile_cut_narrows_and_cannot_add(self):
def test_deleted_lineup_and_channel_ids_are_ignored(self):   # lineups ["A", "Z"], cut ["88"] -> {"1", "2"}
def test_lineup_ids_lists_only_lineups_with_something(self): # lineups ["A"], cut ["1","2"], add ["4"] -> {"C"}
def test_role_is_the_lowest_of_user_profile_and_cap(self):
    self.assertEqual(access.role(recorder, {"role": "viewer"}, "admin", False, None), "viewer")
    self.assertEqual(access.role(admin, {"role": None}, "viewer", True, None), "admin")
```

- [ ] **Step 2: Run**, expect import error. **Step 3: Implement.** **Step 4: Run**, expect PASS.
- [ ] **Step 5: Commit** `access.py: what a user and profile may list and play`.

### Task 4: Identity in the request handler

**Files:** Modify `app/server.py` (`_identify`, `_media_device`, `_device_role`, `_pin_lifted`, `_home_cap`, `_sign_out`,
`_full_account`, `_recorder_user`, the `Devices`, `Sessions`, `Links` call sites), `app/auth.py` (`Devices.create` and
`set_user` take `profile=`; `lookup` and `list` return it; `Devices.set_profile(device_id, profile, pin=None)`).
Test `tests/test_users_server.py` (subclass `ApiTestCase` as `tests/test_auth_server.py` does); keep
`test_auth_server`, `test_devices`, `test_link`, `test_client_api`, `test_recordings_api` passing, changing an old
assertion only where the spec changes the behavior.

**Interfaces, produces:**

- `self.user`: still the user's name (or `"local"`, or None). `self.account`: the `Users.get` record or None.
  `self.profile`: the open profile's record or None.
- Everything written to `devices.json`, `sessions.json`, links and recordings is `self.account["id"]`. `_sign_out`
  takes a name or id and passes the id on. `_recorder_user` returns the user id (the default user's for a tokenless
  home request).
- `_home_cap()` returns `self.app.users.default()["role"]`. `access.home_device_admin` is no longer read anywhere
  but `main.py`'s migrate call; `config.py` keeps accepting the key.
- A blocked user: bearer token 401 `this device is not signed in`; cookie session treated as signed out.
- `_media_device`: a `t=` that names a device whose user is gone or blocked, or a channel that user may not play
  (wired in Task 6), raises 403 `This channel is not shared with you.` instead of returning None. A malformed or
  expired `t=` keeps today's behavior.

- [ ] **Step 1: Write the failing tests:**

```python
def test_blocked_user_token_is_refused(self): ...        # sign in a device, set_blocked, GET /client/v1/me -> 401
def test_profile_ceiling_lowers_the_device(self): ...    # recorder user, profile role viewer, /me role == "viewer"
def test_deleted_profile_falls_to_the_owner_profile(self): ...   # /me profile_id == owner id, 200
def test_home_cap_is_the_default_users_role(self): ...   # default role viewer: profiles/select at home -> role viewer
def test_rename_keeps_devices_signed_in(self): ...       # users.rename; same token, /me user == new name
def test_recording_owner_is_the_user_id(self): ...
```

- [ ] **Step 2: Run**, expect failures. **Step 3: Implement.** Grep every `devices.`, `sessions.`, `links.` and
  `users.role(` call in `server.py` (about 70) and check each passes or accepts an id.
- [ ] **Step 4: Run** the new module and the five kept ones. Expected: PASS. Run `pyflakes app/server.py app/auth.py`.
- [ ] **Step 5: Commit** `Requests carry the user record and its open profile; stored references are ids`.

### Task 5: Profiles in the client API

**Files:** Modify `app/server.py` (`h_client_profiles`, `_profile`, `_check_pin`, `h_client_profiles_select`,
`h_client_me`, `h_client_link_approve`, three new handlers and their route rows), `docs/client-api/openapi.yaml`,
`tests/fixtures/clientapi`, `app/web/link.js` (the home page stops offering accounts). Test
`tests/test_users_server.py`, update `tests/test_client_api.py` and `tests/test_link.py`.

**Interfaces, produces:**

- `GET /client/v1/profiles`: the caller's user's profiles (the default user's without a token at home), each
  `{id, name, role, pin, owner}` with `role` the effective one.
- `POST /client/v1/profiles/select` body `{id}` or `{name}` (plus `pin`, and `device_name`, `kind` without a token):
  switches within the user. Answer keeps `device_id`, `user`, `role`, `token` and adds `profile`, `profile_id`.
  Without a token at home it makes a `home` device on the default user. A profile with a PIN needs it (existing
  `_check_pin` limits, keyed by profile id); the PIN lift (`pin`, `top`) works as today within the user.
- `GET /client/v1/me` adds `user_id`, `profile`, `profile_id`.
- `POST /client/v1/profiles` `{name}`, `PUT /client/v1/profiles/<id>` `{name?, pin?, role?, cut?}` (`pin: null` clears),
  `DELETE /client/v1/profiles/<id>`: role `viewer`; allowed only when `self.profile["owner"]` and `_full_account()`,
  else 403 `Only this account's main profile can change profiles.` Devices on a deleted profile move to the owner
  profile with `pin` and `top` cleared.
- `h_client_link_approve` when `self.trusted`: the body's `name` is ignored, the TV goes on the default user at
  `_home_cap()`. Signed in, unchanged.

- [ ] **Step 1: Write the failing tests:**

```python
def test_profiles_lists_only_the_callers_user(self): ...          # two users; Dana's device sees only Dana's
def test_select_cannot_reach_another_users_profile(self): ...     # id of Keith's profile from Dana's device -> 404
def test_home_without_token_gets_the_default_user(self): ...      # profiles -> ["default"]; select -> user "default"
def test_select_with_pin_and_wrong_pin(self): ...                 # 403 "Wrong PIN.", then 200
def test_only_the_owner_profile_manages_profiles(self): ...       # on a second profile: POST/PUT/DELETE -> 403
def test_deleting_a_profile_moves_its_devices_home(self): ...
def test_me_names_user_and_profile(self): ...
def test_home_link_goes_to_the_default_user(self): ...            # body name "Keith" at home -> TV's /me user "default"
```

- [ ] **Step 2: Run**, expect failures. **Step 3: Implement**, then add the fields and three routes to
  `openapi.yaml` and re-record the fixtures the way `tests/test_client_api.py` documents.
- [ ] **Step 4: Run** `tests.test_users_server tests.test_client_api tests.test_link tests.test_devices`. Expected: PASS.
- [ ] **Step 5: Commit** `Client API: profiles belong to the signed-in user`.

### Task 6: Enforcement

**Files:** Modify `app/server.py` (the `/client/v1` list, token, DRM and recording-start handlers, `_media_device`,
`_xc_login` and the Xtream handlers), `app/xcapi.py` (`entries`, `categories`, `live_streams`, `find`, `m3u_plus`,
`write_xmltv` take `allowed=None`, a set of channel ids or None for no filter). Test `tests/test_users_server.py`,
`tests/test_client_outputs.py`.

**Interfaces:**

- Consumes: `access.channels`, `access.may_play`, `access.lineup_ids`; `self.account`, `self.profile`.
- Produces: `Handler._allowed() -> set | None` (None for no filter, for `"local"` and for a missing account) and
  `Handler._need_channel(channel_id)` raising 403 `This channel is not shared with you.`
- `_xc_login`: a login matching an app password sets `self.account` to that user at home and away (at home a
  wrong one is not an error and not counted); any other home login is the default user.

Before writing code, list every handler under `/client/v1` and `/live`, `/player_api.php`, `/get.php`, `/xmltv.php`
that names or plays a channel and put the list in the commit message. At least: `h_client_lineups`,
`h_client_channels`, `h_client_epg`, `h_client_media_token`, each `h_client_drm_*`, `h_client_recordings_start`,
`_media_device`. Recordings already made stay listed and playable.

Game channels are not config channels (their ids are made up and short-lived), so `_allowed()` cannot name them:
a listed channel that is not in `cfg["channels"]` is permitted exactly when its lineup is in the user's
`grants.lineups` (or the user is unfiltered), and it cannot be cut. A source-only slot or team channel is a config
channel in no lineup, so a filtered user does not get it.

- [ ] **Step 1: Write the failing tests** (viewer Dana granted lineup A with channel 2 cut; lineup C not granted):

```python
def test_lineups_and_channels_leave_out_what_is_not_shared(self): ...
def test_epg_of_a_lineup_not_shared_is_404(self): ...
def test_media_token_for_a_cut_channel_is_403(self): ...
def test_token_minted_before_a_cut_is_refused_at_home_too(self): ...   # mint, cut, GET the stream address -> 403
def test_drm_routes_refuse_a_cut_channel(self): ...
def test_recording_start_on_a_cut_channel_is_403_and_old_ones_still_play(self): ...
def test_game_channel_follows_its_lineups_grant(self): ...           # listed and playable in A, not in C
def test_admin_and_all_lineups_see_everything(self): ...               # answers equal to before this task
def test_tokenless_stream_at_home_still_plays(self): ...               # Channels DVR path untouched
def test_xtream_lists_and_live_follow_the_app_passwords_user(self): ... # at home and through the tunnel
def test_xtream_home_login_without_app_password_is_the_default_user(self): ...
```

- [ ] **Step 2: Run**, expect failures. **Step 3: Implement.** **Step 4: Run** `tests.test_users_server
  tests.test_client_outputs tests.test_client_api tests.test_recordings_api tests.test_recordings_playback`, then
  `pyflakes app/server.py app/xcapi.py`. Expected: PASS, no undefined names.
- [ ] **Step 5: Commit** `A user's grants are enforced on every signed-in list and play`.

### Task 7: Web API for users

**Files:** Modify `app/server.py` (`h_users_*`, route table), `app/web/api.js`. Test `tests/test_users_server.py`,
keep `tests/test_auth_server.py`.

**Interfaces, produces** (admin only; `<key>` is a user id or, as today, a name):

- `GET /api/users` -> `{"accounts": [Users.get(...) + {"devices": n, "used": newest device time or 0}], "users": [names]}`
  (`accounts` and `users` keep their meaning for an open old page).
- `PUT /api/users/<key>` body with any of `name`, `role`, `grants`, `blocked`, `password`; only sent fields change;
  unknown fields ignored. `role` and `password` sign the user out as today; `blocked: true` signs out; `grants`
  and `name` do not. Answers `h_users_list()`.
- `POST /api/users/<key>/profiles` `{name}`, `PUT /api/users/<key>/profiles/<pid>` `{name?, pin?, role?, cut?}`,
  `DELETE /api/users/<key>/profiles/<pid>`.
- `GET /api/devices?user=<key>`: that user's devices with `profile` (the profile's name).
- `api.js`: `saveUser(id, fields)`, `addProfile(id, name)`, `saveProfile(id, pid, fields)`, `deleteProfile(id, pid)`,
  `userDevices(id)`; existing calls stay.

- [ ] **Step 1: Write the failing tests:** `test_put_changes_only_sent_fields`, `test_put_ignores_unknown_fields`,
  `test_grants_change_keeps_the_user_signed_in`, `test_block_signs_out_and_refuses_sign_in`,
  `test_default_user_role_is_editable_but_it_cannot_be_blocked_or_deleted` (400 with the store's wording),
  `test_list_never_holds_a_hash_or_pin`, `test_profile_routes_for_another_user`, `test_non_admin_is_403`.
- [ ] **Step 2: Run**, expect failures. **Step 3: Implement.** **Step 4: Run** both modules, expect PASS.
- [ ] **Step 5: Commit** `Web API: users with grants, profiles and a block switch`.

### Task 8: Backups

**Files:** Modify `app/snapshots.py`. Test the module that covers `snapshots.restore` today (find it with
`grep -l snapshots tests/*.py`).

**Interfaces:** `users.json` is added to the archive as it is on disk (never `sessions.json` or `devices.json`). In
`restore`: when the server's `users.json` has any user with a `hash`, the archive's copy is skipped; otherwise it is
written and `auth.migrate` is run on it (a backup from before this change restores cleanly).

- [ ] **Step 1: Write the failing tests:** `test_backup_holds_users_but_no_sessions_or_devices`,
  `test_restore_keeps_a_servers_own_users` (delete Dana, restore a backup that has her, she stays gone),
  `test_restore_onto_only_the_default_user_takes_the_backups`, `test_restore_of_an_old_shape_is_migrated`.
- [ ] **Step 2: Run**, expect failures. **Step 3: Implement.** **Step 4: Run**, expect PASS.
- [ ] **Step 5: Commit** `Backups hold users.json; a restore never replaces a server's users`.

### Task 9: The Users page

**Files:** Create `app/web/pages/users.js`, `tests/web/users.test.mjs` (follow the existing jsdom tests' harness;
find one with `ls tests/web` or `grep -rl jsdom tests`). Modify `app/web/app.js` (sidebar entry
`{ id: "users", label: "Users", icon: "users", ... }` between Lineups and Settings, plus the icon where the others
are defined), `app/web/pages/settings.js` (remove the Accounts card and its code from the Access section; the
sign-in-at-home switch, the tunnel and the home-device switch's replacement note stay or go as below), the
stylesheet only if an existing class does not fit.

**What the page shows** (spec, "The Users page"): one row per user, the default user first with the label
`Home, no sign-in`; role; access summary (`Everything`, `All lineups`, or lineup names with `(-N channels)`); device
count; last used. A row opens in place to four parts: account (name, role, email shown, password reset, app
password), Access (a check per lineup or All, then channels cut and added through the Channels page's existing
picker and `selection.js`), Profiles (name, PIN set or not, ceiling, add, remove), Devices (name, kind, profile,
last used, Rename, Sign out), and a Block switch (absent on the default user). `Add user` reuses the existing
account dialog moved from `settings.js`.

**Exact copy the spec fixes:**

- Under Access or Profiles, when the user has a cut or a profile has a limit while `require_signin_at_home` is off:
  `At home these limits only hide channels. Turn on Require sign-in at home in Settings > Access to enforce them there.`
- Under Profiles, when the owner profile has no PIN and another profile has a ceiling, cuts or a PIN:
  `The main profile has no PIN, so anyone on this account can open it and change these limits.`
- The default user, when `require_signin_at_home` is on: row greyed, `Not used while sign-in at home is required.`
- Settings > Access loses the home-device admin switch; in its place: `What devices at home can do without a
  sign-in is the default user's role, on the Users page.`

Rows are updated in place on each poll; an open row and its unsaved edits survive a poll (lesson 48). Saves send
changed fields only through `api.saveUser`.

- [ ] **Step 1: Write the failing jsdom tests** against a fake fetch: `lists the default user first`,
  `access summary reads "Friends (-2 channels)"`, `saving access sends only grants`, `a poll does not close an open
  row or drop an unsaved edit`, `the home warning shows only with a limit and sign-in at home off`,
  `the default user has no Block or Delete`, `Settings no longer renders the Accounts card`.
- [ ] **Step 2: Run** them, expect failures. **Step 3: Implement.** **Step 4: Run**, expect PASS.
- [ ] **Step 5: Render check.** Start the real server on a scratch data dir with three users, two lineups and a
  second profile; with the cached Playwright Chromium (AGENTS.md "Layout checks") screenshot the page, an open row,
  the Access picker and the add dialog at 390 px and 1280 px; read each screenshot for overflow or clipped text.
- [ ] **Step 6: Commit** `Users page; the Accounts card leaves Settings`.

### Task 10: Documentation and the whole suite

**Files:** Modify `AGENTS.md` (the layout list, the files paragraph, the Client API section), `README.md` (a Users
section in plain English: sharing with family and friends, the default user, lineups and channel cuts, profiles
and PINs, the at-home note; no versioning language), `CLAUDE.md` section 8 (open items below).

Open items to add, as not tested: the installed Apple app and Kodi add-on against a picker that lists one user's
profiles; the migration on the production server's real files; the Users page on a real phone.

- [ ] **Step 1:** Write the three documents against the code as built (verify each stated behavior by its test name).
- [ ] **Step 2:** Run `python -m unittest discover tests`. Expected: every test passes; report the count.
- [ ] **Step 3: Commit** `Docs: users, profiles and grants`.

---

## Not in this plan

Invite links, per-profile settings and sync, the viewing log and blocking one device: projects 2 to 4 of the spec,
each with its own plan. Nothing here is deployed or released; the maintainer names the version.
