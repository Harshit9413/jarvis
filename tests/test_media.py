"""Checks for play_youtube. No network and no real browser: yt-dlp and webbrowser.open are faked."""
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

from yt_dlp.utils import DownloadError

from tools import media_tools
from tools.media_tools import play_youtube

GOOD, OTHER = "7wtfhZwyrcc", "W0DM5lcj6mw"


def video(id=GOOD, title="Imagine Dragons - Believer", duration=217, **extra):
    return {"id": id, "title": title, "duration": duration, "url": f"https://www.youtube.com/watch?v={id}", **extra}


def fake_ydl(entries=(), error=None):
    """Returns (patcher, YoutubeDL class mock, extract_info mock)."""
    cls = MagicMock()
    extract = cls.return_value.__enter__.return_value.extract_info
    if error:
        extract.side_effect = error
    else:
        extract.return_value = {"entries": list(entries)}
    return patch("yt_dlp.YoutubeDL", cls), cls, extract


def play(query, entries=(), error=None, opened=True):
    patcher, cls, extract = fake_ydl(entries, error)
    with patcher, patch("webbrowser.open", return_value=opened) as wb:
        return play_youtube(query), wb, cls, extract


class PlayYoutube(unittest.TestCase):
    def test_opens_the_watch_page_and_only_says_requested(self):
        result, wb, cls, extract = play("play Believer", [video()])
        wb.assert_called_once_with(f"https://www.youtube.com/watch?v={GOOD}")
        self.assertIn("Imagine Dragons - Believer", result)
        self.assertIn("requested", result)
        self.assertNotIn("is playing", result)
        extract.assert_called_once_with("ytsearch8:play Believer", download=False)
        options = cls.call_args.args[0]
        self.assertTrue(options["quiet"] and options["skip_download"] and options["extract_flat"])
        self.assertIn("socket_timeout", options)
        self.assertIn("logger", options)

    def test_url_is_built_from_the_id_not_taken_from_the_resolver(self):
        _, wb, *_ = play("x", [video(url="https://evil.example/phish")])
        wb.assert_called_once_with(f"https://www.youtube.com/watch?v={GOOD}")

    def test_prefers_a_regular_video(self):
        entries = [
            video("liveliveli1", "Radio LIVE", duration=None, live_status="is_live"),
            video("shortshort1", "A short", duration=30, url="https://www.youtube.com/shorts/shortshort1"),
            video("longlonglo1", "10 hours", duration=36000),
            video("shortshort2", "Short in disguise", duration=150, url="https://www.youtube.com/shorts/shortshort2"),
            video(OTHER, "The real song", duration=200),
        ]
        result, wb, *_ = play("x", entries)
        wb.assert_called_once_with(f"https://www.youtube.com/watch?v={OTHER}")
        self.assertIn("The real song", result)

    def test_takes_the_top_hit_when_nothing_is_regular(self):
        _, wb, *_ = play("lofi radio", [video("liveliveli1", "Radio", duration=None), video("longlonglo1", "10 hours", duration=36000)])
        wb.assert_called_once_with("https://www.youtube.com/watch?v=liveliveli1")

    def test_malicious_ids_are_rejected(self):
        bad = ["x;rm -rf /", "abc", "a" * 12, "abcdefghij\n", "../../etc/pa", "", None, 12345678901]
        result, wb, *_ = play("x", [video(id=i) for i in bad] + ["junk", None])
        wb.assert_not_called()
        self.assertIn("No YouTube video found", result)

    def test_a_bad_id_does_not_block_a_good_one(self):
        _, wb, *_ = play("x", [video(id="x;rm -rf /"), video()])
        wb.assert_called_once_with(f"https://www.youtube.com/watch?v={GOOD}")

    def test_no_results(self):
        result, wb, *_ = play("zzqxj", [])
        self.assertIn("No YouTube video found", result)
        wb.assert_not_called()

    def test_resolver_errors_are_contained(self):
        for error in (DownloadError("ERROR: secret details"), RuntimeError("boom")):
            result, wb, *_ = play("x", error=error)
            self.assertIn("Could not search YouTube", result)
            self.assertNotIn("secret details", result)
            wb.assert_not_called()

    def test_missing_yt_dlp(self):
        with patch.dict(sys.modules, {"yt_dlp": None}), patch("webbrowser.open") as wb:
            self.assertIn("pip install yt-dlp", play_youtube("x"))
        wb.assert_not_called()

    def test_a_hung_lookup_times_out(self):
        release = threading.Event()
        patcher, _, extract = fake_ydl()
        extract.side_effect = lambda *a, **k: release.wait(5)
        with patcher, patch("webbrowser.open") as wb, patch.object(media_tools, "HARD_CAP_SECONDS", 0.05):
            result = play_youtube("x")
        release.set()
        self.assertIn("timed out", result)
        wb.assert_not_called()

    def test_query_length_is_validated(self):
        for query in ("", "   \n ", "a" * 201):
            result, wb, cls, _ = play(query, [video()])
            self.assertIn("1 to 200", result)
            cls.assert_not_called()
            wb.assert_not_called()
        self.assertNotIn("1 to 200", play("a" * 200, [video()])[0])

    def test_untrusted_title_is_cleaned(self):
        result, *_ = play("x", [video(title="Evil\n\x1b[31m\tsong " + "z" * 300)])
        self.assertNotIn("\x1b", result)
        self.assertNotIn("\n", result)
        self.assertLess(len(result), 300)

    def test_browser_refusal_is_reported_honestly(self):
        result, *_ = play("x", [video()], opened=False)
        self.assertIn("did not confirm", result)


if __name__ == "__main__":
    unittest.main()
