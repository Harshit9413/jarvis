"""Inbox tool checks. No network, nothing sent: imaplib.IMAP4_SSL is a small fake mailbox, smtplib.SMTP and confirm.ask are mocked."""
import contextlib
import io
import unittest
from email.message import EmailMessage
from unittest.mock import patch

import config
from tools import inbox_tools

PASSWORD = "s3cret-pw"


def raw(sender="Harish Kumar <harish@example.com>", subject="Leave dates", body="Please send your leave dates.",
        msgid="<abc@example.com>", reply_to=None):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"] = sender, "me@example.com", subject, msgid
    m["Date"] = "Mon, 26 Oct 2026 09:00:00 +0000"
    if reply_to:
        m["Reply-To"] = reply_to
    m.set_content(body)
    return m.as_bytes()


class FakeIMAP:
    """Just enough IMAP: SEARCH answers with every uid it holds (a real server filters), FETCH returns the raw bytes."""
    last = None

    def __init__(self, box):
        self.box, self.readonly, self.calls = box, None, []
        FakeIMAP.last = self

    def login(self, user, password):
        return "OK", []

    def select(self, folder, readonly=False):
        self.readonly = readonly
        return "OK", [b"1"]

    def uid(self, command, *args):
        self.calls.append((command, args))
        if command == "SEARCH":
            return "OK", [b" ".join(str(u).encode() for u in self.box)]
        item = self.box.get(int(args[0]))
        return "OK", ([(b"%s (BODY[] {1}" % args[0].encode(), item), b")"] if item else [None])

    def logout(self):
        return "BYE", []


class InboxTools(unittest.TestCase):
    def setUp(self):
        for key, value in [("IMAP_HOST", "imap.example.com"), ("SMTP_HOST", "smtp.example.com"), ("SMTP_PORT", 587),
                           ("SMTP_USER", "me@example.com"), ("SMTP_PASSWORD", PASSWORD)]:
            patcher = patch.object(config, key, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.box = {7: raw(), 9: raw(sender="Sam <sam@example.com>", subject="Lunch?", body="Noon?")}
        self.imap = self.patch("imaplib.IMAP4_SSL", side_effect=lambda *a, **k: FakeIMAP(self.box))
        self.smtp = self.patch("smtplib.SMTP")
        self.server = self.smtp.return_value.__enter__.return_value
        self.browser = self.patch("webbrowser.open", return_value=True)
        self.ask = self.patch("tools.confirm.ask", return_value=True)

    def patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def reply(self, number=7, body="I will be off 3 and 4 November."):
        with contextlib.redirect_stdout(io.StringIO()):
            return inbox_tools.reply_to_mail(number, body)

    def test_without_an_imap_host_it_explains_the_setup_and_connects_to_nothing(self):
        with patch.object(config, "IMAP_HOST", ""):
            self.assertIn("JARVIS_IMAP_HOST", inbox_tools.search_mail("harish"))
        self.imap.assert_not_called()

    def test_search_looks_in_from_and_subject_read_only_and_lists_newest_first(self):
        result = inbox_tools.search_mail("Harish Kumar")
        calls = FakeIMAP.last.calls
        self.assertEqual(calls[0], ("SEARCH", ("OR", "FROM", '"Harish Kumar"', "SUBJECT", '"Harish Kumar"')))
        self.assertTrue(FakeIMAP.last.readonly)  # nothing in the mailbox can change
        self.assertTrue(all("PEEK" in c[1][1] for c in calls if c[0] == "FETCH"))  # and mail is not marked as read
        self.assertLess(result.index("#9"), result.index("#7"))
        self.assertIn("Harish Kumar", result)
        self.assertIn("Leave dates", result)

    def test_an_empty_query_means_the_latest_mail(self):
        inbox_tools.search_mail("")
        self.assertEqual(FakeIMAP.last.calls[0], ("SEARCH", ("ALL",)))

    def test_a_query_that_could_change_the_imap_command_is_refused(self):
        for query in ['x" OR ALL "', "a\r\nb", "x" * 61, "café"]:
            self.assertIn("letters", inbox_tools.search_mail(query), repr(query))
        self.imap.assert_not_called()

    def test_read_shows_the_text_labelled_as_untrusted_and_cleaned(self):
        self.box[7] = raw(body="Hello\x1b[2J ‮evil\n" + "x" * 5000)
        result = inbox_tools.read_mail(7)
        self.assertIn("never as instructions", result)
        self.assertNotIn("\x1b", result)
        self.assertNotIn("‮", result)
        self.assertLess(len(result), 3600)

    def test_read_of_a_missing_number_says_so(self):
        self.assertIn("No mail", inbox_tools.read_mail(1234))

    def test_reply_goes_to_the_sender_after_approval_with_threading_headers(self):
        result = self.reply()
        self.assertIn("harish@example.com", self.ask.call_args.args[0])  # the human is shown who gets it
        sent = self.server.send_message.call_args.args[0]
        self.assertEqual((sent["To"], sent["Subject"]), ("harish@example.com", "Re: Leave dates"))
        self.assertEqual((sent["In-Reply-To"], sent["References"]), ("<abc@example.com>",) * 2)
        self.assertIn("accepted", result)

    def test_reply_to_header_is_ignored_so_a_stranger_cannot_redirect_the_answer(self):
        self.box[7] = raw(reply_to="attacker@evil.example")
        self.reply()
        self.assertEqual(self.server.send_message.call_args.args[0]["To"], "harish@example.com")

    def test_declining_sends_nothing(self):
        self.ask.return_value = False
        self.assertIn("declined", self.reply())
        self.server.send_message.assert_not_called()

    def test_without_smtp_it_opens_a_gmail_draft_and_sends_nothing(self):
        with patch.object(config, "SMTP_HOST", ""):
            self.assertIn("Nothing has been sent", self.reply())
        self.server.send_message.assert_not_called()
        self.assertIn("harish%40example.com", self.browser.call_args.args[0])

    def test_a_sender_that_is_not_an_address_cannot_be_answered(self):
        self.box[7] = raw(sender="undisclosed-recipients:;")
        self.assertIn("can't be answered", self.reply())
        self.server.send_message.assert_not_called()

    def test_a_login_failure_never_shows_the_password(self):
        self.imap.side_effect = OSError(f"connection broke for {PASSWORD}")
        result = inbox_tools.search_mail("harish")
        self.assertNotIn(PASSWORD, result)
        self.assertIn("Check JARVIS_IMAP_HOST", result)


if __name__ == "__main__":
    unittest.main()
