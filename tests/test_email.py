"""Email tool checks. Nothing is sent and no browser opens: smtplib.SMTP, webbrowser.open and confirm.ask are mocked."""
import contextlib
import io
import smtplib
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import config
from tools import confirm
from tools.email_tools import send_email

PASSWORD = "s3cret-pw"
REAL_ASK = confirm.ask


class EmailTool(unittest.TestCase):
    def setUp(self):
        for key, value in [("CONTACTS", {"manager": "boss@example.com"}), ("SMTP_HOST", "smtp.example.com"),
                           ("SMTP_PORT", 587), ("SMTP_USER", "me@example.com"), ("SMTP_PASSWORD", PASSWORD)]:
            patcher = patch.object(config, key, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.smtp = self.patch("smtplib.SMTP")
        self.server = self.smtp.return_value.__enter__.return_value
        self.browser = self.patch("webbrowser.open", return_value=True)
        self.ask = self.patch("tools.confirm.ask", return_value=True)

    def patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def send(self, to="manager", subject="Sick leave", body="I am unwell today."):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.out = out
            return send_email(to, subject, body)

    def test_hidden_or_control_characters_are_refused(self):
        for subject, body in [("Hi", "ok\x1b[2J\x1b[8m payload"), ("Hi", "a\x00b"), ("Hi\u202e", "x"), ("Hi", "a\u200bb"), ("Hi\x07", "x")]:
            self.assertIn("control or invisible", self.send(subject=subject, body=body), (subject, body))
        self.assertNothingHappened()
        self.assertIn("accepted", self.send(subject="Sick leave", body="Dear Sir,\n\tI am unwell.\nThanks"))  # newlines and tabs are fine

    def test_a_non_ascii_password_error_never_quotes_the_password(self):
        secret = "pässword-secret"
        with patch.object(config, "SMTP_PASSWORD", secret):
            self.server.login.side_effect = UnicodeEncodeError("ascii", secret, 1, 2, "ordinal not in range(128)")
            result = self.send()
        self.assertNotIn(secret, result)
        self.assertNotIn("ä", result)
        self.assertIn("plain ASCII", result)

    def test_an_error_message_that_contains_the_password_is_redacted(self):
        self.server.send_message.side_effect = OSError(f"weird failure for {PASSWORD}")
        result = self.send()
        self.assertNotIn(PASSWORD, result)
        self.assertIn("***", result)

    def assertNothingHappened(self):
        self.smtp.assert_not_called()
        self.browser.assert_not_called()
        self.ask.assert_not_called()

    def test_unknown_contact(self):
        result = self.send(to="evil@example.com")
        self.assertIn("not a known contact", result)
        self.assertIn("manager", result)
        self.assertIn("jarvis.json", result)
        self.assertNothingHappened()

    def test_bad_subject_or_body_is_refused(self):
        bad = [
            ("Hi\r\nBcc: evil@example.com", "x"),  # header injection
            ("Hi\nBcc: evil@example.com", "x"),
            ("Hi\n", "x"),
            ("Hi\u2028there", "x"),
            ("", "x"),
            ("   ", "x"),
            ("s" * 201, "x"),
            ("Hi", ""),
            ("Hi", "  \n "),
            ("Hi", "b" * 5001),
        ]
        for subject, body in bad:
            self.assertRegex(self.send(subject=subject, body=body), r"^The (subject|body) ")
            self.assertNothingHappened()
        self.assertEqual(self.send(to=5), "to, subject and body must all be text.")

    def test_declined_sends_nothing(self):
        self.ask.return_value = False
        self.assertEqual(self.send(), "Not sent: you declined.")
        self.ask.assert_called_once()
        self.smtp.assert_not_called()

    def test_approved_sends_once_with_correct_message(self):
        result = self.send(to="Manager", subject="Sick leave", body="x" * 500)
        self.smtp.assert_called_once_with("smtp.example.com", 587, timeout=30)
        self.server.starttls.assert_called_once()
        self.server.login.assert_called_once_with("me@example.com", PASSWORD)
        self.server.send_message.assert_called_once()
        msg = self.server.send_message.call_args.args[0]
        self.assertEqual((msg["From"], msg["To"], msg["Subject"]), ("me@example.com", "boss@example.com", "Sick leave"))
        self.assertEqual(msg.get_content().strip(), "x" * 500)
        question = self.ask.call_args.args[0]
        self.assertIn("manager", question)
        self.assertIn("Sick leave", question)
        self.assertIn("boss@example.com", question)  # the human hears WHERE it goes, not just the name
        self.assertIn("x" * 300, question)
        self.assertNotIn("x" * 301, question)  # only the start of the body is read out...
        self.assertIn("200 more characters", question)  # ...and the human is told how much they are not hearing
        self.assertIn("Sick leave", self.out.getvalue())  # full draft printed
        self.assertIn("accepted", result)
        self.assertIn("not verified", result)
        self.assertNotIn(PASSWORD, result)
        self.browser.assert_not_called()

    def test_no_asker_installed_sends_nothing(self):
        with patch("tools.confirm.ask", REAL_ASK), patch.object(confirm, "_asker", None):
            self.assertEqual(self.send(), "Not sent: you declined.")
        self.smtp.assert_not_called()

    def test_auth_error_has_hint_and_no_password(self):
        self.server.login.side_effect = smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")
        result = self.send()
        self.assertIn("app password", result)
        self.assertIn("535", result)
        self.assertNotIn(PASSWORD, result)
        self.server.send_message.assert_not_called()

    def test_network_errors_are_contained(self):
        for error in (TimeoutError("timed out"), OSError("no route"), smtplib.SMTPException("boom"),
                      smtplib.SMTPRecipientsRefused({"boss@example.com": (550, b"no")})):
            self.smtp.side_effect = error
            result = self.send()
            self.assertIn("Sending failed", result)
            self.assertNotIn("accepted", result)
            self.assertNotIn(PASSWORD, result)

    def test_half_configured_smtp_asks_nothing(self):
        with patch.object(config, "SMTP_PASSWORD", ""):
            self.assertIn("JARVIS_SMTP_PASSWORD", self.send())
        self.assertNothingHappened()

    def test_no_smtp_opens_encoded_gmail_draft_and_sends_nothing(self):
        subject, body = "Leave & more?", "Hi,\nI'm unwell: 100% & café.\n"
        with patch.object(config, "SMTP_HOST", ""):
            result = self.send(subject=subject, body=body)
        self.smtp.assert_not_called()
        self.ask.assert_not_called()
        self.browser.assert_called_once()
        url = self.browser.call_args.args[0]
        parts = urlparse(url)
        self.assertEqual((parts.scheme, parts.netloc, parts.path), ("https", "mail.google.com", "/mail/"))
        self.assertNotIn(" ", url)
        self.assertNotIn("\n", url)
        query = parse_qs(parts.query)
        self.assertEqual((query["view"], query["fs"]), (["cm"], ["1"]))
        self.assertEqual((query["to"], query["su"], query["body"]), (["boss@example.com"], [subject], [body]))
        self.assertIn("draft", result.lower())
        self.assertIn("nothing has been sent", result.lower())
        self.assertIn("press send", result.lower())

    def test_draft_too_long_for_a_link_suggests_smtp(self):
        with patch.object(config, "SMTP_HOST", ""):
            result = self.send(body="é" * 1500)  # ~9000 characters once encoded
        self.browser.assert_not_called()
        self.smtp.assert_not_called()
        self.assertIn("SMTP", result)
        self.assertIn("Nothing was opened or sent", result)

    def test_browser_failure_does_not_claim_a_draft(self):
        self.browser.return_value = False
        with patch.object(config, "SMTP_HOST", ""):
            result = self.send()
        self.assertIn("Draft not opened", result)
        self.assertIn("Nothing has been sent", result)


if __name__ == "__main__":
    unittest.main()
