"""Plain text mail through the mail server of Settings > Access (config key mail). Standard library only."""
import email.message
import email.utils
import hashlib
import json
import smtplib
import ssl

from app.auth import Users


class MailError(Exception):
    """Why a mail did not go, in a sentence. Never holds the password or the server's own words, which may echo it."""


def digest(cfg):
    """Of the settings a test ran with."""
    text = json.dumps([cfg.get(k) for k in ("host", "port", "user", "password", "sender")])
    return hashlib.sha256(text.encode()).hexdigest()


def ready(cfg):
    return bool(cfg.get("host") and cfg.get("sender") and cfg.get("tested") == digest(cfg))


def send(cfg, to, subject, body, timeout=15):
    """Raises MailError, whatever went wrong."""
    try:
        if not Users._check_email(cfg.get("sender")):
            raise ValueError
    except ValueError:
        raise MailError("The From address is not an email address.") from None
    server = None
    try:
        message = email.message.EmailMessage()
        message["From"], message["To"], message["Subject"] = cfg["sender"], to, subject
        message["Date"] = email.utils.localtime()
        message.set_content(body)
        context = ssl.create_default_context()   # smtplib's own default checks no certificate
        implicit = cfg["port"] == 465
        if implicit:
            server = smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=timeout, context=context)
        else:
            server = smtplib.SMTP(cfg["host"], cfg["port"], timeout=timeout)
            server.ehlo()
            if not server.has_extn("starttls"):
                raise MailError("The mail server offers no encryption.")
            server.starttls(context=context)
        if cfg.get("user"):
            server.login(cfg["user"], cfg.get("password", ""))
        if server.send_message(message, to_addrs=[to]):   # one recipient, whatever the header parser reads
            raise MailError("The mail server refused the address to send to.")
    except MailError:
        raise
    except smtplib.SMTPAuthenticationError:
        raise MailError("The mail server refused the user name or password.") from None
    except smtplib.SMTPSenderRefused:
        raise MailError("The mail server refused the From address.") from None
    except smtplib.SMTPRecipientsRefused:
        raise MailError("The mail server refused the address to send to.") from None
    except smtplib.SMTPException:   # before OSError, which it is one of
        raise MailError("The mail server did not take the message.") from None
    except ssl.SSLCertVerificationError:
        raise MailError("The mail server's certificate could not be checked.") from None
    except OSError:
        raise MailError("Could not connect to the mail server.") from None
    except ValueError:   # a line break in an address, a password outside ASCII
        raise MailError("An address or the login has a character mail cannot carry.") from None
    except Exception:  # noqa: BLE001 - the header parser raises IndexError and others
        raise MailError("The mail could not be sent.") from None
    finally:
        if server is not None:
            _close(server)


def _close(server):
    """A goodbye that fails changes nothing: the message was taken, or the reason it was not is already on its way."""
    try:
        server.quit()
    except Exception:  # noqa: BLE001
        server.close()
