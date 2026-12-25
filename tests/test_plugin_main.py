#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from protocols.usb.dy_frame import build_brightness  # noqa: E402


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Decky Loader provides this module at runtime.
_decky = types.ModuleType("decky")
_decky.logger = logging.getLogger("decky-test")
sys.modules["decky"] = _decky

plugin_main = _load("jsaux_plugin_main", ROOT / "decky-plugin" / "main.py")
game_fps = _load("jsaux_game_fps", ROOT / "src" / "daemon" / "jsaux_game_fps.py")


class PluginMainTests(unittest.TestCase):
    def test_serial_hex_brightness_is_rescaled_to_percent(self) -> None:
        for wire, percent in ((0x00, 0), (0x80, 50), (0xFF, 100)):
            plugin = plugin_main.Plugin()
            plugin.client.apost = mock.AsyncMock(return_value={"ok": True})
            asyncio.run(plugin.write_serial_hex(build_brightness(wire).hex()))
            plugin.client.apost.assert_awaited_once_with(
                "/v1/device/brightness", {"brightness": percent}
            )

    def test_refresh_url_override_and_default(self) -> None:
        with mock.patch.dict(os.environ):
            os.environ.pop("JSAUX_REFRESH_URL", None)
            self.assertEqual(plugin_main.Plugin().refresh_client.base_url, "http://127.0.0.1:39054")
            os.environ["JSAUX_REFRESH_URL"] = "http://127.0.0.1:5000"
            self.assertEqual(plugin_main.Plugin().refresh_client.base_url, "http://127.0.0.1:5000")

    def test_uninstall_keeps_companion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            companion = [
                home / ".local/bin/jsaux-matrix-daemon",
                home / ".local/bin/jsaux-matrix-studio",
                home / ".local/bin/jsaux-matrixlink-uninstall",
                home / ".local/lib/jsaux-matrixlink/runtime.so",
                home / ".config/systemd/user/jsaux-matrix-hub.service",
            ]
            for path in companion:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            with (
                mock.patch.dict(os.environ, {"HOME": tmp}),
                mock.patch.object(plugin_main.subprocess, "run") as run,
            ):
                asyncio.run(plugin_main.Plugin()._uninstall())
            run.assert_not_called()
            self.assertEqual([p for p in companion if not p.exists()], [])


class GameFpsTests(unittest.TestCase):
    def test_default_daemon_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            argv = ["jsaux_game_fps.py", "--parent", str(os.getpid())]
            argv += ["--state", f"{tmp}/state.json", "--log-dir", f"{tmp}/logs"]
            with (
                mock.patch.dict(os.environ),
                mock.patch.object(sys, "argv", argv),
                mock.patch.object(game_fps.signal, "signal"),
                mock.patch.object(game_fps, "update_config"),
                # KeyboardInterrupt leaves the helper's polling loop after one request.
                mock.patch.object(
                    game_fps.urllib.request, "urlopen", side_effect=KeyboardInterrupt
                ) as urlopen,
            ):
                os.environ.pop("JSAUX_DAEMON_URL", None)
                with self.assertRaises(KeyboardInterrupt):
                    game_fps.main()
            self.assertEqual(urlopen.call_args.args[0], "http://127.0.0.1:39052/v1/device")


if __name__ == "__main__":
    unittest.main()
