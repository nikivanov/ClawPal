"""The Claude app's PC side: Claude Code sessions from the hook bridge's files (claude_bridge.py), and,
when switched on, the account's live limits. A port of ClaudeContract.Snapshot, ClaudeUsage and
ClaudeLiveLimits; the display gets the same `claude` object as from the Windows app, plus `focus: false`:
this PC can't bring a session's window forward, so the display shows a read-only banner instead of
"Show on PC".

Live limits read Claude Code's own sign-in (<claude config>/.credentials.json) and make one read-only
request to the same undocumented endpoint the Windows app and Claude Desktop use. The token is only
sent there: never saved, logged or given to the display. Claude Code renews it; a refused one waits
for Claude to replace it.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from . import claude_bridge as bridge

log = logging.getLogger(__name__)
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
MAX_AGE_S = 31536000


def age(timestamp: float, now: float) -> int:
    return int(min(max(now - timestamp, 0), MAX_AGE_S))


def read_sessions(folder: Path | None = None, now: float | None = None) -> list[dict]:
    """The bridge's session files, newest first; files untouched for two days are removed."""
    folder = folder or bridge.sessions_dir()
    now = time.time() if now is None else now
    rows = []
    try:
        files = sorted(folder.glob("*.session.json"), key=lambda f: f.stat().st_mtime, reverse=True)[:64]
    except OSError:
        return rows
    for file in files:
        try:
            info = file.stat()
            if info.st_mtime < now - 2 * 86400:
                file.unlink(missing_ok=True)
                file.with_name(file.name.replace(".session.json", ".lock")).unlink(missing_ok=True)
                continue
            if info.st_size > 16384:
                continue
            row = json.loads(file.read_text(encoding="utf-8"))
            if isinstance(row, dict) and isinstance(row.get("id"), str):
                rows.append(row)
        except (OSError, ValueError):
            continue
    return rows


def alive(session: dict, now: float, namespace: str | None = None) -> bool:
    """Whether its Claude Code is still running. A process in another PID namespace (Claude Code on the
    PC, read from a container, or the other way round) can't be checked; its status line refreshes every
    30 seconds, so a session seen in the last 90 seconds counts."""
    pid = session.get("pid") or 0
    namespace = bridge.pid_namespace() if namespace is None else namespace
    if pid <= 0 or not namespace or session.get("pid_ns") != namespace:
        return now - float(session.get("seen") or 0) < 90
    started = bridge.process_started(pid)
    return started != 0 and started == session.get("started")


def _window(value) -> dict:
    return value if isinstance(value, dict) and value.get("available") else dict(bridge.EMPTY_WINDOW)


def snapshot(sessions: list[dict], now: float, is_alive) -> dict:
    """The `claude` object from the sessions (ClaudeContract.Snapshot)."""
    sessions = sorted((s for s in sessions if now - 86400 < float(s.get("seen") or 0) <= now + 60),
                      key=lambda s: s.get("seen") or 0, reverse=True)[:32]
    live = [s for s in sessions if not s.get("ended") and is_alive(s)]
    running = bool(live)
    # An active session without quota data never borrows another account's old reading.
    usage = (live if running else sessions)[0] if (live if running else sessions) else None
    first, second = _window(usage and usage.get("primary")), _window(usage and usage.get("secondary"))
    if first["resets_at"] <= now:
        first = dict(bridge.EMPTY_WINDOW)
    if second["resets_at"] <= now:
        second = dict(bridge.EMPTY_WINDOW)
    available = first["available"] or second["available"]
    usage_age = age(float(usage.get("usage_at") or 0), now) if usage else 0

    def item(session: dict) -> dict:
        since = age(float(session.get("activity_at") or 0), now)
        state = session.get("state") or "unknown"
        # A permission prompt sends nothing more until it is answered, so waiting lasts longer.
        if ((state == "working" and since > 120) or (state == "waiting" and since > 1800) or
                (state in ("working", "waiting") and (session.get("ended") or not is_alive(session)))):
            state = "unknown"
        return {"title": session.get("title", ""), "project": session.get("project", ""), "state": state, "age_s": since}

    ordered = sorted(sessions, key=lambda s: (not s.get("ended") and is_alive(s), s.get("activity_at") or 0), reverse=True)
    items = [item(s) for s in ordered]
    return {
        "running": running, "available": available, "stale": available and (not running or usage_age > 120),
        "status": "ready" if available else "no_limits" if running else "closed", "plan": "", "age_s": usage_age,
        "primary": first, "secondary": second,
        "activity": {"available": bool(sessions), "stale": not running, "status": "local" if running else "closed",
                     "age_s": 0, "working_count": sum(i["state"] == "working" for i in items),
                     "total_count": len(sessions), "items": items[:3]},
    }


# ---- Live limits ----

