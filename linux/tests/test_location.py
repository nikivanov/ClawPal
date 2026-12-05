import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from clawpal_linux import __main__ as host
from clawpal_linux import config
from clawpal_linux.location import Place, display_city, places_from_response

# Trimmed from a real https://geocoding-api.open-meteo.com/v1/search?name=Krakow reply.
RESPONSE = {"results": [
    {"id": 3094802, "name": "Kraków", "latitude": 50.06143, "longitude": 19.93658, "country": "Poland", "admin1": "Lesser Poland"},
    {"id": 1, "name": "Krakow", "latitude": 44.94, "longitude": -88.38, "country": "United States", "admin1": "Wisconsin"},
    {"id": 2, "name": "Nowhere", "latitude": 123.0, "longitude": 0.0},
    {"id": 3, "name": "No coordinates"},
]}


class SearchTests(unittest.TestCase):
    def test_results_keep_usable_places(self):
        found = places_from_response(RESPONSE)
        self.assertEqual([p.name for p in found], ["Kraków", "Krakow"])
        self.assertEqual(found[0].label(), "Kraków, Lesser Poland, Poland (50.06, 19.94)")
        self.assertEqual(places_from_response({}), [])

    def test_display_settings(self):
        self.assertEqual(Place("Kraków", 50.06143, 19.93658).settings(),
                         {"city": "Kraków", "latitude": 50.06143, "longitude": 19.93658})
        # 63 bytes at most, never cut inside a character.
        self.assertEqual(display_city("ł" * 40), "ł" * 31)
        self.assertEqual(display_city("   "), "Weather")


class ConfigTests(unittest.TestCase):
    def test_saving_keeps_other_values_and_stays_private(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "linux.json"
            path.write_text(json.dumps({"port": "/dev/ttyACM0", "claude_live_limits": True}))
            config.save_location(Place("Kraków", 50.06, 19.94, "Lesser Poland", "Poland"), path)
            values = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(values["port"], "/dev/ttyACM0")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(config.load_location(path), Place("Kraków", 50.06, 19.94, "Lesser Poland", "Poland"))
            config.save_location(None, path)
            self.assertIsNone(config.load_location(path))
            self.assertEqual(config.load(path), config.Config("/dev/ttyACM0", True))
            # No pairing: a missing file is a plain default config.
            self.assertEqual(config.load(Path(folder) / "missing.json"), config.Config(None, False))

    def test_a_broken_place_is_ignored(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "linux.json"
            path.write_text(json.dumps({"location": {"name": "X", "latitude": "north", "longitude": 1}}))
            self.assertIsNone(config.load_location(path))
            self.assertIsNone(config.load_location(Path(folder) / "missing.json"))


class WantedSettingsTests(unittest.TestCase):
    def test_clock_and_place_together(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "linux.json"
            config.save_location(Place("Kraków", 50.06, 19.94), path)
            with mock.patch.object(host, "host_clock", return_value={"timezone": "CET-1CEST,M3.5.0,M10.5.0/3"}):
                self.assertEqual(host.wanted_settings(path), {"timezone": "CET-1CEST,M3.5.0,M10.5.0/3",
                                                              "city": "Kraków", "latitude": 50.06, "longitude": 19.94})

    def test_coordinates_compare_loosely(self):
        self.assertFalse(host.differs(50.061430000000001, 50.06143))
        self.assertFalse(host.differs(0, 0.0))
        self.assertTrue(host.differs(0, 50.06143))
        self.assertTrue(host.differs("Weather", "Kraków"))
        self.assertTrue(host.differs(None, 50.0))


if __name__ == "__main__":
    unittest.main()
