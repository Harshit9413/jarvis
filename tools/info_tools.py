"""Spoken answers from the web: weather (Open-Meteo) and Wikipedia summaries. No API keys, stdlib only."""
import json
import urllib.parse
import urllib.request

UA = {"User-Agent": "Jarvis-assistant/1.0 (personal desktop assistant)"}  # Wikipedia asks for one

# Open-Meteo weather codes, grouped
SKY = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "foggy"}
SKY |= {c: "drizzle" for c in (51, 53, 55, 56, 57)} | {c: "rain" for c in (61, 63, 65, 66, 67, 80, 81, 82)}
SKY |= {c: "snow" for c in (71, 73, 75, 77, 85, 86)} | {c: "thunderstorms" for c in (95, 96, 99)}


def _get(url: str, **params) -> dict:
    with urllib.request.urlopen(urllib.request.Request(f"{url}?{urllib.parse.urlencode(params)}", headers=UA), timeout=10) as r:
        return json.load(r)


def get_weather(city: str) -> str:
    places = _get("https://geocoding-api.open-meteo.com/v1/search", name=city.strip(), count=1).get("results")
    if not places:
        return f"I couldn't find a place called {city}."
    p = places[0]
    w = _get(
        "https://api.open-meteo.com/v1/forecast", latitude=p["latitude"], longitude=p["longitude"], timezone="auto", forecast_days=1,
        current="temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
        daily="temperature_2m_max,temperature_2m_min,precipitation_probability_max",
    )
    now, day = w["current"], w["daily"]
    return (
        f"{p['name']}, {p.get('country', '')}: {SKY.get(now['weather_code'], 'unknown sky')}, {now['temperature_2m']:.0f}°C "
        f"(feels like {now['apparent_temperature']:.0f}°C), wind {now['wind_speed_10m']:.0f} km/h. "
        f"Today {day['temperature_2m_min'][0]:.0f} to {day['temperature_2m_max'][0]:.0f}°C, "
        f"{day['precipitation_probability_max'][0] or 0}% chance of rain."
    )


def wikipedia_summary(topic: str) -> str:
    hits = _get("https://en.wikipedia.org/w/api.php", action="opensearch", search=topic.strip(), limit=1, format="json")[1]
    if not hits:
        return f"Wikipedia has no article about {topic}."
    page = _get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote(hits[0].replace(' ', '_'))}")
    return f"Wikipedia, {page['title']}: {page.get('extract', 'no summary')[:1200]}"
