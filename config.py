"""Jarvis settings: what Jarvis is allowed to open.

Defaults live here. To change them, copy jarvis.example.json to jarvis.json
(same folder) and edit it; its entries are merged over these defaults.
"""
import json
import os
import re
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).parent


def _load_env_file():
    """Read KEY=value lines from .env into the environment (real env vars win). Understands `export KEY=...`, a leading
    byte-order mark, matching quotes, and a trailing ` # comment` after an unquoted value."""
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.removeprefix("export ").lstrip().partition("=")
        key, value = key.strip(), value.strip()
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        if len(value) >= 2 and value[0] in "'\"" and value[-1] == value[0]:
            value = value[1:-1]  # quoted: taken exactly as written (a password may contain # or a quote)
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        os.environ.setdefault(key, value)


def _env(name: str, default: str = "") -> str:
    """A setting from the environment. Empty or blank counts as not set, so `JARVIS_WORKSPACE=` can't mean 'here'."""
    return (os.environ.get(name) or "").strip() or default


def _path_env(name: str, default) -> Path:
    path = Path(_env(name, str(default))).expanduser()
    return path if path.is_absolute() else Path.home() / path  # never relative to whichever folder Jarvis was started in


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default  # a typo in .env must not stop Jarvis from starting


_load_env_file()
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")  # secret: never print or log
BASE_URL = "https://openrouter.ai/api/v1"
MODEL = _env("JARVIS_MODEL", "openai/gpt-4o-mini")
MIC_DEVICE = _env("JARVIS_MIC", "default")  # ALSA name; list with `arecord -L`
VOICE_FILE = ROOT / "voices" / f"{_env('JARVIS_VOICE', 'en_GB-alan-medium')}.onnx"  # Jarvis's speaking voice (Piper)
TTS_ENGINE = _env("JARVIS_TTS", "edge").lower()  # edge (online, natural; falls back to piper) or piper (offline only)
EDGE_VOICE = _env("JARVIS_EDGE_VOICE", "en-GB-RyanNeural")
VAD = _env("JARVIS_VAD", "neural").lower()  # how hands-free hearing tells speech from noise: neural (Silero) or energy (loudness)
WHISPER_MODEL = _env("JARVIS_STT_MODEL", "base.en")  # downloads ~150 MB on first voice use
MEMORY_DB = _path_env("JARVIS_MEMORY", ROOT / "jarvis_memory.db")  # SQLite memory file
WAKE_WORD = (os.environ.get("JARVIS_WAKE_WORD", "jarvis").strip().lower().split() or [""])[-1]  # one word: "hey jarvis" -> jarvis  # empty = answer everything it hears
USER_NAME = _env("JARVIS_USER_NAME")  # used to sign emails
WORKSPACE = _path_env("JARVIS_WORKSPACE", "~/jarvis_workspace")  # the only place files are created
KNOWLEDGE = _path_env("JARVIS_KNOWLEDGE", "~/jarvis_knowledge")  # documents Jarvis answers from (read only)
SMTP_HOST = _env("JARVIS_SMTP_HOST")  # empty = open a Gmail draft instead of sending
SMTP_PORT = _int_env("JARVIS_SMTP_PORT", 587)
IMAP_HOST = _env("JARVIS_IMAP_HOST")  # empty = Jarvis can't read mail; Gmail: imap.gmail.com (logs in with the SMTP user and password)
SMTP_USER = _env("JARVIS_SMTP_USER")
SMTP_PASSWORD = os.environ.get("JARVIS_SMTP_PASSWORD", "")  # exactly as typed: no stripping  # secret: never print or log
# Browser automation. Empty profile = a clean throwaway browser (no logins). A folder = a saved profile, so sites you
# logged into by hand stay logged in for Jarvis too; riskier, because Jarvis can then act inside those accounts.
BROWSER_PROFILE = str(_path_env("JARVIS_BROWSER_PROFILE", "")) if _env("JARVIS_BROWSER_PROFILE") else ""
BROWSER_HEADLESS = os.environ.get("JARVIS_BROWSER_HEADLESS", "").lower() in ("1", "true", "yes")  # default: visible window

# Secrets live in these constants only. Take them out of the environment so that every program Jarvis starts
# (apps, terminals, Claude Code) can't inherit them.
for _secret in ("OPENROUTER_API_KEY", "JARVIS_SMTP_PASSWORD"):
    os.environ.pop(_secret, None)

# Each app is a LIST: program name first, then its arguments. Never a single string.
DEFAULT_APPS = {
    "vscode": ["code"],
    "calculator": ["gnome-calculator"],
    "file_manager": ["nautilus"],
}
DEFAULT_WEBSITES = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "github": "https://github.com",
}   
DEFAULT_FOLDERS = {"jarvis": str(ROOT)}

# Program used to open a folder (xdg-open uses your desktop's default file manager).
FOLDER_OPENER = ["xdg-open"]


def is_valid_url(url) -> bool:
    parts = urlparse(url) if isinstance(url, str) else None
    return bool(parts and parts.scheme in ("http", "https") and parts.hostname)


def _is_command(cmd) -> bool:
    return isinstance(cmd, list) and bool(cmd) and all(isinstance(c, str) and c for c in cmd)


def build(overrides: dict):
    """Merge user overrides over the defaults and validate them. Raises ValueError."""
    apps = {**DEFAULT_APPS, **overrides.get("apps", {})}
    websites = {**DEFAULT_WEBSITES, **overrides.get("websites", {})}
    folders = {**DEFAULT_FOLDERS, **overrides.get("folders", {})}

    for name, cmd in apps.items():
        if not _is_command(cmd):
            raise ValueError(f"apps.{name} must be a list like [\"code\"], got {cmd!r}")
    for name, url in websites.items():
        if not is_valid_url(url):
            raise ValueError(f"websites.{name} must be an http(s) URL, got {url!r}")
    folders = {name: str(Path(p).expanduser().resolve()) for name, p in folders.items()}

    return (
        {k.lower(): v for k, v in apps.items()},
        {k.lower(): v for k, v in websites.items()},
        {k.lower(): v for k, v in folders.items()},
    )


def build_contacts(overrides: dict) -> dict:
    """Name -> email address. Jarvis may only email people listed here. Raises ValueError."""
    contacts = {k.lower(): v for k, v in overrides.get("contacts", {}).items()}
    for name, address in contacts.items():
        if not (isinstance(address, str) and re.fullmatch(r"[^@\s,;<>.]+(\.[^@\s,;<>.]+)*@[^@\s,;<>.]+(\.[^@\s,;<>.]+)+", address)):
            raise ValueError(f"contacts.{name} must be one email address, got {address!r}")
    return contacts


def read_overrides() -> dict:
    """jarvis.json as a dict ({} if there is none). A broken file is explained, not shown as a traceback."""
    path = ROOT / "jarvis.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError) as error:
        raise SystemExit(f"jarvis.json can't be read ({error}). Fix it, or delete it to start fresh.") from None
    if not isinstance(data, dict) or any(not isinstance(data.get(k, {}), dict) for k in ("apps", "websites", "folders", "contacts")):
        raise SystemExit('jarvis.json must be an object whose "apps", "websites", "folders" and "contacts" are objects.')
    return data


_read_overrides = read_overrides


_overrides = read_overrides()
try:
    APPS, WEBSITES, FOLDERS = build(_overrides)
    CONTACTS = build_contacts(_overrides)
except ValueError as _error:
    raise SystemExit(f"jarvis.json problem: {_error}") from None
