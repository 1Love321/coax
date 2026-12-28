"""The mail server in Settings (app/mail.py, config key mail). Nothing here reaches a real mail server: smtplib is faked."""
import json
import logging
import os
import smtplib
import ssl
import threading
import unittest
from unittest import mock

from app import auth
from app import config as configmod
from app import hub as hubmod
from app import mail
from app import report
from tests.test_auth_server import remote
from tests.test_server_api import ApiTestCase

SECRET = "Raccoon-mail-9731"
BLOCK = {"host": "smtp.example.com", "port": 587, "user": "coax-sender", "password": SECRET, "sender": "coax@example.com"}


class FakeSMTP:
    """Stands for smtplib.SMTP and SMTP_SSL: records what was asked of it."""
    log, starttls_offered, failure, contexts, quit_failure = [], True, None, [], None
    envelopes, refused = [], {}

    def __init__(self, host, port, timeout=None, context=None):
        self.ssl = context is not None
        if context is not None:
            self.contexts.append(context)
        self.log.append(("connect", type(self).__name__, host, port, timeout))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.quit()
        return False

    def quit(self):
        if self.quit_failure:
            raise self.quit_failure

    def close(self):
        pass

    def ehlo(self):
        self.log.append(("ehlo",))

    def has_extn(self, name):
        return name == "starttls" and self.starttls_offered

    def starttls(self, context=None):
        self.contexts.append(context)
        self.log.append(("starttls",))

    def login(self, user, password):
        self.log.append(("login", user))
        if self.failure:
            raise self.failure

    def send_message(self, message, from_addr=None, to_addrs=None):
        self.envelopes.append(to_addrs)
        self.log.append(("send", message["From"], message["To"], message["Subject"], message.get_content()))
        return self.refused


class FakeSMTP_SSL(FakeSMTP):
    pass


class Faked(unittest.TestCase):
    def fake(self, offered=True, failure=None):
        FakeSMTP.log, FakeSMTP.contexts = [], []
        FakeSMTP.starttls_offered, FakeSMTP.failure, FakeSMTP.quit_failure = offered, failure, None
        FakeSMTP.envelopes, FakeSMTP.refused = [], {}
        for name, cls in (("SMTP", FakeSMTP), ("SMTP_SSL", FakeSMTP_SSL)):
            patch = mock.patch.object(smtplib, name, cls)
            patch.start()
            self.addCleanup(patch.stop)
        return FakeSMTP.log

    def checked_context(self):
        self.assertEqual([(c.verify_mode, c.check_hostname) for c in FakeSMTP.contexts], [(ssl.CERT_REQUIRED, True)])


