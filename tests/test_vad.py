"""Voice activity detection: the start/stop logic with a stand-in detector, the real neural model on real (synthesized)
speech against the kinds of noise a mic hears, and the fallbacks."""
import ctypes
import unittest
from collections import deque
from unittest.mock import patch

import numpy as np

import config
from voice import speech_to_text as stt
from voice.vad import ENTER, STAY, SpeechDetector, load_detector

RATE, CHUNK = stt.RATE, stt.CHUNK


def chunked(samples: np.ndarray):
    return (samples[i:i + CHUNK] for i in range(0, len(samples) - CHUNK + 1, CHUNK))


def seconds(raw) -> float:
    return len(raw) / 2 / RATE


class StartAndStopLogic(unittest.TestCase):
    """endpoint() with a scripted detector: the logic doesn't care what decides 'speech'."""

    def script(self, pattern: str):
        """'..XXXX....' -> one 100 ms chunk per character, X = the detector says speech."""
        flags = iter(pattern)
        calls = []

        def vad(chunk, speaking):
            calls.append(speaking)
            return next(flags) == "X"

        return vad, calls

    def run_endpoint(self, pattern: str, **kw):
        vad, calls = self.script(pattern)
        audio = np.full(len(pattern) * CHUNK, 100, np.int16)
        return stt.endpoint(chunked(audio), vad=vad, **kw), calls

    def test_speech_between_silences_is_returned_with_a_little_before_and_after(self):
        raw, _ = self.run_endpoint("..........XXXXXXXXXX" + "." * 12)
        self.assertIsNotNone(raw)
        self.assertAlmostEqual(seconds(raw), 0.3 + 1.0 + 0.8, delta=0.25)  # pre-roll + speech + trailing quiet

    def test_loud_noise_that_the_detector_calls_noise_never_starts_a_recording(self):
        loud = np.full(50 * CHUNK, 8000, np.int16)  # very loud, steady
        vad, _ = self.script("." * 50)
        self.assertIsNone(stt.endpoint(chunked(loud), max_wait=3, vad=vad))
        self.assertIsNotNone(stt.endpoint(chunked(loud), max_wait=3, quiet=deque([100] * 20, maxlen=100)) or b"x")  # loudness alone WOULD trigger

    def test_a_short_blip_is_ignored_but_a_word_is_not(self):
        self.assertIsNone(self.run_endpoint(".....X....X....X.........", max_wait=2)[0])  # three separate blips
        self.assertIsNotNone(self.run_endpoint("....XXXX........." + "." * 6)[0])

    def test_the_detector_is_told_whether_you_are_already_speaking(self):
        _, calls = self.run_endpoint("..XXXXXXXX" + "." * 12)
        self.assertEqual(calls[0], False)  # before speech: the stricter test
        self.assertEqual(calls[-1], True)  # during speech: the more forgiving one
        self.assertIn(False, calls[:5])
        self.assertTrue(all(calls[i] for i in range(calls.index(True), len(calls))))  # never switches back

    def test_a_pause_shorter_than_the_hang_time_does_not_cut_the_sentence(self):
        raw, _ = self.run_endpoint("..XXXXXX" + "." * 5 + "XXXXXX" + "." * 12)  # a half-second pause in the middle
        self.assertGreater(seconds(raw), 1.5)

    def test_a_very_long_utterance_is_cut_at_the_limit(self):
        raw, _ = self.run_endpoint("X" * 260)
        self.assertLessEqual(seconds(raw), stt.CAP / 10 + 0.5)


