# Invite Links Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An admin makes a one-use invite link on the Users page; the person accepts on their phone with a name and
password and lands on a welcome page listing every way to watch. Email verification is an option that starts off.

**Architecture:** Invites are rows in a new `invites.json`, handled by a small `app/invites.py` beside `auth.Users`.
Accepting goes through `Users.add`, so the new account is an ordinary one. Two open static pages (`invite.html`,
`welcome.html`) talk to a handful of new routes in `app/server.py`. Mail is one standard-library module,
`app/mail.py`, used only when the owner filled in Settings > Access > Mail server.

**Tech Stack:** Python standard library only (`secrets`, `hashlib`, `smtplib`, `ssl`), the existing vanilla JS web
UI, `unittest`, the repo's JS page tests (Node, the fake DOM in `tests/test_users_page.py`).

**Spec:** `docs/superpowers/specs/2026-12-27-invite-links-design.md`. Read it first; it is the authority.

## Global Constraints

- Python standard library only. No new dependency, no new process.
- Run tests with `/Users/hermes/src/coax/.venv/bin/python -m unittest tests.<module> -v`. Never the whole suite
  inside a task (it takes about 19 minutes); the controller runs it once at the end.
- Never start a server on port 7780, never touch `/opt`, the production server or any provider. Scratch data
  folders only.
- One fix per commit. American English, no em dashes, no time estimates in code comments, docs or messages.
- The invite code is `secrets.token_urlsafe(32)`; only its SHA-256 hex is stored. One use, 7 days
  (`INVITE_DAYS = 7`), at most 50 waiting (`MAX_INVITES = 50`).
- Email code: six digits, 10 minutes, 5 tries, at most 3 sends an hour per invite, in memory.
- The mail password never appears in a log line, a problem report, a response body or a test's printed output.
- Server validation ignores unknown fields rather than rejecting a save (CLAUDE.md lesson 45).
- Engine log wording is an API: grep `PROBLEMS` in `app/` before adding a log line with words such as "error".
- UI text follows the Users page's existing tone. Every page works at 390 px wide.
- The public README never mentions the `/tv` page.

## Review Focus

- A code used twice at the same moment from two phones: one account, the second answer is 404.
- A taken name or a too-short password at accept: 400, and the same link still works afterwards.
- A manager saving config with a `mail` block: ignored, and a manager's config read holds no `mail.password`.
- An invite whose maker was demoted, blocked or deleted between making and accepting: 404 at accept.
- At home with Require sign-in at home off, the welcome page's code box links the TV to the signed-in person,
  not the default user, and `link.html` keeps its old behavior.

---

### Task 1: The invite store

**Files:**
- Create: `app/invites.py`
- Test: `tests/test_invites.py`

**Interfaces:**
- Produces:
  - `INVITE_DAYS = 7`, `MAX_INVITES = 50`
  - `class Invites(data_dir)`, file `<data_dir>/invites.json`, mode 0600, saved with `auth._save`, read with
    `auth._load`, one `threading.Lock`.
  - `make(made_by, name_hint="", email="", role="viewer", grants=None, now=None) -> (row, code)`; `row` is the
    public form `{id, name_hint, email, role, grants, made_by, created, expires}`. Raises `ValueError("There are
    already 50 invites waiting. Revoke one first.")` at the limit, and for a role outside `auth.ROLES`, a
    `name_hint` over 64 characters, or an email that fails the check in `auth.Users.set_email`.
  - `list(now=None) -> [row]`, oldest first, expired ones dropped (and saved away).
  - `look(code, now=None) -> row | None`
  - `take(code, use, now=None)`: under the lock, finds the row (None when missing), deletes it and saves, then
    returns `use(row)`. When `use` raises `ValueError`, the row is put back and saved, and the error re-raised.
  - `revoke(invite_id) -> bool`
  - `recode(invite_id, send) -> row`: makes a new code, calls `send(row, code)`, and stores the new key only
    when `send` returned without raising. `id` and `expires` stay. `ValueError` for an unknown id.
  - `drop_maker(user_id) -> int`, `drop_lineup(lineup_id)` (removes the id from every row's `grants.lineups`
    list; a row whose list becomes empty keeps an empty list).
- Consumes: `auth._save`, `auth._load`, `auth.ROLES`.

- [ ] **Step 1: Write the failing tests** in `tests/test_invites.py` (class `InvitesTest`, a temp dir per test):

