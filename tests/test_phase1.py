"""Phase 1 checks. Run from the project folder: python -m unittest -v

Windows never open: Popen and webbrowser are mocked, except one real launch of `true`.
"""
import subprocess
import unittest
from unittest.mock import MagicMock, patch

import config
from tools import app_tools, browser_tools


def fake_proc(exit_code=None):
    """exit_code None = still running after 1s; otherwise it exited with that code."""
    proc = MagicMock()
    if exit_code is None:
        proc.wait.side_effect = subprocess.TimeoutExpired("x", 1)
    else:
        proc.wait.return_value = exit_code
    return proc


class OpenApplication(unittest.TestCase):
    def test_unknown_app_is_refused_and_nothing_runs(self):
        with patch("subprocess.Popen") as popen:
            self.assertIn("not an approved", app_tools.open_application("rm -rf /"))
            popen.assert_not_called()

    def test_missing_launcher(self):
        with patch("shutil.which", return_value=None), patch("subprocess.Popen") as popen:
            self.assertIn("Launcher not found", app_tools.open_application("vscode"))
            popen.assert_not_called()

    def test_launch_uses_arg_list_without_shell(self):
        with patch("shutil.which", return_value="/usr/bin/code"), \
             patch("subprocess.Popen", return_value=fake_proc()) as popen:
            msg = app_tools.open_application("  VSCode ")
        self.assertEqual(popen.call_args.args[0], ["code"])
        self.assertNotIn("shell", popen.call_args.kwargs)
        self.assertIn("Launch request sent", msg)
        self.assertIn("not verified", msg)

    def test_immediate_crash_is_reported(self):
        with patch("shutil.which", return_value="/x"), patch("subprocess.Popen", return_value=fake_proc(1)):
            self.assertIn("exited immediately with code 1", app_tools.open_application("vscode"))

    def test_oserror_is_reported(self):
        with patch("shutil.which", return_value="/x"), patch("subprocess.Popen", side_effect=PermissionError("denied")):
            self.assertIn("Could not launch", app_tools.open_application("vscode"))

    def test_real_process_clean_exit(self):
        with patch.dict(config.APPS, {"noop": ["true"]}):
            self.assertIn("exited cleanly", app_tools.open_application("noop"))


class OpenProjectFolder(unittest.TestCase):
    def test_unknown_folder_refused(self):
        self.assertIn("not an approved folder", app_tools.open_project_folder("/etc"))

    def test_missing_folder(self):
        with patch.dict(config.FOLDERS, {"ghost": "/no/such/dir"}):
            self.assertIn("does not exist", app_tools.open_project_folder("ghost"))

    def test_opens_folder_with_opener(self):
        with patch("shutil.which", return_value="/usr/bin/xdg-open"), \
             patch("subprocess.Popen", return_value=fake_proc(0)) as popen:
            app_tools.open_project_folder("jarvis")
        self.assertEqual(popen.call_args.args[0], ["xdg-open", config.FOLDERS["jarvis"]])


class OpenWebsite(unittest.TestCase):
    def test_approved_site_opens(self):
        with patch("webbrowser.open", return_value=True) as wb:
            msg = browser_tools.open_website("YouTube")
        wb.assert_called_once_with("https://www.youtube.com")
        self.assertIn("requested", msg)

    def test_unapproved_site_is_refused(self):
        with patch("webbrowser.open") as wb:
            self.assertIn("not an approved", browser_tools.open_website("https://evil.example"))
            wb.assert_not_called()

    def test_browser_not_confirming(self):
        with patch("webbrowser.open", return_value=False):
            self.assertIn("did not confirm", browser_tools.open_website("google"))


class ConfigValidation(unittest.TestCase):
    def test_overrides_merge_over_defaults(self):
        apps, sites, _ = config.build({"apps": {"term": ["gnome-terminal"]}, "websites": {"docs": "https://docs.python.org"}})
        self.assertIn("vscode", apps)
        self.assertEqual(apps["term"], ["gnome-terminal"])
        self.assertEqual(sites["docs"], "https://docs.python.org")

    def test_bad_urls_rejected(self):
        for bad in ("javascript:alert(1)", "file:///etc/passwd", "ftp://x.com", "https://", "youtube", 5):
            with self.assertRaises(ValueError, msg=bad):
                config.build({"websites": {"x": bad}})

    def test_command_must_be_a_list(self):
        for bad in ("code", [], [""], ["code", 1]):
            with self.assertRaises(ValueError, msg=bad):
                config.build({"apps": {"x": bad}})


if __name__ == "__main__":
    unittest.main()
