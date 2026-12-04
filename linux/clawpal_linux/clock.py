"""The PC's clock settings, for the display: its time zone as a POSIX TZ string and 12- or 24-hour time.

The display keeps a POSIX TZ string (`timezone` in its settings, applied with setenv("TZ")), not a zone
name, so the rules come from the PC's own zone file: TZif version 2+ files end with that string (RFC 8536).
"""
from __future__ import annotations

import locale
import os
import re
from pathlib import Path

# What the display accepts (firmware/main/settings/buddy_settings.c, buddy_settings_parse).
_DISPLAY_TZ = re.compile(r"^[A-Za-z0-9+,.:/<>-]{3,127}$")
LOCALTIME = Path("/etc/localtime")
ZONEINFO = Path("/usr/share/zoneinfo")


def posix_tz_from_tzif(data: bytes) -> str | None:
    """The POSIX TZ string in a TZif file's footer, or None when it has none the display can use."""
    if not data.startswith(b"TZif") or data[4:5] not in (b"2", b"3", b"4") or not data.endswith(b"\n"):
        return None
    start = data.rfind(b"\n", 0, len(data) - 1)
    try:
        value = data[start + 1:-1].decode("ascii")
    except UnicodeDecodeError:
        return None
    return value if _DISPLAY_TZ.match(value) else None


def host_timezone(tz: str | None = None, localtime: Path = LOCALTIME, zoneinfo: Path = ZONEINFO) -> str | None:
    """The PC's time zone: $TZ when set (a zone name, a file, or already a POSIX string), else /etc/localtime."""
    tz = os.environ.get("TZ") if tz is None else tz
    path = localtime
    if tz:
        name = tz.removeprefix(":")
        path = Path(name) if name.startswith("/") else zoneinfo / name
        if not path.is_file():
            # Not a zone file: a POSIX string has an offset in it ("UTC0", "CET-1CEST,M3.5.0,M10.5.0/3").
            return tz if not tz.startswith(":") and _DISPLAY_TZ.match(tz) and any(c.isdigit() for c in tz) else None
    try:
        return posix_tz_from_tzif(path.read_bytes())
    except OSError:
        return None


def uses_24_hour(time_format: str) -> bool | None:
    """Whether a strftime time format (a locale's T_FMT) shows 24-hour time; None when it doesn't say."""
    if re.search(r"%[EO]?[Ilrp]", time_format):
        return False
    if re.search(r"%[EO]?[HkTR]", time_format):
        return True
    return None


def host_24_hour() -> bool | None:
    """From the PC's time locale (LC_ALL, LC_TIME or LANG); None for the C locale, which says nothing."""
    previous = locale.setlocale(locale.LC_TIME)
    try:
        name = locale.setlocale(locale.LC_TIME, "")
        if name in ("C", "POSIX") or name.startswith(("C.", "POSIX.")):
            return None
        return uses_24_hour(locale.nl_langinfo(locale.T_FMT))
    except locale.Error:
        return None
    finally:
        locale.setlocale(locale.LC_TIME, previous)


def host_clock() -> dict[str, object]:
    """The display settings to match the PC: `timezone` and `use_24h`, each only when the PC says."""
    wanted: dict[str, object] = {}
    if (timezone := host_timezone()) is not None:
        wanted["timezone"] = timezone
    if (use_24h := host_24_hour()) is not None:
        wanted["use_24h"] = use_24h
    return wanted
