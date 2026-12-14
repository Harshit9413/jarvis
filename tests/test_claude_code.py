"""Opening Claude Code with a spoken task. Popen is mocked: no terminal opens."""
import unittest
from unittest.mock import MagicMock, patch

from tools import claude_tools, confirm


class ClaudeCode(unittest.TestCase):
    def tearDown(self):
        confirm.set_asker(None)

    def test_needs_approval_of_the_exact_task(self):
        with patch("subprocess.Popen") as popen:
            self.assertIn("not approved", claude_tools.run_claude_code("fix the login bug", "jarvis"))
            popen.assert_not_called()
        questions = []
        confirm.set_asker(lambda q: questions.append(q) or True)
        proc = MagicMock()
        proc.wait.return_value = 0
        with patch("subprocess.Popen", return_value=proc) as popen:
            self.assertIn("Launch request sent", claude_tools.run_claude_code("fix the  login bug; rm -rf ~", "jarvis"))
        self.assertIn('"fix the login bug; rm -rf ~"', questions[0])  # the human sees exactly what Claude will get
        argv = popen.call_args.args[0]
        self.assertEqual(argv[0], "gnome-terminal")
        self.assertIn("--working-directory=" + claude_tools.PLACES["jarvis"], argv)
        self.assertEqual(argv[-1], "fix the login bug; rm -rf ~")  # one argument, no shell: ';' is just text
        self.assertNotIn("shell", popen.call_args.kwargs)

    def test_only_approved_folders_and_sane_tasks(self):
        confirm.set_asker(lambda q: True)
        with patch("subprocess.Popen") as popen:
            self.assertIn("not an approved folder", claude_tools.run_claude_code("x", "/etc"))
            self.assertIn("1 to 2000", claude_tools.run_claude_code("   ", "jarvis"))
            self.assertIn("1 to 2000", claude_tools.run_claude_code("bad\x1b[2Jescape", "home"))
            popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
