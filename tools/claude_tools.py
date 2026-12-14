"""Open Claude Code in a terminal, already working on a task you said.

Claude Code can edit files and run commands, so the human approves the exact task first; inside the terminal
Claude Code still asks its own permission before risky steps. No shell: the task is one argument to `claude`.
"""
import shutil
from pathlib import Path

from config import FOLDERS
from tools import confirm
from tools.app_tools import _launch

PLACES = {**FOLDERS, "home": str(Path.home())}


def run_claude_code(task: str, folder: str) -> str:
    task = " ".join(task.split())
    if not 0 < len(task) <= 2000 or not task.isprintable():
        return "The task must be 1 to 2000 characters."
    if task.startswith("-"):  # it would be read as an option to `claude`, e.g. --dangerously-skip-permissions
        return "The task can't start with a dash. Say what you want done in words."
    where = PLACES.get(folder.strip().lower())
    if where is None:
        return f"'{folder}' is not an approved folder. Approved: {', '.join(sorted(PLACES))}."
    claude = shutil.which("claude") or str(Path.home() / ".local/bin/claude")
    if not Path(claude).exists():
        return "Claude Code is not installed (no `claude` command found)."
    if not confirm.ask(f"Open Claude Code in {folder} with this task: \"{task}\"?"):
        return "Not opened: the task was not approved."
    return _launch(["gnome-terminal", f"--working-directory={where}", "--", claude, task], f"Claude Code in {folder}")