class SendTests(Faked):
    def test_port_465_is_tls_from_the_start(self):
        log = self.fake()
        mail.send(dict(BLOCK, port=465), "sam@example.com", "Hi", "Héllo")
        self.assertEqual(log[0], ("connect", "FakeSMTP_SSL", "smtp.example.com", 465, 15))
        self.assertNotIn(("starttls",), log)
        self.assertEqual(log[-1], ("send", "coax@example.com", "sam@example.com", "Hi", "Héllo\n"))
        self.checked_context()

    def test_another_port_needs_starttls(self):
        log = self.fake()
        mail.send(BLOCK, "sam@example.com", "Hi", "Hello")
        self.assertEqual([step[0] for step in log], ["connect", "ehlo", "starttls", "login", "send"])
        self.assertEqual(log[0][1], "FakeSMTP")
        self.checked_context()
        log = self.fake(offered=False)
        with self.assertRaisesRegex(mail.MailError, "^The mail server offers no encryption.$"):
            mail.send(BLOCK, "sam@example.com", "Hi", "Hello")
        self.assertEqual([step[0] for step in log], ["connect", "ehlo"])

    def test_the_envelope_has_exactly_one_recipient(self):
        self.fake()
        mail.send(BLOCK, "sam@example.com", "Hi", "Hello")
        self.assertEqual(FakeSMTP.envelopes, [["sam@example.com"]])
        FakeSMTP.refused = {"sam@example.com": (550, SECRET.encode())}
        with self.assertRaisesRegex(mail.MailError, "^The mail server refused the address to send to.$"):
            mail.send(BLOCK, "sam@example.com", "Hi", "Hello")

    def test_no_user_no_login(self):
        log = self.fake()
        mail.send(dict(BLOCK, user=""), "sam@example.com", "Hi", "Hello")
        self.assertNotIn("login", [step[0] for step in log])

    def test_a_failure_never_names_the_password(self):
        for failure in (smtplib.SMTPAuthenticationError(535, ("bad " + SECRET).encode()), smtplib.SMTPException(SECRET),
                        OSError(SECRET), ssl.SSLCertVerificationError(SECRET),
                        UnicodeEncodeError("ascii", SECRET, 0, 1, SECRET)):
            self.fake(failure=failure)
            with self.assertRaises(mail.MailError) as caught:
                mail.send(BLOCK, "sam@example.com", "Hi", "Hello")
            self.assertNotIn(SECRET, str(caught.exception))
            self.assertIsNone(caught.exception.__cause__)
            self.assertTrue(caught.exception.__suppress_context__)

    def test_a_header_with_a_line_break_is_a_mail_error(self):
        self.fake()
        with self.assertRaises(mail.MailError):
            mail.send(dict(BLOCK, sender="a@example.com\r\nBcc: b@example.com"), "sam@example.com", "Hi", "Hello")

    def test_a_bad_from_address_is_a_mail_error_and_nothing_connects(self):
        log = self.fake()
        for sender in ('"', "<", "a@", "[", "<>", "a@b.co, c@d.co", "Coax <a@b.co>", "", None):
            with self.assertRaises(mail.MailError, msg=sender):
                mail.send(dict(BLOCK, sender=sender), "sam@example.com", "Hi", "Hello")
        self.assertNotIn("send", [step[0] for step in log])

    def test_any_exception_is_a_mail_error(self):
        self.fake(failure=RuntimeError(SECRET))
        with self.assertRaisesRegex(mail.MailError, "^The mail could not be sent.$"):
            mail.send(BLOCK, "sam@example.com", "Hi", "Hello")

    def test_a_failed_goodbye_does_not_fail_a_delivered_message(self):
        for failure in (smtplib.SMTPResponseException(421, b"bye"), smtplib.SMTPServerDisconnected(), OSError()):
            log = self.fake()
            FakeSMTP.quit_failure = failure
            mail.send(BLOCK, "sam@example.com", "Hi", "Hello")
            self.assertEqual(log[-1][0], "send")

    def test_a_failed_goodbye_does_not_hide_no_encryption(self):
        self.fake(offered=False)
        FakeSMTP.quit_failure = smtplib.SMTPResponseException(421, b"bye")
        with self.assertRaisesRegex(mail.MailError, "^The mail server offers no encryption.$"):
            mail.send(BLOCK, "sam@example.com", "Hi", "Hello")

    def test_ready_needs_a_test_of_these_settings(self):
        block = dict(BLOCK, tested=mail.digest(BLOCK))
        self.assertTrue(mail.ready(block))
        for key, value in (("host", "other"), ("port", 465), ("user", "x"), ("password", "x"), ("sender", "x@y")):
            self.assertFalse(mail.ready(dict(block, **{key: value})), key)
        self.assertFalse(mail.ready(dict(block, host="", tested=mail.digest(dict(block, host="")))))


class ConfigTests(unittest.TestCase):
    def test_an_old_config_gets_the_defaults(self):
        old = configmod.default_config()
        del old["mail"]
        cfg = configmod.fill_defaults(old)
        configmod.validate(cfg)
        self.assertEqual(cfg["mail"], {"host": "", "port": 587, "user": "", "password": "", "sender": "", "tested": "",
                                       "verify_invites": False})


