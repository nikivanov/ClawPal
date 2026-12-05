import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from clawpal_linux import __main__ as host
from clawpal_linux import config


def cli(path, *args):
    return subprocess.run([sys.executable, "-m", "clawpal_linux", "--config", str(path), *args],
                          capture_output=True, text=True, cwd=Path(__file__).parents[1])


class AppsTests(unittest.TestCase):
    def test_commands_keep_the_lists_consistent(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "linux.json"
            path.write_text(json.dumps({"token": "ab" * 32}))
            self.assertEqual(cli(path, "apps", "off", "codex").returncode, 0)
            self.assertEqual(cli(path, "home", "pc_monitor", "claude", "weather", "music", "clock").returncode, 0)
            self.assertEqual(config.load_apps(path), (["pc_monitor", "claude", "weather", "music", "clock"], ["codex"]))
            self.assertEqual(json.loads(path.read_text())["token"], "ab" * 32)
            # Switching an app off takes it off Home; putting it on Home switches it back on.
            cli(path, "apps", "off", "weather")
            self.assertEqual(config.load_apps(path), (["pc_monitor", "claude", "music", "clock"], ["codex", "weather"]))
            cli(path, "home", "weather", "clock")
            self.assertEqual(config.load_apps(path), (["weather", "clock"], ["codex"]))
            refused = cli(path, "home", "a", "b")
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("Unknown apps", refused.stderr)
            self.assertNotEqual(cli(path, "home", *config.APP_KEYS[:6]).returncode, 0)  # six won't fit

    def test_sync_takes_a_switched_off_app_off_home(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "linux.json"
            path.write_text(json.dumps({"apps_off": ["codex"]}))
            with mock.patch.object(host, "host_clock", return_value={}):
                wanted = host.wanted_settings(path)
            self.assertEqual(wanted, {"apps_off": ["codex"]})
            display = {"schema": 14, "home_order": ["pc_monitor", "codex", "claude", "music", "clock"], "apps_off": []}
            saved = {}

            async def get(link, auth):
                return dict(display)

            async def save(link, auth, settings):
                saved.update(settings)

            with mock.patch.object(host, "get_settings", get), mock.patch.object(host, "save_settings", save):
                self.assertTrue(asyncio.run(host.sync_settings(None, None, wanted)))
            self.assertEqual((saved["apps_off"], saved["home_order"]), (["codex"], ["pc_monitor", "claude", "music", "clock"]))


if __name__ == "__main__":
    unittest.main()
