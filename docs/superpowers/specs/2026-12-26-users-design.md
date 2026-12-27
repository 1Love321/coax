# Users as a first-class part of coax

Dec 26, 2026. Status: project 1 (groundwork) is built, projects 2 to 4 are not started. "Decided while building"
at the end lists where the build settled or changed what was written here. "Yours" marks what the maintainer decided in the
brainstorm; "call" marks a choice made while writing this, open to correction.

## Intent

The maintainer shares his coax with family and friends, the way a Plex owner shares a server, and wants to manage
and watch over them the same way. Today an account is a card under Settings > Access with a name, a password and
one of four roles. This design makes the user the center: what each one may watch, their devices, their profiles,
their own favorites and numbering, and what they played.

It is four projects. This document fixes the data shapes of all four so nothing is redone, and specifies the
first (groundwork) fully. Projects 2 to 4 each get their own plan when their turn comes.

1. **Groundwork:** user ids, profiles under users, the default user, migration, one permission check with
   lineup and channel grants, the Users page.
2. **Invite links.**
3. **Per-profile settings and sync:** favorites, hidden channels, own numbers, own groupings.
4. **Monitoring:** per-device viewing log, now playing by user, block a device.

## Goals

- A user is one sign-in. Profiles live under a user and can only narrow what the user has (yours).
- Anything at home without a sign-in is one built-in user, named "default", which can be renamed (yours).
- The owner grants a user lineups, plus channels cut or added for that one person (yours: both).
- A grant is enforced on the server at every list and every play, on every signed-in output.
- A user owns their favorites, hidden channels, channel numbers and groupings; apps check a revision at sign-in
  and refetch only when it changed (yours).
- The owner sees each user's devices and viewing, and can block one device (yours).
- The owner can send an invite link (yours).
- Users is a top-level page of the web UI, working on a phone.

## Non-goals

- Channels DVR. It never signs in, is not a user, and its M3U, XMLTV and sync paths do not change.
- Per-user M3U, XMLTV or HDHomeRun outputs.
- Grants for on demand. This design covers live channels and recordings.
- A web page where a shared user manages their own things. They use the apps.
- SQLite now. See Storage.

## Anti-goals

- A grant that only hides a channel in an app while its address still plays.
- A migration that signs devices out, drops a PIN, or changes what any existing account can do.
- A restore that brings back a deleted user or undoes a block.
- A favorite tapped by a friend rewriting `config.json` or firing the DVR sync.
- New settings switches. One existing switch is removed (see The default user).

## Constraints

- No database; JSON files and memory (CLAUDE.md, settled). Credentials stay out of `config.json`.
- `/client/v1` only adds fields; `docs/client-api/openapi.yaml` and `tests/fixtures/clientapi` change with each
  route. The Apple app and the Kodi add-on are out in the field.
- Unknown fields are ignored, never a reason to refuse a save (lesson 45). Saves add to the server's state
  (lesson 46).
- Every UI change is checked in jsdom and rendered at phone and desktop width.

## Approaches

- **A. Extend the files coax already has (picked, yours).** `users.json` gains ids, profiles and grants; each
  profile's own settings go in `users/<user id>.json`; viewing goes in a `jsonl` log. Matches how auth works and
  the no-database decision. Cost: accounts are in no backup today, handled under Backups below.
- **B. A `users` section in `config.json`.** Rides backups and restore for free, but puts password hashes in
  backups and in `GET /api/config`, lets a restore undo a block, and makes every favorite a whole-config write
  that fires the DVR sync listeners. Rejected.
- **C. SQLite.** Better for history queries across many users, but reopens the JSON-and-memory decision for a
  household-sized table. The maintainer expects to move there eventually, not now.

Because of C: only `auth.Users`, `auth.Devices`, `auth.Sessions` and the new stores below open their files.
Everything else goes through their methods and never sees a file layout, so a later move to SQLite changes the
inside of those classes only.

## Data shapes (all four projects)

### `users.json` (project 1)

A list, as today. Each user:

