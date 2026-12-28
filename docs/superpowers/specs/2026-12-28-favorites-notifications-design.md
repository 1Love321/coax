# Favorites and notifications in every client: design

Approved Dec 28, 2026.

## Goal

Every coax client (Apple, Android, web client, Kodi) has the same favorites and the same notifications. A star set on the
phone is there on the TV. coax can tell a person something in the app they have open, with a button where there is something
to do.

This is the first of five pieces. The others get their own designs, in this order: FairPlay over AirPlay, casting from
Android, recordings screens. (Favorites and notifications are pieces one and two, built together: each touches every client.)

**Goals**
- Favorites belong to a profile and live on the server. Stars already on a device are kept.
- One notification system: today's bell grows into it. No second store.
- Alerts are seen when an app is open, or the next time it is opened.

**Not goals:** push to a closed app, reminders for programs, settings for each kind of alert, ordering or folders for favorites,
favorites in the server's own web UI, sending a message from an app.

**Must not happen:** a star removed on one device comes back from another (but see *First time* for one exception); one profile's stars or recording
alerts reach another profile; a routine stream alert covers the picture on a TV; one viewer's Dismiss removes a message for everybody.

## Approaches

How an open app hears of a notification:
- **The app asks every 30 s, and when it opens (picked by the maintainer).** Small in four codebases and works through a tunnel. An alert can be 30 s late.
- A connection held open per app. Instant, but reconnects have to be handled in every client.
- In the answer to `POST /client/v1/playing`. No extra request, but nothing arrives while nobody plays anything.

Where favorites are kept (one sensible way): on the profile in `users.json`, beside its `cut` list, which has the same shape and
the same add and remove calls. A file of its own would need its own backup, restore and profile-deletion rules.

## Who a request is

Favorites and read marks belong to the request's profile. A request at home without a sign-in has no account
(`Handler.trusted`): it is the default user's main profile, as with recordings (`_recorder_user`). One helper gives
(user, profile) for both features. Neither uses `_need_profile`, which refuses those requests.

A browser signed in at home while home needs no sign-in is `trusted` too, and its cookie is not read. The helper reads it (`_cookie_account`), so two
managers signed in at home each have their own bell. Only whose marks they are changes, not what the request may do.

**In the apps:** Apple, Android and the web client name a viewer by server and *account* today, and read no profile id, so all profiles of an account on
one device share their stars. They have to read `profile_id` and store the favorites, the *first time* mark and the ids already
popped up by server and profile id. Only the profile select answer and `/me` have it: after a login or a link an app asks `/me`
before it stores or sends favorites.

## Favorites

`favorites` on a profile: channel uids as strings, at most `MAX_IDS`, through `Users._ids` and `Users._delta`.

| Route | Role | |
|---|---|---|
| `GET /client/v1/favorites` | viewer | `{"favorites": [12, 45]}`, uids as integers as in the channel list |
| `POST /client/v1/favorites` | viewer | `{"add": [..], "remove": [..]}`, answers the new list |

- Only changes are sent, never a whole list, so two devices never undo each other.
- An added uid that is not a channel in the config is skipped, not an error: a device can hold a star of a channel deleted since.
  Config channel ids are never used twice, so a stored star can never come to mean another channel.
- Game channels (`GAME_UID_BASE` and up) are skipped too: their numbers are used again for other games. Clients show no star on them.
- A damaged list in `users.json` is read for the strings of digits in it, and the next change repairs it.
- The list can name channels the profile may not see or that no lineup has now. Clients show only those in the lineup, as today.
- Any role may change its own favorites, a TV linked as a viewer included.

**On a device**
- The server's list is the truth. The stored copy stays, for a start without the server, Top Shelf and Android's home row.
- The list is asked for with the channels and when the app comes back to the front.
- **First time:** the stars a device stored for an account go up as one `add`, when that account's main profile is first open there. The main profile
  gets them because nothing says which profile set them; other profiles start with none. The mark that it is done is saved only after the
  server answered, so a failed try is repeated and a done one is not. A device updated later than the others can bring back, once, a star that
  was removed meanwhile. Preventing that needs a list of removed stars kept for good, and is not worth it.
