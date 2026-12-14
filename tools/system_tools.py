"""Read-only system status (stdlib, no psutil) and speaker volume through PipeWire's wpctl."""
import os
import re
import shutil
import subprocess
from pathlib import Path

SINK = "@DEFAULT_AUDIO_SINK@"
GB = 1024**3


def _meminfo() -> dict:
    """/proc/meminfo values in bytes."""
    info = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, _, rest = line.partition(":")
        info[key] = int(rest.split()[0]) * 1024
    return info


def _battery() -> str | None:
    for bat in sorted(Path("/sys/class/power_supply").glob("BAT*")):
        try:
            return f"Battery {(bat / 'capacity').read_text().strip()}%, {(bat / 'status').read_text().strip().lower()}."
        except OSError:
            continue
    return None  # desktop: no battery


def system_status() -> str:
    cpus = os.cpu_count() or 1
    load = os.getloadavg()[0] / cpus * 100
    mem = _meminfo()
    used = (mem["MemTotal"] - mem["MemAvailable"]) / GB
    disk = shutil.disk_usage(Path.home())
    minutes = int(float(Path("/proc/uptime").read_text().split()[0]) // 60)
    parts = [
        f"CPU load {load:.0f}% across {cpus} cores.",
        f"Memory {used:.1f} of {mem['MemTotal'] / GB:.1f} GB used.",
        f"Disk {disk.free / GB:.0f} GB free of {disk.total / GB:.0f} GB.",
        _battery(),
        f"Up {minutes // 60} h {minutes % 60} min.",
    ]
    return " ".join(p for p in parts if p)


def _wpctl(*args) -> subprocess.CompletedProcess:
    return subprocess.run(["wpctl", *args], capture_output=True, text=True, timeout=5)


def set_volume(level: str) -> str:
    """level: 0-100, 'up', 'down', 'mute', 'unmute'."""
    if shutil.which("wpctl") is None:
        return "Volume control needs wpctl (PipeWire). Install it: sudo apt install wireplumber"
    level = level.strip().lower().rstrip("%")
    if level in ("mute", "unmute"):
        args = ("set-mute", SINK, "1" if level == "mute" else "0")
    elif level in ("up", "down"):
        args = ("set-volume", "-l", "1.0", SINK, "10%+" if level == "up" else "10%-")
    elif re.fullmatch(r"[0-9]{1,3}", level) and int(level) <= 100:  # ASCII digits only: '٣' or '²' pass isdigit() but aren't numbers we can use
        args = ("set-volume", SINK, f"{int(level)}%")
    else:
        return "Volume must be 0 to 100, 'up', 'down', 'mute' or 'unmute'."
    done = _wpctl(*args)
    if done.returncode != 0:
        return f"Could not change the volume: {done.stderr.strip() or 'wpctl failed'}"
    now = _wpctl("get-volume", SINK).stdout  # e.g. "Volume: 0.40 [MUTED]"
    m = re.search(r"([\d.]+)", now)
    return f"Volume is now {round(float(m[1]) * 100)}%{' (muted)' if 'MUTED' in now else ''}." if m else "Volume changed."
