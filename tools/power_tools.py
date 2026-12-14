"""Shut down or restart the computer, always after the human says yes, and with a 1-minute countdown that
"cancel shutdown" stops. Runs the system's own `shutdown` command (no shell, fixed arguments)."""
import subprocess
from datetime import datetime, timedelta

from tools import confirm

ACTIONS = {"shutdown": ("--poweroff", "Shut down"), "restart": ("--reboot", "Restart")}
DELAY_MINUTES = 1  # time to save work, or to say "cancel shutdown"


def _shutdown(*args) -> subprocess.CompletedProcess:
    return subprocess.run(["shutdown", *args], capture_output=True, text=True, timeout=10)


def power(action: str) -> str:
    """action: 'shutdown', 'restart' or 'cancel'."""
    action = action.strip().lower()
    if action == "cancel":
        done = _shutdown("-c")
        return "Cancelled the pending shutdown or restart." if done.returncode == 0 else \
            f"Could not cancel: {done.stderr.strip() or 'nothing was scheduled'}"
    if action not in ACTIONS:
        return "Say shutdown, restart or cancel."
    flag, verb = ACTIONS[action]
    if not confirm.ask(f"{verb} the computer in {DELAY_MINUTES} minute? Save your work first."):
        return f"Not done: {verb.lower()} was not approved."
    done = _shutdown(flag, f"+{DELAY_MINUTES}", f"Jarvis: {verb.lower()} requested by voice")
    if done.returncode != 0:
        return f"Could not {verb.lower()}: {done.stderr.strip() or 'shutdown failed'}"
    at = (datetime.now() + timedelta(minutes=DELAY_MINUTES)).strftime("%H:%M")
    return f"{verb} scheduled for {at}. Say 'cancel shutdown' to stop it."