```python
def test_a_code_works_once(self):
    row, code = self.inv.make("u_1", name_hint="Sam", role="viewer", grants={"lineups": "all"})
    self.assertEqual(self.inv.look(code)["id"], row["id"])
    self.assertEqual(self.inv.take(code, lambda r: r["role"]), "viewer")
    self.assertIsNone(self.inv.look(code))
    self.assertIsNone(self.inv.take(code, lambda r: 1))

def test_the_file_never_holds_the_code(self):
    _, code = self.inv.make("u_1")
    text = open(os.path.join(self.dir, "invites.json")).read()
    self.assertNotIn(code, text)
    self.assertEqual(os.stat(os.path.join(self.dir, "invites.json")).st_mode & 0o777, 0o600)

def test_it_ends_after_seven_days(self):
    _, code = self.inv.make("u_1", now=1000)
    self.assertIsNotNone(self.inv.look(code, now=1000 + 7 * 86400 - 1))
    self.assertIsNone(self.inv.look(code, now=1000 + 7 * 86400))
    self.assertEqual(self.inv.list(now=1000 + 7 * 86400), [])

def test_a_refused_use_keeps_the_invite(self):
    _, code = self.inv.make("u_1")
    def taken(row): raise ValueError("There is already an account named Sam.")
    with self.assertRaises(ValueError): self.inv.take(code, taken)
    self.assertIsNotNone(self.inv.look(code))

def test_the_fifty_first_is_refused(self):
    for _ in range(50): self.inv.make("u_1")
    with self.assertRaises(ValueError): self.inv.make("u_1")

def test_two_takes_at_once_use_it_once(self):   # 8 threads, a Barrier, results collected
    ...assert exactly one non-None result

def test_a_new_code_replaces_the_old_only_when_sent(self):
    row, old = self.inv.make("u_1", email="sam@example.com")
    def fails(r, c): raise OSError("no route")
    with self.assertRaises(OSError): self.inv.recode(row["id"], fails)
    self.assertIsNotNone(self.inv.look(old))
    got = []
    self.inv.recode(row["id"], lambda r, c: got.append(c))
    self.assertIsNone(self.inv.look(old))
    self.assertEqual(self.inv.look(got[0])["id"], row["id"])

def test_invites_end_with_their_maker_and_lose_a_deleted_lineup(self):
    _, a = self.inv.make("u_1", grants={"lineups": ["l1", "l2"]}); _, b = self.inv.make("u_2")
    self.inv.drop_lineup("l1")
    self.assertEqual(self.inv.look(a)["grants"]["lineups"], ["l2"])
    self.assertEqual(self.inv.drop_maker("u_1"), 1)
    self.assertIsNone(self.inv.look(a)); self.assertIsNotNone(self.inv.look(b))
```

- [ ] **Step 2: Run** `python -m unittest tests.test_invites -v`. Expected: import error for `app.invites`.
- [ ] **Step 3: Implement `app/invites.py`** to the interface above. `grants` is stored as given (Task 2 cleans it
  with `Users._clean_grants` before calling `make`).
- [ ] **Step 4: Run** the module. Expected: all pass.
- [ ] **Step 5: Commit** `Invites: a one-use, seven-day invite store`.

### Task 2: Admin routes, and invites that end with their maker

**Files:**
- Modify: `app/server.py` (the `App` constructor near line 306, the route table near 1426, `h_users_*` near 2309,
  the three `drop_lineup` call sites at 374, 7665, 8070, `_sign_out` callers for delete, block and role)
- Test: `tests/test_invites_server.py` (base it on `tests/test_users_server.py`: `ApiTestCase`, `remote`)

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - `self.invites = invitesmod.Invites(store.data_dir)` on the app.
  - `GET /api/invites` (admin) -> `{"invites": [row]}`.
  - `POST /api/invites` (admin) `{name_hint, email, role, grants}` -> `{"invite": row, "link": str, "home_only":
    bool, "invites": [row]}`. `grants` goes through `self.app.users._clean_grants` (unknown lineup ids dropped as
    `h_users_update` does). `made_by` is `self.account["id"]`, or the default user's id when `self.trusted`.
    Refused 400 when `self.app.users.none_made()` or no admin account exists: "Make an admin account first."
  - `DELETE /api/invites/([0-9a-f]{12})` (admin) -> `{"invites": [row]}`, 404 for an unknown id.
  - `_invite_base() -> (base, home_only)`: the tunnel's public address when `self.server.tunnel` reports it
    connected (read `Tunnel.status()` in `app/tunnel.py` for the field), else `server.base_url` from config with
    `home_only=True`. `link = base + "/invite.html?code=" + code`.
  - `_invite_maker_ok(row) -> bool`: the maker is the default user, or an existing, unblocked admin.
  - Wherever a user is deleted, blocked, or its role changed to below admin: `self.app.invites.drop_maker(id)`.
    Wherever `users.drop_lineup(lineup_id)` is called: `invites.drop_lineup(lineup_id)` beside it.
  - `tests/test_roles.py` MATRIX gains the three routes as admin-only.

