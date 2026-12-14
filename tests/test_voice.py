"""Hands-free voice checks: synthetic audio and a fake `arecord`. No microphone, no network, no Whisper model.

Run from the project folder: python -m unittest tests.test_voice -v
"""
import subprocess
import tempfile
import unittest
from collections import deque
from unittest.mock import MagicMock, patch

import numpy as np

import config
from voice import speech_to_text as stt

RNG = np.random.default_rng(0)


def noise(seconds, rms=20):
    return RNG.normal(0, rms, int(seconds * stt.RATE))


def tone(seconds, rms=3000):
    t = np.arange(int(seconds * stt.RATE)) / stt.RATE
    return np.sin(2 * np.pi * 440 * t) * rms * np.sqrt(2)


def talking(seconds, rms=4000):
    """Like real speech: ~4 Hz syllables, with a breath-length pause every 2 s. A steady tone would not pause."""
    t = np.arange(int(1.6 * stt.RATE)) / stt.RATE
    phrase = np.concatenate([tone(1.6, rms) * np.abs(np.sin(2 * np.pi * 2 * t)), noise(0.4)])
    return np.tile(phrase, int(seconds / 2))


def pcm(*parts) -> np.ndarray:
    return np.concatenate(parts).astype(np.int16)


def chunked(samples):
    return (samples[i:i + stt.CHUNK] for i in range(0, len(samples) - stt.CHUNK + 1, stt.CHUNK))


def seconds(raw: bytes) -> float:
    return len(raw) / 2 / stt.RATE


class Endpoint(unittest.TestCase):
    def test_silence_is_none(self):
        self.assertIsNone(stt.endpoint(chunked(pcm(noise(3))), max_wait=1))
        self.assertIsNone(stt.endpoint(chunked(pcm(noise(3)))))  # audio ran out, nobody spoke

    def test_tone_burst_with_preroll_and_hangover(self):
        raw = stt.endpoint(chunked(pcm(noise(1), tone(1), noise(3))))
        self.assertAlmostEqual(seconds(raw), 0.3 + 1.0 + 0.8, delta=0.15)  # pre-roll + speech + trailing silence
        self.assertGreater(np.abs(np.frombuffer(raw, np.int16)).max(), 3000)

    def test_blip_is_ignored(self):
        self.assertIsNone(stt.endpoint(chunked(pcm(noise(1), tone(0.2), noise(2))), max_wait=2.5))

    def test_speech_with_a_short_pause_is_one_utterance(self):
        raw = stt.endpoint(chunked(pcm(noise(0.5), tone(1), noise(0.5), tone(1), noise(2))))
        self.assertGreater(seconds(raw), 2.5)

    def test_waits_through_noise_until_speech(self):
        raw = stt.endpoint(chunked(pcm(noise(4), tone(1), noise(2))), max_wait=10)
        self.assertIsNotNone(raw)

    def test_gives_up_after_max_wait_even_if_speech_comes_later(self):
        self.assertIsNone(stt.endpoint(chunked(pcm(noise(2), tone(1), noise(2))), max_wait=1))

    def test_hard_cap(self):
        raw = stt.endpoint(chunked(pcm(noise(1), talking(30))))
        self.assertAlmostEqual(seconds(raw), 20, delta=0.2)

    def test_threshold_follows_the_noise_floor(self):
        quiet_voice = tone(1, rms=300)
        self.assertIsNotNone(stt.endpoint(chunked(pcm(noise(3, 20), quiet_voice, noise(2, 20)))))
        self.assertIsNone(stt.endpoint(chunked(pcm(noise(3, 150), quiet_voice, noise(2, 150)))))  # same voice, noisier room

    def test_steady_sound_longer_than_the_window_becomes_background(self):
        raw = stt.endpoint(chunked(pcm(noise(1), tone(30))))
        self.assertAlmostEqual(seconds(raw), 11, delta=1)  # a constant hum is not a talker

    def test_steady_loud_noise_is_not_speech(self):
        self.assertIsNone(stt.endpoint(chunked(pcm(noise(10, 400)))))

    def test_noise_estimate_carries_over_between_calls(self):
        quiet = deque(maxlen=stt.WINDOW)
        self.assertIsNone(stt.endpoint(chunked(pcm(noise(1.5, 400))), quiet=quiet))  # learns the room
        speech_at_once = pcm(tone(1, 3000), noise(2, 400))
        self.assertIsNotNone(stt.endpoint(chunked(speech_at_once), quiet=quiet))
        self.assertIsNone(stt.endpoint(chunked(speech_at_once)))  # cold start mistakes it for background


def fake_mic(samples):
    """A Popen stand-in whose stdout is a pipe-like file already holding `samples`."""
    out = tempfile.TemporaryFile()
    out.write(samples.tobytes())
    out.seek(0)
    mic = MagicMock(stdout=out)
    mic.wait.return_value = 0
    return mic


