"""The systemd user service: its unit file, installing and removing it, and logging to the journal."""
import logging
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from clawpal_linux import service


class UnitTests(unittest.TestCase):
    def test_unit_runs_start_sh_and_restarts_after_a_crash(self):
        text = service.unit_text(Path("/srv/claw pal"))
        self.assertIn('ExecStart="/srv/claw pal/scripts/start.sh"', text)
        self.assertIn("Restart=on-failure", text)
        self.assertIn("WantedBy=default.target", text)

    def test_specifiers_and_quotes_in_the_path_are_escaped(self):
        text = service.unit_text(Path('/home/a%b/"x"'))
        self.assertIn('ExecStart="/home/a%%b/\\"x\\"/scripts/start.sh"', text)

    @unittest.skipUnless(shutil.which("systemd-analyze"), "needs systemd-analyze")
    def test_systemd_accepts_the_unit(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / service.UNIT
            path.write_text(service.unit_text(), encoding="utf-8")
            result = subprocess.run(["systemd-analyze", "verify", str(path)], capture_output=True, text=True)
        # verify also reports on the machine's other units; only this one's lines matter.
        problems = [line for line in result.stderr.splitlines() if service.UNIT in line]
        self.assertEqual(problems, [])


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": self.folder.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.folder.cleanup()

    def test_refused_in_a_container(self):
        with mock.patch.object(service, "in_container", return_value=True), self.assertRaises(service.ServiceError):
            service.install()
        self.assertFalse((service.unit_dir() / service.UNIT).exists())

    def test_install_then_remove(self):
        calls = []

        def run(args, **kwargs):
            calls.append(args[2:])
            return subprocess.CompletedProcess(args, 0, "", "")

        with mock.patch.object(service, "in_container", return_value=False), \
                mock.patch.object(service.shutil, "which", return_value="/usr/bin/systemctl"), \
                mock.patch.object(service.subprocess, "run", run):
            path = service.install()
            self.assertEqual(path.read_text(encoding="utf-8"), service.unit_text())
            self.assertEqual(calls, [["daemon-reload"], ["enable", service.UNIT], ["restart", service.UNIT]])
            calls.clear()
            self.assertEqual(service.remove(), path)
            self.assertFalse(path.exists())
            self.assertEqual(calls, [["disable", "--now", service.UNIT], ["daemon-reload"]])
            self.assertIsNone(service.remove())


class JournalTests(unittest.TestCase):
    def test_lines_carry_their_priority(self):
        formatter = service.JournalFormatter()
        record = logging.LogRecord("x", logging.WARNING, __file__, 1, "first\nsecond", None, None)
        self.assertEqual(formatter.format(record), "<4>first\n<4>second")
        record = logging.LogRecord("x", logging.INFO, __file__, 1, "fine", None, None)
        self.assertEqual(formatter.format(record), "<6>fine")

    def test_journal_is_recognised_by_stderr(self):
        info = os.fstat(2)
        with mock.patch.dict(os.environ, {"JOURNAL_STREAM": f"{info.st_dev}:{info.st_ino}"}):
            self.assertTrue(service.under_journal())
        with mock.patch.dict(os.environ, {"JOURNAL_STREAM": "1:2"}):
            self.assertFalse(service.under_journal())
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(service.under_journal())


if __name__ == "__main__":
    unittest.main()
