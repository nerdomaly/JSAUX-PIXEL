#!/usr/bin/env python3
"""Receives faces on the Steam Machine and runs the script of the selected one.

tools/send_face.py copies this file to the Steam Machine on its own, so it uses
only the standard library and imports nothing from the repository.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import fcntl
import http.client
import io
import json
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import zlib
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

COMPANION_URL = "http://127.0.0.1:39052"
SERVICE = "jsaux-face-runner.service"
FACE_NAME = re.compile(r"[a-z0-9_][a-z0-9_-]{0,63}")
WIDTH, HEIGHT = 64, 54

# The companion keeps six images. With all six used it refuses PNG updates, so
# new faces stop at five and script faces can always keep drawing.
GALLERY_LIMIT = 6
NEW_FACE_LIMIT = 5

TICK_SECONDS = 0.5  # at most one picture per tick, so two a second
CHECK_SECONDS = 1.0  # how often to ask which face is selected
STOP_SECONDS = 3.0  # time a script gets to end by itself
RETRY_SECONDS = 2.0  # wait after a first crash; doubles up to the maximum
RETRY_MAX_SECONDS = 60.0  # also how long a script must run to count as healthy again
UPLOAD_RETRY_SECONDS = 10.0

COMPANION_ERRORS = {
    "custom_asset_limit_reached": (
        "the panel's custom image list is full; delete an image in the panel and try again"
    ),
    "custom_asset_decode_failed": "the companion app could not read the picture",
}


class FaceError(Exception):
    """A failure to report to the owner as one line."""


class CompanionError(FaceError):
    """The companion app did not answer, or refused the request."""


class Companion:
    """The companion app's local HTTP API."""

    def __init__(self, url: str = COMPANION_URL) -> None:
        address = urlsplit(url)
        self.host = address.hostname or "127.0.0.1"
        self.port = address.port or 80

    def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        # http.client connects directly, whatever proxy the environment names.
        timeout = 5 if method == "GET" else 30
        connection = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            body = None if payload is None else json.dumps(payload)
            connection.request(method, path, body, {"Content-Type": "application/json"})
            response = connection.getresponse()
            reply = json.loads(response.read())
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise CompanionError(f"the companion app is not answering ({exc})") from exc
        finally:
            connection.close()
        if response.status >= 400 or not isinstance(reply, dict) or reply.get("ok") is False:
            code = str(reply.get("error")) if isinstance(reply, dict) else f"HTTP {response.status}"
            raise CompanionError(
                COMPANION_ERRORS.get(code, f"the companion app refused the request: {code}")
            )
        return reply

    def gallery(self) -> list[str]:
        return self._request("GET", "/v1/custom/assets")["assets"]["gallery"]

    def selected(self) -> str | None:
        """Name of the custom image on the panel, or None in any other mode."""
        settings = self._request("GET", "/v1/settings/display")
        if settings.get("displaySettings", settings).get("activeModuleId") != "custom":
            return None
        reply = self._request("GET", "/v1/custom/assets")
        current = reply.get("current_asset")
        return Path(current).stem if current in reply["assets"]["gallery"] else None

    def upload(self, name: str, picture: bytes) -> None:
        self._request(
            "POST",
            "/v1/custom/assets/upload",
            {
                "filename": f"{name}.{picture_type(picture)}",
                "content_base64": base64.b64encode(picture).decode("ascii"),
            },
        )

    def select(self, name: str) -> None:
        """Show an image. This also switches the panel to its custom image mode."""
        self._request("POST", "/v1/custom/assets/select", {"asset": f"{name}.gif"})

    def delete(self, name: str) -> None:
        self._request("POST", "/v1/custom/assets/delete", {"asset": f"{name}.gif"})


def picture_type(data: bytes) -> str | None:
    signatures = {b"\x89PNG\r\n\x1a\n": "png", b"GIF8": "gif", b"\xff\xd8\xff": "jpg", b"BM": "bmp"}
    return next((kind for start, kind in signatures.items() if data.startswith(start)), None)


