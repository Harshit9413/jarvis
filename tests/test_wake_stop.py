"""Wake word ("hey jarvis" via openWakeWord) and stopping Jarvis mid-sentence. No mic or speaker is used."""
import json
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import MagicMock, patch

import numpy as np

import config
from voice import text_to_speech as tts
from voice import wake_word


def say(text: str) -> np.ndarray:
    """Piper speech at 16 kHz int16, with half a second of silence either side."""
    from piper import PiperVoice

    voice = PiperVoice.load(config.ROOT / "voices" / "en_US-ryan-high.onnx")
    a = np.concatenate([c.audio_float_array for c in voice.synthesize(text)])
    a = np.interp(np.arange(0, len(a), voice.config.sample_rate / 16000), np.arange(len(a)), a)
    a = np.concatenate([np.zeros(8000), a, np.zeros(8000)])
    return (np.clip(a, -1, 1) * 32767).astype(np.int16)


def chunks(audio: np.ndarray, size=1600):
    return (audio[i:i + size] for i in range(0, len(audio), size))


@unittest.skipUnless(wake_word.available(), "openwakeword not installed")
class Detect(unittest.TestCase):
    def test_hey_jarvis_wakes_normal_talk_and_noise_do_not(self):
        self.assertTrue(wake_word.detect(chunks(say("Hey Jarvis, open VS Code"))))
        self.assertFalse(wake_word.detect(chunks(say("Okay, open VS Code and play some music."))))
        noise = np.random.default_rng(0).normal(0, 1500, 48000).astype(np.int16)
        self.assertFalse(wake_word.detect(chunks(noise)))

    def test_stop_and_max_wait_end_the_wait(self):
        silence = np.zeros(16000 * 30, np.int16)
        self.assertFalse(wake_word.detect(chunks(silence), max_wait=1))
        self.assertFalse(wake_word.detect(chunks(say("Hey Jarvis")), stop=lambda: True))

    def test_command_after_wake_word_on_the_same_stream(self):
        audio = say("Hey Jarvis, open VS Code")
        mic = MagicMock()
        with patch.object(wake_word, "_open_mic", return_value=(mic, chunks(audio))), \
             patch.object(wake_word.stt, "transcribe", return_value="Jarvis, open VS Code.") as transcribe:
            woke = []
            self.assertEqual(wake_word.listen_for_command(on_wake=lambda: woke.append(1)), "open VS Code.")
        self.assertEqual(woke, [1])
        self.assertGreater(len(transcribe.call_args.args[0]), 0)  # it recorded the words after the wake word
        mic.terminate.assert_called_once()  # the mic is always closed

    def test_not_called_means_none(self):
        with patch.object(wake_word, "_open_mic", return_value=(MagicMock(), chunks(say("open VS Code")))), \
             patch.object(wake_word.stt, "transcribe") as transcribe:
            self.assertIsNone(wake_word.listen_for_command(max_wait=10))
        transcribe.assert_not_called()  # Whisper never ran: background talk isn't even transcribed


class Stop(unittest.TestCase):
    def test_stop_silences_mid_sentence_without_switching_voice(self):
        player = MagicMock()
        player.poll.return_value = None
        written = []
        player.stdin.write.side_effect = lambda c: (written.append(c), time.sleep(0.05))

        def endless(text, voice_file=None):  # a long reply: chunks keep coming until stopped
            tts._play((b"\0\0" * 100 for _ in range(1000)), 22050)

        with patch("subprocess.Popen", return_value=player), patch.dict(tts.ENGINES, {"piper": endless}), \
             patch.object(tts, "_spd") as robot, patch.object(config, "TTS_ENGINE", "piper"):
            t = threading.Thread(target=tts.speak, args=("a very long answer",))
            t.start()
            time.sleep(0.3)
            tts.stop()
            t.join(3)
        self.assertFalse(t.is_alive())
        self.assertLess(len(written), 50)  # stopped early, not after all 1000 chunks
        player.terminate.assert_called()
        robot.assert_not_called()  # no fallback to the robotic voice after a stop

    def test_next_reply_speaks_normally_after_a_stop(self):
        tts.stop()
        with patch.dict(tts.ENGINES, {"piper": MagicMock()}) as engines, patch.object(config, "TTS_ENGINE", "piper"):
            tts.speak("hello")
            engines["piper"].assert_called_once_with("hello")


class ServerEndpoints(unittest.TestCase):
    def setUp(self):
        from ui import server

        self.server = server
        self.stop, self.speak = MagicMock(), MagicMock(return_value=True)
        self.listen_wake = MagicMock(return_value="open VS Code")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
        self.port = httpd.server_port
        with patch.object(server, "PORT", self.port):
            httpd.RequestHandlerClass = server.make_handler(
                MagicMock(), server.State(), lambda: "", self.speak, stop=self.stop, listen_wake=self.listen_wake)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

    def post(self, path, body):
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", json.dumps(body).encode(), {
            "X-Jarvis-Token": self.server.TOKEN, "Content-Type": "application/json", "Host": f"127.0.0.1:{self.port}"})
        with urllib.request.urlopen(r, timeout=5) as res:
            return json.loads(res.read())

    def test_wake_listen_stop_and_interrupt(self):
        self.assertEqual(self.post("/api/listen", {"wake": True}), {"text": "open VS Code", "command": "open VS Code"})
        self.listen_wake.return_value = None  # nobody said "hey jarvis"
        self.assertEqual(self.post("/api/listen", {"wake": True}), {"text": "", "command": None})
        self.assertEqual(self.post("/api/speak", {"text": "long reply"}), {"interrupted": True})
        self.post("/api/stop", {})
        self.stop.assert_called_once()


if __name__ == "__main__":
    unittest.main()