```json
{"id": "u_3f9a1c2b", "name": "Dana", "hash": "...", "role": "viewer", "email": "...", "app": "...",
 "default": false, "blocked": false,
 "grants": {"lineups": "all", "add": [], "cut": []},
 "profiles": [{"id": "p_77aa01ce", "name": "Dana", "owner": true, "pin": "...", "pin_digits": 4,
               "role": null, "cut": []}]}
```

- `id`: random, never reused, never shown as a name. Everything stored elsewhere refers to users by id.
- `name`: unique ignoring case, as today. A rename is now safe.
- `role`: the existing ladder (viewer, recorder, manager, admin), unchanged. Recording is granted by the
  `recorder` role; there is no second recording switch (call).
- `grants.lineups`: `"all"` or a list of lineup ids. `add`: channel ids granted outside those lineups. `cut`:
  channel ids removed. Unknown ids are ignored and kept,
  but for a lineup id that does not exist: its id goes to the next lineup, so it is dropped at the save and
  whenever a lineup is made or removed. A user's grants bind viewers and recorders, and every
  profile below manager; a manager or admin on the main profile has every channel (call). A profile's `cut` binds
  everyone.
- `"all"` with nothing cut (by the user or the profile) means no filter at all: everything today's code lists and plays, game channels and
  the source-only slot and team channels an older list may still tune included (call), so a migrated account
  loses nothing. With a list of lineups: a game channel follows the lineup that carries it and cannot be cut on
  its own (its id is made up and short-lived); a source-only channel is not granted; `add` takes only channels
  that some switched-on lineup lists, and another is kept in the file and ignored (call).
- `blocked`: sign-in and every token of the user are refused; nothing is deleted. In project 1, with a switch
  in the user's row (call). Blocking one device is project 4.
- Exactly one profile has `owner: true`: the first one, and the one a migrated account becomes. Only a device
  on the owner profile may add, change or remove the user's profiles (call, the Plex Home model). A restricted
  profile is only as closed as the owner profile's PIN makes it; the page says so when the owner profile has
  none and another profile has a limit.
- `profiles`: at least one, order kept. `pin` and `pin_digits` move here from the user. `role`: null or a role
  below the user's, a ceiling for that profile; only the main profile is ever a manager or an admin. `cut`: channel ids hidden from that profile on top of the
  user's. A profile cannot add anything.
- The default user has `"default": true` and no `hash`. It cannot sign in, be deleted or be blocked. Exactly
  one exists.

### `devices.json`, `sessions.json` (project 1)

`user` and `linked_by` hold user ids. Devices gain `profile` (the profile id open on it) and, for project 4,
`blocked`. `cap`, `pin`, `top`, `kind`, `name`, `created`, `used` are unchanged.

### `users/<user id>.json` (project 3)

```json
{"profiles": {"p_77aa01ce": {"rev": 12, "favorites": ["<channel id>"], "hidden": ["<channel id>"],
  "numbers": {"<channel id>": "12"}, "groups": [{"id": "g_...", "name": "Sports", "channels": ["<channel id>"]}]}}}
```

Written only by that user's own requests, one file per user so one friend's taps never rewrite another's.
`rev` goes up by one on every change. Channel ids that no longer exist or are no longer granted are kept in the
file and left out of answers, so a channel that comes back keeps its place.

### `invites.json` (project 2)

Keyed by the SHA-256 of the code: `{role, grants, made_by, created, expires, name_hint}`. Single use, 7 days,
0600. The link is the Base URL or the tunnel's address plus `/invite.html?code=...`. The page sets the name and
password, creates the user with one profile, and signs in. Wrong codes count with the failed sign-ins
(`app.fails`).

### `viewing.jsonl` (project 4)

One row per finished play: `{start, end, user, profile, device, channel, kind, place}` with ids, `kind` one of
live, recording; `place` home or away. Kept a year like `dvr-history.jsonl`, with open plays in
`cache/viewing-open.json` closed at their last-seen time on the next start (the `dvrmon.py` pattern).