- [ ] **Step 1: Write failing tests:** an admin makes an invite and the answer's link ends with
  `/invite.html?code=` plus a code that `app.invites.look` knows; `GET` never contains the code; a manager and a
  viewer get 403 on all three routes; a second admin's invite is gone after `DELETE /api/users/<that admin>`, after
  blocking them, and after `PUT .../role` to manager; an invite for lineup `l1` holds no `l1` after that lineup is
  deleted through the API; `POST` with no accounts answers 400.
- [ ] **Step 2: Run** `python -m unittest tests.test_invites_server -v`. Expected: 404s.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests.test_invites_server tests.test_roles tests.test_users_server`. Expected: pass.
- [ ] **Step 5: Commit** `Invites: an admin makes, lists and revokes them`.

### Task 3: Accepting an invite

**Files:**
- Create: `app/web/invite.html`, `app/web/invite.js`
- Modify: `app/server.py` (`OPEN_PATHS` at 76, the route table, `_serve_static` at 2187, the sign-in handler
  near 2278 for how the session cookie is set at 1948), `app/auth.py` only if `Users.add` needs the grants
- Test: `tests/test_invites_server.py`, `tests/test_invite_page.py` (the fake DOM pattern of
  `tests/test_users_page.py`)

**Interfaces:**
- Consumes: Tasks 1 and 2; `Users.add(name, password, role)`, `Users.update(key, grants=...)`,
  `Users.set_email`, `Sessions.create(user_id)`, `app.fails.attempt(ip)` / `refund(ip)`.
- Produces:
  - `OPEN_PATHS` gains `/invite.html`, `/invite.js`, `/api/invite/look`, `/api/invite/accept`,
    `/api/invite/code`.
  - `POST /api/invite/look` `{code}` (open) -> `{name_hint, verify: false, email_hint: ""}`; 404 "This invite has
    ended or was already used." for an unknown code or a maker that fails `_invite_maker_ok` (that row is
    deleted). Calls `fails.attempt` first (429 when blocked) and `refund` on a good code.
  - `POST /api/invite/accept` `{code, name, password}` (open) -> `{"next": "/welcome.html"}` with the same
    `Set-Cookie` the password sign-in sends. Inside `invites.take(code, use)`: `use(row)` checks the maker, then
    `users.add(name, password, row["role"])`, `users.update(id, grants=row["grants"])`, the email when the row
    has one, and returns the new id. A `ValueError` from the name or password becomes a 400 with its message,
    and the invite stays. Audited as its own event (add both paths to `AUTH_EVENTS`); the code and password are
    never logged.
  - `_serve_static` sends `Referrer-Policy: no-referrer` for `/invite.html`.
  - `invite.html`: one form, phone first, `name` (`autocomplete="username"`, filled from `name_hint`),
    `password` (`type="password" autocomplete="new-password"`), an Accept button, an error line. `invite.js`
    reads `code` from the query, calls `history.replaceState(null, "", "/invite.html")`, calls `look`, and on
    Accept posts and goes to `next`. An ended invite shows the 404's message and no form.

- [ ] **Step 1: Write failing server tests** (from `remote` addresses, so nothing rides on home trust):

```python
def test_accepting_makes_an_ordinary_account_and_signs_in(self):
    link = self.invite(role="recorder", grants={"lineups": [self.lineup]})   # helper: POST as admin, return code
    status, data, headers = self.request("POST", "/api/invite/accept",
                                         {"code": link, "name": "Mia", "password": "a-long-pass"}, remote())
    self.assertEqual((status, data), (200, {"next": "/welcome.html"}))
    self.assertIn(auth.COOKIE + "=", headers["Set-Cookie"])
    mia = self.app.users.get("Mia")
    self.assertEqual((mia["role"], mia["grants"]["lineups"]), ("recorder", [self.lineup]))
    self.assertEqual(self.app.users.check("Mia", "a-long-pass"), "Mia")
    self.assertEqual(self.request("POST", "/api/invite/look", {"code": link}, remote())[0], 404)

