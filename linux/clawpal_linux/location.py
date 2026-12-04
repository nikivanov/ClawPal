"""The weather's place: found by name with Open-Meteo's geocoding (as the Windows app's settings do) and
given to the display as its `city`, `latitude` and `longitude` settings. The display fetches the weather
itself, over its own Wi-Fi."""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass

SEARCH_URL = "https://geocoding-api.open-meteo.com/v1/search"
TIMEOUT_S = 12
# The display keeps the name in 64 bytes (buddy_settings_t.city), NUL included.
CITY_BYTES = 63


@dataclass(frozen=True)
class Place:
    name: str
    latitude: float
    longitude: float
    region: str = ""
    country: str = ""

    def label(self) -> str:
        where = ", ".join(part for part in (self.name, self.region, self.country) if part)
        return f"{where} ({self.latitude:.2f}, {self.longitude:.2f})"

    def settings(self) -> dict[str, object]:
        """The display settings that put its weather here."""
        return {"city": display_city(self.name), "latitude": round(self.latitude, 6), "longitude": round(self.longitude, 6)}


def display_city(name: str) -> str:
    """The name cut to what the display keeps, never inside a character."""
    data = name.strip().encode("utf-8")[:CITY_BYTES]
    return data.decode("utf-8", "ignore").strip() or "Weather"


def valid_coordinates(latitude: float, longitude: float) -> bool:
    return -90 <= latitude <= 90 and -180 <= longitude <= 180


def places_from_response(data: dict) -> list[Place]:
    """Open-Meteo's search results; entries without usable coordinates are skipped."""
    places = []
    for result in data.get("results") or []:
        try:
            place = Place(str(result["name"]), float(result["latitude"]), float(result["longitude"]),
                          str(result.get("admin1") or ""), str(result.get("country") or ""))
        except (KeyError, TypeError, ValueError):
            continue
        if place.name.strip() and valid_coordinates(place.latitude, place.longitude):
            places.append(place)
    return places


def search(name: str, language: str = "en", count: int = 8) -> list[Place]:
    """Places matching `name`; raises OSError when the search can't be reached."""
    query = urllib.parse.urlencode({"name": name.strip(), "count": count, "language": language, "format": "json"})
    request = urllib.request.Request(f"{SEARCH_URL}?{query}", headers={"User-Agent": "clawpal-linux"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
        return places_from_response(json.loads(response.read(1 << 20)))