## Project 1: groundwork

### Migration

Runs at startup, before the server listens, when a user lacks an `id` or there is no default user (an install
without accounts included). Copies `users.json`, `devices.json` and `sessions.json` to `.bak` first (once), writes
users last so a crash reruns it. Recording owners and resume points move in the background afterwards, looked at again
at every start.

- Every account becomes a user with a new id, `grants` of all lineups, and one profile of the same name that
  takes the account's PIN. Role, password, email and app password are kept.
- The default user is added, named "default", with one profile named "default". Its role is `admin` when
  `access.home_device_admin` is true, else `viewer`. Recordings whose owner is `""` (made at home without a
  token) become the default user's.
- Sessions, devices, recording owners (`recordings/store.py` `owner`) and anything else keyed by account name
  move to the id. Audit rows keep names; they are history.
- A device that signed in with an account (`linked_by`) and sits on it stays on that user, on its one profile,
  with its `cap`, `pin` and `top` as they are.
- A device that was switched to another account's profile goes back to the user that signed it in, on that
  user's profile, without the PIN lift and with no more rights than it had on the other account (call: cross-account hopping is what this design removes).
- A device made at home without a sign-in is `kind` `home` with `linked_by` equal to the account it first
  picked, so it cannot be told from a signed-in one by stored fields alone. It stays with that user (call):
  nothing it could do changes, and only devices made after the migration land on the default user.

The tests for this run the real migration over fixture files written by the current code and must fail on the
old code.

### The default user

- `profiles` and `profiles/select` at home without a token answer for the default user, and `profiles/select`
  makes a `home` device on it. Every other route keeps what a tokenless home request can do today (call): this
  project takes nothing away from it.
- The link page at home without a sign-in approves a TV onto the default user only, at the default user's
  role, and asks for that user's main PIN when it has one. coax ignores a browser sign-in at home while Require
  sign-in at home is off, so putting a TV on a named user takes a sign-in on the TV, the link page through the
  tunnel, or that switch (call): naming any account with no
  password is the cross-user path this design removes.
- Its role is edited on the Users page like any user's and replaces `access.home_device_admin` (call): the old
  key is read once by the migration and ignored after. `_home_cap` returns the default user's role.
- With `access.require_signin_at_home` on, the default user is listed but greyed, with a note that new devices cannot join. No home request joins it,
  but its existing devices stay signed in (and can link a TV to it), and Xtream Codes logins at home still go by it.
- The web UI at home without a sign-in keeps working exactly as today (admin); it is not the default user.
- The Xtream Codes output: a login that matches a user's app password is that user, at home and away, so one
  person's lists are the same in both places; any other login at home is the default user (call).

### Profiles in the client API

- `GET /client/v1/profiles` lists the profiles of the device's user (the default user for a home request
  without a token), each with `name`, `role` (the profile's effective role) and `pin`, plus new `id`.
- `POST /client/v1/profiles/select` takes `name` as today, or new `id`, and switches the device among its own
  user's profiles. A profile with a PIN needs it. The answer keeps `user` (now the user's name) and `role` and
  adds `profile` and `profile_id`. `/me` adds the same two fields and `user_id`.
- A device's rights on each request are the lowest of: the user's role, the profile's `role` when set, and the
  device's `cap`. The existing rule that a profile opened with its PIN lifts the device's cap stays, within the
  user (`pin`, `top`, `_pin_lifted`).
- A user manages their own profiles from an app: `POST`, `PUT`, `DELETE /client/v1/profiles[/<id>]` for name,
  PIN, role ceiling and cut channels, from a device on the owner profile that also passes the
  `_need_full_account` rule guarding PIN and device changes today. The owner profile cannot be deleted or
  given a ceiling. The owner can do the same for any user from the Users page.
- PIN length: at least `LONG_PIN` digits when the profile's effective role is manager or admin, as today.

Known effect on apps already installed: the picker shows one user's profiles where it showed every account.
Nothing breaks in shape; a household that used accounts as profiles signs each device in once more, or the
owner recreates those people as profiles.

