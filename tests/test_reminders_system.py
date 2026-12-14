"""Reminders and system status. No real timers or volume changes: subprocess is mocked."""
import json
import subprocess
import unittest
from datetime import datetime
from unittest.mock import patch

from tools import reminder_tools as rt
from tools import system_tools as st

NOON = datetime(2026, 10, 20, 12, 0)


def done(stdout="", code=0):
    return subprocess.CompletedProcess([], code, stdout, "")


class ParseTime(unittest.TestCase):
    def test_understood(self):
        cases = {"in 10 minutes": 600, "in 2 hours": 7200, "in 30s": 30, "In 1 Hour": 3600,
                 "17:30": 5.5 * 3600, "5 pm": 5 * 3600, "at 5:15pm": 5.25 * 3600, "12 am": 12 * 3600,
                 "11:00": 23 * 3600}  # already past today -> tomorrow
        for when, seconds in cases.items():
            self.assertEqual(rt.seconds_until(when, NOON), seconds, when)

    def test_refused(self):
        for when in ("5", "tomorrow", "25:00", "13 pm", "in ten minutes", "12:60", "now; rm -rf ~"):
            self.assertIsNone(rt.seconds_until(when, NOON), when)


class SetReminder(unittest.TestCase):
    def test_command_has_no_shell_and_message_after_double_dash(self):
        with patch("subprocess.run", return_value=done()) as run:
            reply = rt.set_reminder("in 10 minutes", "-u low call mom")
        argv = run.call_args.args[0]
        self.assertEqual(argv[:2], ["systemd-run", "--user"])
        self.assertIn("--on-active=600s", argv)
        self.assertEqual(argv[-3:], ["--", "Reminder", "-u low call mom"])
        self.assertNotIn("shell", run.call_args.kwargs)
        self.assertIn("Reminder set", reply)

    def test_bad_input_runs_nothing(self):
        with patch("subprocess.run") as run:
            self.assertIn("didn't understand", rt.set_reminder("whenever", "x"))
            self.assertIn("1 to 200", rt.set_reminder("in 1 minute", ""))
            self.assertIn("1 to 200", rt.set_reminder("in 1 minute", "bad\x07bell"))
            self.assertIn("7 days", rt.set_reminder("in 900 hours", "x"))
            run.assert_not_called()

    def test_list_and_cancel(self):
        timers = json.dumps([{"unit": "jarvis-reminder-1.timer", "activates": "jarvis-reminder-1.service",
                              "next": NOON.timestamp() * 1e6}])

        def fake(argv, **_):
            if "list-timers" in argv:
                return done(timers)
            if "show" in argv:
                return done("Jarvis reminder: call mom\n")
            return done()

        with patch("subprocess.run", side_effect=fake) as run:
            self.assertIn("12:00 call mom", rt.list_reminders())
            self.assertIn("Cancelled: call mom", rt.cancel_reminder("MOM"))
            self.assertEqual(run.call_args.args[0], ["systemctl", "--user", "stop", "jarvis-reminder-1.timer"])
            self.assertIn("No reminder", rt.cancel_reminder("dentist"))


class SystemStatus(unittest.TestCase):
    def test_report_reads_real_system(self):
        report = st.system_status()
        for word in ("CPU load", "Memory", "Disk", "Up "):
            self.assertIn(word, report)

    def test_volume(self):
        with patch("shutil.which", return_value="/usr/bin/wpctl"), \
             patch("subprocess.run", return_value=done("Volume: 0.40\n")) as run:
            self.assertEqual(st.set_volume("40%"), "Volume is now 40%.")
            self.assertEqual(run.call_args_list[0].args[0], ["wpctl", "set-volume", st.SINK, "40%"])
            st.set_volume("up")
            self.assertIn("10%+", run.call_args_list[2].args[0])
            run.reset_mock()
            for bad in ("150", "-5", "loud", "40; reboot"):
                self.assertIn("0 to 100", st.set_volume(bad))
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