- A tap shows at once. If the server refuses or cannot be reached, the star goes back and the app says so.
- The web client gets favorites for the first time: star, Favorites filter, the same words as Apple and Android.
- **Kodi:** a channel group *Favorites*, first in the list; a provider group of that name is joined into it. The channel menu gets *Add to or remove from
  Coax favorites*, which calls the server and then `TriggerChannelGroupsUpdate`. Stars set elsewhere show up when the add-on next
  notices a change, with its notification check (below). Kodi's own favorites are left alone.

## Notifications

### What is sent

| Kind | To | Pops up | Buttons |
|---|---|---|---|
| Stream blocked, promoted, reordered; too many games (today's bell) | managers and admins | no | Undo, where there is one today |
| A recording stopped early (disk full, unreadable stream), or less than 90% of its time was saved | each profile that started it | yes | none yet |
| A recording is finished | each profile that started it | no | none yet |
| A message | everyone | yes | *Watch <channel>*, if the sender picked one |

- Recording alerts get a Play button with the recordings screens. A recording ended by hand sends nothing.
- The 90% is needed because a recording whose source died ends as `done`, like a good one. It compares the saved `duration` with `end - start`; the text rounds the planned minutes up and the saved ones down.
- A recording stores its user only. It gains `profiles`, the ids of the profiles that started it: a second start of a program that is
  already recording adds its own, once. A recording without them goes to the owner's main profile, which a later start keeps.
  One profile's alert failing does not cost the others theirs.
  A browser with a session at home without sign-in starts it as that session's profile, though the recording stays the default user's.
  Who may see and delete recordings does not change.
- **Message:** written by an admin in the web UI's bell (*Send a message*): plain text, up to 280 characters, at least one of them visible, and optionally a channel (no game channel: its
  number is another game's before the message is gone). The audit
  log records the channel, not the text. It is gone for everyone after 7 days, or when an admin deletes it. The bell's *Delete for everyone* is on messages only.
- Problem reports stay where they are, in the web UI's bell only.

### Stored

`notifications.json`, still written by `FeedHealth`. A note gains:
- `to`: `"managers"`, `"all"`, or `{"profile": id}`. A note without it is from before this and is for managers.
- `read_by` and `gone_for`: profile ids. `read: true` on an old note means read by everyone. Profile ids are unique across users; a record from
  before ids goes by its user's id.
- `popup` and `uid` (the channel it is about). Actions are not stored: they are worked out for each request.

Read, Dismiss and Clear all act for the caller's profile only. This changes the web UI: today one manager's Clear all clears it for every manager. Undo stays
one for all: a note undone by one manager reads *Undone* for the others.

When the file is loaded, an entry that is damaged (no string `id` and `kind`, no finite number `t`, or `read_by` or `gone_for` that
is not a list) is dropped, and the log says how many.

Reading, dismissing and clearing are no change for the audit log, from an app or the web bell. Undo, sending and deleting are.

The limit is kept per audience (200 for managers, 50 messages, 50 for each profile), so a bad night of stream alerts pushes out no message.

### Asked for

| Route | Role | |
|---|---|---|
| `GET /client/v1/notifications` | viewer | `{"unread": 1, "items": [...]}`, newest first, only what this request may see |
| `POST /client/v1/notifications/read` | viewer | `{"ids": [...]}` |
| `POST /client/v1/notifications/{id}/dismiss` | viewer | |
| `POST /client/v1/notifications/clear` | viewer | |
| `POST /client/v1/notifications/{id}/undo` | manager | 409 with the reason when it can no longer be undone |
| `POST /api/notifications` | admin | sends a message |
| `DELETE /api/notifications/{id}` | admin | deletes a message for everyone |

The existing `/api/notifications` routes keep their paths and answers, and act per profile through the same code.

An item: `{"id", "t", "kind", "title", "text", "popup", "read", "undone", "actions"}`. `title` and `text` are ready to show, so a client needs
to know no kind. Actions:
- `{"type": "undo", "label": "Undo"}`: the client posts to the undo route.
- `{"type": "channel", "label": "Watch ESPN", "uid": 45}`: the client opens the channel. It is left out for a profile that may not play it.
- A client ignores a type it does not know, and still shows the text.

Rules for the answer:
- The role is the request's, so a manager's TV linked as a viewer gets no stream alerts.
- Names go through `_named`, as in the bell today. A message's text is shown as the admin wrote it.
- A recording alert follows `_hidden_recording`: a profile with that channel cut does not get it, also for its own recording.
  As there, a cut counts only for a filtered request: at home without a sign-in needed, the alert is shown.
- There is no "since": note ids are not in the order notes are saved in. The whole list is small, and the client knows what it has shown.

### In an app

- Asks when it opens, when it comes back to the front, and every 30 s while it is there. Not in the background.
- **Pops up:** items with `popup` that are unread and that this device has not popped up for this viewer before. Several at once are one: the newest, and
  *and 2 more*. This includes what came while the app was closed. The device remembers the ids it showed, as long as the server still lists them.
- **On a phone, tablet or computer:** a banner at the top for 8 s, with its buttons. A tap opens the list. Closing it marks the item read.
- **On a TV with nothing playing:** the banner takes the focus and its buttons can be pressed. It stays until answered.
- **On a TV during a play:** text only for 8 s, and it takes no focus, so no press meant for the player lands on it. It stays unread, with its buttons in the list.
- **The list:** *Notifications* in Settings, with the unread count on it and on the Settings tab. Opening it marks what it shows as read.
- **Kodi:** a Kodi pop-up with the text, for `popup` items only. No list and no buttons: add-ons cannot put buttons on Kodi's pop-ups. It marks nothing read.
  The check has a thread and a transport of its own: the events thread watches for failed plays and must not wait for coax. It never holds the lock that
  channel loads take. The same check asks for the favorites and refreshes the groups only when they changed.
- The banner is read out by VoiceOver and TalkBack.

### Where recordings send from

`Recorders._finish` is the one way a recording ends. The note is sent after its lock is released, and only when the state was changed by that call.
`Recorders` is made before `app.health` is set, so it is looked up when needed. A failure to write a note is logged and never
touches the recording.

## Old and new together

`GET /client/v1/capabilities` gains `"favorites": true` and `"notifications": 30`, the seconds between checks. Without them a client keeps its stars on
the device and asks for nothing. An older app on a new server sees no change.

## Where it is built

| Part | Repo, base branch |
|---|---|
| Server, web UI bell, `docs/client-api/openapi.yaml`, README, AGENTS.md | `coax`, `main` |
| Apple (phone, tablet, Mac, TV) | `coax-clients`, `feat/apple-mvp` |
| Android (phone, tablet, TV, Fire TV) | `coax-clients`, `main` |
| Web client | `coax-clients`, `claude/web-client-5b5251` |
| Kodi | `coax-pvr`, `main` |

The server comes first. The four clients then do not depend on each other.

## Tests

- **Server:** two devices changing favorites at once; a skipped unknown and game uid; home without a sign-in; who sees each kind, by role, profile and cut; a browser signed in at home;
  read and dismiss per profile; an old `notifications.json`; the limits per audience; each way a recording ends, with little saved too; the role table and the OpenAPI contract.
- **Clients:** the first merge, once, also after a failed try, into the main profile only; two profiles on one device; a star that is refused; a pop-up shown once; no focus taken during a play; an unknown action; a server without the capability.
- **On devices:** iPhone XR, an Apple TV and an Android TV. Kodi on a computer.

## Left to the builder

Names of functions, how the message form looks in the bell, the exact words of alerts, where the banner sits in each layout.

## Limits

- At home, apps and browsers without a sign-in are one person: they share favorites and read marks, everyone sees stream alerts, and anyone can send a message.
- A backup restored on a server that has accounts brings back no favorites, as with everything else in `users.json`.
- An alert can be 30 s late.