def test_a_taken_name_or_a_short_password_keeps_the_invite(self): ...   # 400 twice, then 200 with good values
def test_a_wrong_code_counts_as_a_failed_sign_in(self): ...            # 10 wrong looks, the 11th is 429
def test_an_invite_of_a_demoted_admin_is_refused(self): ...            # 404 at look and at accept
def test_the_page_is_open_away_from_home_and_sends_no_referrer(self): ...
def test_two_accepts_at_once_make_one_account(self): ...               # threads; one 200, the rest 404
```

- [ ] **Step 2: Write the failing page test:** with a fake `fetch`, the page fills the name from `name_hint`,
  removes the code from the address, posts `{code, name, password}` and sets `location` to `next`; a 404 from
  `look` hides the form and shows the message; a 400 from accept shows its message and keeps the form.
- [ ] **Step 3: Run both modules.** Expected: failures.
- [ ] **Step 4: Implement.**
- [ ] **Step 5: Run** `tests.test_invites_server tests.test_invite_page tests.test_auth_server`. Expected: pass.
- [ ] **Step 6: Commit** `Invites: accept with a name and a password`.

### Task 4: The welcome page

**Files:**
- Create: `app/web/welcome.html`, `app/web/welcome.js`, `app/web/applinks.js`
- Modify: `app/server.py` (route table near 1444, `h_client_link_approve` at 3196, `h_users_app_new` at 2309)
- Test: `tests/test_welcome_server.py`, `tests/test_welcome_page.py`

**Interfaces:**
- Produces:
  - `_cookie_account()`: the account of the request's session cookie when it exists, is not blocked and is not
    the default user, else None. Works whatever `self.trusted` says.
  - `GET /api/welcome` ("viewer") -> `{name, address, web_player: bool, xtream_user}`: `name` and `xtream_user`
    from `_cookie_account()` (401 "Sign in first." when there is none and the request has no account),
    `address` the origin the request came to (scheme and host as the server already computes them for the
    tunnel and for home), `web_player` whether `<data>/tv/index.html` is a file.
  - `POST /client/v1/me/app-password` and `DELETE` ("viewer"): `Users.new_app_password` /
    `revoke_app_password` for `_cookie_account()` first, else `self.account`; 403 for a device whose role is
    below its account's (a limited TV must not mint one). Answer `{"password": str}` / `{}`.
  - `h_client_link_approve`: when the body has `"own": true` and `_cookie_account()` is not None, the link goes
    to that account's main profile through the non-trusted branch, whatever `self.trusted` says. Without `own`
    nothing changes.
  - `applinks.js`: `export const APPLE_APP_URL = "https://testflight.apple.com/join/HgF397SK"; export const
    ANDROID_APP_URL = ""; export const KODI_ADDON_URL = "";` with a comment that an empty one hides its
    section. The APK has no public address yet, and the Kodi add-on cannot sign in by code yet.
  - `welcome.html` / `welcome.js`: the address with Copy, the sections of the spec's table in its order, each
    hidden by its rule, one code box posting `{user_code, own: true}` to `/client/v1/link/approve`, and **Make an
    app password** showing the password once. Signed-out: goes to `/login.html`.
  - `docs/client-api/openapi.yaml`: the two `me/app-password` operations and the `own` field.

- [ ] **Step 1: Write failing server tests:** an account makes and revokes its own app password and
  `users.check_app` accepts it; a viewer-capped TV of an admin gets 403; **at home with sign-in off**, a browser
  holding Mia's cookie posts `{user_code, own: true}` and the linked device's `user` is Mia's id, while the same
  post without `own` links it to the default user; `GET /api/welcome` there names Mia; `web_player` follows the
  presence of `tv/index.html` in the scratch data folder.
- [ ] **Step 2: Write the failing page test:** with all three constants empty (the page takes them as a parameter, so the test can) and `web_player: false` only the
  IPTV section and the code box show; with `APPLE_APP_URL` set its section shows with that link; the code box
  posts `own: true`; the app password shows once.
- [ ] **Step 3: Run.** Expected: failures.
- [ ] **Step 4: Implement.**
- [ ] **Step 5: Run** `tests.test_welcome_server tests.test_welcome_page tests.test_link tests.test_roles
  tests.test_client_api`. Expected: pass.
- [ ] **Step 6: Commit** `Invites: a welcome page with every way to watch`.

### Task 5: Invite on the Users page

**Files:**
- Modify: `app/web/pages/users.js`, `app/web/app.css` (only if a new class is needed)
- Test: `tests/test_users_page.py`

**Interfaces:**
- Consumes: Task 2's routes.
- Produces: an **Invite** button beside Add user; a dialog with name, email, role and the page's existing
  lineup and channel picker (reuse the grants editor of a user card, do not copy it); after Create, the link in
  a read-only field with **Copy** and, when `navigator.share` exists, **Share**; the note "This link only works
  on your home network. Connect a tunnel in Settings > Access to invite someone away from home." when
  `home_only`; a **Waiting invites** list (name hint or "No name", role, who made it, when it ends) with
  **Revoke**, updated in place.

- [ ] **Step 1: Write failing page tests:** Create posts `{name_hint, email, role, grants}` with the picker's
  values and shows the returned link; the home-only note follows `home_only`; Revoke sends `DELETE` and the row
  leaves the list; the list is not rebuilt when a poll returns the same rows; a manager's page has no Invite
  button.
- [ ] **Step 2: Run** `python -m unittest tests.test_users_page -v`. Expected: the new tests fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the module. Expected: pass.
- [ ] **Step 5: Commit** `Users page: make an invite, see and revoke the waiting ones`.

### Task 6: A mail server in Settings

**Files:**
- Create: `app/mail.py`
- Modify: `app/config.py` (defaults: `mail: {host: "", port: 587, user: "", password: "", sender: "", tested:
  "", verify_invites: false}`), `app/server.py` (`ADMIN_SETTINGS` at 786, `_keep_for_admin` at 4071, the config
  masking and `_learn_secrets` near 4181, a new route), `app/report.py` only if the scrubber does not already
  take every learned secret, `app/web/pages/settings.js` (the Access tab)
- Test: `tests/test_mail.py`, `tests/test_settings_page.py` if it exists, else the Settings tests beside it

**Interfaces:**
- Produces:
  - `mail.send(cfg, to, subject, body, timeout=15)`: port 465 uses `smtplib.SMTP_SSL`; any other port
    `smtplib.SMTP` then `starttls()`, raising `mail.MailError("The mail server offers no encryption.")` when the
    server does not offer it. Logs in when `user` is set. Plain text, UTF-8, `From: sender`. Every failure is a
    `mail.MailError` with a short message that never holds the password.
  - `mail.digest(cfg) -> str`: SHA-256 hex of host, port, user, password and sender.
  - `mail.ready(cfg) -> bool`: host and sender set and `tested == digest(cfg)`.
  - `POST /api/mail/test` (admin) `{to}` -> `{"ok": true}` and stores `mail.tested = digest`; a failure is a 400
    with the `MailError` message and clears `tested`.
  - `mail` is admin-only: in `ADMIN_SETTINGS`, kept from a manager's save by `_keep_for_admin`, its `password`
    masked in every config read and unmasked on save the way a provider login is, and learned as a secret.
    `verify_invites: true` is refused (400 "Send a test first.") unless `mail.ready`. Any change to host, port,
    user, password or sender clears `tested` and `verify_invites`.
  - Settings > Access: a **Mail server** block (Host, Port, User name, Password, From address), **Send a test**
    with a To field filled with the admin's own email when there is one, and the **Verify email on invites**
    switch, disabled with the reason until a test has passed.

- [ ] **Step 1: Write failing tests** with a fake SMTP server in the test (a `socketserver.TCPServer` thread
  speaking just enough SMTP: greeting, EHLO with or without STARTTLS, AUTH, MAIL, RCPT, DATA, QUIT; a self-signed
  certificate made by the test is not required: test STARTTLS refusal with a server that does not offer it, and
  the happy path by patching `smtplib.SMTP` / `SMTP_SSL` with a recording fake):

```python
def test_port_465_is_tls_from_the_start(self): ...        # SMTP_SSL used, SMTP not
def test_another_port_needs_starttls(self): ...           # fake without STARTTLS -> MailError, nothing sent
def test_a_failure_never_names_the_password(self): ...    # str(error) and the captured log lack it
def test_a_manager_cannot_read_or_change_mail(self): ...  # GET /api/config as manager: no mail.password;
                                                          # PUT with mail.host changed: stored host unchanged
