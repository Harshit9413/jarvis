"""Wake word: a small always-on "hey jarvis" detector (openWakeWord), so Whisper only runs after you call Jarvis.

Measured on test voices: "Hey Jarvis" scores 1.00; normal talk, Jarvis's own sentences and noise score ~0.00.
"Jarvis" alone is unreliable: say "Hey Jarvis". Lookalikes such as "Hey Travis" reached ~0.8 in noise, so if
it wakes by mistake raise JARVIS_WAKE_THRESHOLD (e.g. 0.7); if it misses you, lower it (e.g. 0.3).
The model is bundled with openwakeword (offline). Its licence is non-commercial: fine for personal use.
"""
import os
import subprocess
from collections import deque
from itertools import chain

import numpy as np

from voice import speech_to_text as stt

THRESHOLD = float(os.environ.get("JARVIS_WAKE_THRESHOLD", "0.5"))
FRAME = 1280  # 80 ms at 16 kHz: the step openWakeWord works in
COMMAND_WAIT = 5  # after "hey jarvis", seconds to start speaking the command
PREROLL = 10  # 100 ms chunks kept from before the detector fired: it fires ~0.5 s late, mid-way into the command
_model = None


def available() -> bool:
    try:
        import openwakeword  # noqa: F401
    except ImportError:
        return False
    return True


def _get_model():
    global _model
    if _model is None:
        import openwakeword
        from openwakeword.model import Model

        _model = Model(wakeword_model_paths=[openwakeword.models["hey_jarvis"]["model_path"]])
    return _model


def detect(chunks, stop=lambda: False, max_wait: float | None = None, quiet=None, recent=None) -> bool:
    """Feed int16 audio chunks until "hey jarvis" is heard (True), or stop(), max_wait s or the audio runs out (False).
    quiet: the speech recorder's background-noise memory, kept up to date while we wait, so the command recorded
    right after the wake word isn't mistaken for background noise. recent: a deque that keeps the latest chunks."""
    model = _get_model()
    model.reset()  # forget audio from the last call
    buf = np.zeros(0, np.int16)
    waited = 0.0
    for chunk in chunks:
        if stop():
            return False
        if quiet is not None:
            quiet.append(float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2))))  # same loudness measure as stt
        if recent is not None:
            recent.append(chunk)
        buf = np.concatenate([buf, chunk])
        while len(buf) >= FRAME:
            score = max(model.predict(buf[:FRAME]).values())
            buf = buf[FRAME:]
            if score >= THRESHOLD:
                model.reset()
                return True
        waited += len(chunk) / stt.RATE
        if max_wait is not None and waited >= max_wait:
            return False
    return False


def _open_mic():
    mic = stt._arecord(subprocess.PIPE)
    return mic, stt._mic_chunks(mic)


def _close_mic(mic) -> None:
    mic.terminate()
    try:
        mic.wait(timeout=2)
    except subprocess.TimeoutExpired:
        mic.kill()
        mic.wait()
    mic.stdout.close()


def listen_for_command(max_wait: float = 8, on_wake=lambda: None) -> str | None:
    """Wait up to max_wait s for "hey jarvis", then record what follows on the same mic stream (so words said
    straight after it aren't lost) and transcribe it. None = nobody called Jarvis; "" = called, but no command."""
    mic, chunks = _open_mic()
    try:
        recent = deque(maxlen=PREROLL)
        if not detect(chunks, max_wait=max_wait, quiet=stt._quiet, recent=recent):
            return None
        on_wake()
        pcm = stt.endpoint(chain(recent, chunks), COMMAND_WAIT, stt._quiet)
    finally:
        _close_mic(mic)
    if not pcm:
        return ""
    text = stt.transcribe(pcm)
    rest = stt.strip_wake_word(text, "jarvis")  # the pre-roll usually holds "hey Jarvis" itself
    return text if rest is None else rest


def heard_while(busy) -> bool:
    """Listen for "hey jarvis" while busy() is true (e.g. while Jarvis talks). True = someone called it."""
    mic, chunks = _open_mic()
    try:
        return detect(chunks, stop=lambda: not busy())
    finally:
        _close_mic(mic)