def placeholder_picture() -> bytes:
    """A plain dark PNG, shown until a new script face draws its first picture."""

    def chunk(kind: bytes, body: bytes) -> bytes:
        checksum = struct.pack(">I", zlib.crc32(kind + body))
        return struct.pack(">I", len(body)) + kind + body + checksum

    rows = (b"\0" + bytes((16, 16, 24)) * WIDTH) * HEIGHT
    header = struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


@contextlib.contextmanager
def face_lock(base: Path, wait: bool = True) -> Iterator[bool]:
    """Keep a send and the service from changing the same image at once.

    Yields False when `wait` is off and the lock is taken.
    """
    base.mkdir(parents=True, exist_ok=True)
    with open(base / ".lock", "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
        else:
            yield True


def unpack(archive: bytes, folder: Path) -> None:
    # A tar cut off between two files still looks valid; only the end marker tells.
    if not archive.endswith(bytes(1024)):
        raise FaceError("the face did not arrive completely; send it again")
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
            for member in tar.getmembers():
                path = PurePosixPath(member.name)
                if path.is_absolute() or ".." in path.parts:
                    raise FaceError(f"unsafe path in the face: {member.name}")
            tar.extractall(folder, filter="data")
    except tarfile.TarError as exc:
        raise FaceError(f"cannot unpack the face: {exc}") from exc


def read_picture(folder: Path) -> bytes:
    files = list(folder.iterdir())
    if len(files) != 1 or not files[0].is_file():
        raise FaceError("a face must be one picture, or a folder holding main.py")
    picture = files[0].read_bytes()
    if picture_type(picture) is None:
        raise FaceError("the picture is not a PNG, GIF, JPEG or BMP file")
    return picture


def receive(base: Path, companion: Companion, name: str, archive: bytes) -> None:
    """Store a face, put it in the panel's list and select it.

    Any failure up to the upload leaves the previous version in place.
    """
    if not FACE_NAME.fullmatch(name):
        raise FaceError(f"invalid face name: {name}")
    faces = base / "faces"
    faces.mkdir(parents=True, exist_ok=True)
    # The old script may still be writing files while its folder is cleaned up.
    incoming = tempfile.TemporaryDirectory(
        prefix=".incoming-", dir=faces, ignore_cleanup_errors=True
    )
    with face_lock(base), incoming as staging:
        new, old, final = Path(staging, "new"), Path(staging, "old"), faces / name
        new.mkdir()
        unpack(archive, new)
        picture = None if (new / "main.py").is_file() else read_picture(new)

        gallery = companion.gallery()
        listed = f"{name}.gif" in gallery
        if not listed and len(gallery) >= NEW_FACE_LIMIT:
            raise FaceError(
                f"the panel already holds {len(gallery)} custom images and the limit for a new "
                f"face is {NEW_FACE_LIMIT}; delete one in the panel and try again"
            )
        if picture and len(gallery) >= GALLERY_LIMIT and picture_type(picture) != "gif":
            raise FaceError(
                f"all {GALLERY_LIMIT} places in the panel are used, so only a GIF can be replaced; "
                "delete an image in the panel and try again"
            )
        if picture is None and not listed:
            picture = placeholder_picture()

        # Swap before uploading: the service must not draw an old script over a new picture.
        try:
            if final.exists():
                final.rename(old)
            new.rename(final)
            if picture:
                companion.upload(name, picture)
        except BaseException:
            if not new.exists():
                final.rename(new)
            if old.exists():
                old.rename(final)
            raise
        try:
            companion.select(name)
        except CompanionError as exc:
            raise FaceError(f"{name} was sent but could not be selected: {exc}") from exc


def log(message: str) -> None:
    print(message, flush=True)


def complete_picture_size(data: bytes) -> tuple[int, int] | None:
    """Width and height of a PNG or GIF, or None while it is not fully written."""
    kind = picture_type(data)
    if kind == "png" and data.endswith(b"IEND\xaeB`\x82"):
        return struct.unpack(">II", data[16:24])
    if kind == "gif" and data.endswith(b";") and len(data) > 13:
        return struct.unpack("<HH", data[6:10])
    return None


def stop_group(process: subprocess.Popen) -> None:
    """End a script and everything it started."""
    with contextlib.suppress(ProcessLookupError, subprocess.TimeoutExpired):
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(STOP_SECONDS)
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


class FaceRunner:
    """Runs the script of the selected face and sends its pictures to the panel."""

    def __init__(self, base: Path, companion: Companion) -> None:
        self.base = base
        self.companion = companion
        self.away = False
        self.next_check = 0.0
        self.face: tuple[str, int, int] | None = None
        self.process: subprocess.Popen | None = None

    def tick(self) -> None:
        picture = self._new_picture()
        if picture is None:
            if time.monotonic() >= self.next_check:
                self._follow_selection()
        else:
            # An upload selects its image, so make sure this face is still the selected one.
            with face_lock(self.base, wait=False) as locked:
                if locked and self._follow_selection():
                    self._send(*picture)
        self._supervise()

    def stop(self) -> None:
        if self.face is None:
            return
        if self.process:
            stop_group(self.process)
            self.process = None
        shutil.rmtree(self.output.parent, ignore_errors=True)
        log(f"{self.face[0]}: stopped")
        self.face = None

    def _follow_selection(self) -> bool:
        """Match the running script to the selection. True when nothing changed."""
        self.next_check = time.monotonic() + CHECK_SECONDS
        try:
            name = self.companion.selected()
        except CompanionError as exc:
            if not self.away:
                log(f"waiting for the companion app: {exc}")
            self.away = True
            return False
        if self.away:
            log("the companion app is back")
            self.away = False
        face = self._identify(name)
        if face == self.face:
            return True
        self.stop()
        if face:
            self._activate(face)
        return False

    def _identify(self, name: str | None) -> tuple[str, int, int] | None:
        """The script face of this name; differs after every new send of it."""
        if name is None or not FACE_NAME.fullmatch(name):
            return None
        try:
            script = (self.base / "faces" / name / "main.py").stat()
        except (FileNotFoundError, NotADirectoryError):
            return None
        return name, script.st_ino, script.st_ctime_ns

    def _activate(self, face: tuple[str, int, int]) -> None:
        # systemd provides RUNTIME_DIRECTORY and clears it when the service stops.
        folder = tempfile.mkdtemp(prefix=f"{face[0]}-", dir=os.environ.get("RUNTIME_DIRECTORY"))
        self.output = Path(folder, "face.png")
        self.face = face
        self.finished = False
        self.start_at = 0.0
        self.retry_delay = RETRY_SECONDS
        self.seen: tuple[int, int, int] | None = None
        self.sent = b""
        self.upload_at = 0.0
        self.problem = ""

    def _supervise(self) -> None:
        """Start the selected script, and start it again after a crash."""
        if self.face is None or self.finished:
            return
        name, now = self.face[0], time.monotonic()
        if self.process is None:
            if now >= self.start_at:
                self._launch(name)
            return
        code = self.process.poll()
        if code is None:
            return
        stop_group(self.process)
        self.process = None
        if code == 0:
            self.finished = True
            log(f"{name}: finished")
            return
        if now - self.started >= RETRY_MAX_SECONDS:
            self.retry_delay = RETRY_SECONDS
        self._retry_later(f"{name}: stopped with exit code {code}")

    def _launch(self, name: str) -> None:
        self.started = time.monotonic()
        try:
            self.process = subprocess.Popen(
                [sys.executable, "-u", "main.py"],
                cwd=self.base / "faces" / name,
                env={**os.environ, "JSAUX_FACE_OUTPUT": str(self.output)},
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            self._retry_later(f"{name}: could not start: {exc}")
        else:
            log(f"{name}: started")

    def _retry_later(self, reason: str) -> None:
        log(f"{reason}; trying again in {self.retry_delay:g} s")
        self.start_at = time.monotonic() + self.retry_delay
        self.retry_delay = min(self.retry_delay * 2, RETRY_MAX_SECONDS)

    def _new_picture(self) -> tuple[tuple[int, int, int], bytes] | None:
        """The script's picture when it is complete, 64x54 and not on the panel yet."""
        if self.face is None or time.monotonic() < self.upload_at:
            return None
        try:
            status = self.output.stat()
            seen = (status.st_ino, status.st_mtime_ns, status.st_size)
            if seen == self.seen:
                return None
            data = self.output.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as exc:
            self._report(f"cannot read the picture: {exc}")
            return None
        size = complete_picture_size(data)
        if size == (WIDTH, HEIGHT) and data != self.sent:
            return seen, data
        self.seen = seen
        if data and picture_type(data) not in ("png", "gif"):
            self._report("the picture must be a PNG or GIF")
        elif size and size != (WIDTH, HEIGHT):
            self._report(f"the picture is {size[0]}x{size[1]}, but must be {WIDTH}x{HEIGHT}")
        return None

    def _send(self, seen: tuple[int, int, int], picture: bytes) -> None:
        try:
            self.companion.upload(self.face[0], picture)
        except CompanionError as exc:
            self.upload_at = time.monotonic() + UPLOAD_RETRY_SECONDS
            self._report(f"cannot show the picture: {exc}")
            return
        self.seen, self.sent, self.problem = seen, picture, ""

    def _report(self, problem: str) -> None:
        """Log a problem once, until a picture gets through again."""
        if problem != self.problem:
            log(f"{self.face[0]}: {problem}")
        self.problem = problem


def run(base: Path, companion: Companion) -> None:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    runner = FaceRunner(base, companion)
    log("face runner started")
    try:
        while True:
            runner.tick()
            time.sleep(TICK_SECONDS)
    finally:
        runner.stop()


def systemctl(*arguments: str) -> None:
    result = subprocess.run(["systemctl", "--user", *arguments], capture_output=True, text=True)
    if result.returncode != 0:
        raise FaceError(result.stderr.strip() or f"systemctl {arguments[0]} failed")


def uninstall(home: Path, base: Path, companion: Companion) -> None:
    """Remove the service, the sent faces and their images, and nothing else.

    Goes on after a failure, then reports everything that is left.
    """
    problems = []
    try:
        systemctl("disable", "--now", SERVICE)
    except (FaceError, OSError) as exc:
        problems.append(f"the service could not be stopped ({exc})")
    try:
        (home / ".config/systemd/user" / SERVICE).unlink(missing_ok=True)
        systemctl("daemon-reload")
    except (FaceError, OSError) as exc:
        problems.append(f"the service file could not be removed cleanly ({exc})")

    sent = sorted(folder.name for folder in (base / "faces").glob("*") if folder.is_dir())
    for name in filter(FACE_NAME.fullmatch, sent):
        try:
            if f"{name}.gif" in companion.gallery():
                companion.delete(name)
        except CompanionError as exc:
            problems.append(f"image {name} is still in the panel, delete it there ({exc})")
    try:
        shutil.rmtree(base)
    except OSError as exc:
        problems.append(f"{base} could not be deleted ({exc})")
    if problems:
        raise FaceError("removed, except: " + "; ".join(problems))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="face_runner", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_receive = sub.add_parser("receive", help="Store the face sent as a tar archive on stdin")
    p_receive.add_argument("name")
    sub.add_parser("run", help="Follow the selection and run script faces (the service)")
    sub.add_parser("uninstall", help="Remove the service, the sent faces and their images")
    args = parser.parse_args(argv)

    base = Path.home() / ".local/share/jsaux-remote-faces"
    companion = Companion(os.environ.get("JSAUX_DAEMON_URL") or COMPANION_URL)
    try:
        if args.command == "receive":
            receive(base, companion, args.name, sys.stdin.buffer.read())
            print(f"ok face={args.name} sent and selected")
        elif args.command == "run":
            run(base, companion)
        else:
            uninstall(Path.home(), base, companion)
            print("ok removed the service, the sent faces and their images")
    except (FaceError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