def test_the_switch_needs_a_passed_test_and_an_edit_resets_it(self): ...
def test_the_report_scrubs_the_mail_password(self): ...
```

- [ ] **Step 2: Run** `python -m unittest tests.test_mail -v`. Expected: failures.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests.test_mail tests.test_roles tests.test_access` and the config and report modules the
  change touched. Expected: pass.
- [ ] **Step 5: Commit** `Settings: a mail server, admin only, with a test`.

### Task 7: Email verification and mailing the link

**Files:**
- Modify: `app/invites.py` (the in-memory codes), `app/server.py` (the invite routes), `app/web/invite.js`,
  `app/web/invite.html`, `app/web/pages/users.js`
- Test: `tests/test_invites.py`, `tests/test_invites_server.py`, `tests/test_invite_page.py`,
  `tests/test_users_page.py`

**Interfaces:**
- Consumes: Tasks 1 to 6.
- Produces:
  - `Invites.email_code(invite_id, now=None) -> str`: a new six-digit code good for 600 s, replacing the last
    one; `ValueError("Too many codes were sent. Try again in an hour.")` after 3 in an hour.
  - `Invites.check_email_code(invite_id, code, now=None) -> bool`: 5 tries per issued code, then that code is
    dead. Compared with `hmac.compare_digest`.
  - A row "needs a code" when it has an `email` and `mail.verify_invites` is on and `mail.ready`.
  - `POST /api/invites`: `email` required while `verify_invites` is on (400 "Add their email address: email
    verification is on.").
  - `POST /api/invite/look`: `verify` true and `email_hint` (first character, `***`, `@domain`) for such a row.
  - `POST /api/invite/code` `{code}` (open): mails the six digits to the row's address; `{}`; 400 with the
    `MailError` message; counts with `fails` like `look`.
  - `POST /api/invite/accept`: for such a row `email_code` is checked before anything else; a wrong one is 403
    "That code is wrong." and counts with `fails`; the invite stays.
  - `POST /api/invites/([0-9a-f]{12})/email` (admin): `invites.recode(id, send)` where `send` mails the new
    link; 400 when mail is not ready or the row has no address. Add it to the `tests/test_roles.py` MATRIX.
  - `invite.js`: when `verify`, a "Send code to k***@example.com" button and a code field before Accept.
  - Users page: **Email it** in the link dialog and on a waiting row, only when the page's settings say mail is
    ready; the dialog's email field is required while verification is on.
  - Mail text, plain: subject "Your coax invite" / "Your coax code"; body one sentence and the link or the code.

- [ ] **Step 1: Write failing tests:** three codes in an hour then a refusal; the sixth try on one code fails
  even with the right digits; a code ends after 600 s; with verification on, accept without `email_code` is 403
  and keeps the invite, with it is 200; an invite made before the switch (no email) accepts without a code;
  `email` posts mail to the row's address, the old link answers 404 and the mailed one works; a failed send
  keeps the old link; the page shows the masked address and sends the code with accept.
- [ ] **Step 2: Run** the four modules. Expected: the new tests fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the four modules plus `tests.test_roles`. Expected: pass.
- [ ] **Step 5: Commit** `Invites: optional email verification, and mailing the link`.

### Task 8: Docs and the rendered check

**Files:**
- Modify: `README.md` (the Users section and the Settings table: invites, the welcome page without naming the
  `/tv` page, the mail server, email verification), `AGENTS.md` (the new files, routes and `invites.json`),
  `CLAUDE.md` section 8 (what was and was not tested), `docs/client-api/openapi.yaml` if Task 4 left anything out
- Test: none new

- [ ] **Step 1: Write the docs.** Plain English, no versioning language, no list of fixes.
- [ ] **Step 2: Render.** Start the real server on a free port with a scratch data folder
  (`nice lockf -k /tmp/coax-build.lock <command>`), make an admin, an invite, accept it in Playwright's cached
  Chromium at 390x844 and 1280x900, and screenshot: the Invite dialog, the waiting list, `invite.html`,
  `welcome.html` (once with a scratch `tv/index.html`, once without), Settings > Access > Mail server. Read every
  screenshot for overflow. Stop the server by its PID.
- [ ] **Step 3: Run** `python -m compileall -q app` and the eight test modules this plan touched.
- [ ] **Step 4: Commit** `Docs: invite links, the welcome page and the mail server`.