class RecordUtterance(unittest.TestCase):
    def setUp(self):
        stt._quiet.clear()
        vad = patch.object(stt, "_vad", return_value=None)  # these tests feed tones and noise, so they use the loudness check
        vad.start()
        self.addCleanup(vad.stop)

    def test_returns_speech_and_always_stops_arecord(self):
        mic = fake_mic(pcm(noise(1), tone(1), noise(2)))
        with patch("subprocess.Popen", return_value=mic) as popen:
            raw = stt.record_utterance()
        self.assertAlmostEqual(seconds(raw), 2.1, delta=0.15)
        self.assertEqual(popen.call_args.args[0][:3], ["arecord", "-q", "-D"])
        self.assertIn(config.MIC_DEVICE, popen.call_args.args[0])
        mic.terminate.assert_called_once()
        self.assertTrue(mic.stdout.closed)

    def test_max_wait_gives_none(self):
        mic = fake_mic(pcm(noise(3)))
        with patch("subprocess.Popen", return_value=mic):
            self.assertIsNone(stt.record_utterance(max_wait=1))
        mic.terminate.assert_called_once()

    def test_dead_mic_is_a_helpful_error_and_arecord_is_stopped(self):
        mic = fake_mic(pcm(noise(1)))  # then EOF: arecord died
        with patch("subprocess.Popen", return_value=mic), self.assertRaisesRegex(RuntimeError, "JARVIS_MIC"):
            stt.record_utterance()
        mic.terminate.assert_called_once()

    def test_stuck_arecord_is_killed(self):
        mic = fake_mic(pcm(noise(3)))
        mic.wait.side_effect = [subprocess.TimeoutExpired("arecord", 2), 0]
        with patch("subprocess.Popen", return_value=mic):
            stt.record_utterance(max_wait=1)
        mic.kill.assert_called_once()

    def test_missing_arecord(self):
        with patch("subprocess.Popen", side_effect=FileNotFoundError), self.assertRaisesRegex(RuntimeError, "arecord"):
            stt.record_utterance()


class ListenHandsFree(unittest.TestCase):
    def test_nothing_heard(self):
        with patch.object(stt, "record_utterance", return_value=None), patch.object(stt, "transcribe") as t:
            self.assertEqual(stt.listen_hands_free(5), "")
        t.assert_not_called()

    def test_transcribes_speech(self):
        with patch.object(stt, "record_utterance", return_value=b"\0\0") as rec, \
             patch.object(stt, "transcribe", return_value="hello") as t:
            self.assertEqual(stt.listen_hands_free(5), "hello")
        rec.assert_called_once_with(5)
        t.assert_called_once_with(b"\0\0")


class WakeWord(unittest.TestCase):
    def test_strips_wake_word(self):
        for heard, rest in [
            ("Jarvis, open VS Code.", "open VS Code."),
            ("jarvis open vscode", "open vscode"),
            ("Hey Jarvis, what's the time?", "what's the time?"),
            ("Okay, Jarvis. Play some music", "Play some music"),
            ("OK jarvis open youtube", "open youtube"),
            ("  Jarvis!  ", ""),
            ("Hey, Jarvis.", ""),
            ("Jarvis,open vscode", "open vscode"),
        ]:
            self.assertEqual(stt.strip_wake_word(heard, "jarvis"), rest, heard)

    def test_whisper_mishearings(self):
        for word in ("Jarvas", "Jervis", "Jarves", "Jarvus", "Jarvis's"):
            self.assertEqual(stt.strip_wake_word(f"{word} open vscode", "jarvis"), "open vscode", word)

    def test_not_addressed_to_jarvis(self):
        for heard in ("open vscode", "Travis open vscode", "tell Jarvis to open it", "Hey there", "hey", "", "   ", "...", "Harvest time"):
            self.assertIsNone(stt.strip_wake_word(heard, "jarvis"), heard)

    def test_no_wake_word_means_everything(self):
        self.assertEqual(stt.strip_wake_word("open vscode", ""), "open vscode")


class YesNo(unittest.TestCase):
    def test_yes(self):
        for s in ("yes", "Yeah.", "yep", "Sure!", "go ahead", "Send it", "do it", "confirm", "Okay", "Yes, please send it"):
            self.assertTrue(stt.is_yes(s), s)
            self.assertFalse(stt.is_no(s), s)

    def test_no(self):
        for s in ("no", "Nope.", "cancel", "don't", "Don’t do that", "stop", "No, stop!", "do not send it"):
            self.assertTrue(stt.is_no(s), s)
            self.assertFalse(stt.is_yes(s), s)

    def test_no_beats_yes(self):
        for s in ("yes, no wait", "no, go ahead and cancel", "I'm not sure", "yeah don't"):
            self.assertFalse(stt.is_yes(s), s)

    def test_goodbye_pauses_only_on_short_sign_offs(self):
        for s in ("bye", "Bye.", "Bye Jarvis!", "ok bye", "Thanks, bye-bye", "goodbye jarvas", "Good bye.",
                  "go to sleep", "that's all, thank you, bye", "good night", "see you later"):
            self.assertTrue(stt.is_goodbye(s, "jarvis"), s)
        for s in ("", "thank you", "write a goodbye email to my manager", "play bye bye bye by nsync",
                  "open youtube", "pause the music", "jarvis"):
            self.assertFalse(stt.is_goodbye(s, "jarvis"), s)

    def test_unclear_is_not_yes(self):
        for s in ("", "hmm", "maybe", "what", "know", "token", "Thank you."):
            self.assertFalse(stt.is_yes(s), s)


if __name__ == "__main__":
    unittest.main()
