"""Jarvis HUD: an animated control screen in your browser, served from this computer only.

    python -m ui.server              start it and open the browser
    python -m ui.server --no-browser
    python -m ui.server --lan        also open it from your phone/laptop at http://<your IP>:8765 (PIN needed)

Safety: by default it listens on 127.0.0.1 only. With --lan, other devices must enter JARVIS_UI_PIN first
(5 wrong tries lock it for a minute); this computer never needs the PIN. Every /api call must carry a random
token that is written into the page this server serves, so other websites open in your browser can't drive
Jarvis. Host headers that are domain names are refused (blocks DNS-rebinding tricks).
"""
import argparse
import html
import ipaddress
import json
import logging
import os
import queue
import re
import secrets
import socket
import stat
import sys
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import config
from tools import confirm, hologram_tools
from voice.speech_to_text import is_no, is_yes, strip_wake_word

PORT = 8765
PAGE = Path(__file__).with_name("index.html")
HOLO_ROOT = Path(__file__).with_name("holo")  # the only folder /holo/... serves from (plus the user's models)
HOLO_TYPES = {  # the only file types /holo/... serves
    ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".json": "application/json",
    ".wasm": "application/wasm", ".glb": "model/gltf-binary", ".task": "application/octet-stream",
}
CHUNK = 64 * 1024
MAX_HOLO, HOLO_LIVE_SECONDS = 50, 3  # queued page commands; a page that polled this recently counts as open
# The page may only talk to this server and show local images: even a hostile 3D model or script in the page can't
# send anything to the internet (fonts are style/font loads, which this doesn't touch).
PAGE_CSP = "connect-src 'self'; img-src 'self' data: blob:"
HOLO_EXPIRE_SECONDS = 15  # a hologram command nobody picked up by then is dropped, not run whenever the screen opens
TOKEN = secrets.token_urlsafe(32)
CONFIRM_SECONDS = 60  # unanswered confirmation = no
MAX_BODY = 64_000
SESSION = secrets.token_urlsafe(32)  # cookie another device gets after the right PIN; new on every start
MAX_PIN_TRIES, PIN_LOCK_SECONDS = 5, 60
LOGIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>J.A.R.V.I.S.</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#03070d;color:#cfefff;
font-family:system-ui,sans-serif}form{display:grid;gap:14px;padding:28px;border:1px solid #4fd8ff55;width:min(88vw,320px)}
h1{margin:0;font-size:18px;letter-spacing:.3em;color:#4fd8ff}input,button{font:inherit;padding:12px;background:#071420;
color:#cfefff;border:1px solid #4fd8ff}button{cursor:pointer;color:#4fd8ff;letter-spacing:.2em}p{margin:0;color:#ff5d6c;min-height:1em}
</style></head><body><form method="post" action="/login"><h1>J.A.R.V.I.S.</h1>
<input name="pin" type="password" autocomplete="current-password" placeholder="PIN" aria-label="PIN" autofocus required>
<button>UNLOCK</button><p>__ERROR__</p></form></body></html>"""


class State:
    """What the page polls: tool-call log lines, any yes/no question waiting for the human, and hologram commands."""

    def __init__(self):
        self.lock = threading.Lock()
        self.events = []
        self.question = None
        self.answer = None
        self.answered = threading.Event()
        self.holo = []  # commands from the hologram tools; the page's next poll takes them all
        self.holo_at = []  # when each one was queued (monotonic), so a stale command never switches the camera on later
        self.last_poll = float("-inf")  # time.monotonic() of the page's last /api/state poll

    def log(self, text: str) -> None:
        print(" ", text, flush=True)
        with self.lock:
            self.events = (self.events + [text])[-200:]

    def push_holo(self, command: dict) -> bool:
        """hologram_tools' sink. Queues the command; True if a page polled recently, so someone will see it."""
        with self.lock:
            now = time.monotonic()
            self.holo = (self.holo + [command])[-MAX_HOLO:]
            self.holo_at = (self.holo_at + [now])[-MAX_HOLO:]
            return now - self.last_poll < HOLO_LIVE_SECONDS

    def take_holo(self) -> list:
        """The page's poll: every queued command that is still fresh. Call with self.lock held."""
        now = time.monotonic()
        fresh = [c for c, at in zip(self.holo, self.holo_at) if now - at <= HOLO_EXPIRE_SECONDS]
        self.holo, self.holo_at, self.last_poll = [], [], now
        return fresh

    def ask(self, question: str, voice=None) -> bool:
        """confirm.ask() lands here: show the question in the page, then take a spoken yes/no
        (voice(question) -> True/False/None) or a click, whichever comes first."""
        with self.lock:
            self.question, self.answer = question, None
            self.answered.clear()
        spoken = voice(question) if voice else None
        with self.lock:
            if spoken is not None and not self.answered.is_set():
                self.answer = spoken
                self.answered.set()
        self.answered.wait(CONFIRM_SECONDS)
        with self.lock:
            yes, self.question = self.answer is True, None
        self.log(f"confirmation {'approved' if yes else 'declined'}: {question}")
        return yes


class _LogToState(logging.Handler):
    def __init__(self, state):
        super().__init__()
        self.state = state

    def emit(self, record):
        self.state.log(record.getMessage())


def single_thread_brain(make_jarvis):
    """SQLite only works on the thread that opened it, so Jarvis gets one thread of its own.
    Returns handle(text) -> reply, callable from any request thread."""
    pool = ThreadPoolExecutor(max_workers=1)
    jarvis = pool.submit(make_jarvis).result()
    return lambda text, on_text=None: pool.submit(jarvis.handle, text, on_text).result()


class Speaker:
    """Speaks a reply sentence by sentence while the AI is still writing it, so the first words come out early.
    speak(sentence) says one sentence; stop() silences the current one; watch(active) -> True if the user said
    "hey jarvis" while active() (None = can't listen while talking). prefetch(sentence) gets its audio ready early."""

    SENTENCE_END = re.compile(r"(?<=[.!?;:])\s+|\n+")

    def __init__(self, speak, stop, watch=None, prefetch=lambda sentence: None):
        self._speak, self._stop, self._watch, self._prefetch = speak, stop, watch, prefetch
        self._thread = None
        self.cut = False

    def start(self) -> None:
        self.cut, self._buffer, self._fed, self._queue = False, "", False, queue.Queue()
        self._thread = threading.Thread(target=self._talk, daemon=True)
        self._thread.start()

    def feed(self, piece: str) -> None:
        """Text as it streams in; every finished sentence is queued for speaking at once."""
        self._fed = True
        *done, self._buffer = self.SENTENCE_END.split(self._buffer + piece)
        for sentence in done:
            self._add(sentence)

    def finish(self, reply: str) -> None:
        if not self._fed:  # nothing streamed (an error message, say): speak the whole reply
            self._buffer = reply
        self._add(self._buffer)
        self._queue.put(None)

    def _add(self, sentence: str) -> None:
        if sentence := sentence.strip():
            self._prefetch(sentence)  # audio downloads while earlier sentences play: no gap between them
            self._queue.put(sentence)

    def cancel(self) -> None:
        self.cut = True
        self._stop()

    def wait(self) -> bool:
        """Block until everything is said (or cut off). True if the user interrupted."""
        if self._thread:
            self._thread.join()
        return self.cut

    def _talk(self) -> None:
        talking = threading.Event()
        while (sentence := self._queue.get()) is not None:
            if self.cut:
                continue  # drain without speaking
            if self._watch and not talking.is_set():  # first sentence: start listening for "hey jarvis"
                talking.set()
                threading.Thread(target=lambda: self._watch(talking.is_set) and self.cancel(), daemon=True).start()
            self._speak(sentence)
        talking.clear()


def _is_local(address: str) -> bool:
    return ipaddress.ip_address(address).is_loopback


def _good_host(host: str, port: int) -> bool:
    """localhost or a bare IP, on our port. Real domain names are refused: that is what DNS rebinding needs."""
    name, _, given = (host or "").rpartition(":")
    if given != str(port):
        return False
    try:
        ipaddress.ip_address(name.strip("[]"))
    except ValueError:
        return name == "localhost"
    return True


def _open_plain(root: Path, parts: list, limit=None):
    """Open root/<parts> for reading, but only a regular file (never a symlink, folder or device) that stays inside
    root and is at most `limit` bytes. Returns (file, stat) or None."""
    if not parts or any(not p or p.startswith(".") or "\\" in p or "\0" in p for p in parts):  # also rules out ".." and "//"
        return None
    try:
        folder = root.joinpath(*parts[:-1]).resolve(strict=True)  # follows symlinked folders, so escapes show up here
        if not folder.is_relative_to(root.resolve(strict=True)):
            return None
        fd = os.open(folder / parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)  # NONBLOCK: a FIFO can't hang us
    except (OSError, ValueError, RuntimeError):
        return None
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or (limit is not None and info.st_size > limit):
        os.close(fd)
        return None
    return os.fdopen(fd, "rb"), info


def holo_models() -> dict:
    """What the page can show: the built-in models and the .glb files in the workspace models folder."""
    return {
        "builtin": [{"id": name, "label": name.title()} for name in hologram_tools.MODEL_IDS],
        "user": [{"id": f"user:{s}", "label": s, "url": f"/holo/user/{s}.glb"} for s in hologram_tools.user_models()],
    }


def make_handler(handle, state, listen, speak, pin=None, stop=lambda: None, listen_wake=None, speaker=None):
    """pin: required from other devices (--lan). None = this computer only.
    speak(text) returns True if someone interrupted it. stop() silences it. listen_wake(on_wake) waits for
    "hey jarvis" and returns the command after it (None = not called); None = no wake-word engine installed.
    speaker: a Speaker, so /api/chat {"speak": true} talks while the AI is still writing."""
    busy = threading.Lock()  # one request to the brain at a time
    port = PORT
    guard = {"fails": 0, "locked_until": 0.0, "lock": threading.Lock()}

    class Handler(BaseHTTPRequestHandler):
        timeout = 60  # a client that stalls mid-request can't hold a thread forever (waiting for Jarvis to answer is not affected)

        def log_message(self, *args):
            pass

        def _send(self, code, body, kind="application/json", headers=()):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for name, value in headers:
                self.send_header(name, value)
            try:
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass  # tab closed or reloaded before the answer came back: nobody left to tell

        def _signed_in(self) -> bool:
            """This computer always; another device only after the right PIN gave it the session cookie."""
            if _is_local(self.client_address[0]):
                return True
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get("jarvis_session")
            return bool(pin and cookie and secrets.compare_digest(cookie.value, SESSION))

        def _login(self, error="", code=200):
            page = LOGIN_PAGE.replace("__ERROR__", html.escape(error))
            self._send(code, page.encode(), "text/html; charset=utf-8")

        def _check_pin(self):
            length = int(self.headers.get("Content-Length") or 0)
            given = parse_qs(self.rfile.read(min(length, 1000)).decode(errors="replace")).get("pin", [""])[0]
            with guard["lock"]:
                wait = guard["locked_until"] - time.monotonic()
                if wait > 0:
                    return self._login(f"Too many wrong PINs. Try again in {int(wait) + 1} s.", 429)
                if not (pin and secrets.compare_digest(given.encode(), pin.encode())):
                    guard["fails"] += 1
                    if guard["fails"] >= MAX_PIN_TRIES:
                        guard["fails"], guard["locked_until"] = 0, time.monotonic() + PIN_LOCK_SECONDS
                    state.log(f"wrong HUD PIN from {self.client_address[0]}")
                    return self._login("Wrong PIN.", 401)
                guard["fails"] = 0
            state.log(f"HUD opened from {self.client_address[0]}")
            cookie = f"jarvis_session={SESSION}; HttpOnly; SameSite=Strict; Path=/"
            self._send(303, b"", "text/plain", headers=[("Location", "/"), ("Set-Cookie", cookie)])

        def _allowed(self, api: bool) -> bool:
            if not _good_host(self.headers.get("Host"), port):
                self._send(403, {"error": "bad host"})
                return False
            if api and not self._signed_in():
                self._send(403, {"error": "sign in first"})
                return False
            if api and not secrets.compare_digest(self.headers.get("X-Jarvis-Token", ""), TOKEN):
                self._send(403, {"error": "bad token"})
                return False
            return True

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 <= length <= MAX_BODY:
                return {}
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                return {}
            return body if isinstance(body, dict) else {}

        def do_GET(self):
            if self.path == "/":
                if not self._allowed(api=False):
                    return
                if not self._signed_in():
                    return self._login() if pin else self._send(403, {"error": "this computer only"})
                self._send(200, PAGE.read_text().replace("__TOKEN__", TOKEN).encode(), "text/html; charset=utf-8",
                           headers=[("Content-Security-Policy", PAGE_CSP)])
            elif self.path.startswith("/api/state"):
                if self._allowed(api=True):
                    with state.lock:  # the poll takes every queued hologram command, and shows a page is open
                        reply = {"events": state.events, "question": state.question, "holo": state.take_holo()}
                    self._send(200, reply)
            elif urlsplit(self.path).path == "/api/holo/models":
                if self._allowed(api=True):
                    self._send(200, holo_models())
            elif self.path.startswith("/holo/"):
                self._holo()
            else:
                self._send(404, {"error": "not found"})

        def do_HEAD(self):
            self._holo(head=True) if self.path.startswith("/holo/") else self._send(404, b"")

        def _holo(self, head=False):
            """/holo/<file>: the hologram page's scripts, styles and models, and /holo/user/<name>.glb. Same Host and
            sign-in rules as the page itself; no token, because <script> and import can't send one."""
            if not self._allowed(api=False):
                return
            if not self._signed_in():
                return self._send(403, {"error": "sign in first"})
            parts = unquote(urlsplit(self.path).path[len("/holo/"):]).split("/")
            if parts[0] == "user":  # the user's own models, from the workspace models folder only
                name = parts[1] if len(parts) == 2 else ""
                valid = hologram_tools.USER_MODEL.fullmatch(name)
                opened = valid and _open_plain(hologram_tools.models_dir(), [name], hologram_tools.MAX_MODEL_BYTES)
                kind, cache = HOLO_TYPES[".glb"], "no-cache"
            else:
                kind = HOLO_TYPES.get(Path(parts[-1]).suffix.lower())
                opened = kind and _open_plain(HOLO_ROOT, parts)
                cache = "public, max-age=31536000, immutable" if parts[0] == "vendor" else "no-cache"  # vendor/ is pinned
            if not opened:
                return self._send(404, {"error": "not found"})
            file, info = opened
            with file:
                etag = f'"{info.st_size:x}-{info.st_mtime_ns:x}"'
                unchanged = etag in [t.strip() for t in self.headers.get("If-None-Match", "").split(",")]
                self.send_response(304 if unchanged else 200)
                for header, value in (("Content-Type", kind), ("Cache-Control", cache), ("ETag", etag),
                                      ("X-Content-Type-Options", "nosniff")):
                    self.send_header(header, value)
                if not unchanged:
                    self.send_header("Content-Length", str(info.st_size))
                try:
                    self.end_headers()
                    left = 0 if head or unchanged else info.st_size  # never send more than we promised
                    while left > 0 and (chunk := file.read(min(CHUNK, left))):
                        self.wfile.write(chunk)
                        left -= len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # tab closed while a big file was streaming

        def do_POST(self):
            if self.path == "/login":
                return self._check_pin() if _good_host(self.headers.get("Host"), port) else self._send(403, {"error": "bad host"})
            if not self._allowed(api=True):
                return
            body = self._body()
            if self.path == "/api/confirm":
                with state.lock:
                    if state.question is not None and not state.answered.is_set():  # first answer counts
                        state.answer = body.get("yes") is True
                        state.answered.set()
                return self._send(200, {})
            if self.path == "/api/speak":
                if body.get("wait") is True:  # the streamed reply: wait until it has all been said
                    interrupted = speaker.wait() if speaker else False
                else:
                    text = body.get("text")
                    interrupted = bool(isinstance(text, str) and text.strip() and speak(text[:2000]))
                if interrupted:
                    state.log("interrupted: stopped talking")
                return self._send(200, {"interrupted": interrupted})
            if self.path == "/api/stop":
                if speaker:
                    speaker.cancel()
                stop()
                return self._send(200, {})
            if self.path not in ("/api/chat", "/api/listen"):
                return self._send(404, {"error": "not found"})
            if not busy.acquire(blocking=False):
                return self._send(409, {"error": "Jarvis is busy with the last request."})
            try:
                if self.path == "/api/listen" and body.get("wake") is True and listen_wake:
                    try:  # the wake-word engine listens; Whisper runs only after "hey jarvis"
                        command = listen_wake(lambda: state.log("wake word heard"))
                    except RuntimeError as error:
                        return self._send(200, {"text": "", "command": None, "error": str(error)})
                    if command:
                        state.log(f"heard: {command}")
                    return self._send(200, {"text": command or "", "command": command})
                if self.path == "/api/listen":
                    try:
                        text = listen()
                    except RuntimeError as error:  # mic problem: tell the page, keep running
                        return self._send(200, {"text": "", "command": None, "error": str(error)})
                    # right after a reply no wake word is needed; otherwise "Jarvis, ..." starts a command
                    command = strip_wake_word(text, config.WAKE_WORD)
                    if command is None and body.get("follow_up") is True:
                        command = text
                    if text:  # shown in the System Log, so a misheard wake word is visible
                        state.log(f"heard: {text}" + ("" if command is not None else f"  (ignored: doesn't start with '{config.WAKE_WORD}')"))
                    return self._send(200, {"text": text, "command": command if text else None})
                text = body.get("text")
                if not isinstance(text, str) or not 0 < len(text.strip()) <= 2000:
                    return self._send(400, {"error": "Say something (up to 2000 characters)."})
                if speaker and body.get("speak") is True:  # start speaking each sentence as soon as it's written
                    speaker.start()
                    reply = ""
                    try:
                        reply = handle(text.strip(), speaker.feed)
                    finally:
                        speaker.finish(reply)
                    return self._send(200, {"reply": reply, "speaking": True})
                self._send(200, {"reply": handle(text.strip())})
            finally:
                busy.release()

    return Handler


def main():
    parser = argparse.ArgumentParser(prog="python -m ui.server", description="Jarvis HUD in your browser")
    parser.add_argument("--no-browser", action="store_true", help="don't open the browser")
    parser.add_argument("--lan", action="store_true", help="also reachable from other devices at your IP (needs JARVIS_UI_PIN)")
    args = parser.parse_args()
    if not config.OPENROUTER_API_KEY:
        sys.exit("No API key. Copy .env.example to .env and set OPENROUTER_API_KEY.")
    pin = os.environ.get("JARVIS_UI_PIN", "").strip() if args.lan else None
    if args.lan and len(pin) < 6:
        sys.exit("--lan needs a PIN of at least 6 characters. Add JARVIS_UI_PIN=... to .env")

    from agent import Jarvis
    from memory.database import Memory
    from voice import wake_word
    from voice.speech_to_text import record_utterance, transcribe
    from voice.text_to_speech import prefetch, speak, stop

    def listen() -> str:
        pcm = record_utterance(max_wait=8)  # stops by itself when you go quiet; '' if nobody spoke
        return transcribe(pcm) if pcm else ""

    has_wake = wake_word.available()
    if not has_wake:
        print("  (openwakeword not installed: wake word falls back to checking what Whisper heard)")

    def speak_interruptible(text: str) -> bool:
        """Speak; meanwhile listen for "hey jarvis", which cuts Jarvis off. True if that happened."""
        if not has_wake:
            speak(text)
            return False
        talking, cut = threading.Event(), threading.Event()
        talking.set()

        def watch():
            try:
                if wake_word.heard_while(talking.is_set):
                    cut.set()
                    stop()
            except RuntimeError:  # mic busy or missing: just can't interrupt this time
                pass

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            speak(text)
        finally:
            talking.clear()
            watcher.join(timeout=3)
        return cut.is_set()

    def listen_wake(on_wake):
        return wake_word.listen_for_command(max_wait=8, on_wake=on_wake)

    state = State()
    log = logging.getLogger("jarvis")
    log.setLevel(logging.INFO)
    log.addHandler(_LogToState(state))
    def voice_answer(question: str):
        speak(f"{question} Say yes or no.")
        try:
            heard = listen()
        except RuntimeError:
            return None
        state.log(f"heard for confirmation: {heard or '(nothing)'}")
        return True if is_yes(heard) else False if is_no(heard) else None  # unclear: wait for a click

    confirm.set_asker(lambda question: state.ask(question, voice_answer))
    hologram_tools.use(state.push_holo)
    handle = single_thread_brain(lambda: Jarvis(memory=Memory(config.MEMORY_DB)))

    try:
        server = ThreadingHTTPServer(("0.0.0.0" if args.lan else "127.0.0.1", PORT), make_handler(
            handle, state, listen, speak_interruptible, pin, stop=stop, listen_wake=listen_wake if has_wake else None,
            speaker=Speaker(speak, stop, wake_word.heard_while if has_wake else None, prefetch)))
    except OSError:
        sys.exit(f"Port {PORT} is busy. Is the Jarvis HUD already running?")
    url = f"http://127.0.0.1:{PORT}/"
    print(f"Jarvis HUD running at {url}  (Ctrl+C to stop)")
    if args.lan:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:  # finds the LAN address; sends nothing
            probe.connect(("8.8.8.8", 80))
            print(f"Other devices: http://{probe.getsockname()[0]}:{PORT}/  (PIN from JARVIS_UI_PIN)")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()
