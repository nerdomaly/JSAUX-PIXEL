# Send faces to the Steam Machine

Make a face on your own computer and send it to the Steam Machine's LED panel with one command. A face is either a **picture** or a **Python script** that keeps drawing while it is selected.

The official companion app must be installed and running. It is not changed, and neither is the official plugin: sent faces appear in the plugin's custom image list, next to your own images.

## Set up once

### 1. Turn on SSH

This is the only step that needs desktop mode on the Steam Machine. Open Konsole there and run:

```bash
passwd                              # only if your account has no password yet
sudo systemctl enable --now sshd
```

The rest happens on your own computer, with the Steam Machine in Game Mode. It needs Python 3.10 or newer and `ssh`.

### 2. Allow your computer in with a key

```bash
ssh-keygen -t ed25519               # skip this if you already have a key
ssh-copy-id deck@<address>
ssh deck@<address>
```

`<address>` is the Steam Machine's name or IP address on your network. The last command must log in without asking for the account's password.

If your key has a passphrase, load it with `ssh-add` first. The tool never stops to ask for one.

### 3. Install the service

From this repository:

```bash
python3 tools/send_face.py setup --host deck@<address>
```

This installs a small service in your home folder on the Steam Machine. It needs no administrator password, opens no network port, and SteamOS updates leave it in place. The address is saved on your own computer, in `~/.config/jsaux-remote-faces/`.

To update the service later, run `python3 tools/send_face.py setup`. Faces you sent stay.

## Send a face

```bash
python3 tools/send_face.py send cat.png
python3 tools/send_face.py send clock.py
python3 tools/send_face.py send examples/faces/moving_bar
```

You can send a picture (`.png`, `.gif`, `.jpg`, `.jpeg`, `.bmp`), one Python script, or a folder holding `main.py` and the files it needs. The face is added to the list and selected straight away. The panel is 64x54 pixels, and the companion resizes other pictures to that.

The face is named after the file or folder. Sending the same name again replaces it, including an image of that name you added in the panel yourself. It then counts as a sent face, so `remove` deletes it too.

To switch faces, or to delete one, use the custom image list in the panel. The selected face stays selected after a restart.

## Write a script face

`main.py` runs on the Steam Machine while its face is selected, and is stopped when you select something else. To show a picture, write it to the path in the `JSAUX_FACE_OUTPUT` environment variable:

- The picture must be a 64x54 PNG or GIF.
- Write it to another file in the same folder, then rename it with `os.replace`, so that a half-written picture is never read.
- Write a new picture whenever something changes. At most two a second are shown.
- The panel shows only four brightness steps each of red, green and blue: 0, 85, 170 and 255. Other values are rounded, so dark colours can turn black.

[`examples/faces/moving_bar/main.py`](../examples/faces/moving_bar/main.py) is a complete example. [`examples/faces/game_icon/main.py`](../examples/faces/game_icon/main.py) shows the icon of the running Steam game, and mixes the steps to get the shades in between.

What else to know:

- **Full access.** A script runs as your normal account on the Steam Machine and can read, change and delete everything that account can. Only send scripts you trust.
- **No extra Python libraries.** SteamOS has only Python's standard library, so Pillow, for example, is missing. Put any library your face needs in its folder.
- **Working folder.** The script starts in its own folder, so it can open the files you sent by name. Sending the face again replaces that folder, with anything the script saved there.
- **Ending.** A script that ends normally is finished: its last picture stays, and it runs again when it is selected or sent again. A script that crashes is started again, after a delay that grows from 2 to 60 seconds.
- **First picture.** A new script face shows a dark picture until it draws. When a face is replaced, the old picture stays until the new script draws.

## See what went wrong

```bash
python3 tools/send_face.py logs
```

This shows the last 100 lines from the service, with everything your scripts print and their errors.

| Message | What to do |
|---|---|
| `cannot reach ..., or it refused the SSH key` | Check that the Steam Machine is awake and that `ssh deck@<address>` logs in without a password |
| `the companion app is not answering` | Start the official companion app, or restart the Steam Machine |
| `the panel already holds 5 custom images ...` | Delete an image in the panel |
| `all 6 places in the panel are used ...` or `the panel's custom image list is full` | Delete an image in the panel. A script face carries on by itself within a few seconds |

## Limits

**Five faces.** The companion keeps six custom images, your own included. With all six used it no longer accepts updated PNG pictures, so a new face is refused once there are five.

## Undo

```bash
python3 tools/send_face.py remove
```

This removes the service, the faces you sent and their images in the panel. The companion, the official plugin and your other images stay. If the companion is not running, the command names the images it could not remove, and you can delete those in the panel.

SSH stays on. To turn it off, run `sudo systemctl disable --now sshd` on the Steam Machine.
