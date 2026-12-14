"""Tools that let the AI drive Hologram Mode on the Jarvis browser screen.

Each tool only queues a NAMED command ({"cmd": "mode" | "show" | "adjust", ...}) for the page, which runs it with its
own code. Nothing here touches the camera, a shell or any file except the list of model names.
"""
import os
import re
from itertools import islice
from pathlib import Path

import config

MODEL_IDS = ("sphere", "cube", "earth", "skeleton", "robot")
ALIASES = {
    "globe": "earth", "world": "earth", "planet": "earth",
    "skull": "skeleton", "bones": "skeleton", "human": "skeleton", "anatomy": "skeleton",
    "droid": "robot", "ball": "sphere", "orb": "sphere", "box": "cube",
}
ADJUST_ACTIONS = (
    "rotate", "stop_rotating", "zoom_in", "zoom_out", "reset",
    "move_left", "move_right", "move_up", "move_down", "center",
)
USER_MODEL = re.compile(r"[A-Za-z0-9_-]{1,60}\.glb")  # always used with fullmatch: "$" would let a trailing newline through
MAX_MODEL_BYTES = 30_000_000
MAX_USER_MODELS = 50

NO_SCREEN = "Hologram mode lives on the Jarvis browser screen. Start it with: python -m ui.server"
NOT_OPEN = "The Jarvis screen isn't open in a browser, so I can't show the hologram. Open it with: python -m ui.server"

_sink = None


def use(sink) -> None:
    """`sink(command: dict) -> bool` hands a command to the browser page (True = a page is open and got it).
    ui/server.py installs State.push_holo at startup."""
    global _sink
    _sink = sink


def models_dir() -> Path:
    return config.WORKSPACE / "models"  # read at call time so tests can patch it


def user_models() -> list[str]:
    """Names (without .glb) of the models the user dropped in the workspace models folder: valid names, plain files
    (no symlinks), not too big, sorted, at most MAX_USER_MODELS. Read from disk on every call."""
    folder = models_dir()
    try:
        with os.scandir(folder) as entries:
            names = sorted(e.name for e in entries if USER_MODEL.fullmatch(e.name) and e.is_file(follow_symlinks=False))
    except OSError:
        return []

    def small(name: str) -> bool:
        try:
            return (folder / name).lstat().st_size <= MAX_MODEL_BYTES
        except OSError:
            return False

    return list(islice((name[:-4] for name in names if small(name)), MAX_USER_MODELS))


def model_choices() -> list[str]:
    """Built-in ids plus the user's models (a user model named like a built-in is reached as 'user:<name>')."""
    return [*MODEL_IDS, *(stem for stem in user_models() if stem not in MODEL_IDS)]


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _resolve(model: str) -> str | None:
    """The id the page understands ('earth' or 'user:<name>') for what was asked for, or None."""
    name = _text(model)
    forced = name.lower().startswith("user:")  # explicit user model, even if a built-in has the same name
    name = name[5:].strip() if forced else name
    lower = name.lower()
    if lower in MODEL_IDS and not forced:
        return lower
    stems = user_models()
    stem = next((s for s in stems if s == name), None) or next((s for s in stems if s.lower() == lower), None)
    if stem:
        return f"user:{stem}"
    return None if forced else ALIASES.get(lower)


def _send(command: dict, done: str) -> str:
    """Queue the command for the page. `done` says what was asked, and is returned only if a page got it."""
    if _sink is None:
        return NO_SCREEN
    try:
        delivered = _sink(command)
    except Exception as error:  # a broken page link must not crash the assistant
        return f"Couldn't reach the Jarvis screen: {error}"
    return done if delivered else NOT_OPEN


def hologram_mode(action: str) -> str:
    action = _text(action).lower()
    if action not in ("on", "off"):
        return "Hologram mode needs action 'on' or 'off'."
    if action == "on":
        return _send({"cmd": "mode", "on": True}, "Hologram mode requested; the browser may ask for camera permission.")
    return _send({"cmd": "mode", "on": False}, "Closing hologram mode requested.")


def hologram_show(model: str) -> str:
    model_id = _resolve(model)
    if model_id is None:
        shown = _text(model)[:40]
        return f"I don't have a hologram model called '{shown}'. Available: {', '.join(model_choices())}."
    return _send({"cmd": "show", "model": model_id}, f"Showing the {model_id.removeprefix('user:')} hologram requested.")


def hologram_adjust(action: str) -> str:
    action = _text(action).lower()
    if action not in ADJUST_ACTIONS:
        return f"Unknown hologram adjustment. Use one of: {', '.join(ADJUST_ACTIONS)}."
    return _send({"cmd": "adjust", "action": action}, f"Hologram adjustment requested: {action.replace('_', ' ')}.")
