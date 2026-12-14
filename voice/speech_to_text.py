"""Microphone -> text, offline. `arecord` (ALSA) records, Whisper (faster-whisper) turns the sound into words.

Two ways in: `listen()` is push-to-talk (it records until you press Enter); `listen_hands_free()` waits for speech and
stops by itself. Hands-free decides when you start and stop talking with a neural voice-activity detector (voice/vad.py,
Silero), which ignores fans, hiss and keyboard clicks; if it can't load, or JARVIS_VAD=energy, a plain loudness check is
used instead. Whisper's own Silero filter in transcribe() removes whatever noise still slips through.
"""
import os
import re
import select
import subprocess
import tempfile
from collections import deque
from difflib import SequenceMatcher

import numpy as np

import config
from voice.vad import load_detector

RATE = 16000  # samples per second; what Whisper expects
CHUNK = RATE // 10  # 100 ms: one voice-activity decision
# Endpointing, in 100 ms chunks: speech must last 0.3 s to count (shorter blips are ignored), 0.3 s before it is
# kept, 0.8 s of quiet ends the utterance, 20 s is the longest one.
ONSET, PREROLL, HANG, CAP = 3, 3, 8, 200
# Speech = louder (int16 RMS) than MIN_LEVEL and than RATIO x the quietest of the last WINDOW chunks (10 s), which is
# the background noise. Real rooms are not silent: one test mic idled at 200-700, so no fixed threshold works.
# The window is long so a talker's own loudness can't raise it (speech always pauses within 10 s). Cost: a steady
# new noise (fan, TV) is mistaken for speech for up to 10 s, once.
MIN_LEVEL, RATIO, WINDOW = 250, 3, 100
_quiet = deque(maxlen=WINDOW)  # recent loudness, kept across calls so every listen starts calibrated (loudness fallback)
_model = None
_detector = False  # the neural VAD once loaded; None if unavailable; False = not tried yet
HOTWORDS = ", ".join(filter(None, [config.WAKE_WORD.title(), "VS Code", "Claude Code", "YouTube", "GitHub", "Google", "Chrome"]))


def _mic_error() -> RuntimeError:
    return RuntimeError(f"Could not record from mic '{config.MIC_DEVICE}'. Try `arecord -L`, set JARVIS_MIC.")


def _arecord(stdout) -> subprocess.Popen:
    try:
        return subprocess.Popen(
            ["arecord", "-q", "-D", config.MIC_DEVICE, "-f", "S16_LE", "-r", str(RATE), "-c", "1", "-t", "raw"],
            stdout=stdout,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
    except FileNotFoundError:
        raise RuntimeError("`arecord` not found. Install it: sudo apt install alsa-utils") from None


def record() -> bytes:
    """Record from the mic until you press Enter. Returns raw 16 kHz, 16-bit, mono audio."""
    with tempfile.TemporaryFile() as out:  # arecord writes straight to a file, so nothing can overflow
        mic = _arecord(out)
        try:
            input("  Recording... press Enter when you're done. ")
            if mic.poll() is not None:
                raise _mic_error()
        finally:
            mic.terminate()
            mic.wait()
        out.seek(0)
        return out.read()


def _vad():
    """The neural speech detector, loaded once; None means "use loudness" (JARVIS_VAD=energy, or it couldn't load)."""
    global _detector
    if _detector is False:
        _detector = None if config.VAD == "energy" else load_detector()
    return _detector


def endpoint(chunks, max_wait: float | None = None, quiet: deque | None = None, vad=None) -> bytes | None:
    """Pure endpointing. `chunks`: iterator of ~100 ms int16 arrays. Returns one utterance as raw PCM, or None if
    speech did not start within `max_wait` seconds (or the audio ran out first). `vad(chunk, speaking) -> bool` says
    whether a chunk is speech; with none, loudness decides, and `quiet` carries the noise estimate between calls
    (the first chunk is assumed to be background)."""
    quiet = deque(maxlen=WINDOW) if quiet is None else quiet
    recent = deque(maxlen=ONSET + PREROLL)
    heard = hush = 0
    waited = 0.0
    speech = None
    for chunk in chunks:
        level = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))
        limit = max(MIN_LEVEL, RATIO * min(quiet, default=level))
        quiet.append(level)
        if speech is None:
            recent.append(chunk)
            voiced = vad(chunk, False) if vad else level > limit
            heard = heard + 1 if voiced else max(0, heard - 1)
            waited += len(chunk) / RATE
            if heard >= ONSET:
                speech = list(recent)
            elif max_wait is not None and waited >= max_wait and not heard:
                return None
        else:
            speech.append(chunk)
            voiced = vad(chunk, True) if vad else level > limit
            hush = 0 if voiced else hush + 1
            if hush >= HANG or len(speech) >= CAP:
                break
    return b"".join(c.tobytes() for c in speech) if speech else None


def _mic_chunks(mic):
    """Yield 100 ms chunks from arecord's pipe. Reads nonstop, so the pipe never backs up and audio is never old."""
    fd, buf = mic.stdout.fileno(), b""
    while True:
        if not select.select([fd], [], [], 3)[0]:  # a live mic sends audio constantly; silence on the wire = it died
            raise _mic_error()
        data = os.read(fd, 65536)
        if not data:  # arecord exited (unplugged, busy, wrong device)
            raise _mic_error()
        buf += data
        while len(buf) >= CHUNK * 2:
            yield np.frombuffer(buf[:CHUNK * 2], np.int16)
            buf = buf[CHUNK * 2:]


