"""The host's config file.

    {"port": "/dev/ttyACM0",
     "location": {"name": "Kraków", "latitude": 50.06, "longitude": 19.94, "region": "...", "country": "..."}}
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from .location import Place, valid_coordinates

DEFAULT_PATH = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "clawpal" / "linux.json"


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    port: str | None
    claude_live_limits: bool = False


def load(path: Path = DEFAULT_PATH) -> Config:
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        values = {}
    except (OSError, ValueError) as error:
        raise ConfigError(f"{path}: {error}") from error
    return Config(values.get("port"), values.get("claude_live_limits") is True)


def load_location(path: Path = DEFAULT_PATH) -> Place | None:
    """The weather's place, or None when none is set (or the file can't be read: the host keeps going)."""
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("location")
        place = Place(str(value["name"]), float(value["latitude"]), float(value["longitude"]),
                      str(value.get("region", "")), str(value.get("country", "")))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    return place if place.name.strip() and valid_coordinates(place.latitude, place.longitude) else None


# The display's apps (firmware/main/ui/buddy_apps.c); Home is always there and isn't listed.
APP_KEYS = ("pc_monitor", "clock", "music", "timer", "codex", "weather", "claude", "shortcuts", "audio", "printer",
            "pins", "wifi")
HOME_SLOTS = 5


def check_apps(home_order: list[str] | None, apps_off: list[str] | None) -> None:
    """Raises ConfigError for lists the display would refuse (buddy_settings.c, parse_apps)."""
    for name, keys in (("home", home_order), ("apps off", apps_off)):
        if keys is None:
            continue
        unknown = [key for key in keys if key not in APP_KEYS]
        if unknown:
            raise ConfigError(f"Unknown app{'s' if len(unknown) > 1 else ''} for {name}: {', '.join(unknown)} "
                              f"(apps: {', '.join(APP_KEYS)})")
        if len(set(keys)) != len(keys):
            raise ConfigError(f"An app is listed twice for {name}")
    if home_order is not None and len(home_order) > HOME_SLOTS:
        raise ConfigError(f"Home has room for {HOME_SLOTS} apps")
    clash = set(home_order or []) & set(apps_off or [])
    if clash:
        raise ConfigError(f"Switched-off apps can't be on Home: {', '.join(sorted(clash))}")


def load_apps(path: Path = DEFAULT_PATH) -> tuple[list[str] | None, list[str] | None]:
    """Home's apps in order and the apps switched off, each None when this PC leaves it to the display."""
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    lists = []
    for key in ("home_order", "apps_off"):
        value = values.get(key)
        lists.append(list(value) if isinstance(value, list) and all(isinstance(k, str) for k in value) else None)
    try:
        check_apps(*lists)
    except ConfigError:
        return None, None
    return lists[0], lists[1]


# Home dims to its darkest after this many minutes untouched (firmware: home_dim_seconds, 15 s to an hour, 0 never).
HOME_DIM_MAX_MINUTES = 60


def check_home_dim(minutes: object) -> int:
    """The minutes as a whole number the display accepts (0 is never); raises ConfigError otherwise."""
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 <= minutes <= HOME_DIM_MAX_MINUTES:
        raise ConfigError(f"Home dims after 1 to {HOME_DIM_MAX_MINUTES} whole minutes, or off")
    return minutes


def load_home_dim(path: Path = DEFAULT_PATH) -> int | None:
    """Minutes before an untouched Home dims (0 never), or None when this PC leaves it to the display."""
    try:
        return check_home_dim(json.loads(path.read_text(encoding="utf-8"))["home_dim_minutes"])
    except (OSError, ValueError, TypeError, KeyError, ConfigError):
        return None


def load_printers(path: Path = DEFAULT_PATH):
    """(alerts on, the saved Bambu printers); printers that don't check out are left out."""
    from .printers import MAX_PRINTERS, PrinterConfig, valid_access_code, valid_host, valid_serial
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True, []
    printers = []
    for entry in values.get("printers") or []:
        try:
            printer = PrinterConfig(int(entry["id"]), str(entry["name"]), str(entry["host"]), str(entry["serial"]),
                                    str(entry["access_code"]), entry.get("pin") or None)
        except (KeyError, TypeError, ValueError):
            continue
        if (1 <= printer.id <= 255 and printer.name.strip() and valid_host(printer.host) and valid_serial(printer.serial)
                and valid_access_code(printer.access_code) and all(p.id != printer.id for p in printers)):
            printers.append(printer)
    return values.get("printer_alerts") is not False, printers[:MAX_PRINTERS]


def printer_camera(path: Path = DEFAULT_PATH) -> bool:
    """Whether to send the display printers' camera stills (on unless switched off)."""
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("printer_camera") is not False
    except (OSError, ValueError, AttributeError):
        return True


def save_printers(printers, path: Path = DEFAULT_PATH) -> None:
    save_value("printers", [{"id": p.id, "name": p.name, "host": p.host, "serial": p.serial,
                             "access_code": p.access_code, "pin": p.pin} for p in printers] or None, path)


def save_printer_pin(printer_id: int, pin: str, path: Path = DEFAULT_PATH) -> None:
    """Keeps a newly learned certificate pin, only for a printer that hasn't got one yet."""
    _, printers = load_printers(path)
    for printer in printers:
        if printer.id == printer_id and not printer.pin:
            printer.pin = pin
            save_printers(printers, path)


def save_value(key: str, value, path: Path = DEFAULT_PATH) -> None:
    """Sets (or with None, removes) one top-level value, keeping everything else in the file."""
    _update(path, lambda values: values.pop(key, None) if value is None else values.__setitem__(key, value))


def save_location(place: Place | None, path: Path = DEFAULT_PATH) -> None:
    """Sets (or with None, clears) the place, keeping everything else in the file."""
    location = None if place is None else {"name": place.name, "latitude": place.latitude, "longitude": place.longitude,
                                           "region": place.region, "country": place.country}
    save_value("location", location, path)


def _update(path: Path, change) -> None:
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        values = {}
    except (OSError, ValueError) as error:
        raise ConfigError(f"{path}: {error}") from error
    change(values)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(values, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.chmod(0o600)  # it holds the pairing token
    temporary.replace(path)
