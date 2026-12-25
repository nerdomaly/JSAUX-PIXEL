#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from remote_faces import face_runner  # noqa: E402
from tools import send_face  # noqa: E402

HOST = "player@192.0.2.10"


class SendFaceTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.config = self.folder / "config"
        self.reply = subprocess.CompletedProcess([], 0, b"ok\n", b"")
        for patcher in (
            mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.config)}),
            mock.patch.object(send_face.subprocess, "run", side_effect=lambda *a, **k: self.reply),
        ):
            started = patcher.start()
            self.addCleanup(patcher.stop)
        self.ssh = started

    def run_cli(self, *arguments: str) -> tuple[int, str]:
        """Run the command line; returns the exit code and what it printed."""
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = send_face.main(list(arguments))
        return code, output.getvalue()

    def set_up(self) -> None:
        self.assertEqual(self.run_cli("setup", "--host", HOST)[0], 0)
        self.ssh.reset_mock()

    def ssh_call(self) -> tuple[list[str], str, Path]:
        """The one ssh call made: its options, its remote command and its unpacked input."""
        self.ssh.assert_called_once()
        *options, separator, host, command = self.ssh.call_args.args[0]
        self.assertEqual((separator, host), ("--", HOST))
        unpacked = Path(tempfile.mkdtemp(dir=self.folder))
        face_runner.unpack(self.ssh.call_args.kwargs["input"], unpacked)
        return options, command, unpacked

    def test_setup_installs_the_service_and_remembers_the_host(self) -> None:
        self.assertEqual(self.run_cli("setup", "--host", HOST)[0], 0)
        options, command, home = self.ssh_call()
        self.assertEqual(options[0], "ssh")
        self.assertIn("BatchMode=yes", options)
        self.assertNotIn("StrictHostKeyChecking", " ".join(options))
        self.assertIn(f"enable {face_runner.SERVICE}", command)
        self.assertIn(f"restart {face_runner.SERVICE}", command)
        self.assertNotIn("sudo", command)
        installed = home / ".local/share/jsaux-remote-faces/face_runner.py"
        self.assertEqual(installed.read_bytes(), Path(face_runner.__file__).read_bytes())
        self.assertTrue((home / ".config/systemd/user" / face_runner.SERVICE).is_file())

        self.ssh.reset_mock()
        self.assertEqual(self.run_cli("setup")[0], 0)
        self.ssh_call()

    def test_picture_script_and_folder_are_sent(self) -> None:
        self.set_up()
        picture = self.folder / "My Cat; reboot.PNG"
        picture.write_bytes(b"picture")
        script = self.folder / "clock.py"
        script.write_bytes(b"script")
        face = self.folder / "game_icon"
        for name in ("main.py", "lib/util.py", "lib/__pycache__/util.pyc", ".git/config"):
            (face / name).parent.mkdir(parents=True, exist_ok=True)
            (face / name).write_bytes(b"x")
        expected = {
            picture: ("my-cat--reboot", ["picture.png"]),
            script: ("clock", ["main.py"]),
            face: ("game_icon", ["lib/util.py", "main.py"]),
        }
        for path, (name, files) in expected.items():
            with self.subTest(name):
                self.ssh.reset_mock()
                self.assertEqual(self.run_cli("send", str(path)), (0, "ok\n"))
                _, command, unpacked = self.ssh_call()
                self.assertTrue(command.endswith(f'face_runner.py" receive {name}'), command)
                self.assertRegex(name, face_runner.FACE_NAME)
                sent = [p.relative_to(unpacked) for p in unpacked.rglob("*") if p.is_file()]
                self.assertEqual(sorted(map(str, sent)), files)

    def test_unusable_faces_and_hosts_fail_before_connecting(self) -> None:
        face = self.folder / "face.png"
        face.write_bytes(b"picture")
        self.assertIn("not set up yet", self.run_cli("send", str(face))[1])
        for host in ("-oProxyCommand=x@host", "user@-host", "user@host;reboot", "host", "a@b c"):
            with self.subTest(host):
                code, output = self.run_cli("setup", f"--host={host}")
                self.assertEqual((code, "not a valid user@address" in output), (1, True))
        self.assertFalse(self.config.exists())
        self.ssh.assert_not_called()

        self.set_up()
        (self.folder / "notes.txt").touch()
        (self.folder / "empty").mkdir()
        bad = {"missing.png": "no such file", "notes.txt": "unsupported", "empty": "no main.py"}
        for name, reason in bad.items():
            with self.subTest(name):
                code, output = self.run_cli("send", str(self.folder / name))
                self.assertEqual(code, 1)
                self.assertIn(reason, output)
        self.ssh.assert_not_called()

    def test_ssh_failure_and_remote_error_are_told_apart(self) -> None:
        self.set_up()
        face = self.folder / "face.png"
        face.write_bytes(b"picture")
        self.reply = subprocess.CompletedProcess([], 255, b"", b"Permission denied (publickey).\n")
        code, output = self.run_cli("send", str(face))
        self.assertEqual(code, 1)
        self.assertRegex(output, "^error: cannot reach .*Permission denied")
        self.reply = subprocess.CompletedProcess([], 1, b"", b"error: the list is full\n")
        self.assertEqual(self.run_cli("send", str(face)), (1, "error: the list is full\n"))

    def test_logs_and_remove(self) -> None:
        self.set_up()
        self.reply = subprocess.CompletedProcess([], 0, b"clock: started\n", b"")
        self.assertEqual(self.run_cli("logs"), (0, "clock: started\n"))
        self.assertIn(face_runner.SERVICE, self.ssh.call_args.args[0][-1])
        saved = self.config / "jsaux-remote-faces" / "host"
        self.reply = subprocess.CompletedProcess([], 1, b"", b"error: removed, except: x\n")
        self.assertEqual(self.run_cli("remove")[0], 1)
        self.assertTrue(saved.exists())
        self.reply = subprocess.CompletedProcess([], 0, b"ok\n", b"")
        self.assertEqual(self.run_cli("remove")[0], 0)
        self.assertTrue(self.ssh.call_args.args[0][-1].endswith('face_runner.py" uninstall'))
        self.assertFalse(saved.exists())


if __name__ == "__main__":
    unittest.main()
