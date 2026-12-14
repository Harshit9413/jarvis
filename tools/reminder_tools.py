"""Reminders as systemd user timers: they pop a desktop notification even if Jarvis is closed.

No shell: systemd-run gets an argument list, and the message is passed after `--` so it can't act as an option.
"""
import html
import json
import re
import subprocess
import time
from datetime import datetime, timedelta

PREFIX = "jarvis-reminder-"
MAX_SECONDS = 7 * 24 * 3600
UNITS = {"s": 1, "m": 60, "h": 3600}


def seconds_until(when: str, now: datetime | None = None) -> int | None:
    """'in 10 minutes', 'in 2 hours', '17:30', '5 pm', 'at 5:15pm' -> seconds from now. None if not understood."""
    now = now or datetime.now()
    w = " ".join(when.lower().split())
    m = re.fullmatch(r"in (\d{1,5}) ?(s|sec|secs|seconds?|m|min|mins|minutes?|h|hr|hrs|hours?)", w)
    if m:
        return int(m[1]) * UNITS[m[2][0]]
    m = re.fullmatch(r"(?:at )?(\d{1,2})(?::(\d{2}))? ?(am|pm)?", w)
    if not m or (m[2] is None and m[3] is None):  # a bare "5" is too vague
        return None
    hour, minute = int(m[1]), int(m[2] or 0)
    if m[3]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if m[3] == "pm" else 0)
    if hour > 23 or minute > 59:
        return None
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)  # "7:00" when it's already 9:00 means tomorrow
    return int((target - now).total_seconds())


def _systemctl(*args) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=10)


def set_reminder(when: str, message: str) -> str:
    message = " ".join(message.split())
    if not 0 < len(message) <= 200 or not message.isprintable():
        return "A reminder message must be 1 to 200 characters."
    seconds = seconds_until(when)
    if seconds is None:
        return f"I didn't understand the time '{when}'. Use 'in 10 minutes', 'in 2 hours', '17:30' or '5 pm'."
    if not 0 < seconds <= MAX_SECONDS:
        return "Reminders can be from 1 second to 7 days ahead."
    unit = f"{PREFIX}{time.time_ns()}"
    literal = message.replace("%", "%%").replace("$", "$$")  # systemd would expand %n and ${HOME} inside the command line
    shown = html.escape(message, quote=False)  # notify-send displays markup: a reminder must not be able to add a link
    try:
        done = subprocess.run(
            ["systemd-run", "--user", f"--unit={unit}", f"--description=Jarvis reminder: {literal}",
             f"--on-active={seconds}s", "--timer-property=AccuracySec=1s",
             "notify-send", "-u", "critical", "-a", "Jarvis", "--", "Reminder", shown.replace("%", "%%").replace("$", "$$")],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"Could not set the reminder: {error}"
    if done.returncode != 0:
        return f"Could not set the reminder: {done.stderr.strip() or 'systemd-run failed'}"
    at = (datetime.now() + timedelta(seconds=seconds)).strftime("%a %H:%M")
    return f"Reminder set for {at}: {message}"


def _pending() -> list:
    """[(timer unit, message, due datetime)] for Jarvis reminders still waiting."""
    out = _systemctl("list-timers", f"{PREFIX}*", "--output=json", "--no-pager")
    timers = json.loads(out.stdout or "[]") if out.returncode == 0 else []
    pending = []
    for t in timers:
        service = t["activates"]
        desc = _systemctl("show", service, "-p", "Description", "--value").stdout.strip()
        pending.append((t["unit"], desc.removeprefix("Jarvis reminder: "), datetime.fromtimestamp(t["next"] / 1e6)))
    return sorted(pending, key=lambda p: p[2])


def list_reminders() -> str:
    pending = _pending()
    if not pending:
        return "No reminders are set."
    return "Reminders: " + "; ".join(f"{due:%a %H:%M} {msg}" for _, msg, due in pending)


def cancel_reminder(words: str) -> str:
    words = words.strip().lower()
    if len(words) < 3:
        return "Say a few words from the reminder to cancel (at least 3 letters), so I don't cancel the wrong one."
    hits = [p for p in _pending() if words in p[1].lower()]
    cancelled = [m for unit, m, _ in hits if _systemctl("stop", unit).returncode == 0]  # only count what really stopped
    if hits and not cancelled:
        return "I found the reminder but could not cancel it."
    return f"Cancelled: {'; '.join(cancelled)}" if cancelled else f"No reminder mentions '{words}'."
