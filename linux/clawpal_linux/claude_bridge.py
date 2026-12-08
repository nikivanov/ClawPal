#!/usr/bin/env python3
"""Claude Code's side of the Claude app: what its hooks and status line run. A port of
the Windows companion's ClaudeBridge.cs and ClaudeContract.Observe (since removed).

Claude Code runs this, with its hook or status-line JSON on stdin:
    python3 .../claude_bridge.py --claude-event        (every hook event)
    python3 .../claude_bridge.py --claude-statusline   (the status line; it runs the one it wrapped)

Each event leaves one small file per session in <claude config>/clawpal/sessions/: a session ID, its
name, project folder name, state, timestamps, quota windows from the status line and the Claude Code
process that owns it. Prompts, transcripts and tool arguments are never kept. The host process
(clawpal_linux.claude) reads these files. The folder sits in Claude Code's own config directory, so
sessions on the PC and in a devcontainer that mounts ~/.claude both reach the host.

Standard library only: this runs under whatever python3 the machine Claude Code runs on has.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

EVENT_FLAG, STATUS_FLAG = "--claude-event", "--claude-statusline"
EVENTS = ["SessionStart", "SessionEnd", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PermissionRequest",
          "Notification", "Stop", "StopFailure"]
MAX_INPUT = 1 << 20
SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def claude_dir() -> Path:
    custom = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(custom).expanduser().resolve() if custom else Path.home() / ".claude"


def bridge_dir() -> Path:
    return claude_dir() / "clawpal"


def sessions_dir() -> Path:
    return bridge_dir() / "sessions"


def limit_text(text: str | None, max_bytes: int) -> str:
    """MusicContract.LimitText: control characters become spaces, then whole characters up to the limit."""
    out, used = [], 0
    for char in text or "":
        if unicodedata.category(char) == "Cc" or char in "\u2028\u2029":
            char = " "
        size = len(char.encode("utf-8"))
        if used + size > max_bytes:
            break
        out.append(char)
        used += size
    return "".join(out).strip()


def _text(root: dict, key: str) -> str | None:
    value = root.get(key) if isinstance(root, dict) else None
    return value if isinstance(value, str) else None


EMPTY_WINDOW = {"available": False, "remaining_percent": 0.0, "window_minutes": 0, "reset_text": "", "resets_at": 0}


def window(limits: dict, name: str, minutes: int, now: float) -> dict:
    """One status-line quota window: what is left of it and when it resets."""
    value = limits.get(name) if isinstance(limits, dict) else None
    if not isinstance(value, dict):
        return dict(EMPTY_WINDOW)
    used, reset = value.get("used_percentage"), value.get("resets_at")
    if (not isinstance(used, (int, float)) or isinstance(used, bool) or not 0 <= used <= 100 or
            not isinstance(reset, int) or isinstance(reset, bool) or reset <= now or reset > 0xFFFFFFFF):
        return dict(EMPTY_WINDOW)
    return {"available": True, "remaining_percent": round(100 - used, 1), "window_minutes": minutes, "reset_text": "",
            "resets_at": reset}


def state_for(kind: str, root: dict, prior: dict | None) -> str | None:
    notification = _text(root, "notification_type")
    return {
        "SessionStart": "recent", "UserPromptSubmit": "working", "PreToolUse": "working", "PostToolUse": "working",
        "PermissionRequest": "waiting", "Stop": "completed", "StopFailure": "interrupted", "SessionEnd": "interrupted",
        "statusline": (prior or {}).get("state", "recent"),
    }.get(kind) or ("waiting" if kind == "Notification" and notification in ("permission_prompt", "elicitation_dialog")
                    else "completed" if kind == "Notification" and notification == "idle_prompt" else None)


def observe(root: dict, status_line: bool, prior: dict | None, now: float, owner: dict | None = None) -> dict | None:
    """The session after one hook event or status-line update (ClaudeContract.Observe), or None to keep it."""
    session_id = _text(root, "session_id")
    if not session_id or not SESSION_ID.match(session_id):
        return None
    if prior and prior.get("id") != session_id:
        prior = None
    kind = "statusline" if status_line else (_text(root, "hook_event_name") or "")
    state = state_for(kind, root, prior)
    if state is None:
        return None
    title = limit_text(_text(root, "session_name") or (prior or {}).get("title", ""), 63)
    cwd = _text(root, "cwd") or ""
    workspace = root.get("workspace")
    if isinstance(workspace, dict):
        cwd = _text(workspace, "project_dir") or cwd
    project = limit_text(cwd.replace("\\", "/").rstrip("/").split("/")[-1], 31) or (prior or {}).get("project", "")
    primary = (prior or {}).get("primary", dict(EMPTY_WINDOW))
    secondary = (prior or {}).get("secondary", dict(EMPTY_WINDOW))
    usage_at = (prior or {}).get("usage_at", 0.0)
    if status_line:
        limits = root.get("rate_limits")
        primary, secondary = window(limits, "five_hour", 300, now), window(limits, "seven_day", 10080, now)
        usage_at = now
    owner = owner if owner and owner.get("pid") else {key: (prior or {}).get(key) for key in ("pid", "started", "pid_ns")}
    return {"id": session_id, "title": title, "project": project, "state": state, "seen": now,
            "activity_at": (prior or {}).get("activity_at", now) if status_line else now,
            "pid": owner.get("pid") or 0, "started": owner.get("started") or 0, "pid_ns": owner.get("pid_ns") or "",
            "ended": kind == "SessionEnd", "primary": primary, "secondary": secondary, "usage_at": usage_at}


def process_started(pid: int) -> int:
    """A process's start time in clock ticks since boot, which tells a reused PID from the original."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return int(stat[stat.rindex(")") + 2:].split()[19])
    except (OSError, ValueError, IndexError):
        return 0


