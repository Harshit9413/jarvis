"""Desktop-app discovery checks. Fake .desktop files in temp dirs; no real app ever starts."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config
from tests.test_phase1 import fake_proc
from tools import app_tools


def entry(name, extra="", group="Desktop Entry"):
    return f"[{group}]\nType=Application\nName={name}\nExec=true\n{extra}"


class FakeDesktopDirs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.user, self.system = Path(tmp.name, "user"), Path(tmp.name, "system")
        self.user.mkdir()
        self.system.mkdir()
        patcher = patch.object(app_tools, "SEARCH_DIRS", [self.user, self.system, Path(tmp.name, "missing")])
        patcher.start()
        self.addCleanup(patcher.stop)
        app_tools.installed_apps.cache_clear()
        self.addCleanup(app_tools.installed_apps.cache_clear)

    def add(self, directory, filename, text, mode="w"):
        path = directory / filename
        with open(path, mode) as f:
            f.write(text)
        return path


class Discovery(FakeDesktopDirs):
    def test_finds_app_by_lowercase_name(self):
        path = self.add(self.system, "org.example.Calc.desktop", entry("Calc"))
        self.assertEqual(app_tools.installed_apps(), {"calc": str(path)})

    def test_skips_entries_a_menu_would_not_show(self):
        self.add(self.system, "a.desktop", entry("NoDisp", "NoDisplay=true\n"))
        self.add(self.system, "b.desktop", entry("Gone", "Hidden=true\n"))
        self.add(self.system, "c.desktop", "[Desktop Entry]\nType=Link\nName=Link\nURL=http://x\n")
        self.add(self.system, "d.desktop", entry("NoProgram", "TryExec=definitely-not-installed-xyz\n"))
        self.add(self.system, "e.desktop", entry("HasProgram", "TryExec=sh\n"))
        self.add(self.system, "f.desktop", "[Desktop Entry]\nType=Application\nExec=true\n")  # no Name
        self.add(self.system, "g.txt", entry("NotDesktopFile"))
        self.assertEqual(list(app_tools.installed_apps()), ["hasprogram"])

    def test_only_show_in_and_not_show_in(self):
        self.add(self.system, "a.desktop", entry("Gnome Only", "OnlyShowIn=GNOME;Unity;\n"))
        self.add(self.system, "b.desktop", entry("Kde Only", "OnlyShowIn=KDE;\n"))
        self.add(self.system, "c.desktop", entry("Not Gnome", "NotShowIn=GNOME;\n"))
        self.add(self.system, "d.desktop", entry("Anywhere"))
        with patch.dict("os.environ", {"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}):
            self.assertEqual(sorted(app_tools.installed_apps()), ["anywhere", "gnome only"])

    def test_uses_english_name_of_desktop_entry_group_only(self):
        self.add(self.system, "a.desktop",
                 "[Desktop Action new]\nName=Action\n[Desktop Entry]\nType=Application\nName[fr]=Calculatrice\n"
                 "Name=Calculator\nExec=true\n[Other]\nName=Other\n")
        self.assertEqual(list(app_tools.installed_apps()), ["calculator"])

    def test_bad_encoding_and_unreadable_files_do_not_crash(self):
        self.add(self.system, "bad.desktop", b"\xff\xfe[Desktop Entry]\nName=\xff\x00\n", mode="wb")
        (self.system / "dir.desktop").mkdir()  # reading a directory raises OSError
        self.add(self.system, "empty.desktop", "")
        self.add(self.system, "ok.desktop", entry("Fine"))
        self.assertEqual(list(app_tools.installed_apps()), ["fine"])

    def test_user_dir_wins_duplicates(self):
        self.add(self.system, "x.desktop", entry("Same"))
        mine = self.add(self.user, "y.desktop", entry("Same"))
        self.assertEqual(app_tools.installed_apps()["same"], str(mine))

    def test_user_file_can_hide_a_system_entry(self):
        self.add(self.system, "x.desktop", entry("Unwanted"))
        self.add(self.user, "x.desktop", entry("Unwanted", "Hidden=true\n"))
        self.assertEqual(app_tools.installed_apps(), {})

    def test_scan_happens_once_until_cache_cleared(self):
        self.assertEqual(app_tools.installed_apps(), {})
        self.add(self.system, "late.desktop", entry("Late"))
        self.assertEqual(app_tools.installed_apps(), {})
        app_tools.installed_apps.cache_clear()
        self.assertEqual(list(app_tools.installed_apps()), ["late"])

    def test_app_names_is_sorted_union_without_duplicates(self):
        self.add(self.system, "a.desktop", entry("Zed Editor"))
        self.add(self.system, "b.desktop", entry("Calculator"))  # same name as an allowlist key
        with patch.dict(config.APPS, {"calculator": ["gnome-calculator"], "vscode": ["code"]}, clear=True):
            self.assertEqual(app_tools.app_names(), ["calculator", "vscode", "zed editor"])


class OpenInstalledApp(FakeDesktopDirs):
    def setUp(self):
        super().setUp()
        self.path = self.add(self.system, "org.example.TextTool.desktop", entry("Text Tool"))

    def launch(self, name):
        with patch("shutil.which", return_value="/usr/bin/gio"), \
             patch("subprocess.Popen", return_value=fake_proc()) as popen:
            return app_tools.open_application(name), popen

    def test_launches_with_gio_and_arg_list(self):
        for name in ("Text Tool", "  text_tool ", "TEXT-TOOL", "org.example.TextTool"):
            msg, popen = self.launch(name)
            self.assertEqual(popen.call_args.args[0], ["gio", "launch", str(self.path)], name)
            self.assertNotIn("shell", popen.call_args.kwargs)
            self.assertIn("Launch request sent for text tool", msg)

    def test_allowlist_beats_installed_app(self):
        self.add(self.system, "calc.desktop", entry("Calculator"))
        with patch.dict(config.APPS, {"calculator": ["gnome-calculator"]}):
            _, popen = self.launch("Calculator")
        self.assertEqual(popen.call_args.args[0], ["gnome-calculator"])

    def test_missing_gio_is_reported(self):
        with patch("shutil.which", return_value=None), patch("subprocess.Popen") as popen:
            self.assertIn("Launcher not found: 'gio'", app_tools.open_application("text tool"))
            popen.assert_not_called()

    def test_unknown_names_and_paths_are_refused(self):
        for bad in ("nothing", "", str(self.path), "../system/org.example.TextTool", "text tool; rm -rf /"):
            msg, popen = self.launch(bad)
            self.assertIn("is not an approved application", msg, bad)
            popen.assert_not_called()

    def test_refusal_lists_few_examples(self):
        for i in range(60):
            self.add(self.system, f"app{i}.desktop", entry(f"App {i:02}"))
        app_tools.installed_apps.cache_clear()
        msg, _ = self.launch("nothing")
        self.assertIn("Any installed app is accepted", msg)
        self.assertLessEqual(msg.count(","), 15)
        self.assertIn("vscode", msg)


if __name__ == "__main__":
    unittest.main()