class ServerMailTests(ApiTestCase, Faked):
    def setUp(self):
        super().setUp()
        self.log = self.fake()

    def put(self, block, headers=None):
        return self.request("PUT", "/api/config", {"mail": block}, headers=headers)[:2]

    def stored(self):
        return self.store.get()["mail"]

    def send_test(self, to="sam@example.com"):
        return self.request("POST", "/api/mail/test", {"to": to})[:2]

    def test_a_bad_from_address_is_not_saved(self):
        self.put(BLOCK)
        for sender in ('"', "<>", "a@b.co, c@d.co", "x,sam@example.com", "a@b;c", "<svg/onload=alert(1)>@x", 5):
            status, answer = self.put({"sender": sender})
            self.assertEqual(status, 400, sender)
            self.assertIn("email address", answer["error"])
        self.assertEqual(self.stored()["sender"], BLOCK["sender"])
        self.assertEqual(self.put({"sender": " b@example.com "})[0], 200)
        self.assertEqual(self.stored()["sender"], "b@example.com")
        self.assertEqual(self.put({"sender": ""})[0], 200)   # removing it is allowed

    def test_a_stored_from_address_the_parser_chokes_on_is_a_400(self):
        self.put(BLOCK)
        self.send_test()
        self.store.update(lambda cfg: cfg["mail"].update(sender='"'))   # a hand edit or a restore
        with self.assertLogs("coax", logging.WARNING):
            self.assertEqual(self.send_test()[0], 400)
        self.assertEqual(self.stored()["tested"], "")

    def test_the_password_is_masked_and_kept(self):
        status, cfg = self.put(BLOCK)
        self.assertEqual((status, cfg["mail"]["password"]), (200, configmod.MASK))
        self.assertEqual(self.request("GET", "/api/config")[1]["mail"]["password"], configmod.MASK)
        self.put(dict(BLOCK, password=configmod.MASK))
        self.put({"host": "smtp.example.com", "junk": 1})   # no password, an unknown key
        self.assertEqual(self.stored()["password"], SECRET)
        self.assertNotIn("junk", self.stored())
        self.request("PUT", "/api/config", {"mail": None})
        self.assertEqual(self.stored()["password"], SECRET)

    def test_the_password_does_not_follow_to_another_server(self):
        for key, value in (("host", "evil.example.com"), ("port", 2525), ("user", "other")):
            for sent in ({}, {"password": configmod.MASK}):
                self.put(BLOCK)
                status, cfg = self.put(dict(sent, **{key: value}))
                self.assertEqual((status, self.stored()["password"], cfg["mail"]["password"]), (200, "", ""), (key, sent))
            self.put(BLOCK)
            self.put({key: value, "password": SECRET})   # typed again, so it is meant for the new server
            self.assertEqual(self.stored()["password"], SECRET, key)
        self.put(BLOCK)
        self.put(dict(BLOCK, password=configmod.MASK, sender="b@example.com"))   # the same server
        self.assertEqual(self.stored()["password"], SECRET)

    def test_a_signed_in_admin_is_told_their_address(self):   # the card fills To with it
        self.app.users.add("Keith", "s3cret-pass")
        self.app.users.set_email("Keith", "keith@example.com")
        cookie = {"Cookie": "%s=%s" % (auth.COOKIE, self.app.sessions.create(self.app.users.id_of("Keith")))}
        with remote():
            status, me = self.request("GET", "/client/v1/me", headers=cookie)[:2]
        self.assertEqual((status, me.get("email")), (200, "keith@example.com"))

    def test_a_manager_cannot_read_or_change_mail(self):
        self.put(BLOCK)
        before = dict(self.stored())
        self.app.users.add("Keith", "s3cret-pass")
        self.app.users.add("Sam", "other-pass", "manager")
        cookie = {"Cookie": "%s=%s" % (auth.COOKIE, self.app.sessions.create(self.app.users.id_of("Sam")))}
        with remote():
            status, cfg = self.request("GET", "/api/config", headers=cookie)[:2]
            self.assertEqual(status, 200)
            self.assertNotIn("mail", cfg)
            for block in ({"host": "evil.example.com", "password": "x"}, {"verify_invites": True}, None):
                status, answer = self.put(block, headers=cookie)
                self.assertEqual(status, 200, block)
                self.assertNotIn("mail", answer)
                self.assertEqual(self.stored(), before)

    def test_the_switch_needs_a_passed_test_and_an_edit_needs_a_new_one(self):
        self.put(BLOCK)
        status, answer = self.put({"verify_invites": True})
        self.assertEqual((status, answer), (400, {"error": "Send a test first."}))
        self.put({"tested": mail.digest(BLOCK)})   # only a test stores it
        self.assertEqual(self.stored()["tested"], "")
        self.assertEqual(self.send_test(), (200, {"ok": True}))
        self.assertEqual(self.stored()["tested"], mail.digest(BLOCK))
        self.assertEqual(self.put({"verify_invites": True})[0], 200)
        self.put(dict(BLOCK, password=configmod.MASK))   # nothing changed
        self.assertTrue(self.stored()["verify_invites"] and mail.ready(self.stored()))
        for key, value in (("host", "mx.example.com"), ("port", 465), ("user", "other"), ("password", "other-pass-1"),
                           ("sender", "b@example.com")):
            self.put(BLOCK)
            self.send_test()
            self.put({"verify_invites": True})
            self.assertEqual(self.put({key: value, "verify_invites": True})[0], 200, key)   # a whole block sent back
            self.assertEqual((self.stored()["tested"], self.stored()["verify_invites"]), ("", True), key)
        self.assertEqual(self.put({"verify_invites": False})[0], 200)   # by hand it still goes off
        self.assertFalse(self.stored()["verify_invites"])
        self.put(BLOCK)
        self.send_test()
        self.put({"verify_invites": True})
        self.assertEqual(self.put({"host": "mx.example.com", "verify_invites": False})[0], 200)   # with an edit too
        self.assertFalse(self.stored()["verify_invites"])

    def test_a_test_that_fails_clears_tested(self):
        self.put(BLOCK)
        self.send_test()
        self.fake(failure=smtplib.SMTPAuthenticationError(535, SECRET.encode()))
        with self.assertLogs("coax", logging.WARNING) as logs:
            status, answer = self.send_test()
        self.assertEqual((status, answer), (400, {"error": "The mail server refused the user name or password."}))
        self.assertEqual(self.stored()["tested"], "")
        self.assertNotIn(SECRET, "\n".join(logs.output))

    def test_a_slow_test_leaves_a_newer_ones_result_alone(self):
        for outcome in (mail.MailError("Could not connect to the mail server."), None):
            self.put(BLOCK)
            started, release, calls, got = threading.Event(), threading.Event(), [], []

            def send(cfg, *args):
                calls.append(cfg["host"])
                if len(calls) > 1:
                    return
                started.set()
                release.wait(10)
                if outcome:
                    raise outcome
            with mock.patch("app.mail.send", send), self.assertLogs("coax", logging.INFO):
                slow = threading.Thread(target=lambda: got.append(self.send_test()[0]))
                slow.start()
                self.assertTrue(started.wait(10))
                self.put({"host": "mx.example.com", "password": SECRET})
                self.assertEqual(self.send_test()[0], 200)
                release.set()
                slow.join()
            self.assertEqual(got, [400 if outcome else 200])
            self.assertTrue(mail.ready(self.stored()), outcome)

    def test_a_bad_address_or_no_server_sends_nothing(self):
        self.assertEqual(self.send_test()[0], 400)
        self.put(BLOCK)
        self.send_test()
        for to in ("", "nobody", "a@b\r\nBcc: c@d", None):
            self.assertEqual(self.send_test(to)[0], 400, to)
        self.assertEqual(self.stored()["tested"], mail.digest(BLOCK))
        self.assertEqual(len([step for step in self.log if step[0] == "send"]), 1)

    def test_the_report_scrubs_the_mail_password(self):
        short = "q7!x"   # under the log mask's length
        for password in (SECRET, short):
            self.put(dict(BLOCK, password=password))
            scrub = report.scrubber(self.store.get())
            self.assertNotIn(password, scrub("the server said %s again" % password))
        self.put(BLOCK)
        hubmod._learn_secrets(self.store.get())
        self.assertNotIn(SECRET, hubmod._redact("AUTH %s" % SECRET))


if __name__ == "__main__":
    unittest.main()