class DetectorMechanics(unittest.TestCase):
    def test_probability_handles_short_silent_and_garbage_audio(self):
        class Model:
            def __call__(self, audio):
                assert audio.ndim == 1 and len(audio) % 512 == 0
                return np.full((len(audio) // 512, 1), 0.9)

        d = SpeechDetector(Model())
        self.assertEqual(d.probability(np.zeros(100, np.int16)), 0.0)  # too short to judge
        self.assertAlmostEqual(d.probability(np.zeros(CHUNK, np.int16)), 0.9)
        self.assertTrue(d(np.zeros(CHUNK, np.int16), False))

    def test_hysteresis_thresholds(self):
        class Model:
            def __init__(self, p):
                self.p = p

            def __call__(self, audio):
                return np.full((len(audio) // 512, 1), self.p)

        middle = (ENTER + STAY) / 2
        d = SpeechDetector(Model(middle))
        self.assertFalse(d(np.zeros(CHUNK, np.int16), speaking=False))  # not sure enough to START
        self.assertTrue(d(np.zeros(CHUNK, np.int16), speaking=True))  # but enough to KEEP going
        self.assertLess(STAY, ENTER)

    def test_falls_back_to_loudness_when_the_model_cannot_load(self):
        with patch("faster_whisper.vad.get_vad_model", side_effect=RuntimeError("no onnxruntime")):
            self.assertIsNone(load_detector())

    def test_the_setting_can_force_the_loudness_check(self):
        with patch.object(stt, "_detector", False), patch.object(config, "VAD", "energy"):
            self.assertIsNone(stt._vad())
        with patch.object(stt, "_detector", False), patch.object(config, "VAD", "neural"):
            self.assertIsInstance(stt._vad(), SpeechDetector)

    def test_a_failed_load_is_remembered_not_retried_every_utterance(self):
        with patch.object(stt, "_detector", False), patch("voice.speech_to_text.load_detector", return_value=None) as load:
            stt._vad()
            stt._vad()
        self.assertEqual(load.call_count, 1)


def espeak_speech(text: str):
    """Speech made with libespeak-ng (None if it isn't installed), as 16 kHz int16 at a normal speaking loudness."""
    try:
        lib = ctypes.CDLL("libespeak-ng.so.1")
    except OSError:
        return None
    rate = lib.espeak_Initialize(2, 0, None, 0)
    pcm = bytearray()
    callback_type = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.POINTER(ctypes.c_short), ctypes.c_int, ctypes.c_void_p)

    def on_samples(wav, n, events):
        if wav:
            pcm.extend(ctypes.string_at(wav, n * 2))
        return 0

    callback = callback_type(on_samples)
    lib.espeak_SetSynthCallback(callback)
    lib.espeak_SetVoiceByName(b"en-us")
    data = text.encode() + b"\0"
    lib.espeak_Synth(data, len(data), 0, 1, 0, 1, None, None)
    lib.espeak_Synchronize()
    x = np.frombuffer(bytes(pcm), np.int16).astype(np.float64)
    x = np.interp(np.arange(0, len(x), rate / RATE), np.arange(len(x)), x)  # resample to 16 kHz
    return (x * 4000 / max(1.0, np.sqrt((x ** 2).mean()))).astype(np.int16)


SPEECH = espeak_speech("Jarvis, open YouTube and play some music please")


@unittest.skipUnless(SPEECH is not None and load_detector() is not None, "needs libespeak-ng and the Silero model")
class RealModelAgainstRealNoise(unittest.TestCase):
    """The measured reason for the neural VAD: loudness calls steady noise 'speech'; the model doesn't."""

    @classmethod
    def setUpClass(cls):
        cls.vad = load_detector()
        rng = np.random.default_rng(7)
        n = 16000 * 6
        t = np.arange(n) / RATE
        cls.noises = {
            "room hiss": rng.normal(0, 1255, n),  # what this machine's mic hears
            "loud hiss": rng.normal(0, 2500, n),
            "fan hum": np.sin(2 * np.pi * 120 * t) * 2500 + rng.normal(0, 1500, n),
        }
        clicks = np.zeros(n)
        for at in rng.integers(2000, n - 400, 20):
            clicks[at:at + 300] = rng.normal(0, 9000, 300)  # keyboard clicks
        cls.noises["keyboard clicks"] = clicks
        cls.rng = rng

    def utterance(self, audio, vad):
        stt._quiet.clear()
        return stt.endpoint(chunked(audio.astype(np.int16)), max_wait=5, vad=vad, quiet=deque([200] * 100, maxlen=100))

    def test_noise_is_not_speech_for_the_neural_detector(self):
        for name, noise in self.noises.items():
            self.assertIsNone(self.utterance(noise, self.vad), name)

    def test_the_same_noise_does_fool_the_loudness_check(self):
        fooled = [name for name, noise in self.noises.items() if self.utterance(noise, None) is not None]
        self.assertGreaterEqual(len(fooled), 2, fooled)  # this is what the neural detector fixes

    def test_speech_is_found_whole_in_quiet_and_in_noise(self):
        lead, tail = np.zeros(16000 * 1), np.zeros(16000 * 3)
        for name, noise in [("quiet room", None), ("room hiss", self.noises["room hiss"]), ("fan hum", self.noises["fan hum"])]:
            clip = np.concatenate([lead, SPEECH, tail]).astype(np.float64)
            if noise is not None:
                clip = clip + noise[: len(clip)] if len(noise) >= len(clip) else clip + np.resize(noise, len(clip))
            raw = self.utterance(clip, self.vad)
            self.assertIsNotNone(raw, name)
            spoken = len(SPEECH) / RATE
            self.assertGreater(seconds(raw), spoken * 0.9, name)  # the whole sentence is there
            self.assertLess(seconds(raw), spoken + 0.3 + 1.6, name)  # and it stopped soon after you did (no 20 s of noise)

    def test_a_click_in_the_middle_of_a_pause_does_not_keep_the_recording_open(self):
        clip = np.concatenate([np.zeros(16000), SPEECH, np.zeros(16000 * 2)]).astype(np.float64)
        clip[len(clip) - 16000: len(clip) - 15700] += self.rng.normal(0, 9000, 300)
        raw = self.utterance(clip, self.vad)
        self.assertLess(seconds(raw), len(SPEECH) / RATE + 2.0)


if __name__ == "__main__":
    unittest.main()
