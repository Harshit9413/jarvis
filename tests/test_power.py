"""Shutdown / restart by voice. `shutdown` is mocked: nothing really powers off."""
import subprocess
import unittest
from unittest.mock import patch

from tools import confirm, power_tools, registry


def done(code=0, err=""):
    return subprocess.CompletedProcess([], code, "", err)


class Power(unittest.TestCase):
    def tearDown(self):
        confirm.set_asker(None)

    def test_needs_a_yes_and_never_runs_without_one(self):
        with patch("subprocess.run") as run:
            self.assertIn("not approved", power_tools.power("shutdown"))  # no asker installed = no
            confirm.set_asker(lambda q: False)
            self.assertIn("not approved", power_tools.power("restart"))
            run.assert_not_called()

    def test_approved_schedules_with_a_countdown(self):
        questions = []
        confirm.set_asker(lambda q: questions.append(q) or True)
        with patch("subprocess.run", return_value=done()) as run:
            self.assertIn("Restart scheduled", power_tools.power("Restart"))
        self.assertIn("Restart the computer", questions[0])
        argv = run.call_args.args[0]
        self.assertEqual(argv[:3], ["shutdown", "--reboot", "+1"])  # 1 minute to cancel, no shell
        with patch("subprocess.run", return_value=done()) as run:
            power_tools.power("shutdown")
        self.assertEqual(run.call_args.args[0][:3], ["shutdown", "--poweroff", "+1"])

    def test_cancel_needs_no_approval(self):
        with patch("subprocess.run", return_value=done()) as run:
            self.assertIn("Cancelled", power_tools.power("cancel"))
        self.assertEqual(run.call_args.args[0], ["shutdown", "-c"])

    def test_only_known_actions(self):
        confirm.set_asker(lambda q: True)
        with patch("subprocess.run") as run:
            self.assertIn("Say shutdown", power_tools.power("now; rm -rf ~"))
            run.assert_not_called()
        spec = next(s for s in registry.SPECS if s["function"]["name"] == "power")
        self.assertEqual(spec["function"]["parameters"]["properties"]["action"]["enum"], ["shutdown", "restart", "cancel"])


if __name__ == "__main__":
    unittest.main()
