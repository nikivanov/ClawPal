import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from clawpal_linux import claude, claude_bridge as bridge

NOW = 1_800_000_000.0
BRIDGE = Path(bridge.__file__).resolve()


def event(name, **extra):
    return {"session_id": "abc-123", "hook_event_name": name, "cwd": "/home/me/git/ClawPal", **extra}


class ObserveTests(unittest.TestCase):
    def test_states_follow_the_events(self):
        states = {}
        for name, extra in [("SessionStart", {}), ("UserPromptSubmit", {}), ("PreToolUse", {}),
                            ("Notification", {"notification_type": "permission_prompt"}), ("PermissionRequest", {}),
                            ("Stop", {}), ("Notification", {"notification_type": "idle_prompt"}), ("SessionEnd", {})]:
            states[(name, extra.get("notification_type"))] = bridge.observe(event(name, **extra), False, None, NOW)["state"]
        self.assertEqual(list(states.values()), ["recent", "working", "working", "waiting", "waiting", "completed",
                                                 "completed", "interrupted"])
        self.assertIsNone(bridge.observe(event("Unknown"), False, None, NOW))
        self.assertIsNone(bridge.observe({"session_id": "../etc", "hook_event_name": "Stop"}, False, None, NOW))

    def test_project_title_and_status_line_limits(self):
        start = bridge.observe(event("UserPromptSubmit", session_name="Port the USB link"), False, None, NOW,
                               {"pid": 42, "started": 7, "pid_ns": "pid:[1]"})
        self.assertEqual((start["project"], start["title"], start["pid"]), ("ClawPal", "Port the USB link", 42))
        line = bridge.observe({"session_id": "abc-123", "workspace": {"project_dir": "/x/Other"}, "rate_limits": {
            "five_hour": {"used_percentage": 37.5, "resets_at": int(NOW) + 3600},
            "seven_day": {"used_percentage": 120, "resets_at": int(NOW) + 3600}}}, True, start, NOW + 5)
        self.assertEqual((line["state"], line["activity_at"], line["pid"], line["project"]), ("working", NOW, 42, "Other"))
        self.assertEqual((line["primary"]["remaining_percent"], line["primary"]["window_minutes"]), (62.5, 300))
        self.assertFalse(line["secondary"]["available"])  # 120% used isn't a reading


class SnapshotTests(unittest.TestCase):
    def session(self, sid, state, since, **extra):
        return {"id": sid, "title": sid, "project": "p", "state": state, "seen": NOW - since, "activity_at": NOW - since,
                "ended": False, "primary": dict(bridge.EMPTY_WINDOW), "secondary": dict(bridge.EMPTY_WINDOW), "usage_at": 0, **extra}

    def test_waiting_and_working_expire(self):
        rows = [self.session("a", "waiting", 600), self.session("b", "working", 300), self.session("c", "waiting", 2000)]
        out = claude.snapshot(rows, NOW, lambda s: True)
        self.assertEqual({i["title"]: i["state"] for i in out["activity"]["items"]}, {"a": "waiting", "b": "unknown", "c": "unknown"})
        self.assertTrue(out["running"])
        self.assertEqual((out["activity"]["total_count"], out["activity"]["working_count"]), (3, 0))

    def test_dead_sessions_and_limits(self):
        window = {"available": True, "remaining_percent": 40.0, "window_minutes": 300, "reset_text": "", "resets_at": int(NOW) + 60}
        rows = [self.session("a", "working", 10, primary=window, usage_at=NOW - 30)]
        out = claude.snapshot(rows, NOW, lambda s: False)
        self.assertEqual((out["running"], out["activity"]["items"][0]["state"], out["status"]), (False, "unknown", "ready"))
        self.assertTrue(out["stale"])
        live = claude.snapshot(rows, NOW, lambda s: True)
        self.assertEqual((live["running"], live["stale"], live["age_s"], live["primary"]["remaining_percent"]), (True, False, 30, 40.0))
        self.assertEqual(claude.snapshot([], NOW, lambda s: True)["status"], "closed")

    def test_other_namespaces_go_by_their_status_line(self):
        session = {"pid": 99999, "pid_ns": "pid:[elsewhere]", "seen": NOW - 30}
        self.assertTrue(claude.alive(session, NOW, "pid:[here]"))
        self.assertFalse(claude.alive(session | {"seen": NOW - 200}, NOW, "pid:[here]"))
        mine = {"pid": os.getpid(), "pid_ns": "pid:[here]", "started": bridge.process_started(os.getpid()), "seen": 0}
        self.assertTrue(claude.alive(mine, NOW, "pid:[here]"))
        self.assertFalse(claude.alive(mine | {"started": 1}, NOW, "pid:[here]"))


