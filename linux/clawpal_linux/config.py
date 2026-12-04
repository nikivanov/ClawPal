"""The host's config file, shared with scripts/write-display-settings.py, which writes the pairing token.

    {"token": "<64 hex>", "port": "/dev/ttyACM0",
     "location": {"name": "Kraków", "latitude": 50.06, "longitude": 19.94, "region": "...", "country": "..."}}
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from .location import Place, valid_coordinates
from .protocol import is_lower_hex

DEFAULT_PATH = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "clawpal" / "linux.json"


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    token: str
    port: str | None


def load(path: Path = DEFAULT_PATH) -> Config:
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        values = {}
    except (OSError, ValueError) as error:
        raise ConfigError(f"{path}: {error}") from error
    token = values.get("token", "")
    if not is_lower_hex(token, 64):
        raise ConfigError(f"No pairing token in {path}. Pair the display over USB first:\n"
                          "  python scripts/write-display-settings.py --port /dev/ttyACM0")
    return Config(token, values.get("port"))


def load_location(path: Path = DEFAULT_PATH) -> Place | None:
    """The weather's place, or None when none is set (or the file can't be read: the host keeps going)."""
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("location")
        place = Place(str(value["name"]), float(value["latitude"]), float(value["longitude"]),
                      str(value.get("region", "")), str(value.get("country", "")))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    return place if place.name.strip() and valid_coordinates(place.latitude, place.longitude) else None


def save_location(place: Place | None, path: Path = DEFAULT_PATH) -> None:
    """Sets (or with None, clears) the place, keeping everything else in the file."""
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        values = {}
    except (OSError, ValueError) as error:
        raise ConfigError(f"{path}: {error}") from error
    if place is None:
        values.pop("location", None)
    else:
        values["location"] = {"name": place.name, "latitude": place.latitude, "longitude": place.longitude,
                              "region": place.region, "country": place.country}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(values, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.chmod(0o600)  # it holds the pairing token
    temporary.replace(path)
