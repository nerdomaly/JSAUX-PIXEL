"""Face that shows the running Steam game's icon, or the Steam logo when no game runs."""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

PROCESSES = Path("/proc")
ARTWORK = Path.home() / ".local/share/Steam/appcache/librarycache"
STEAM_LOGO = Path("/usr/share/pixmaps/steam.png")
CHECK_SECONDS = 3

# The panel shows four steps of red, green and blue: 0, 85, 170 and 255. A shade in between is
# mixed from two steps within its 2x2 block. Green takes the opposite order, which keeps the
# four lights of a block about equally bright.
MIX = "85*floor({}(X,Y)/85+if(mod(Y,2),7-4*mod(X,2),1+4*mod(X,2))/8)"
MIX_GREEN = "85*floor({}(X,Y)/85+if(mod(Y,2),1+4*mod(X,2),7-4*mod(X,2))/8)"

# Transparency becomes black, then 27x27 blocks of 2x2 pixels, centred on the 64x54 panel.
PIXELATE = (
    "format=gbrap,premultiply=inplace=1,scale=27:27:flags=area,eq=saturation=1.4:contrast=1.1,"
    "format=gbrp,scale=54:54:flags=neighbor,pad=64:54:5:0,"
    f"geq=r='{MIX.format('r')}':g='{MIX_GREEN.format('g')}':b='{MIX.format('b')}',format=rgb24"
)


def running_game() -> str | None:
    """The app ID of the running game; with several, the one with the highest process number."""
    games = []
    for process in PROCESSES.glob("[0-9]*"):
        try:
            arguments = (process / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue  # It ended while being looked at.
        # Steam starts a game with: <path>/reaper SteamLaunch AppId=<number> -- <command>
        if len(arguments) > 2 and arguments[1] == b"SteamLaunch":
            if match := re.fullmatch(rb"AppId=(\d+)", arguments[2]):
                games.append((int(process.name), match[1].decode()))
    return max(games)[1] if games else None


def find_icon(game: str) -> Path | None:
    """The game's icon: the one picture that is named with 40 hexadecimal characters."""
    for path in (ARTWORK / game).glob("*.jpg"):
        if re.fullmatch("[0-9a-f]{40}", path.stem):
            return path
    return None


def draw(source: Path) -> bool:
    """Show a picture as blocks; returns False, and logs why, when that fails."""
    output = os.environ["JSAUX_FACE_OUTPUT"]
    # Without "explode", ffmpeg accepts a cut-off picture and fills in the rest.
    command = ["ffmpeg", "-v", "error", "-nostdin", "-err_detect", "explode", "-i", str(source)]
    command += ["-vf", PIXELATE, "-frames:v", "1", "-f", "image2pipe", "-c:v", "png"]
    command += ["-y", output + ".tmp"]
    try:
        subprocess.run(command, check=True, stderr=subprocess.PIPE, text=True, timeout=10)
        os.replace(output + ".tmp", output)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"cannot draw {source}: {getattr(exc, 'stderr', None) or exc}")
        return False
    return True


def update(showing: tuple | None) -> tuple:
    """Draw if the game or its icon is not the one showing; returns what is showing now."""
    game = running_game()
    icon = find_icon(game) if game else None
    if (game, icon) != showing:
        name = f"game {game}" if game else "no game"
        if icon and draw(icon):
            print(f"{name}: showing its icon")
        elif draw(STEAM_LOGO):
            reason = "no icon, " if game and not icon else ""
            print(f"{name}: {reason}showing the Steam logo")
    return game, icon


def main() -> None:
    showing = None
    while True:
        showing = update(showing)
        time.sleep(CHECK_SECONDS)


if __name__ == "__main__":
    main()