class LiveLimitTests(unittest.TestCase):
    def test_usage_response_and_merge(self):
        first, second = claude.parse_usage({"five_hour": {"utilization": 25, "resets_at": "2027-06-01T08:00:00+00:00"},
                                            "seven_day": {"utilization": 10, "resets_at": None}}, NOW)
        self.assertEqual((first["remaining_percent"], second["remaining_percent"], second["resets_at"]), (75.0, 90.0, 0))
        local = claude.snapshot([], NOW, lambda s: True)
        merged = claude.merge(local, (NOW - 10, first, second), NOW, "live")
        self.assertEqual((merged["status"], merged["available"], merged["stale"], merged["age_s"]), ("live", True, False, 10))
        self.assertEqual(claude.merge(local, None, NOW, "signed_out")["status"], "signed_out")
        with self.assertRaises(ValueError):
            claude.parse_usage({"error": "nope"}, NOW)


class SettingsTests(unittest.TestCase):
    def test_connect_keeps_the_users_own_and_disconnect_gives_it_back(self):
        with tempfile.TemporaryDirectory() as folder:
            home, keep = Path(folder), Path(folder) / "clawpal"
            mine = {"statusLine": {"type": "command", "command": "~/bin/line.sh"},
                    "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "notify-send done"}]}]}, "model": "opus"}
            (home / "settings.json").write_text(json.dumps(mine))
            self.assertTrue(bridge.connect(home, keep))
            self.assertFalse(bridge.connect(home, keep))  # twice changes nothing
            settings = json.loads((home / "settings.json").read_text())
            self.assertTrue(bridge.connected(home))
            self.assertIn("--claude-statusline", settings["statusLine"]["command"])
            self.assertEqual(len(settings["hooks"]["Stop"]), 2)
            self.assertEqual(set(settings["hooks"]), set(bridge.EVENTS))
            self.assertTrue(bridge.disconnect(home, keep))
            self.assertEqual(json.loads((home / "settings.json").read_text()), mine)


class BridgeProcessTests(unittest.TestCase):
    """The script as Claude Code runs it: JSON on stdin, under a plain python3."""

    def run_bridge(self, folder, flag, payload):
        env = dict(os.environ, CLAUDE_CONFIG_DIR=folder)
        return subprocess.run([sys.executable, "-I", str(BRIDGE), flag], input=json.dumps(payload).encode(),
                              capture_output=True, env=env, timeout=10)

    def test_event_and_status_line(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(self.run_bridge(folder, "--claude-event", event("PermissionRequest")).returncode, 0)
            rows = claude.read_sessions(Path(folder) / "clawpal" / "sessions", now=os.path.getmtime(folder))
            self.assertEqual([(r["state"], r["project"]) for r in rows], [("waiting", "ClawPal")])
            # No wrapped status line: the model's name, as the Windows bridge shows.
            line = self.run_bridge(folder, "--claude-statusline", {"session_id": "abc-123", "model": {"display_name": "Opus"}})
            self.assertEqual(line.stdout.decode(), "Opus")
            # A wrapped one runs with the same input.
            (Path(folder) / "clawpal" / "previous-statusline.json").write_text(json.dumps({"command": "cat"}))
            payload = {"session_id": "abc-123", "model": {"display_name": "Opus"}}
            self.assertEqual(json.loads(self.run_bridge(folder, "--claude-statusline", payload).stdout), payload)
            self.assertEqual(self.run_bridge(folder, "--claude-event", "not json").returncode, 0)


if __name__ == "__main__":
    unittest.main()