def pid_namespace() -> str:
    try:
        return os.readlink("/proc/self/ns/pid")
    except OSError:
        return ""


def owner_process() -> dict:
    """The Claude Code process this hook runs under (a `claude` or `node` ancestor), so a crashed session
    can't stay live. PIDs only mean something in the same PID namespace, which is recorded with them."""
    pid = os.getpid()
    for depth in range(8):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            name = stat[stat.index("(") + 1:stat.rindex(")")]
            parent = int(stat[stat.rindex(")") + 2:].split()[1])
        except (OSError, ValueError, IndexError):
            break
        if depth > 0 and name.lower() in ("claude", "node"):
            return {"pid": pid, "started": process_started(pid), "pid_ns": pid_namespace()}
        if parent <= 1:
            break
        pid = parent
    return {}


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def store(root: dict, status_line: bool) -> None:
    session_id = _text(root, "session_id")
    if not session_id or not SESSION_ID.match(session_id):
        return
    key = hashlib.sha256(session_id.encode()).hexdigest()
    folder = sessions_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{key}.session.json"
    with open(folder / f"{key}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prior = None
        try:
            if path.stat().st_size < 16384:
                prior = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        value = observe(root, status_line, prior if isinstance(prior, dict) else None, time.time(),
                        None if status_line else owner_process())
        if value is not None:
            atomic_write(path, json.dumps(value))


def forward_status_line(text: str) -> None:
    """Shows what the status line showed before ClawPal wrapped it: its own command, fed the same input."""
    try:
        saved = json.loads((bridge_dir() / "previous-statusline.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = None
    command = saved.get("command") if isinstance(saved, dict) else None
    if not isinstance(command, str) or not command.strip():
        try:
            model = json.loads(text).get("model") or {}
            sys.stdout.write(limit_text(model.get("display_name") if isinstance(model, dict) else "", 63))
        except (ValueError, AttributeError):
            pass
        return
    try:
        done = subprocess.run(["bash", "-c", command], input=text.encode(), capture_output=True, timeout=1.8)
        sys.stdout.buffer.write(done.stdout)
    except (OSError, subprocess.TimeoutExpired):
        pass


def receive(status_line: bool) -> int:
    text = ""
    try:
        data = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(data) <= MAX_INPUT:
            text = data.decode("utf-8", "replace")
            root = json.loads(text)
            if isinstance(root, dict):
                store(root, status_line)
    except Exception:  # a monitor failure must never interrupt a Claude session
        pass
    if status_line:
        forward_status_line(text)
    return 0


# ---- Connecting and disconnecting (the Windows app's Connect / Disconnect Claude Code) ----

class SettingsError(Exception):
    pass


def hook_command(flag: str) -> str:
    # ~/.claude is often shared with devcontainers that don't have this checkout. There, python3 can't open
    # the script and exits 2, which Claude Code treats as "block". So a missing script succeeds silently.
    script = shlex.quote(str(Path(__file__).resolve()))
    return f"test ! -f {script} || /usr/bin/env python3 {script} {flag}"


def _load_settings(path: Path) -> tuple[str, dict]:
    original = path.read_text(encoding="utf-8") if path.exists() else "{}"
    if len(original) > MAX_INPUT:
        raise SettingsError(f"{path} is too large to edit safely")
    try:
        settings = json.loads(original)
    except ValueError as error:
        raise SettingsError(f"{path} isn't valid JSON: {error}") from error
    if not isinstance(settings, dict):
        raise SettingsError(f"{path} isn't a settings object")
    return original, settings


def _ours(command: object, flag: str) -> bool:
    return isinstance(command, str) and flag in command and "claude_bridge.py" in command


def _drop_our_hooks(hooks: dict) -> None:
    for name in EVENTS:
        entries = hooks.get(name)
        if not isinstance(entries, list):
            continue
        for entry in list(entries):
            actions = entry.get("hooks") if isinstance(entry, dict) else None
            if isinstance(actions, list):
                actions[:] = [a for a in actions if not (isinstance(a, dict) and _ours(a.get("command"), EVENT_FLAG))]
                if not actions:
                    entries.remove(entry)
        if not entries:
            hooks.pop(name, None)


def _write_settings(path: Path, original: str, settings: dict) -> bool:
    updated = json.dumps(settings, indent=2, ensure_ascii=False) + "\n"
    if updated.strip() == original.strip():
        return False
    # Refuse to overwrite an edit made in the meantime.
    if path.exists() and path.read_text(encoding="utf-8") != original:
        raise SettingsError(f"{path} changed while being edited; try again")
    atomic_write(path, updated)
    return True


def connected(directory: Path | None = None) -> bool:
    try:
        _, settings = _load_settings((directory or claude_dir()) / "settings.json")
    except (OSError, SettingsError):
        return False
    status = settings.get("statusLine")
    return isinstance(status, dict) and _ours(status.get("command"), STATUS_FLAG)


def connect(directory: Path | None = None, bridge: Path | None = None) -> bool:
    """Adds the hooks and wraps the status line, keeping everything already there. True if it changed."""
    directory, bridge = directory or claude_dir(), bridge or bridge_dir()
    path = directory / "settings.json"
    original, settings = _load_settings(path)
    status = settings.get("statusLine")
    if status is not None and not isinstance(status, dict):
        raise SettingsError("statusLine isn't an object")
    if not (isinstance(status, dict) and _ours(status.get("command"), STATUS_FLAG)):
        atomic_write(bridge / "previous-statusline.json", json.dumps(status))
    replacement = dict(status or {})
    replacement["type"], replacement["command"] = "command", hook_command(STATUS_FLAG)
    requested = replacement.get("refreshInterval")
    replacement["refreshInterval"] = min(30, requested) if isinstance(requested, int) and requested >= 1 else 30
    settings["statusLine"] = replacement
    hooks = settings.get("hooks", {})
    if not isinstance(hooks, dict):
        raise SettingsError("hooks isn't an object")
    _drop_our_hooks(hooks)
    for name in EVENTS:
        entries = hooks.setdefault(name, [])
        if not isinstance(entries, list):
            raise SettingsError(f"hooks.{name} isn't a list")
        entries.append({"hooks": [{"type": "command", "command": hook_command(EVENT_FLAG), "timeout": 3}]})
    settings["hooks"] = hooks
    if path.exists() and not (bridge / "settings-before-clawpal.json").exists():
        atomic_write(bridge / "settings-before-clawpal.json", original)
    return _write_settings(path, original, settings)


def disconnect(directory: Path | None = None, bridge: Path | None = None) -> bool:
    """Removes only ClawPal's hooks and gives back the status line it wrapped. True if it changed."""
    directory, bridge = directory or claude_dir(), bridge or bridge_dir()
    path = directory / "settings.json"
    previous_path = bridge / "previous-statusline.json"
    changed = False
    if path.exists():
        original, settings = _load_settings(path)
        status = settings.get("statusLine")
        if isinstance(status, dict) and _ours(status.get("command"), STATUS_FLAG):
            settings.pop("statusLine")
            try:
                previous = json.loads(previous_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                previous = None
            if isinstance(previous, dict):
                settings["statusLine"] = previous
        hooks = settings.get("hooks")
        if isinstance(hooks, dict):
            _drop_our_hooks(hooks)
            if not hooks:
                settings.pop("hooks")
        changed = _write_settings(path, original, settings)
    previous_path.unlink(missing_ok=True)
    return changed


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[1] in (EVENT_FLAG, STATUS_FLAG):
        return receive(argv[1] == STATUS_FLAG)
    sys.stderr.write(f"usage: {argv[0]} {EVENT_FLAG}|{STATUS_FLAG}  (run by Claude Code)\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
