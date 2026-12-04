"""The host's config file, shared with scripts/write-display-settings.py, which writes the pairing token."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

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
