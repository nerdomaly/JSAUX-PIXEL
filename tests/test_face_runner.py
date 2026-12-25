#!/usr/bin/env python3
from __future__ import annotations

import base64
import io
import json
import os
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from remote_faces import face_runner  # noqa: E402
from remote_faces.face_runner import CompanionError, FaceError  # noqa: E402

UNREACHABLE = "http://127.0.0.1:1"


def gif(shade: int) -> bytes:
    """The outline of a 64x54 GIF: header, one distinguishing byte and trailer."""
    return b"GIF89a" + struct.pack("<HH", 64, 54) + bytes((0, shade, 0)) + b";"


def png(width: int = 64, height: int = 54, shade: int = 0) -> bytes:
    """The outline of a PNG: signature, header, one distinguishing byte and trailer."""
    header = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", width, height)
    return header + bytes((8, 2, 0, 0, 0, shade)) + b"\0\0\0\0IEND\xaeB`\x82"


def archive(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


class FakeCompanion:
    """Behaves the way the panel test found the real companion does."""

    def __init__(self) -> None:
        self.mode = "dashboard"
        self.current = ""
        self.images: dict[str, bytes] = {}
        self.uploads: list[tuple[str, bytes]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/v1/settings/display":
                    self.reply({"activeModuleId": fake.mode})
                else:
                    gallery = {"gallery": list(fake.images)}
                    self.reply({"current_asset": fake.current, "assets": gallery})

            def do_POST(self) -> None:
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                error = getattr(fake, self.path.rsplit("/", 1)[1])(**payload)
                self.reply({"ok": False, "error": error} if error else {"ok": True})

            def reply(self, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(400 if body.get("ok") is False else 200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args) -> None:
                del args

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def upload(self, filename: str, content_base64: str) -> str | None:
        data = base64.b64decode(content_base64)
        path = Path(filename)
        stored = f"{path.stem}.gif"
        if path.suffix != f".{face_runner.picture_type(data)}" or b"broken" in data:
            return "custom_asset_decode_failed"
        if len(self.images) >= 6 and (stored not in self.images or path.suffix != ".gif"):
            return "custom_asset_limit_reached"
        self.images[stored] = data
        self.current = stored
        self.uploads.append((stored, data))
        return None

    def select(self, asset: str) -> str | None:
        if asset not in self.images:
            return "custom_asset_not_found"
        self.current, self.mode = asset, "custom"
        return None

    def delete(self, asset: str) -> str | None:
        if self.images.pop(asset, None) is None:
            return "custom_asset_not_found"
        if self.current == asset:
            self.current = next(iter(self.images), "")
        return None


class FaceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.base = self.home / ".local/share/jsaux-remote-faces"
        self.faces = self.base / "faces"
        self.fake = FakeCompanion()
        self.addCleanup(self.fake.close)
        self.companion = face_runner.Companion(self.fake.url)

    def receive(self, name: str, files: dict[str, bytes]) -> None:
        face_runner.receive(self.base, self.companion, name, archive(files))

    def stored(self) -> dict[str, bytes]:
        """Every file under faces/, so leftovers of a failed receive show up too."""
        files = (path for path in self.faces.rglob("*") if path.is_file())
        return {str(path.relative_to(self.faces)): path.read_bytes() for path in files}


class ReceiveTests(FaceTestCase):
    def test_picture_is_listed_selected_and_replaced_in_place(self) -> None:
        self.receive("cat", {"picture.png": png(128, 108)})
        self.assertEqual((self.fake.mode, self.fake.current), ("custom", "cat.gif"))
        self.receive("cat", {"picture.gif": gif(2)})
        self.assertEqual(self.fake.images, {"cat.gif": gif(2)})
        self.assertEqual(self.stored(), {"cat/picture.gif": gif(2)})

    def test_script_and_picture_replace_each_other(self) -> None:
        self.receive("clock", {"main.py": b"pass", "lib/util.py": b""})
        first = self.fake.images["clock.gif"]
        self.assertEqual(struct.unpack(">II", first[16:24]), (64, 54))
        self.assertEqual(self.fake.current, "clock.gif")
        self.receive("clock", {"picture.gif": gif(1)})
        self.assertEqual(self.stored(), {"clock/picture.gif": gif(1)})
        self.receive("clock", {"main.py": b"pass"})
        self.assertEqual(self.stored(), {"clock/main.py": b"pass"})
        self.assertEqual(list(self.fake.images), ["clock.gif"])

    def test_full_list_is_refused_but_existing_faces_can_be_replaced(self) -> None:
        self.receive("mine", {"main.py": b"old"})
        self.fake.images.update({f"other{number}.gif": gif(number) for number in range(4)})
        with self.assertRaisesRegex(FaceError, "limit for a new face is 5"):
            self.receive("extra", {"picture.gif": gif(9)})
        self.fake.images["sixth.gif"] = gif(5)
        with self.assertRaisesRegex(FaceError, "only a GIF can be replaced"):
            self.receive("mine", {"picture.png": png()})
        self.assertEqual(self.stored(), {"mine/main.py": b"old"})
        self.receive("mine", {"main.py": b"new"})
        self.assertEqual(self.stored(), {"mine/main.py": b"new"})

    def test_failed_receive_keeps_the_previous_version(self) -> None:
        self.receive("cat", {"main.py": b"old"})
        before = dict(self.fake.images)
        with self.assertRaisesRegex(FaceError, "could not read the picture"):
            self.receive("cat", {"picture.gif": b"GIF89a broken"})
        with self.assertRaisesRegex(FaceError, "could not read the picture"):
            self.receive("dog", {"picture.gif": b"GIF89a broken"})
        self.companion = face_runner.Companion(UNREACHABLE)
        with self.assertRaisesRegex(CompanionError, "not answering"):
            self.receive("cat", {"main.py": b"new"})
        self.assertEqual(self.stored(), {"cat/main.py": b"old"})
        self.assertEqual(self.fake.images, before)

    def test_unsafe_or_incomplete_archives_are_refused(self) -> None:
        link = tarfile.TarInfo("link")
        link.type, link.linkname = tarfile.SYMTYPE, "../../../outside"
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            tar.addfile(link)
        bad = {
            "parent path": archive({"main.py": b"", "../escape.py": b"x"}),
            "absolute path": archive({"main.py": b"", str(self.home / "escape.py"): b"x"}),
            "escaping link": buffer.getvalue(),
            "cut short": archive({"main.py": b"", "other.py": b""})[:512],
            "not a tar": b"hello",
            "no picture or script": archive({"notes.txt": b"hello"}),
        }
        for label, data in bad.items():
            with self.subTest(label), self.assertRaises(FaceError):
                face_runner.receive(self.base, self.companion, "bad", data)
        for name in ("../up", "a/b", "", ".hidden", "-x", "Cat"):
            with self.subTest(name=name), self.assertRaisesRegex(FaceError, "invalid face name"):
                self.receive(name, {"main.py": b""})
        self.assertEqual(self.stored(), {})
        self.assertFalse(list(self.home.rglob("escape.py")))
        self.assertEqual(self.fake.uploads, [])


# Script faces for the tests. DRAW hands over the picture sent along with it.
WAIT = b"import time\ntime.sleep(60)\n"
DRAW = b"""
import os, shutil
shutil.copyfile("first.png", os.environ["JSAUX_FACE_OUTPUT"] + ".tmp")
os.replace(os.environ["JSAUX_FACE_OUTPUT"] + ".tmp", os.environ["JSAUX_FACE_OUTPUT"])
"""


def is_running(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


class RunTests(FaceTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.logs: list[str] = []
        fast = {"CHECK_SECONDS": 0.02, "RETRY_SECONDS": 0.05, "UPLOAD_RETRY_SECONDS": 0.05}
        patcher = mock.patch.multiple(face_runner, log=self.logs.append, **fast)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.runner = self.new_runner()

    def new_runner(self) -> face_runner.FaceRunner:
        runner = face_runner.FaceRunner(self.base, self.companion)
        self.addCleanup(runner.stop)
        return runner

    def wait_for(self, condition, message: str) -> None:
        deadline = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), deadline, f"timed out: {message}; log: {self.logs}")
            self.runner.tick()
            time.sleep(0.01)

    def ticks(self, count: int = 20) -> None:
        for _ in range(count):
            self.runner.tick()
            time.sleep(0.01)

    def shown(self) -> bytes:
        return self.fake.images[self.fake.current]

    def test_pictures_of_the_selected_script_reach_the_panel(self) -> None:
        self.receive("clock", {"main.py": DRAW + WAIT, "first.png": png(shade=1)})
        self.wait_for(lambda: self.shown() == png(shade=1), "first picture")
        uploads = len(self.fake.uploads)

        output = self.runner.output
        for unusable in (png(shade=1), png(shade=2)[:-5], png(32, 32, 1), png(32, 32, 2)):
            output.write_bytes(unusable)
            self.ticks(5)
        self.assertEqual(len(self.fake.uploads), uploads)
        self.assertEqual(sum("32x32" in line for line in self.logs), 1)

        output.write_bytes(gif(7))
        self.wait_for(lambda: self.shown() == gif(7), "next picture")
        self.assertEqual(len(self.fake.uploads), uploads + 1)

    def test_full_list_is_logged_once_and_drawing_resumes(self) -> None:
        self.receive("clock", {"main.py": DRAW + WAIT, "first.png": png(shade=1)})
        self.fake.images.update({f"other{number}.gif": gif(number) for number in range(5)})
        self.wait_for(lambda: any("list is full" in line for line in self.logs), "full list")
        self.ticks()
        self.assertEqual(sum("list is full" in line for line in self.logs), 1)
        del self.fake.images["other0.gif"]
        self.wait_for(lambda: self.shown() == png(shade=1), "picture after making room")

    def test_other_selection_stops_the_script_and_its_children(self) -> None:
        children = b"import subprocess, sys\nsubprocess.Popen(['sleep', '60'])\n"
        self.receive("clock", {"main.py": children + DRAW + WAIT, "first.png": png(shade=1)})
        self.wait_for(lambda: self.shown() == png(shade=1), "first picture")
        group = self.runner.process.pid
        members = [
            int(entry.name)
            for entry in Path("/proc").iterdir()
            if entry.name.isdigit() and self.group_of(int(entry.name)) == group
        ]
        self.assertEqual(len(members), 2)

        # A picture that is ready when the selection changes must not take the panel back.
        self.fake.images["other.gif"] = gif(9)
        self.runner.output.write_bytes(png(shade=5))
        self.runner.next_check = time.monotonic() + 60
        self.fake.current = "other.gif"
        uploads = len(self.fake.uploads)
        self.runner.tick()
        self.assertIsNone(self.runner.process)
        self.wait_for(lambda: not any(map(is_running, members)), "script to end")
        self.assertEqual((self.fake.current, len(self.fake.uploads)), ("other.gif", uploads))

        self.fake.current = "clock.gif"
        self.wait_for(lambda: self.runner.process, "script to start again")
        self.fake.mode = "dashboard"
        self.wait_for(lambda: self.runner.process is None, "mode change")

    @staticmethod
    def group_of(pid: int) -> int | None:
        try:
            return os.getpgid(pid)
        except ProcessLookupError:
            return None

    def test_crashed_script_is_retried_with_a_growing_delay(self) -> None:
        self.receive("bad", {"main.py": b"raise SystemExit(3)"})
        with mock.patch.object(face_runner, "RETRY_MAX_SECONDS", 0.15):
            self.wait_for(lambda: len(self.logs) >= 9, "retries")
        crashes = [line for line in self.logs if "exit code 3" in line]
        delays = [line.split()[-2] for line in crashes[:4]]
        self.assertEqual(delays, ["0.05", "0.1", "0.15", "0.15"])
        self.receive("clock", {"main.py": DRAW + WAIT, "first.png": png(shade=1)})
        self.wait_for(lambda: self.shown() == png(shade=1), "another face")

    def test_finished_script_runs_again_only_when_selected_or_sent_again(self) -> None:
        files = {"main.py": DRAW, "first.png": png(shade=1)}
        self.receive("once", files)
        self.wait_for(lambda: "once: finished" in self.logs, "script to finish")
        self.wait_for(lambda: self.shown() == png(shade=1), "last picture")
        self.ticks()
        self.assertEqual(self.logs.count("once: started"), 1)
        self.receive("once", files)
        self.wait_for(lambda: self.logs.count("once: finished") == 2, "run after a new send")
        self.fake.mode = "dashboard"
        self.wait_for(lambda: self.runner.face is None, "deselection")
        self.fake.mode = "custom"
        self.wait_for(lambda: self.logs.count("once: finished") == 3, "run after selecting")

    def test_script_keeps_running_while_the_companion_is_away(self) -> None:
        self.receive("clock", {"main.py": WAIT})
        self.wait_for(lambda: self.runner.process, "start")
        process = self.runner.process
        self.runner.companion = face_runner.Companion(UNREACHABLE)
        self.wait_for(lambda: self.runner.away, "loss")
        self.ticks()
        self.runner.companion = self.companion
        self.wait_for(lambda: not self.runner.away, "recovery")
        self.ticks()
        self.assertIs(self.runner.process, process)
        self.assertIsNone(process.poll())
        self.assertEqual(sum("companion app" in line for line in self.logs), 2)

    def test_selection_is_followed_after_a_restart_until_the_face_is_deleted(self) -> None:
        self.receive("clock", {"main.py": WAIT})
        self.wait_for(lambda: self.runner.process, "start")
        self.runner.stop()
        self.runner = self.new_runner()
        self.wait_for(lambda: self.runner.process, "start after a restart")
        self.fake.delete("clock.gif")
        self.wait_for(lambda: self.runner.process is None, "stop after deletion")
        self.ticks()
        self.assertIsNone(self.runner.process)
        self.assertEqual(self.fake.images, {})

    def test_service_command_draws_and_ends_cleanly(self) -> None:
        self.receive("clock", {"main.py": DRAW + WAIT, "first.png": png(shade=1)})
        environment = {**os.environ, "HOME": str(self.home), "JSAUX_DAEMON_URL": self.fake.url}
        environment |= {"http_proxy": UNREACHABLE, "RUNTIME_DIRECTORY": str(self.home)}
        service = subprocess.Popen(
            [sys.executable, "-u", face_runner.__file__, "run"],
            env=environment,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(service.kill)
        deadline = time.monotonic() + 10
        while self.shown() != png(shade=1) and time.monotonic() < deadline:
            time.sleep(0.05)
        service.terminate()
        output, _ = service.communicate(timeout=10)
        self.assertEqual(self.shown(), png(shade=1))
        self.assertEqual(service.returncode, 0)
        self.assertIn("clock: stopped", output)
        self.assertEqual(list(self.home.glob("clock-*")), [])


class UninstallTests(FaceTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.receive("cat", {"picture.gif": gif(1)})
        self.receive("clock", {"main.py": b"pass"})
        self.fake.images["mine.gif"] = gif(2)
        units = self.home / ".config/systemd/user"
        units.mkdir(parents=True)
        self.unit = units / face_runner.SERVICE
        self.companion_unit = units / "jsaux-matrix-hub.service"
        self.unit.touch()
        self.companion_unit.touch()

    def uninstall(self) -> None:
        with mock.patch.object(face_runner, "systemctl") as systemctl:
            try:
                face_runner.uninstall(self.home, self.base, self.companion)
            finally:
                self.calls = [call.args for call in systemctl.call_args_list]

    def test_uninstall_removes_only_what_was_installed(self) -> None:
        self.uninstall()
        self.assertEqual(self.fake.images, {"mine.gif": gif(2)})
        self.assertEqual(self.calls, [("disable", "--now", self.unit.name), ("daemon-reload",)])
        self.assertFalse(self.base.exists() or self.unit.exists())
        self.assertTrue(self.companion_unit.exists())

    def test_uninstall_finishes_locally_when_the_companion_is_down(self) -> None:
        self.companion = face_runner.Companion(UNREACHABLE)
        with self.assertRaisesRegex(FaceError, "image cat .*; image clock "):
            self.uninstall()
        self.assertFalse(self.base.exists() or self.unit.exists())


if __name__ == "__main__":
    unittest.main()
