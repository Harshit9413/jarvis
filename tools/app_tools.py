"""Tools that start desktop programs. No shell, no AI-written commands: names map to a fixed allowlist."""
import functools
import os
import re
import shutil
import subprocess
from pathlib import Path

from config import APPS, FOLDER_OPENER, FOLDERS

# Highest priority first: a user's .desktop file shadows a system one with the same file name.
SEARCH_DIRS = [
    Path.home() / ".local/share/applications",
    Path.home() / ".local/share/flatpak/exports/share/applications",
    Path("/usr/local/share/applications"),
    Path("/usr/share/applications"),
    Path("/var/lib/flatpak/exports/share/applications"),
    Path("/var/lib/snapd/desktop/applications"),
]


def _launch(command: list, label: str) -> str:
    if shutil.which(command[0]) is None:  # same PATH search the shell does
        return f"Launcher not found: '{command[0]}' (needed for {label}). Is it installed?"
    try:
        proc = subprocess.Popen(
            command,  # a list, so no shell and no injection
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,  # app keeps running if Jarvis exits
        )
    except OSError as error:
        return f"Could not launch {label}: {error}"
    try:
        code = proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        return f"Launch request sent for {label}. Process is running; window not verified."
    if code != 0:
        return f"{label} exited immediately with code {code}; it probably failed to start."
    # e.g. `code` hands over to an existing window and exits 0
    return f"Launch request sent for {label}. Launcher exited cleanly; window not verified."


def _read_entry(path: Path) -> dict:
    """Key/value pairs of the [Desktop Entry] group; {} if the file is unreadable."""
    entry, inside = {}, False
    try:
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return {}
    for line in lines:
        line = line.strip()
        if line.startswith("["):
            if inside:
                break  # next group; only [Desktop Entry] matters
            inside = line == "[Desktop Entry]"
        elif inside and "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            entry.setdefault(key.strip(), value.strip())  # plain Name, not Name[xx]
    return entry


def _listed(entry: dict) -> bool:
    """Would a menu show this entry on this desktop (and could it start)?"""
    if entry.get("Type") != "Application":
        return False
    if any(entry.get(k, "").lower() == "true" for k in ("NoDisplay", "Hidden")):
        return False
    desktops = {d for d in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":") if d}
    only, never = (set(entry.get(k, "").split(";")) - {""} for k in ("OnlyShowIn", "NotShowIn"))
    if never & desktops or (only and desktops and not only & desktops):
        return False
    return not entry.get("TryExec") or shutil.which(entry["TryExec"]) is not None


@functools.cache  # in tests: installed_apps.cache_clear()
def installed_apps() -> dict[str, str]:
    """Lowercase display name -> path of its .desktop file, from SEARCH_DIRS (scanned once)."""
    apps, seen = {}, set()
    for directory in SEARCH_DIRS:
        try:
            files = sorted(directory.glob("*.desktop"))
        except OSError:
            continue
        for path in files:
            if path.stem in seen:  # same desktop ID in a higher-priority dir wins, even if hidden
                continue
            seen.add(path.stem)
            entry = _read_entry(path)
            name = entry.get("Name", "").strip().lower()
            if name and name.isprintable() and _listed(entry):
                apps.setdefault(name, str(path))
    return apps


def app_names() -> list:
    """Sorted, unique names open_application accepts: allowlist keys plus installed apps."""
    return sorted({*APPS, *installed_apps()})


def _norm(text: str) -> str:
    return re.sub(r"[\s_-]+", " ", text.lower()).strip()


def _find_installed(name: str):
    """(display name, .desktop path) matching by normalised name or exact file stem, else None."""
    wanted = _norm(name)
    for label, path in installed_apps().items():
        if _norm(label) == wanted or Path(path).stem == name.strip():
            return label, path
    return None


def open_application(name: str) -> str:
    key = name.strip().lower()
    command = APPS.get(key)
    if command is not None:
        return _launch(command, key)
    found = _find_installed(name)
    if found is not None:
        label, path = found  # only paths found in SEARCH_DIRS are ever launched, never one from the AI
        return _launch(["gio", "launch", path], label)
    examples = list(dict.fromkeys([*sorted(APPS), *sorted(installed_apps())]))[:15]
    return (f"'{name}' is not an approved application. Any installed app is accepted by its name; "
            f"examples: {', '.join(examples)}.")


def open_project_folder(name: str) -> str:
    key = name.strip().lower()
    folder = FOLDERS.get(key)
    if folder is None:
        return f"'{name}' is not an approved folder. Approved: {', '.join(sorted(FOLDERS))}."
    if not Path(folder).is_dir():
        return f"Folder for '{key}' does not exist: {folder}"
    return _launch([*FOLDER_OPENER, folder], f"folder {key}")
