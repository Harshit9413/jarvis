"""Email tool: write to a named contact, and send only after the human says yes.

`to` is a contact NAME from jarvis.json, never an address, so the AI can't mail strangers.
With JARVIS_SMTP_HOST set we send over SMTP (STARTTLS). Gmail needs an app password (2-Step
Verification on) or OAuth, and Microsoft 365 admins often switch SMTP AUTH off, so a login
failure is common. Without a host we only open a pre-filled Gmail draft; the human presses Send.
"""
import smtplib
import ssl
import unicodedata
from email.message import EmailMessage
from urllib.parse import quote, urlencode

import config
from tools import browser_tools, confirm

MAX_SUBJECT, MAX_BODY = 200, 5000
# Gmail documents no limit; ~2000 characters is the size that works with any browser and server.
MAX_URL = 2000


def _hidden_characters(text: str) -> bool:
    """Control characters (terminal escape codes, NUL) and invisible formatting (right-to-left overrides, zero-width
    marks) could disguise what the human is asked to approve. Newlines and tabs are fine in a body."""
    return any((unicodedata.category(c) == "Cc" and c not in "\n\t") or unicodedata.category(c) == "Cf" for c in text)


def _open_draft(name: str, address: str, subject: str, body: str) -> str:
    query = urlencode({"view": "cm", "fs": 1, "to": address, "su": subject, "body": body}, quote_via=quote)
    url = f"https://mail.google.com/mail/?{query}"
    if len(url) > MAX_URL:
        return ("Nothing was opened or sent: this email is too long to pre-fill in Gmail from a link. "
                "Shorten it, or set up SMTP (JARVIS_SMTP_HOST, JARVIS_SMTP_USER, JARVIS_SMTP_PASSWORD) so Jarvis can send it.")
    result = browser_tools._open(url, f"a Gmail draft to {name}")
    if not result.startswith("Browser opening requested"):
        return f"Draft not opened. {result} Nothing has been sent."
    return (f"Opened a Gmail draft to {name} (browser opening requested, window not verified). "
            "Nothing has been sent: you must press Send yourself.")


def _send(name: str, address: str, subject: str, body: str, reply_to_id: str = "") -> str:
    user, password = config.SMTP_USER, config.SMTP_PASSWORD
    if not (user and password):
        return "Nothing was sent: JARVIS_SMTP_USER and JARVIS_SMTP_PASSWORD must be set along with JARVIS_SMTP_HOST."
    print(f"\n--- Email draft ---\nTo: {name} <{address}>\nSubject: {subject}\n\n{body}\n-------------------", flush=True)
    start = " ".join(body[:300].split())  # one line, easy to read aloud
    more = f" ...and {len(body) - 300} more characters; the whole text is in the terminal." if len(body) > 300 else ""
    if not confirm.ask(f"Send this email to {name} at {address}? Subject: {subject}. It says: {start}{more}"):
        return "Not sent: you declined."
    try:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = user, address, subject
        msg.set_content(body)
        if reply_to_id:
            msg["In-Reply-To"] = msg["References"] = reply_to_id
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=30) as server:
            server.starttls(context=ssl.create_default_context())
            server.login(user, password)
            server.send_message(msg)
    except smtplib.SMTPAuthenticationError as error:
        return (f"Not sent: the mail server refused the login (code {error.smtp_code}). Gmail and Microsoft 365 need an "
                "app password or OAuth, and an organization policy may block SMTP sign-in. "
                "Check JARVIS_SMTP_USER and JARVIS_SMTP_PASSWORD.")
    except ValueError as error:  # e.g. a non-ASCII password: the message could quote it, so say only what kind of error
        return (f"Sending failed ({type(error).__name__}); the server did not confirm accepting it. "
                "The SMTP user and password must be plain ASCII (an app password is).")
    except OSError as error:  # SMTPException, TimeoutError, DNS and TLS errors are all OSError
        text = str(error).replace(password, "***")
        return (f"Sending failed ({type(error).__name__}: {text}); the server did not confirm accepting it. "
                "Check JARVIS_SMTP_HOST and JARVIS_SMTP_PORT (587 with STARTTLS).")
    return f"The mail server accepted the message for {name} ({address}). Delivery is not verified."


def _problem(subject: str, body: str):
    """Why this subject/body must not be prepared, or None."""
    if not subject.strip() or subject.splitlines() != [subject]:  # CR/LF in a header would let the AI add recipients
        return "The subject must be one non-empty line."
    if _hidden_characters(subject) or _hidden_characters(body):
        return "The email contains control or invisible characters, so it was not prepared."
    if len(subject) > MAX_SUBJECT:
        return f"The subject is too long (max {MAX_SUBJECT} characters)."
    if not body.strip() or len(body) > MAX_BODY:
        return f"The body must be 1 to {MAX_BODY} characters."
    return None


def send_email(to: str, subject: str, body: str) -> str:
    if not all(isinstance(x, str) for x in (to, subject, body)):
        return "to, subject and body must all be text."
    name = to.strip().lower()
    address = config.CONTACTS.get(name)
    if address is None:
        known = ", ".join(sorted(config.CONTACTS)) or "none yet"
        return f"'{to}' is not a known contact. Known contacts: {known}. Contacts live in jarvis.json under \"contacts\"."
    problem = _problem(subject, body)
    if problem:
        return problem
    if not config.SMTP_HOST:
        return _open_draft(name, address, subject, body)
    return _send(name, address, subject, body)


def send_reply(name: str, address: str, subject: str, body: str, message_id: str) -> str:
    """Answer a mail found in the inbox. `address` comes from that mail's From line, never from the AI."""
    problem = _problem(subject, body)
    if problem:
        return problem
    if not config.SMTP_HOST:
        return _open_draft(name, address, subject, body)
    return _send(name, address, subject, body, message_id)
