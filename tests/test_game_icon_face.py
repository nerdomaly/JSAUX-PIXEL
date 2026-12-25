#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "game_icon_face", ROOT / "examples" / "faces" / "game_icon" / "main.py"
)
face = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(face)

WIDTH, HEIGHT = 64, 54
ICON = "0123456789abcdef0123456789abcdef01234567.jpg"
BLACK = (0, 0, 0)
needs_ffmpeg = unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is not installed")


def ffmpeg(*arguments: str) -> bytes:
    command = ["ffmpeg", "-v", "error", "-nostdin", *arguments]
    return subprocess.run(command, check=True, stdout=subprocess.PIPE).stdout


class GameIconFaceTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.processes = self.folder / "proc"
        self.artwork = self.folder / "librarycache"
        self.logo = self.folder / "steam.png"
        self.output = self.folder / "face.png"
        for patcher in (
            mock.patch.object(face, "PROCESSES", self.processes),
            mock.patch.object(face, "ARTWORK", self.artwork),
            mock.patch.object(face, "STEAM_LOGO", self.logo),
            mock.patch.dict(os.environ, {"JSAUX_FACE_OUTPUT": str(self.output)}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def start(self, number: int, *arguments: str) -> Path:
        """Add a running program; returns the file that holds its command line."""
        command_line = self.processes / str(number) / "cmdline"
        command_line.parent.mkdir(parents=True)
        command_line.write_bytes(b"".join(argument.encode() + b"\0" for argument in arguments))
        return command_line

    def start_game(self, number: int, game: str) -> Path:
        return self.start(number, "/steam/reaper", "SteamLaunch", f"AppId={game}", "--", "/game")

    def make_picture(self, path: Path, picture: str) -> None:
        """Make a 32x32 picture from one of ffmpeg's built-in sources."""
        path.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg("-f", "lavfi", "-i", picture, "-frames:v", "1", str(path))

    def update(self, showing: tuple | None) -> tuple[tuple, str]:
        """Run one check; returns what is showing and what was logged."""
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            showing = face.update(showing)
        return showing, log.getvalue()

    def pixels(self) -> list[tuple[int, ...]]:
        """The colours of the picture that was handed over, row by row."""
        data = ffmpeg("-i", str(self.output), "-f", "rawvideo", "-pix_fmt", "rgb24", "-")
        self.assertEqual(len(data), WIDTH * HEIGHT * 3)
        return [tuple(data[i : i + 3]) for i in range(0, len(data), 3)]

    def blocks(self) -> list[tuple[tuple[int, ...], ...]]:
        """The four pixels of each 2x2 block of the icon."""
        pixels = self.pixels()
        corners = [y * WIDTH + x for y in range(0, HEIGHT, 2) for x in range(5, 59, 2)]
        return [(*pixels[i : i + 2], *pixels[i + WIDTH : i + WIDTH + 2]) for i in corners]

    def assert_shows(self, colour: str) -> None:
        """Check that the middle of the picture is mostly red, green or blue."""
        middle = self.pixels()[HEIGHT // 2 * WIDTH + WIDTH // 2]
        self.assertEqual(("red", "green", "blue")[middle.index(max(middle))], colour)

    def test_finds_the_newest_running_game(self) -> None:
        self.assertIsNone(face.running_game())
        self.start_game(900, "220")
        self.assertEqual(face.running_game(), "220")
        self.start_game(1000, "375820")
        self.assertEqual(face.running_game(), "375820")

    def test_other_and_ended_programs_are_not_games(self) -> None:
        self.start(10)
        self.start(11, "reaper", "SteamLaunch")
        self.start(12, "/bin/sh", "/steam/reaper", "SteamLaunch", "AppId=220", "--", "/game")
        self.start(13, "reaper", "SteamLaunch", "AppId=220/..")
        self.start(14, "reaper", "Other", "AppId=220")
        self.start_game(15, "220").unlink()
        self.assertIsNone(face.running_game())

    def test_finds_the_icon_among_other_artwork(self) -> None:
        self.assertIsNone(face.find_icon("220"))
        folder = self.artwork / "220"
        folder.mkdir(parents=True)
        for name in ("header.jpg", "library_600x900.jpg", "logo.png"):
            (folder / name).touch()
        self.assertIsNone(face.find_icon("220"))
        (folder / ICON).touch()
        self.assertEqual(face.find_icon("220"), folder / ICON)

    @needs_ffmpeg
    def test_draws_blocks_in_panel_colours_between_black_sides(self) -> None:
        icon = self.folder / ICON
        self.make_picture(icon, "testsrc2=s=32x32")
        self.assertTrue(face.draw(icon))
        pixels = self.pixels()
        self.assertLessEqual({value for pixel in pixels for value in pixel}, {0, 85, 170, 255})
        for y in range(HEIGHT):
            row = pixels[y * WIDTH : (y + 1) * WIDTH]
            self.assertEqual({*row[:5], *row[59:]}, {BLACK})
        self.assertGreater(len(set(self.blocks())), 100)

        # A shade between two steps is mixed the same way in every block.
        shade = self.folder / "shade.png"
        self.make_picture(shade, "color=0x707070:s=32x32")
        self.assertTrue(face.draw(shade))
        self.assertEqual(len(set(self.blocks())), 1)
        for channel in zip(*self.blocks()[0]):
            self.assertEqual(set(channel), {85, 170})
            self.assertAlmostEqual(sum(channel) / 4, 0x70, delta=20)

        # Hidden white under full transparency must come out black.
        self.make_picture(self.logo, "color=white@0:s=32x32,format=rgba")
        self.assertTrue(face.draw(self.logo))
        self.assertEqual(set(self.pixels()), {BLACK})

    @needs_ffmpeg
    def test_picture_and_log_change_once_per_game(self) -> None:
        self.make_picture(self.logo, "color=blue:s=32x32")
        self.make_picture(self.artwork / "220" / ICON, "color=red:s=32x32")

        def check(showing: tuple | None, colour: str, message: str) -> tuple:
            showing, log = self.update(showing)
            self.assertEqual(log, message)
            self.assert_shows(colour)
            with mock.patch.object(face, "draw") as draw:
                self.assertEqual(self.update(showing), (showing, ""))
            draw.assert_not_called()
            return showing

        showing = check(None, "blue", "no game: showing the Steam logo\n")
        game = self.start_game(900, "220")
        showing = check(showing, "red", "game 220: showing its icon\n")
        game.unlink()
        check(showing, "blue", "no game: showing the Steam logo\n")

    @needs_ffmpeg
    def test_missing_and_damaged_pictures_do_not_stop_the_face(self) -> None:
        self.make_picture(self.logo, "color=blue:s=32x32")
        self.start_game(900, "220")
        showing, log = self.update(None)
        self.assertEqual(log, "game 220: no icon, showing the Steam logo\n")
        self.assert_shows("blue")

        # Steam may download the icon while the game runs.
        icon = self.artwork / "220" / ICON
        self.make_picture(icon, "color=red:s=32x32")
        showing, log = self.update(showing)
        self.assertEqual(log, "game 220: showing its icon\n")
        self.assert_shows("red")

        damaged = self.artwork / "330" / ICON
        self.make_picture(damaged, "testsrc2=s=32x32")
        damaged.write_bytes(damaged.read_bytes()[:-150])
        self.start_game(901, "330")
        showing, log = self.update(showing)
        self.assertRegex(log, f"^cannot draw {damaged}: .*\\w")
        self.assertTrue(log.endswith("\ngame 330: showing the Steam logo\n"), log)
        self.assert_shows("blue")
        self.assertEqual(self.update(showing), (showing, ""))

        self.logo.unlink()
        self.start_game(902, "440")
        showing, log = self.update(showing)
        self.assertRegex(log, f"^cannot draw {self.logo}: .*No such file")
        self.assertNotIn("showing", log)
        self.assertEqual(self.update(showing), (showing, ""))


if __name__ == "__main__":
    unittest.main()
