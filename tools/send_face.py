#!/usr/bin/env python3
"""Send faces to the Steam Machine's LED panel over SSH. See docs/remote-faces.md."""

from __future__ import annotations

import argparse
import io
import os
import re
import shlex
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE = "jsaux-face-runner.service"
RUNNER = ".local/share/jsaux-remote-faces/face_runner.py"
INSTALLED_FILES = {
    RUNNER: ROOT / "remote_faces" / "face_runner.py",
    f".config/systemd/user/{SERVICE}": ROOT / "remote_faces" / SERVICE,
}
PICTURES = (".png", ".gif", ".jpg", ".jpeg", ".bmp")
SKIPPED = ("__pycache__", ".git")


class SendError(Exception):
    """A failure to report to the owner as one line."""


def host_file() -> Path:
    config = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(config) / "jsaux-remote-faces" / "host"


def check_host(host: str) -> str:
    # The pattern also keeps a host from being read as an ssh option.
    if not re.fullmatch(r"[A-Za-z0-9_][\w.-]*@[A-Za-z0-9_][\w.:%-]*", host, re.ASCII):
        raise SendError(f"not a valid user@address: {host!r}")
    return host


def saved_host() -> str:
    try:
        return check_host(host_file().read_text(encoding="utf-8").strip())
    except FileNotFoundError:
        raise SendError("not set up yet; run: send_face.py setup --host user@address") from None


def run_ssh(host: str, command: str, data: bytes = b"") -> str:
    """Run a command on the Steam Machine and return what it printed."""
    options = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    result = subprocess.run(["ssh", *options, "--", host, command], input=data, capture_output=True)
    if result.returncode != 0:
        lines = result.stderr.decode(errors="replace").strip().splitlines()
        reason = lines[-1].removeprefix("error: ") if lines else f"exit code {result.returncode}"
        if result.returncode == 255:
            raise SendError(f"cannot reach {host}, or it refused the SSH key: {reason}")
        raise SendError(reason)
    return result.stdout.decode(errors="replace").strip()


def run_face_runner(host: str, arguments: str, data: bytes = b"") -> str:
    runner = f'"$HOME/{RUNNER}"'
    missing = "echo 'not installed there; run: send_face.py setup --host user@address' >&2; exit 1"
    return run_ssh(host, f"[ -f {runner} ] || {{ {missing}; }}; python3 {runner} {arguments}", data)


def pack(files: dict[str, Path]) -> bytes:
    """Tar files and folders under the given names, without caches and git data."""

    def wanted(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        return None if Path(info.name).name in SKIPPED else info

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, path in files.items():
            tar.add(path, name, filter=wanted)
    return buffer.getvalue()


def read_face(path: Path) -> tuple[str, bytes]:
    """Check a face and return its name and its files."""
    path = path.resolve()
    if path.is_dir():
        if not (path / "main.py").is_file():
            raise SendError(f"{path} has no main.py")
        title, files = path.name, {child.name: child for child in path.iterdir()}
    elif not path.is_file():
        raise SendError(f"no such file: {path}")
    elif path.suffix.lower() == ".py":
        title, files = path.stem, {"main.py": path}
    elif path.suffix.lower() in PICTURES:
        title, files = path.stem, {f"picture{path.suffix.lower()}": path}
    else:
        raise SendError(f"unsupported file type: {path.name}; use .py, {', '.join(PICTURES)}")
    name = re.sub(r"[^a-z0-9_-]", "-", title.lower()).lstrip("-")[:64]
    if not name:
        raise SendError(f"cannot make a face name from {path.name!r}; use letters or digits")
    return name, pack(files)


def cmd_setup(args: argparse.Namespace) -> int:
    host = check_host(args.host) if args.host else saved_host()
    run_ssh(
        host,
        'tar -xf - -C "$HOME" && systemctl --user daemon-reload'
        f" && systemctl --user enable {SERVICE} && systemctl --user restart {SERVICE}",
        pack(INSTALLED_FILES),
    )
    host_file().parent.mkdir(parents=True, exist_ok=True)
    host_file().write_text(f"{host}\n", encoding="utf-8")
    print(f"ok installed on {host}")
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    name, archive = read_face(Path(args.path))
    print(run_face_runner(saved_host(), f"receive {shlex.quote(name)}", archive))
    return 0


def cmd_logs(_args: argparse.Namespace) -> int:
    print(run_ssh(saved_host(), f"journalctl --user-unit={SERVICE} --lines=100 --no-pager"))
    return 0


def cmd_remove(_args: argparse.Namespace) -> int:
    print(run_face_runner(saved_host(), "uninstall"))
    host_file().unlink()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="send_face", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_setup = sub.add_parser("setup", help="Install or update the service on the Steam Machine")
    p_setup.add_argument("--host", help="user@address (default: the one used last time)")
    p_setup.set_defaults(func=cmd_setup)

    p_send = sub.add_parser("send", help="Send a picture, a .py script or a folder with main.py")
    p_send.add_argument("path")
    p_send.set_defaults(func=cmd_send)

    p_logs = sub.add_parser("logs", help="Show the last 100 log lines of the service")
    p_logs.set_defaults(func=cmd_logs)

    p_remove = sub.add_parser("remove", help="Remove everything setup and send installed")
    p_remove.set_defaults(func=cmd_remove)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except (SendError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
