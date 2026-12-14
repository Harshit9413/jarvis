"""Weather and Wikipedia answers. No network: the HTTP helper is mocked."""
import unittest
from unittest.mock import patch

from tools import info_tools as it
from tools.registry import call

PLACE = {"results": [{"name": "Jaipur", "country": "India", "latitude": 26.9, "longitude": 75.8}]}
WEATHER = {
    "current": {"temperature_2m": 30.4, "apparent_temperature": 31, "weather_code": 63, "wind_speed_10m": 5},
    "daily": {"temperature_2m_min": [20], "temperature_2m_max": [31], "precipitation_probability_max": [None]},
}


class Info(unittest.TestCase):
    def test_weather(self):
        with patch.object(it, "_get", side_effect=[PLACE, WEATHER]):
            reply = it.get_weather("jaipur")
        self.assertIn("Jaipur, India: rain, 30°C", reply)
        self.assertIn("0% chance of rain", reply)  # missing probability reads as 0

    def test_unknown_city(self):
        with patch.object(it, "_get", return_value={}):
            self.assertIn("couldn't find", it.get_weather("Qwzx"))

    def test_wikipedia(self):
        with patch.object(it, "_get", side_effect=[["q", ["Linus Torvalds"]], {"title": "Linus Torvalds", "extract": "Finnish engineer."}]) as get:
            self.assertEqual(it.wikipedia_summary("linus"), "Wikipedia, Linus Torvalds: Finnish engineer.")
        self.assertTrue(get.call_args.args[0].endswith("/Linus_Torvalds"))
        with patch.object(it, "_get", return_value=["q", []]):
            self.assertIn("no article", it.wikipedia_summary("zzz"))

    def test_network_error_is_text_not_crash(self):
        with patch.object(it, "_get", side_effect=OSError("offline")):
            self.assertIn("get_weather failed", call("get_weather", '{"city": "Jaipur"}'))


if __name__ == "__main__":
    unittest.main()