def read_credential(directory: Path | None = None) -> tuple[str, int] | None:
    """Claude Code's access token and its expiry (ms), from its own credentials file; None without one."""
    try:
        data = json.loads(((directory or bridge.claude_dir()) / ".credentials.json").read_text(encoding="utf-8"))
        auth = data["claudeAiOauth"]
        token, expires = auth["accessToken"], auth["expiresAt"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if (not isinstance(token, str) or not 0 < len(token) <= 8192 or any(not "!" <= c <= "~" for c in token)
            or not isinstance(expires, int) or expires <= 0):
        return None
    return token, expires


def parse_usage(data: object, now: float) -> tuple[dict, dict]:
    """The usage response's two windows (ClaudeLiveLimits.Parse)."""
    if not isinstance(data, dict) or ("five_hour" not in data and "seven_day" not in data):
        raise ValueError("unrecognized usage response")

    def one(name: str, minutes: int) -> dict:
        value = data.get(name)
        used = value.get("utilization") if isinstance(value, dict) else None
        if not isinstance(used, (int, float)) or isinstance(used, bool) or used < 0:
            return dict(bridge.EMPTY_WINDOW)
        reset_at = 0
        if isinstance(value.get("resets_at"), str):
            try:
                reset_at = int(datetime.fromisoformat(value["resets_at"].replace("Z", "+00:00")).timestamp())
            except ValueError:
                return dict(bridge.EMPTY_WINDOW)
            if reset_at <= now or reset_at > 0xFFFFFFFF:
                return dict(bridge.EMPTY_WINDOW)
        return {"available": True, "remaining_percent": round(min(max(100 - used, 0), 100), 1), "window_minutes": minutes,
                "reset_text": "", "resets_at": reset_at}

    return one("five_hour", 300), one("seven_day", 10080)


def merge(local: dict, quota: tuple[float, dict, dict] | None, now: float, status: str) -> dict:
    """Live limits over the status line's (ClaudeLiveLimits.Merge): the newer reading wins."""
    if quota is None:
        return local | {"available": False, "stale": False, "primary": dict(bridge.EMPTY_WINDOW),
                        "secondary": dict(bridge.EMPTY_WINDOW), "age_s": 0, "status": status}
    captured, first, second = quota
    quota_age = age(captured, now)
    if local["available"] and not local["stale"] and local["age_s"] < quota_age:
        return local
    timely = captured <= now + 60 and quota_age <= 1800
    valid = lambda w: w if timely and (w["resets_at"] == 0 or w["resets_at"] > now) else dict(bridge.EMPTY_WINDOW)
    first, second = valid(first), valid(second)
    available = first["available"] or second["available"]
    stale = available and (status != "live" or quota_age > 120)
    return local | {"available": available, "primary": first, "secondary": second, "age_s": quota_age if available else 0,
                    "stale": stale, "status": ("cached" if stale else "live") if available else
                    "no_limits" if status == "live" else status}


def fetch_usage(token: str) -> tuple[int, object]:
    """One GET of the usage endpoint: (HTTP status, parsed JSON or None). Redirects aren't followed."""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    request = urllib.request.Request(USAGE_URL, headers={"Authorization": f"Bearer {token}",
                                                         "anthropic-beta": "oauth-2025-04-20",
                                                         "User-Agent": "ClawPal-Linux/0.1"})
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=12) as response:
            body = response.read(65537)
            if len(body) > 65536:
                raise ValueError("usage response too large")
            return response.status, json.loads(body)
    except urllib.error.HTTPError as error:
        return error.code, None


class LiveLimits:
    def __init__(self) -> None:
        self.status = "connecting"
        self._quota: tuple[float, dict, dict] | None = None
        self._next_attempt = 0.0
        self._failures = 0
        self._rejected = ""
        self._task: asyncio.Task | None = None

    def close(self) -> None:
        if self._task:
            self._task.cancel()

    def merged(self, local: dict, now: float) -> dict:
        credential = read_credential()
        if credential is None:
            return local if local["available"] else local | {"status": "signed_out"}
        token, expires = credential
        fingerprint = hashlib.sha256(token.encode()).hexdigest()
        if expires <= (now + 15) * 1000 or fingerprint == self._rejected:
            self.status = "signed_out"
        elif now >= self._next_attempt and self._task is None:
            self._task = asyncio.create_task(self._refresh(token, fingerprint, local["running"]))
        return merge(local, self._quota, now, self.status)

    async def _refresh(self, token: str, fingerprint: str, running: bool) -> None:
        try:
            code, data = await asyncio.to_thread(fetch_usage, token)
            now = time.time()
            if code == 200:
                first, second = parse_usage(data, now)
                self._quota = (now, first, second)
                self.status = "live" if first["available"] or second["available"] else "no_limits"
                self._failures, self._rejected = 0, ""
                self._next_attempt = now + (60 if running else 300)
            elif code in (401, 403):
                # Don't retry a refused token, nor refresh it: Claude Code does that.
                self._rejected, self.status, self._next_attempt = fingerprint, "signed_out", now + 300
            else:
                self._failures += 1
                self.status = "rate_limited" if code == 429 else "error"
                self._next_attempt = now + (300 if code == 429 else min(300, 30 * 2 ** min(self._failures - 1, 4)))
        except asyncio.CancelledError:
            raise
        except (OSError, ValueError) as error:
            # Messages and bodies can hold sensitive data; only the kind of failure is logged.
            log.info("Claude limits unavailable: %s", type(error).__name__)
            self._failures += 1
            self.status = "error"
            self._next_attempt = time.time() + min(300, 30 * 2 ** min(self._failures - 1, 4))
        finally:
            self._task = None


class Claude:
    """The `claude` object for each frame, or None while Claude Code isn't connected to the bridge."""

    def __init__(self, live_limits: bool = False) -> None:
        self._live = LiveLimits() if live_limits else None

    def close(self) -> None:
        if self._live:
            self._live.close()

    def sample(self) -> dict | None:
        now = time.time()
        sessions = read_sessions(now=now)
        if not sessions and not bridge.connected():
            return None
        namespace = bridge.pid_namespace()
        local = snapshot(sessions, now, lambda s: alive(s, now, namespace))
        stats = self._live.merged(local, now) if self._live else local
        stats["focus"] = False
        return stats
