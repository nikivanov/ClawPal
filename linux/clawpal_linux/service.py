"""Runs the host as a systemd user service: it starts with the user's session (so it has the session
D-Bus for media and the user's own access to the display's USB port), restarts if it crashes, and
logs to the journal (`journalctl --user -u clawpal`). The unit runs scripts/start.sh from this
checkout, so it keeps working after the repository is updated.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
from pathlib import Path

NAME = "clawpal"
UNIT = f"{NAME}.service"
REPO = Path(__file__).resolve().parents[2]


class ServiceError(Exception):
    pass


def unit_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user"


def _quote(value: str) -> str:
    """One argument for a unit file: quoted, with systemd's own `%` specifiers escaped."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def unit_text(repo: Path = REPO) -> str:
    return f"""[Unit]
Description=ClawPal display host (feeds the display over USB)
Documentation={_quote("file://" + str(repo / "linux" / "README.md"))}

[Service]
Type=exec
# The host waits for the display by itself, so it may start before the display is plugged in.
ExecStart={_quote(str(repo / "scripts" / "start.sh"))}
# It only ever exits when stopped; any other exit is a crash.
Restart=on-failure
RestartSec=10
Environment=PYTHONUNBUFFERED=1
SyslogIdentifier={NAME}

[Install]
WantedBy=default.target
"""


def in_container() -> bool:
    return Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()


def _systemctl(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], check=check, text=True, capture_output=True)


def _ready() -> None:
    if in_container():
        # A container may reach the PC's systemd through the shared session bus, but a unit written
        # here would land in the container's home, and the service has to run on the PC anyway.
        raise ServiceError("run this on the PC, not in the dev container: scripts/start.sh service install")
    if not shutil.which("systemctl"):
        raise ServiceError("systemctl not found: this needs a systemd user session")


def install() -> Path:
    """Write the unit, enable it for the session and (re)start it. Returns the unit file."""
    _ready()
    path = unit_dir() / UNIT
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(unit_text(), encoding="utf-8")
    try:
        _systemctl("daemon-reload")
        _systemctl("enable", UNIT)
        _systemctl("restart", UNIT)
    except subprocess.CalledProcessError as error:
        raise ServiceError((error.stderr or error.stdout or str(error)).strip()) from error
    return path


def remove() -> Path | None:
    """Stop and disable the service and delete its unit; None when it wasn't installed."""
    _ready()
    path = unit_dir() / UNIT
    if not path.exists():
        return None
    _systemctl("disable", "--now", UNIT, check=False)
    path.unlink()
    _systemctl("daemon-reload", check=False)
    return path


class JournalFormatter(logging.Formatter):
    """Under systemd: no timestamp (the journal adds its own) and a `<N>` syslog priority prefix,
    which the journal reads, so `journalctl -p warning` and its colours work."""

    PRIORITIES = {logging.DEBUG: 7, logging.INFO: 6, logging.WARNING: 4, logging.ERROR: 3, logging.CRITICAL: 2}

    def __init__(self) -> None:
        super().__init__("%(message)s")

    def format(self, record: logging.LogRecord) -> str:
        priority = self.PRIORITIES.get(record.levelno, 6)
        # Every line of a multi-line message (a traceback) gets the priority.
        return "\n".join(f"<{priority}>{line}" for line in super().format(record).splitlines())


def under_journal() -> bool:
    """True when stderr is the journal (systemd sets JOURNAL_STREAM to its device and inode)."""
    stream = os.environ.get("JOURNAL_STREAM", "")
    try:
        device, inode = (int(part) for part in stream.split(":"))
        info = os.fstat(2)
    except (ValueError, OSError):
        return False
    return (info.st_dev, info.st_ino) == (device, inode)