### The permission check

New module `app/access.py`, pure functions over the config and a user record:

- `channels(cfg, user, profile)`: the set of channel ids this user and profile may play, or None for no filter.
  The union of the channels of granted lineups that are switched on, plus `add`, minus the user's `cut`, minus
  the profile's `cut`. A manager or admin (and `lineups: "all"`) starts from every channel; a cut only removes.
- `may_play(cfg, user, profile, channel_id)`.
- `lineup_ids(cfg, user, profile)`: the lineups to list, each with only permitted channels. A channel granted by
  `add` appears in the first switched-on lineup that lists it; a lineup with nothing permitted is not listed.

Every signed-in path calls it. The builder greps for the complete list; at least: `h_client_lineups`,
`h_client_channels`, `h_client_epg`, `h_client_media_token`, every `h_client_drm_*`, `h_client_recordings_start`,
`_media_device` (a media token is checked again at use,
so a cut takes effect on the next request), and `xcapi` (login, lists, `/live/...`, its XMLTV). The web pages a
signed-in viewer or recorder uses (Watch, Guide, `/livetv`) are held to the same grants; a browser sign-in acts
as the main profile. A refused play is 403 with words for the user, never 401.

A grant change takes effect on the next request. A stream already playing runs until its next request for a
token, playlist or key; nothing is killed (call, in line with "a playing stream keeps going until the next
tune" for providers switched off).

A recording made while the channel was granted stays listed and playable by its owner after a cut, and one in
progress finishes; only new recordings are refused (call).

Not touched: `/stream/<uuid>.ts` without a token, `/output/...`, HDHomeRun. Those are the Channels DVR paths
and stay as open as they are today. So `/output/m3u` and `/output/xmltv` are not filtered: a signed-in filtered
viewer can read the names of every lineup's channels there, and is refused when playing one.

**Grants hold away from home and for every signed-in play; at home they are not a lock (yours).** A valid media
token (`t=`) whose channel is not shared fails with 403 instead of falling back to the open home path. One that is
not valid (expired, or its device revoked or its profile deleted) counts as none, as before. Block and delete sign
the user out, which removes its devices, so those tokens count as none too: a live stream then plays at home, while a
recording address with a `t=` that is not valid answers 401 there too. The 403 for a gone or blocked user is only the
fallback for a device that survived. A request at home with no token still plays any address. A household that wants profiles and
cuts to hold inside the house turns on Require sign-in at home; the Users page says so wherever a cut or a
profile limit is set while that switch is off.

### Server API for the web UI

`/api/users` keeps its routes and grows: `GET` returns each user with id, role, grants, profiles (never a hash
or PIN), device count and last-used time; `PUT /api/users/<id>` saves name, role, grants, blocked and, as today on that route, a new password (which
still signs the user out), sent as the changed fields only; profile routes mirror the client ones. Admin only, as today. Names in existing routes are
accepted alongside ids for one release so an open page survives the upgrade.

### The Users page

A sidebar entry, Users, between Lineups and Settings (call). The Accounts card leaves Settings > Access; the
sign-in-at-home switch and the tunnel stay there. Cards are updated in place on each poll (lesson 48).

```
Users                                            [Add user]
----------------------------------------------------------
default        Home, no sign-in   Viewer   All lineups   3 devices
Keith          Admin              Everything             4 devices   now
Dana           Viewer             Friends (-2 channels)  2 devices   2 d ago
```

A row opens to: name, role, email, password reset and app password (as today); **Access** (a check per
lineup or All, then the channels cut and added, picked in the Users page's own dialog); **Profiles**
(name, PIN set or not, ceiling, cut channels, add and remove); **Devices** (name, kind, profile open, last used, Rename,
Sign out); a Blocked switch. Blocking one device and viewing arrive with project 4, Invite with project 2; no
placeholder UI for either now.

### Backups

`users.json` joins the backup archive (`app/snapshots.py`; call), without sessions and devices. It holds scrypt hashes; the archive
already holds provider logins in plain text. On restore, a server that has any account keeps its own
`users.json`, the way `access` is kept through a restore today, so on a server with at least one account a
restore never brings back a deleted user or undoes a block. A server with no accounts takes the backup's, which
is also true of one whose accounts were all deleted. `users/` (project 3) follows the
same rule.

### Testing

- Unit tests for the migration (above), `access.py` (grants, cuts, adds, profile ceilings, lineups switched
  off, unknown ids), the default user, profile routes, and each guarded route refusing a cut channel.
- The recorded client API answers and `openapi.yaml` updated with the added fields.
- The Users page in Node against a hand-written fake DOM and fetch, then rendered against the real server with scratch data at
  phone and desktop width.
- Not possible offline and to be said so at release: the installed Apple app and Kodi add-on against the new
  picker.

## Left to the builder

- Function and file names beyond those given, and the id format.
- Where the migration is called from at startup.
- The exact list of guarded routes, found by grep and listed in the plan.
- The page's markup, following the existing pages and shared modules (`selection.js`, the channel picker).
- Commit split: one change per commit (migration, access check, client routes, web API, page).

## Later projects, decided so far

- **Invites (2):** shape above. The owner picks role and grants when making the link.
- **Settings and sync (3):** `/me` adds `profile_rev` and `access_rev` (the latter changes when the user's
  permitted channels change); `GET` and `PUT /client/v1/profile/settings` with the revision the app last saw,
  409 on a stale one. Own numbers apply in the app's lists and in that user's Xtream Codes output.
- **Monitoring (4):** shape above. Blocking a device refuses its token and keeps the row; a fresh sign-in with
  the password makes a new device, so keeping a person out means blocking the user. Whether new devices of a
  user should wait for the owner's approval is open, to settle then.

## Decided while building

Project 1 (groundwork). Where one of these differs from the plan or an earlier line, this is what the code does.

- **A cut only removes.** The base set is every channel for a manager, an admin or `lineups: "all"`, else the
  granted switched-on lineups plus `add`. The user's cut applies below manager, the profile's cut under any role.
- **Only the main profile can be a manager or admin.** Any other profile is at most a recorder, so a second profile
  cannot get around the main profile's PIN to the admin routes. This changes the design.
- **A profile does not see recordings of channels cut from it** (404, the `t=` address included). A cut on the user
  still leaves their recordings theirs.
- **Grants also hold on the web pages** for a signed-in viewer or recorder (Watch, Guide, `/livetv`). A browser
  sign-in acts as the main profile.
- **The `/output` lists are not filtered,** since Channels DVR's paths are not touched. Names can be read there;
  plays are refused.
- **A filtered user below manager loses the Guide page's provider search and Channels DVR rows.** Those are not
  coax channels, so a grant cannot judge them.
- **Devices on a deleted profile are signed out,** not moved to the main profile, which could give them more than
  they had. A device whose profile is gone is 401.
- **Linking a TV at home asks for the default user's main PIN** when it has one.
- **A switched device keeps the lower rights.** A device the migration sends back to the account that signed it in
  is capped at the lower of its cap and the role of the account it was on.
- **The migration also runs for installs without accounts.** It runs when there is no default user; that user's
  role comes from `access.home_device_admin`.
- **Recording owners move in the background,** looked at again at every start,
  with the name map kept for good: a missing or empty folder can be a share not mounted yet. Live TV does not wait on a share.
- **A user record without an id reports its name as its id** (a failed migration) until the next start migrates it.
  It cannot be renamed until then.
- **Restore:** a server with no accounts takes the backup's. "Never brings back a deleted user or undoes a block"
  holds only for a server with at least one account. A restored old-style `users.json` is migrated with the
  restored server's own setting for the default user's role.
- **The UI tests are in `tests/test_users_page.py`,** with a hand-written fake DOM (the repo's pattern), not in
  `tests/web`.
- **The work builds on the profile code already there** (`profiles/select`, the PIN lift, `_need_profile`,
  `me/password`) and keeps its tests.