def record_utterance(max_wait: float | None = None) -> bytes | None:
    """Wait for speech, record until you stop talking. Returns raw PCM, or None if nobody spoke within `max_wait` s.
    A fresh arecord runs per call and is gone before this returns, so call it only while Jarvis is NOT speaking."""
    mic = _arecord(subprocess.PIPE)
    try:
        return endpoint(_mic_chunks(mic), max_wait, _quiet, _vad())
    finally:
        mic.terminate()
        try:
            mic.wait(timeout=2)
        except subprocess.TimeoutExpired:
            mic.kill()
            mic.wait()
        mic.stdout.close()


def transcribe(pcm: bytes) -> str:
    """Audio bytes (see record) -> text. Returns '' for silence."""
    global _model
    if _model is None:
        from faster_whisper import WhisperModel  # slow import; the model downloads on first use

        _model = WhisperModel(config.WHISPER_MODEL, device="cpu", compute_type="int8")
    audio = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768
    # vad_filter drops silence first; without it Whisper invents words like "Thank you." from quiet audio.
    # hotwords bias it toward words it otherwise mishears ("Jarvis" came out as "service", "VS Code" as "S code");
    # tested: noise and silence still give "".
    segments, _ = _model.transcribe(audio, language="en", beam_size=1, vad_filter=True, hotwords=HOTWORDS)
    return " ".join(s.text.strip() for s in segments).strip()


def listen() -> str:
    return transcribe(record())


def listen_hands_free(max_wait: float | None = None) -> str:
    """Wait for speech and transcribe it. '' if nobody spoke. Raises RuntimeError if the mic is unusable."""
    pcm = record_utterance(max_wait)
    return transcribe(pcm) if pcm else ""


def strip_wake_word(text: str, wake: str) -> str | None:
    """'Hey Jarvis, open vscode' -> 'open vscode'. None if text doesn't start with the (single-word) wake word.
    The first word is matched fuzzily because Whisper hears Jarvis as Jarvas, Jervis, Jarves...; no wake word = text as is."""
    if not wake:
        return text
    m = re.match(r"\W*(?:(?:hey|ok|okay)\b\W*)?([\w']+)\W*(.*)", text, re.I | re.S)
    if m and _sounds_like(m[1], wake):
        return m[2].strip()
    return None


def _sounds_like(word: str, wake: str) -> bool:
    """Whisper hears Jarvis as Jarvas, Jervis, Jaramis... but 'Davis', 'Paris' and 'Marvis' must not wake Jarvis:
    same first letter and a close spelling."""
    word, wake = word.lower(), wake.lower()
    return word[:1] == wake[:1] and SequenceMatcher(None, word, wake).ratio() >= 0.7


_YES = r"yes|yeah|yep|yup|sure|go ahead|send it|do it|confirm|confirmed|okay|ok|affirmative|absolutely|definitely|sounds good"
_NO = (r"no|nope|nah|cancel|don'?t|do not|not|never|stop|won'?t|wouldn'?t|didn'?t|can'?t|cannot|shouldn'?t|"
       r"wait|hold on|negative|abort|hang on")
# An approval is a SHORT answer made only of yes-words and polite filler. Anything else ("I won't confirm",
# "send it to whom?", "yes wait", "ok what is it") is not a yes: approvals fail closed.
_YES_FILLER = {"yes", "yeah", "yep", "yup", "sure", "okay", "ok", "affirmative", "absolutely", "definitely", "confirm",
               "confirmed", "go", "ahead", "send", "it", "do", "please", "sounds", "good", "right", "correct", "fine",
               "alright", "thanks", "thank", "you", "sir", "that", "is", "so", "yes,"}


def _says(words: str, text: str) -> bool:
    return re.search(rf"\b(?:{words})\b", text.lower().replace("’", "'")) is not None


def is_no(text: str) -> bool:
    return _says(_NO, text)


_BYE = {"bye", "bye-bye", "goodbye", "sleep", "goodnight", "night", "later"}
_BYE_FILLER = {"ok", "okay", "thanks", "thank", "you", "hey", "good", "go", "to", "now", "see", "for", "all",
               "that's", "thats", "that", "is", "it", "then", "alright", "sir"}


def is_goodbye(text: str, wake: str = config.WAKE_WORD) -> bool:
    """'Bye', 'ok bye Jarvis', 'thanks, go to sleep' -> True. Only short sign-offs: 'write a goodbye email' is a request."""
    words = [w for w in re.findall(r"[\w'-]+", text.lower().replace("’", "'"))
             if not (wake and _sounds_like(w, wake))]  # Jarvis, Jarvas, Jervis...
    return bool(words) and any(w in _BYE for w in words) and all(w in _BYE | _BYE_FILLER for w in words)


def is_yes(text: str, wake: str = config.WAKE_WORD) -> bool:
    """Spoken confirmation. Only a short answer made of yes-words ("yes", "yes please", "go ahead", "send it")
    counts; a question, a refusal, or anything else is False."""
    if "?" in text or is_no(text):
        return False
    words = [w for w in re.findall(r"[a-z']+", text.lower().replace("’", "'")) if not (wake and _sounds_like(w, wake))]
    return 0 < len(words) <= 5 and all(w in _YES_FILLER for w in words) and _says(_YES, " ".join(words))
