"""Voice activity detection (VAD): is this sound someone talking, or just noise?

Loudness alone can't tell. A fan, room hiss or keyboard clicks are loud too, so a loudness check "hears" speech that
isn't there, or never decides you have finished. Silero VAD is a tiny neural network (about 2 MB, it ships inside
faster-whisper, and runs on the CPU in well under a millisecond per 0.1 s of audio) trained to tell speech from noise.
"""
import numpy as np

WINDOW = 512  # samples (32 ms at 16 kHz): the size of piece the model looks at
# Hysteresis: it takes a fairly sure "speech" to START hearing you, but only a doubtful one to KEEP hearing you, so a
# quiet word or a breath in the middle of a sentence doesn't cut the recording short.
ENTER, STAY = 0.5, 0.35


class SpeechDetector:
    def __init__(self, model):
        self.model = model

    def probability(self, chunk: np.ndarray) -> float:
        """0 to 1: how sure the model is that this int16 audio (16 kHz) contains speech. Looks at the last 96 ms."""
        n = min(3, len(chunk) // WINDOW)
        if n == 0:
            return 0.0
        audio = chunk[len(chunk) - n * WINDOW:].astype(np.float32) / 32768.0
        if not np.isfinite(audio).all():
            return 0.0
        return float(np.max(self.model(audio)))

    def __call__(self, chunk: np.ndarray, speaking: bool) -> bool:
        return self.probability(chunk) >= (STAY if speaking else ENTER)


def load_detector():
    """The neural detector, or None if it can't be loaded (the caller then falls back to loudness)."""
    try:
        from faster_whisper.vad import get_vad_model  # imported here: it pulls in onnxruntime

        return SpeechDetector(get_vad_model())
    except Exception:
        return None
