# Invite links: design

Project 2 of the users work (`2026-12-26-users-design.md`). Project 1 (users, profiles, grants, the Users page)
is merged and deployed. Lines marked (yours) are the maintainer's decisions; (call) marks a choice made here that
he has not confirmed.

## Intent

The owner shares coax with family and friends. Today he has to make each account by hand and pass a password
along. He wants to make a link on the Users page, send it, and have the person accept on their phone and be
watching right away. The person picks their own password; the owner never handles it.

## Goals

- The owner makes an invite on the Users page, picking the role and what the person may watch (yours).
- The person accepts on their phone, with a name and a password (yours, after weighing a passwordless accept).
- After accepting they land on a page that lists every way to watch, with the steps to link each app (yours).
- The page offers the web player and the apps: for now a TestFlight link and a direct APK, later the App Store
  and Play listings. The apps are for anyone on any coax server, so the links are part of coax (yours).
- Email verification is an option, off by default (yours).

## Non-goals

- Anyone signing themselves up without an invite.
- An invite that works more than once.
- Accounts without a password, sign-in links, passkeys and sign-in through Apple, Google or Plex. A lost
  password is reset by the owner on the Users page, as today.
- SMS, or any hosted mail service. Mail goes through a mail server the owner sets up, only when he turns
  verification or emailing on.
- Handing the phone app a token straight from the page (a deep link). Apps link by code.
- Shipping the web player. coax still serves `/tv` only when the owner installed it.

## Anti-goals

