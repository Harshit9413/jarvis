"""The registry's checks for tools with several arguments, and the safety of the AI -> tool -> human path."""
import json
import unittest
from unittest.mock import MagicMock, patch

from tools import confirm, registry


def with_tool(name):
    fn = MagicMock(return_value="ok")
    return patch.dict(registry.REGISTRY, {name: (fn, registry.REGISTRY[name][1])}), fn


class MultiArgument(unittest.TestCase):
    def test_every_tool_is_offered_to_the_ai(self):
        offered = {s["function"]["name"] for s in registry.SPECS}
        self.assertEqual(offered, set(registry.REGISTRY))
        self.assertTrue({"open_application", "play_youtube", "send_email", "create_file", "list_files", "remember"} <= offered)

    def test_create_file_needs_text_text_and_a_real_boolean(self):
        patcher, fn = with_tool("create_file")
        good = {"filename": "hello.py", "content": "print('hi')", "open_in_vscode": True}
        with patcher:
            self.assertEqual(registry.call("create_file", json.dumps(good)), "ok")
            fn.assert_called_once_with(**good)
            for bad in (
                {**good, "open_in_vscode": "true"},  # a string is not a boolean
                {**good, "open_in_vscode": 1},
                {"filename": "a.py", "content": "x"},  # missing argument
                {**good, "shell": "rm -rf /"},  # extra argument
                {**good, "filename": 5},
            ):
                self.assertTrue(registry.call("create_file", json.dumps(bad)).startswith("Error"), bad)
        self.assertEqual(fn.call_count, 1)

    def test_list_files_takes_no_arguments(self):
        patcher, fn = with_tool("list_files")
        with patcher:
            self.assertEqual(registry.call("list_files", "{}"), "ok")
            self.assertTrue(registry.call("list_files", '{"path": "/etc"}').startswith("Error"))
        fn.assert_called_once_with()

    def test_send_email_arguments_and_contact_enum(self):
        spec = next(s for s in registry.SPECS if s["function"]["name"] == "send_email")["function"]["parameters"]
        self.assertEqual(set(spec["required"]), {"to", "subject", "body"})
        patcher, fn = with_tool("send_email")
        with patcher:
            self.assertTrue(registry.call("send_email", '{"to": "manager", "subject": "Leave"}').startswith("Error"))
        fn.assert_not_called()


class ApprovalComesFromTheHuman(unittest.TestCase):
    def tearDown(self):
        confirm.set_asker(None)

    def test_no_asker_means_no(self):
        confirm.set_asker(None)
        self.assertFalse(confirm.ask("Send it?"))

    def test_asker_answer_is_used_and_the_ai_cannot_supply_it(self):
        confirm.set_asker(lambda question: question.startswith("Send"))
        self.assertTrue(confirm.ask("Send it?"))
        self.assertFalse(confirm.ask("Delete it?"))
        # the registry offers no tool that could answer for the human
        self.assertNotIn("confirm", registry.REGISTRY)

    def test_email_without_approval_sends_nothing_end_to_end(self):
        with patch("config.CONTACTS", {"manager": "boss@example.com"}), patch("config.SMTP_HOST", "smtp.example.com"), \
             patch("config.SMTP_USER", "me@example.com"), patch("config.SMTP_PASSWORD", "pw"), \
             patch("smtplib.SMTP") as smtp:
            confirm.set_asker(lambda question: False)
            out = registry.call("send_email", json.dumps({"to": "manager", "subject": "Sick leave", "body": "I am unwell."}))
        self.assertIn("Not sent", out)
        smtp.assert_not_called()


if __name__ == "__main__":
    unittest.main()
