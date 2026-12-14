"""Play a song on YouTube: find the video with yt-dlp (nothing is downloaded) and open its page in your default browser."""
import re
import threading

from tools.browser_tools import _open

_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
SEARCH_RESULTS = 8
MIN_SECONDS, MAX_SECONDS = 60, 3600  # skips clips and hours-long compilations
HARD_CAP_SECONDS = 25  # yt-dlp's socket_timeout is per network call, so also cap the whole lookup


class _Silent:
    """yt-dlp logger that drops everything; it prints errors to stderr even when quiet."""
    debug = warning = error = staticmethod(lambda message: None)


def _lookup(query: str):
    """Runs in a worker thread. Returns the search entries, or the exception that stopped it."""
    try:
        import yt_dlp  # imported late: it is slow to load, and a missing package must not break startup
        options = {"quiet": True, "no_warnings": True, "logger": _Silent(), "skip_download": True,
                   "extract_flat": True, "socket_timeout": 15}
        with yt_dlp.YoutubeDL(options) as ydl:
            return ydl.extract_info(f"ytsearch{SEARCH_RESULTS}:{query}", download=False).get("entries") or []
    except Exception as error:
        return error


def _is_regular(entry: dict) -> bool:
    # Flat results have no duration for live/upcoming streams. Shorts are only recognisable by their URL.
    seconds = entry.get("duration")
    return (isinstance(seconds, (int, float)) and MIN_SECONDS <= seconds <= MAX_SECONDS
            and "/shorts/" not in str(entry.get("url")))


def play_youtube(query: str) -> str:
    query = " ".join(query.split())
    if not 0 < len(query) <= 200:
        return "A song or video request must be 1 to 200 characters."

    found = []
    worker = threading.Thread(target=lambda: found.append(_lookup(query)), daemon=True)
    worker.start()
    worker.join(HARD_CAP_SECONDS)
    if not found:
        return f"The YouTube lookup for '{query}' timed out. Nothing was opened."
    entries = found[0]
    if isinstance(entries, ImportError):
        return "Playing from YouTube needs the yt-dlp package (pip install yt-dlp)."
    if isinstance(entries, Exception):
        return f"Could not search YouTube ({type(entries).__name__}); the network may be down or YouTube refused the lookup."

    # Only the 11-character id is taken from the results; the URL is built here.
    videos = [e for e in entries if isinstance(e, dict) and isinstance(e.get("id"), str) and _VIDEO_ID.fullmatch(e["id"])]
    if not videos:
        return f"No YouTube video found for '{query}'."
    video = next((v for v in videos if _is_regular(v)), videos[0])  # nothing regular: take the top hit

    # The title is untrusted text that goes back to the AI: printable characters only, short.
    title = "".join(c if c.isprintable() else " " for c in str(video.get("title") or ""))
    title = " ".join(title.split())[:100] or "untitled"
    return _open(f"https://www.youtube.com/watch?v={video['id']}", f"YouTube video '{title}'")
