# ClawPal Linux host

Feeds the display over its USB port. USB is only a transport: the display runs an HTTP server and a `pc.stats`
WebSocket, with no pairing or request signing (whoever holds the USB port could flash the display anyway; see
[docs/PROTOCOL.md](../docs/PROTOCOL.md#the-usb-link)), and this process reaches them through a small multiplexing
tunnel (`clawpal_linux/usb_link.py` here, `firmware/main/network/buddy_usb_link.c` on the display). It sends PC
Monitor readings (CPU, GPU, memory and network), media, Claude Code and printers, and keeps the display's clock in
this PC's time zone and 12/24-hour format (`clawpal_linux/clock.py`, from `/etc/localtime` or `$TZ`, and the
`LC_TIME`/`LANG` locale), checked on connecting and once a minute after that.

## Setup

Flash the firmware, optionally choose its look, then start the host:

```sh
python scripts/build-firmware.py --flash /dev/ttyACM0                # the display's USB port
python scripts/write-display-settings.py --port /dev/ttyACM0         # optional: --theme, --accent
scripts/start.sh                                                     # finds the display by its USB ID
```

The host's settings (weather place, apps, printers) live in `~/.config/clawpal/linux.json`.
`scripts/start.sh` sets up `linux/.venv` the first time (and again after `pyproject.toml` changes),
then runs the host with any arguments you give it.

The display fetches its weather itself, over its own Wi-Fi (set up in its Wi-Fi app), for the place
saved here:

```sh
scripts/start.sh location "Kraków"     # search Open-Meteo, choose, save
scripts/start.sh location              # show the saved place
```

`--pick N` takes a result without asking, `--coordinates LAT LON` skips the search and `--clear`
forgets the place. The running host gives a new place to the display within a minute.

When Home is the open screen and nothing touches the display for 5 minutes, Home dims to the darkest the
display goes; the first touch only brightens it again. Other screens (PC Monitor, Claude, the open app)
never dim for it. Change the wait here:

```sh
scripts/start.sh dim 10                # Home dims after 10 minutes untouched (1 to 60)
scripts/start.sh dim off               # Home never dims
scripts/start.sh dim default           # leave it to the display (5 minutes unless changed)
scripts/start.sh dim                   # show what is set
```

The display's log goes to its UART port, not the USB port.

## Running on the PC instead of the devcontainer

`scripts/start.sh` works there too; it keeps its own environment in `linux/.venv-host`, since the
repository folder is shared and the container's `linux/.venv` is built for the container's Python.
Three things the container set up for you:

```sh
sudo apt install python3-venv                    # if Python can't make environments yet
sudo usermod -aG dialout "$USER"                 # the display's USB port; log out and in again
mkdir -p ~/.config/clawpal                       # the config (place, printers) lives in a Docker volume:
docker run --rm -v clawpal-config:/c alpine cat /c/linux.json > ~/.config/clawpal/linux.json
chmod 600 ~/.config/clawpal/linux.json
```

Only one process can hold the display's USB port (a second host waits for it, and says so once), so
stop the host in the container first. From then on the two configs are separate copies. Claude Code's
hooks and session files are in `~/.claude`, which is the same folder on the PC and in the container, so
nothing changes there.

### As a service

To have the host start with your session and come back if it crashes, install it as a systemd user
service, on the PC (not in the container):

```sh
scripts/start.sh service install          # writes ~/.config/systemd/user/clawpal.service, enables and starts it
journalctl --user -u clawpal -f           # its log (-p warning for problems only)
systemctl --user stop clawpal             # before flashing the display or writing its settings
systemctl --user start clawpal            # afterwards (or just log in again)
scripts/start.sh service remove           # stop it and remove the unit
```

The service runs `scripts/start.sh` from this checkout, so updating the repository updates it (restart it
to pick up changes). With the display unplugged it waits quietly; the printers stay connected so their
state is ready, and their cameras pause until a display is there to show them.

## Media

The Media app shows whatever an MPRIS player on the session D-Bus is playing (Spotify, browsers, VLC,
Rhythmbox, mpv: the players GNOME's own media controls show) with its cover, and its buttons control that
player: play/pause, skip, seek, shuffle, repeat and volume (MPRIS has no mute, so mute sets the player's
volume to 0 and back). A playing player wins, the latest to start first (`clawpal_linux/media.py`). Without
a session D-Bus the display shows that this PC doesn't offer media. In the devcontainer that needs the
host's bus socket and `--security-opt=apparmor=unconfined`, both in `.devcontainer/devcontainer.json`.

## Printers (Bambu Lab)

```sh
scripts/start.sh printer find                                # printers announcing themselves on this network
scripts/start.sh printer add <NAME> <PRINTER_IP> <SERIAL>   # asks for the LAN access code
scripts/start.sh printer list | remove <NAME> | alerts on|off | camera on|off
```

The Printer app shows up once a printer is saved. The host connects to each printer's own MQTT server
(TLS, port 8883, user `bblp` and the LAN access code; no Bambu account or cloud) and passes its progress,
times, layers and temperatures to the display (`clawpal_linux/printers.py`). It's read-only, enforced in
code: the only message it can send a printer is Bambu's full-status request, once per connection. The
printer's self-signed certificate is pinned on the first connection; a different one later stops the
connection before the access code is sent (remove the printer and add it again if you trust the change).
The access code is kept in `~/.config/clawpal/linux.json`, readable by you only, and never sent to the
display. The running host picks up added and removed printers within a few seconds.

With the printer's **LAN Only Liveview** setting on (LAN Only Mode can stay off, so Bambu Handy keeps
working), the Printer app also shows the printer's camera: every 10 seconds while the printer is online
the host opens its liveview (RTSP over TLS, port 322; the certificate must match the printer's pin),
takes one frame, shrinks it to a 296 x 190 JPEG and sends it to the display, which shows it in place of
the pixel printer on the wide screen. Stills stay in memory only, and a still older than 45 seconds is
no longer shown. `printer camera off` stops it.

## Claude Code

```sh
scripts/start.sh claude connect          # hooks and a status-line wrapper in ~/.claude/settings.json
scripts/start.sh claude limits on        # optional: live account limits (restart the host)
scripts/start.sh claude status | disconnect
```

`connect` adds ClawPal's hooks and wraps the status line, keeping your own (the wrapped status line
still runs and shows); `disconnect` removes only ClawPal's entries and gives your status line back.
Each hook runs `clawpal_linux/claude_bridge.py` (standard library only), which keeps one small file per
session in `~/.claude/clawpal/sessions/`: its name, project folder name, state and the quota windows
Claude Code reports. Prompts, transcripts and tool arguments are never kept. Because the files live in
Claude Code's own folder, sessions on the PC and in a devcontainer that mounts `~/.claude` both reach
the host. The Claude app shows up to three sessions and the 5-hour and weekly limits; a session waiting
for an answer puts a read-only "Claude Code needs you" banner over the display (this host can't bring
the window forward, so there is no Show on PC button).

Live limits are off by default. When on, the host reads Claude Code's sign-in
(`~/.claude/.credentials.json`) and asks `api.anthropic.com/api/oauth/usage` (undocumented, the same
one Claude Desktop uses) at most once a minute; the token goes nowhere else and is
never saved or logged.

## Tests

```sh
cd linux && .venv/bin/python -m unittest discover -s tests
```

The frame and signature vectors match `tests/firmware_host`, so both ends are checked against the same bytes.