- A link that still works after it was used, revoked or expired.
- An invite that gives more than its maker has.
- The public README advertising the `/tv` page (it stays in the private clients repo's docs). The welcome page
  showing a button to it when it is installed is fine.
- A mail password in a log, a problem report or a chat.

## Approaches

1. **A password at accept (picked, yours).** Name and password on the accept page. The password field is marked
   as a new password, so a phone offers to make and save a strong one. The account is an ordinary account:
   nothing else in coax changes for it.
2. **Email verification (picked, as an option that starts off).** The owner types the person's address into the
   invite; on accept coax mails that address a six-digit code and the person types it. Stops a forwarded or
   leaked link. Costs mail settings, a deliberate exception to the no-knobs rule (yours).
3. **No password, the link alone (rejected).** coax drops a user without a password today, backups refuse one,
   an admin without one cannot count as somebody who can sign in, and a lost phone needs the owner each time.
4. **Passkeys, or sign-in through Apple, Google or Plex (rejected).** A passkey needs HTTPS on a fixed address
   and a signature check the standard library does not have; the others need an app registration per server.

App links: built into coax as two constants (picked, yours), not a links file from the clients repo and not
Settings fields.

## Design

### Storage: `invites.json`

In the data folder, 0600, written like `users.json`. Keyed by the SHA-256 hex of the code; the code itself is
never stored.

```
{id: 12 random hex (kept when the code is replaced), made_by: user id, created, expires,
 name_hint, email, role, grants}
```

- The code is `secrets.token_urlsafe(32)`. One use, 7 days. At most 50 waiting; the 51st is refused.
- Expired rows are dropped at load and at each write. A used or revoked row is deleted.
- Not in backups (call): a restore must not bring back a link that was revoked.
- An invite dies with its maker: when `made_by` is deleted, blocked or no longer an admin, its rows are deleted,
  and accept checks the maker again. At home without a sign-in `made_by` is the default user's id, which never
  ends an invite.
- A deleted lineup is taken out of waiting invites' grants, like `drop_lineup` does for users.
- An invite can be made only once an admin account exists (the first account is never invited).

### Making an invite (admin)

- `GET /api/invites`: the waiting ones, `{id, name_hint, email, role, made_by, expires}`. Never the code.
- `POST /api/invites` `{name_hint, email, role, grants}`: answers the row plus `link`, shown once.
  `role` is viewer, recorder, manager or admin; `grants` is validated like a user's. `email` is required while
  verification is on.
- `DELETE /api/invites/<id>`: revoke.
- `POST /api/invites/<id>/email` (only with mail set up): mails the link to the row's address. Because the code
  is not stored, this makes a fresh code for the row and the old link stops working (call). The expiry stays.
  The new code is saved only after the mail server took the message.

The link is the tunnel's address when a tunnel is connected, else the Base URL, plus `/invite.html?code=...`.

Users page: an **Invite** button opening a dialog (name, email, role, the same lineup and channel picker a user
has); then the link with Copy, Share (the phone's share sheet where the browser has one) and, with mail set up,
Email it. With no tunnel connected the dialog says the link only works on the home network. A **Waiting
invites** list with who made each, when it ends, and Revoke.

### Accepting

`/invite.html` is an open page, phone first, with `Referrer-Policy: no-referrer` (new: static pages send none
today); it reads the code and takes it out of the address bar. The page, its script and the three routes below
join the open lists in `server.py`, so a signed-out phone is not sent to the sign-in page.

- `POST /api/invite/look` `{code}`: `{name_hint, verify: bool, email_hint}` (`email_hint` masked,
  `k***@example.com`), or 404.
- `POST /api/invite/code` `{code}` (verification on): mails the six-digit code to the invite's address. Good for
  10 minutes, 5 tries, at most 3 sends an hour per invite; kept in memory.
- `POST /api/invite/accept` `{code, name, password, email_code}`: makes the user through the same path as the
  Users page's Add (the name and password checked the same way, one main profile, the invite's role and grants,
  the invite's email), deletes the row, signs this browser in with the ordinary session cookie and answers
  `{next: "/welcome.html"}`. A taken name or a refused password is a 400 that keeps the invite. The password
  field is `autocomplete="new-password"` and the name field `autocomplete="username"`.
- Every wrong code counts with the failed sign-ins of that address (`app.fails`), the email code too.
- Accept runs under one lock, so two phones opening one link make one user. The invite row is deleted before
  the user is written: a crash between the two loses the invite, never uses it twice.
- Verification applies to a row that has an address: while the switch is on a
  new invite needs one, and invites made before it was turned on keep working without a code.

### At home

With Require sign-in at home off, coax ignores the session cookie on the home network and treats the browser as
the default user, so the welcome page's actions would land on the wrong account. The welcome page's own calls
(the code box and the app password) therefore act for the account whose session cookie the browser
holds, at home too (call). Nothing else about home changes.

### The welcome page: `/welcome.html`

For any signed-in account; the accept sends people there. It shows the server address to type into an app (the
address the page was opened at), with Copy, then a section per way to watch:

| Way | Shown | Steps on the page |
| --- | --- | --- |
| Watch here | only when `<data>/tv/index.html` exists | a button to `/tv/` |
| iPhone, iPad, Apple TV | when `APPLE_APP_URL` is set | install from TestFlight (`APPLE_APP_URL`), open, enter the server address, sign in with the name and password, or choose the code sign-in and type the code below |
| Android phone, tablet, Android TV, Fire TV | when `ANDROID_APP_URL` is set | download the APK (`ANDROID_APP_URL`), the same steps |
| Kodi | when `KODI_ADDON_URL` is set; empty for now, since the add-on is not on `/client/v1` yet | install the add-on, enter the address, type the code below |
| IPTV apps (TiviMate and the like) | always | the Xtream Codes login: address, user name, and **Make an app password** |
| A TV showing a code | always | the box below |

- One code box for all of them, calling the existing `POST /client/v1/link/approve` with no role, so the device
  gets the account's own role as `link.html` does today.
- **Make an app password**: `POST /client/v1/me/app-password` and `DELETE`, an account for itself, showing the
  password once. Today only an admin can make one.
- `APPLE_APP_URL`, `ANDROID_APP_URL` and `KODI_ADDON_URL` are constants in one place in the web code. The
  maintainer supplies the addresses; a section whose constant is empty is left out.

### Email (optional)

Settings > Access gets a **Mail server** block: host, port, user name, password, From address, and **Send a test**
with a field for where to send it (filled with the signed-in admin's address when there is one). Port 465 is TLS from the start, anything else STARTTLS and refused when
the server offers none (call: no security selector). Stored in config as `mail`; the password is masked like a
provider login in logs and the problem report, and never sent back to the page. `mail` is an admin-only setting:
it joins `ADMIN_SETTINGS`, the masking and unmasking of a config save and `_learn_secrets`, so a manager's
config save can neither read nor change it.

**Verify email on invites** is a switch, off by default, that cannot be turned on until a test has passed. A
passed test is stored as a digest of the settings it ran with, so any edit asks for a new test.
`app/mail.py`: `smtplib` from the standard library, a 15 s limit, plain text mail, one function `send(to,
subject, body)`.

## Left to the builder

- The pages' markup and wording, within the project's writing rules.
- Whether invites live in `app/auth.py` beside `Links` or in a small module of their own.
- The exact masking of `email_hint`.

## Testing

- Unit tests: one use, expiry, revoke, the 50 limit, a taken name keeping the invite, two accepts at once, wrong
  codes counted, role and grants carried over, a refused password keeping the invite, the new account signing in by
  name and password, invites ending with their maker, an account's own app password.
- Email against a fake SMTP server in the test (standard library): the code mail, 5 tries, 3 sends, the test
  mail, STARTTLS refused when missing, the password absent from logs and the report.
- The Users page dialog, the accept page and the welcome page in jsdom, then rendered in headless Chromium at
  phone and desktop width against a server with scratch data, screenshots read.
- Not planned: a real mail provider, a real phone, the installed apps typing a code from this page.

## Open

- The TestFlight link is `https://testflight.apple.com/join/HgF397SK` (yours). The APK has no public address
  yet: the clients repo is private and its APK is only built, not published, so the Android section stays hidden
  until it has one.
- The Apple app's code sign-in was not checked here (the Android app's client has it). Every app can sign in
  with the name and password either way.
