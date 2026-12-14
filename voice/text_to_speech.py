"""Text -> speech. JARVIS_TTS picks the voice engine, and any failure falls back down the list:

    edge   Microsoft neural voices. Natural, free, but ONLINE: your reply text goes to Microsoft.
    piper  Offline neural voice from voices/*.onnx. The fallback (and the choice with JARVIS_TTS=piper).
    (last resort) spd-say, the robotic one.
"""
import asyncio
import io
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor

import config

_loaded = {}  # voice file -> loaded Piper model
_warned = set()
_player = None  # the aplay that is speaking right now, so stop() can silence it
_stopped = threading.Event()
_downloads = {}  # (text, voice) -> Future of its mp3, fetched while the sentence before it is still playing
_fetcher = ThreadPoolExecutor(2)


def stop() -> None:
    """Silence Jarvis mid-sentence (stop button, or "Hey Jarvis" while it talks). Safe from any thread."""
    _stopped.set()
    _downloads.clear()
    player = _player
    if player and player.poll() is None:
        player.terminate()


def _play(chunks, rate: int) -> None:
    """Feed raw 16-bit mono samples to aplay (ALSA) and wait, so the mic never hears Jarvis."""
    global _player
    player = _player = subprocess.Popen(
        ["aplay", "-q", "-t", "raw", "-f", "S16_LE", "-c", "1", "-r", str(rate), "-"], stdin=subprocess.PIPE)
    try:
        for chunk in chunks:
            if _stopped.is_set():
                break
            player.stdin.write(chunk)
    finally:
        try:
            player.stdin.close()
        except BrokenPipeError:  # stop() killed aplay mid-write
            pass
        player.wait(timeout=120)


def _piper(text: str, voice_file=None) -> None:
    from piper import PiperVoice  # slow import, only needed here

    path = voice_file or config.VOICE_FILE
    if not path.exists():
        raise RuntimeError(f"voice file missing: {path.name}")
    if path not in _loaded:
        _loaded[path] = PiperVoice.load(path)
    voice = _loaded[path]
    _play((c.audio_int16_bytes for c in voice.synthesize(text)), voice.config.sample_rate)


def _download(text: str, voice_name: str) -> bytes:
    import edge_tts

    async def download() -> bytes:
        mp3 = bytearray()
        async for part in edge_tts.Communicate(text, voice_name).stream():
            if part["type"] == "audio":
                mp3 += part["data"]
        return bytes(mp3)

    return asyncio.run(asyncio.wait_for(download(), timeout=20))


def prefetch(text: str) -> None:
    """Start fetching a sentence's audio now, so it plays straight after the one before it instead of
    after a network round trip (the ~1 s pause at every . ! ?)."""
    key = (text, config.EDGE_VOICE)
    if config.TTS_ENGINE == "edge" and key not in _downloads:
        _downloads[key] = _fetcher.submit(_download, *key)


def _edge(text: str, voice_name=None) -> None:
    import av

    key = (text, voice_name or config.EDGE_VOICE)
    early = _downloads.pop(key, None)
    mp3 = early.result() if early else _download(*key)
    if not mp3:
        raise RuntimeError("no audio came back")
    resampler = av.AudioResampler(format="s16", layout="mono", rate=24000)  # mp3 -> raw samples, no ffmpeg needed

    frames = [f for frame in av.open(io.BytesIO(mp3)).decode(audio=0) for f in resampler.resample(frame)]
    pcm = b"".join(f.to_ndarray().tobytes() for f in frames + resampler.resample(None))
    _play([_trim(pcm, 24000)], 24000)


def _trim(pcm: bytes, rate: int, lead=0.05, tail=0.15) -> bytes:
    """Cut Edge's silent padding (~0.25 s before, ~0.9 s after every clip), which made each . ! ? a 1 s pause.
    Keeps a short natural breath between sentences."""
    import numpy as np

    samples = np.frombuffer(pcm, dtype=np.int16)
    loud = np.flatnonzero(np.abs(samples.astype(np.int32)) > 500)
    if not loud.size:
        return pcm
    start = max(0, loud[0] - int(lead * rate))
    return samples[start:loud[-1] + int(tail * rate)].tobytes()


def _spd(text: str) -> None:
    if shutil.which("spd-say"):
        subprocess.run(["spd-say", "-w", "--", text], timeout=60, check=False)  # -- : text is never an option


ENGINES = {"edge": _edge, "piper": _piper}


def speak(text: str) -> None:
    _stopped.clear()
    for name in dict.fromkeys([config.TTS_ENGINE, "piper"]):
        try:
            return ENGINES[name](text)
        except Exception as error:  # speech is nice-to-have: never crash Jarvis over it
            if _stopped.is_set():  # we were told to be quiet: don't retry in another voice
                return
            if name not in _warned:
                _warned.add(name)
                print(f"({name} voice unavailable: {error}; falling back)")
    if _stopped.is_set():
        return
    try:
        _spd(text)
    except (OSError, subprocess.TimeoutExpired):
        pass


def audition() -> None:
    """Say one sentence in every voice, naming each, so you can pick by ear."""
    for path in sorted((config.ROOT / "voices").glob("*.onnx")):
        print("piper:", path.stem)
        try:
            _piper(f"This is {path.stem.replace('_', ' ').replace('-', ' ')}. Good evening, I requested to open VS Code.", path)
        except Exception as error:  # one broken voice file shouldn't stop the tour
            print("  unavailable:", error)
    for name in ("en-GB-RyanNeural", "en-GB-ThomasNeural", "en-US-AndrewNeural", "en-US-GuyNeural"):
        print("edge:", name, " (needs internet)")
        try:
            _edge(f"This is {name.split('-', 2)[2].removesuffix('Neural')}. Good evening, I requested to open VS Code.", name)
        except Exception as error:
            print("  unavailable:", error)
            break
    print("robotic backup: spd-say")
    _spd("This is the robotic backup voice.")
