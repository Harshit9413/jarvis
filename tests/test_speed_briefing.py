"""Faster replies (streaming, quick confirmations, speaking sentence by sentence) and the morning briefing rule."""
import threading
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import agent
from memory.database import Memory
from ui.server import Speaker


def stream(*deltas):
    """Fake streamed LLM chunks: each delta is (content, [(index, id, name, args), ...])."""
    for content, calls in deltas:
        tool_calls = [NS(index=i, id=cid, function=NS(name=n, arguments=a)) for i, cid, n, a in calls] or None
        yield NS(choices=[NS(delta=NS(content=content, tool_calls=tool_calls))])


class QuickReplies(unittest.TestCase):
    def test_successes_get_a_short_confirmation(self):
        cases = {
            "Launch request sent for calculator. Process is running; window not verified.": "Opening calculator.",
            "Browser opening requested for youtube (https://www.youtube.com). Page load not verified.": "Opening youtube.",
            "Browser opening requested for a search for 'shoes' (https://x). Page load not verified.": "Searching for shoes.",
            "Browser opening requested for YouTube video 'Barsaat' (https://x). Page load not verified.": "Playing Barsaat.",
            "Volume is now 30%.": "Volume is now 30%.",
        }
        for result, said in cases.items():
            self.assertEqual(agent.quick_reply([result]), said)

    def test_anything_else_goes_to_the_llm(self):
        for result in ("'notepad' is not an approved application.", "Launcher not found: 'code'", "Error: boom",
                       "CPU load 27% across 12 cores.", "Not opened: you didn't approve www.amazon.com."):
            self.assertIsNone(agent.quick_reply([result]), result)
        self.assertIsNone(agent.quick_reply(["Launch request sent for calculator. x", "Error: boom"]))  # all or nothing


class Streaming(unittest.TestCase):
    def test_answer_streams_to_on_text_and_quick_reply_skips_second_call(self):
        client = MagicMock()
        client.chat.completions.create.side_effect = [
            stream((None, [(0, "c1", "open_", "")]), (None, [(0, None, "website", '{"name": ')]), (None, [(0, None, "", '"youtube"}')])),
        ]
        pieces = []
        with patch("agent.call", return_value="Browser opening requested for youtube (https://www.youtube.com). Not verified.") as tool:
            reply = agent.Jarvis(client, Memory(":memory:")).handle("open youtube", pieces.append)
        tool.assert_called_once_with("open_website", '{"name": "youtube"}')  # fragments were joined correctly
        self.assertEqual(reply, "Opening youtube.")
        self.assertEqual(pieces, ["Opening youtube."])
        self.assertEqual(client.chat.completions.create.call_count, 1)  # no second "word the reply" call

    def test_plain_answer_is_passed_on_as_it_arrives(self):
        client = MagicMock()
        client.chat.completions.create.side_effect = [stream(("Paris is ", []), ("the capital.", []))]
        pieces = []
        self.assertEqual(agent.Jarvis(client, Memory(":memory:")).handle("capital of France?", pieces.append),
                         "Paris is the capital.")
        self.assertEqual(pieces, ["Paris is ", "the capital."])

    def test_typed_chat_mode_is_unchanged(self):
        """Without on_text: no streaming and no quick reply (the LLM words every answer, as before)."""
        reply = NS(choices=[NS(message=NS(content=None, tool_calls=[NS(id="c", function=NS(name="open_website", arguments='{"name": "youtube"}'))]))])
        final = NS(choices=[NS(message=NS(content="I've requested YouTube.", tool_calls=None))])
        client = MagicMock()
        client.chat.completions.create.side_effect = [reply, final]
        with patch("agent.call", return_value="Browser opening requested for youtube (https://x). y"):
            self.assertEqual(agent.Jarvis(client, Memory(":memory:")).handle("open youtube"), "I've requested YouTube.")
        self.assertNotIn("stream", client.chat.completions.create.call_args.kwargs)


class SpeakerQueue(unittest.TestCase):
    def test_first_sentence_is_spoken_before_the_reply_is_finished(self):
        said = []
        speaker = Speaker(said.append, lambda: None)
        speaker.start()
        speaker.feed("Good morning, Harish. Today is Wedn")
        time.sleep(0.2)
        self.assertEqual(said, ["Good morning, Harish."])  # already talking while the AI still writes
        speaker.feed("esday.")
        speaker.finish("Good morning, Harish. Today is Wednesday.")
        self.assertFalse(speaker.wait())
        self.assertEqual(said, ["Good morning, Harish.", "Today is Wednesday."])

    def test_every_sentence_is_prefetched_before_it_is_spoken(self):
        fetched, said = [], []
        speaker = Speaker(lambda s: said.append((s, list(fetched))), lambda: None, prefetch=fetched.append)
        speaker.start()
        speaker.feed("Hello, Hudge! How can I ")
        speaker.feed("assist you today?")
        speaker.finish("Hello, Hudge! How can I assist you today?")
        speaker.wait()
        self.assertEqual(fetched, ["Hello, Hudge!", "How can I assist you today?"])
        self.assertIn("Hello, Hudge!", said[0][1])  # its audio was already on the way when speaking began

    def test_unstreamed_reply_is_spoken_whole(self):
        said = []
        speaker = Speaker(said.append, lambda: None)
        speaker.start()
        speaker.finish("I can't reach OpenRouter.")
        speaker.wait()
        self.assertEqual(said, ["I can't reach OpenRouter."])

    def test_cancel_stops_the_rest(self):
        said, gate = [], threading.Event()
        speaker = Speaker(lambda s: (said.append(s), gate.wait(2)), MagicMock())
        speaker.start()
        speaker.feed("One. Two. Three. ")
        time.sleep(0.1)
        speaker.cancel()
        gate.set()
        speaker.finish("")
        self.assertTrue(speaker.wait())
        self.assertEqual(said, ["One."])

    def test_hey_jarvis_while_talking_cuts_it_off(self):
        said, stop = [], MagicMock()
        speaker = Speaker(lambda s: (said.append(s), time.sleep(0.3)), stop, watch=lambda active: True)
        speaker.start()
        speaker.feed("One. Two. Three. ")
        speaker.finish("")
        self.assertTrue(speaker.wait())
        stop.assert_called()
        self.assertLess(len(said), 3)


class BriefingRule(unittest.TestCase):
    def test_prompt_tells_the_ai_how_to_brief(self):
        for word in ("good morning", "get_weather", "list_reminders", "system_status"):
            self.assertIn(word, agent.SYSTEM_PROMPT)


class EdgeSilenceTrim(unittest.TestCase):
    def test_padding_is_cut_to_a_short_breath(self):
        import numpy as np
        from voice.text_to_speech import _trim

        clip = np.zeros(48000, np.int16)  # 0.5 s silence, 0.5 s voice, 1 s silence at 24 kHz
        clip[12000:24000] = 3000
        out = np.frombuffer(_trim(clip.tobytes(), 24000), np.int16)
        self.assertEqual(len(out), 1200 + 12000 + 3599)  # 0.05 s before, 0.15 s after
        self.assertEqual(_trim(b"\0" * 100, 24000), b"\0" * 100)  # all silence: left alone


if __name__ == "__main__":
    unittest.main()
