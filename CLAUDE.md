# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Open-source parts of JSAUX PIXEL, the software for a 64×54 RGB LED matrix faceplate for the Steam Machine: the USB serial protocol and codec, a CLI, a host-side LED API, and a Decky Loader plugin. The official companion app (`jsaux-matrix-daemon` and Studio) is closed source and not in this repo. Docs call this repo the "opensource tip".

## Commands

```bash
python3 tools/run_device_tests.py     # all Python + JS checks; run before a PR (no hardware needed)

# Single file / single test. Tests are plain unittest scripts; pytest is not required.
python3 tests/test_usb_transport.py
python3 tests/test_usb_transport.py TransportTests.test_exchange_returns_matching_reply
node tests/plugin_ui_test.js

# C++ policy tests (64-bit Linux, Qt6 >= 6.2 Core/Gui). Not covered by run_device_tests.py.
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j2
ctest --test-dir build --output-on-failure

# Real hardware (needs pyserial)
python3 tools/matrix_cli.py list      # also: power, brightness, animation, gif
```

Style config is black/isort/flake8 at line length 100, Python >= 3.10 (`pyproject.toml`, `setup.cfg`).

## Architecture

There are two separate paths to the panel:

1. **Direct USB serial (fully open):** `tools/matrix_cli.py` → `protocols/usb/transport.py` (`UsbSerialTransport`: port discovery, retries, GIF upload session) → `protocols/usb/dy_frame.py` (pure codec: "DY" frames, CRC-16/KERMIT). The spec is `docs/protocols/usb-serial-connection.md`; keep it, its `.zh.md` translation, and the codec in sync. `transport.py` takes an injectable `serial_factory`, which is how the tests fake a device.
2. **Decky plugin via the closed companion:** `decky-plugin/dist/index.js` (UI) → RPC methods on `Plugin` in `decky-plugin/main.py` → `backend/client.py` (`DaemonHttpClient`) → companion HTTP API on `127.0.0.1:39052`, plus a second service on `39054` for refresh/do-not-disturb settings. The plugin never opens the serial port: `write_serial_hex` decodes DY frames and maps them to HTTP calls, because the daemon owns USB.

`backend/matrix_api.py` (`MatrixDisplayAPI`) sits outside both: an in-memory framebuffer behind the `matrix_*` RPCs. `matrix_push` only *returns* a GIF and DY frames as hex; it does not write to the device.

The Python packages import each other across directories through `sys.path` edits: `decky-plugin/backend/usb_frames.py` re-exports the codec from the repo-root `protocols/`, while `protocols/matrix/` re-exports `MatrixDisplayAPI` from the plugin. The codec has one implementation, in `protocols/usb/dy_frame.py`.

In `main.py`, background monitor loops (playtime, countdown, chronograph, AI agent) are threads cancelled by generation counters. `_stop_legacy_monitor_loops()` bumps every counter, and mode switches call it before activating a new mode.

`src/daemon/` holds only fragments of the companion: header-only refresh/render policies (tested by `tests/policy_tests.cpp`), plus the MangoHud FPS bridge header and its Python helper. No daemon can be built from this repo.

## Gotchas

- **Brightness scales differ.** `MatrixDisplayAPI` uses 0–100; the wire protocol and `matrix_cli` use 0–255. `push_payload()` and `write_serial_hex` convert between them.
- **The installed layout differs from the repo.** `packaging/installer-template/install-matrixlink.sh` copies the repo-root `protocols/` *into* the plugin folder, where `backend/usb_frames.py` finds it because `main.py` puts the plugin root on `sys.path`. Tests run from the repo and do not cover the installed layout, and copying `decky-plugin/` alone gives a plugin that fails to import.
- **Uninstall paths must never touch the companion.** `Plugin._uninstall()` and `packaging/installer-template/app/bin/jsaux-matrixlink-uninstall` remove only the plugin; the official daemon and Studio are a separate install that the plugin depends on. (`release-support.py cleanup` does delete companion files, but nothing calls it.)
- Decky may run the plugin as root, so path helpers in `main.py` for logs and Codex files fall back to `/home/deck`.

## Contribution constraints

- Use semantic (Conventional Commits) messages for every commit, e.g. `fix(plugin): ...`, `docs: ...`.
- Do not hand-edit `decky-plugin/dist/index.js`. It is a checked-in bundle whose TSX sources are not here, so it cannot be rebuilt.
- Do not add closed companion binaries or serial internals; the install script refuses to run if the companion ELFs are present.
- The AI Agent feature reads only local Codex session files under `~/.codex/`: no network, OAuth, `auth.json`, or usage APIs.
- Keep protocol/transport docs brand-neutral (VID/PID hex is fine).
