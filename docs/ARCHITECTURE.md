# Architecture

Two programs: the display's firmware (ESP-IDF 5.5.2, LVGL 8.4, in `firmware/`) and the Linux host (Python, asyncio,
in `linux/`). They talk only over the display's USB port. [PROTOCOL.md](PROTOCOL.md) is the message-by-message
reference.

## The link

The display's USB port (USB-Serial-JTAG) carries a small multiplexing tunnel ([PROTOCOL.md](PROTOCOL.md#the-usb-link)):
COBS frames with a CRC, channels the PC opens, and credit-based flow control because the USB driver drops what
arrives while its receive buffer is full. On the display, `network/buddy_usb_link.c` turns each channel into a
loopback TCP connection to its own HTTP server (port 42171), which accepts loopback connections only. On the PC,
`usb_link.py` bridges each channel to one end of a socketpair, so the `websockets` library and plain HTTP code run
over USB unchanged. The console and logs use UART0, the board's UART port, so nothing else writes to the USB port.

Nothing is signed. The server is reachable only through the USB link, and whoever can open the USB port can also
flash the display, so a signature would protect nothing the cable doesn't already give away. Firmware is updated by
flashing over USB (`scripts/build-firmware.py --flash`); there are no update slots, rollback or signing keys.

The display's Wi-Fi is its own, for weather and time only: `network/buddy_wifi.c` joins the saved network in station
mode, retries with backoff, and saves a new network only after it gives the display an address. The Wi-Fi app sets
it up from the screen; there is no setup hotspot and no Wi-Fi endpoint.

## Display settings

`GET /settings` and `POST /settings` carry the display's settings as one JSON record with a `schema` number (14).
Settings include dim behaviour, delay and brightness, Home's dim delay (`home_dim_seconds`, optional, default 300), night enabled/start/end, the offline app, `apps_off`,
`home_order`, `use_24h`, `weather_enabled`, city, latitude, longitude and the POSIX time zone. Schema 14 names apps by
key: `apps_off` lists the keys of the apps switched off, and `home_order` and `offline_app` hold keys too. An app the
record doesn't mention is on, so a new app needs no schema change, and keys a display doesn't know are kept. Records
on schemas 2–13 still parse through a frozen table of the old app numbers (Monitor `pc_monitor`, Spotify `music`, and
the rest by name). Home order holds zero to five distinct enabled apps, excluding Home itself. The validated record is
committed to one NVS string, `buddy/display_cfg`, before the in-memory revision is published; the UI applies revisions
under its LVGL lock, and weather drops its cache after a location change. A new look restarts the display a few
seconds after the reply.

The host keeps the clock's time zone and 12/24-hour format and the weather's place in step: it compares what the
display has with what this PC wants on connecting and once a minute, and writes only what differs
(`sync_settings` in `linux/clawpal_linux/__main__.py`). The POSIX rule comes from the PC's own zone file
(`clock.py`). `scripts/write-display-settings.py` writes a fresh settings partition with a look over USB, for a first
flash.

## Apps

Every app on the display is one `buddy_app_def_t` entry in `firmware/main/ui/buddy_apps.c`; its code lives in
`firmware/main/apps/<key>/`. The entry names the app, says which screen sizes it has a layout for and hands the shell
hooks: build the page, apply the look, update from telemetry, say what the Apps tile shows, ask for the screen, and so
on (`ui/buddy_app.h` documents each). The shell in `ui/buddy_ui.c` builds the Apps menu, Home, the footer, auto-open
and the offline app from that list and names only Home; shared widgets are in `ui/buddy_ui_kit.c`. Plugins take the
same shape: six plugin slots follow the built-in apps in the list (ids 26 to 31), each offered only while it holds a
plugin.

Telemetry is split the same way. `network/buddy_telemetry_parse.c` reads the frame's own fields, then
`network/buddy_telemetry_sections.c` hands each app its object, parsed by `apps/<key>/buddy_<key>_telemetry.c` into
the app's part of `buddy_stats_t`. A missing object means "this PC doesn't offer that". On the PC, each object is
built by one module of the host: `metrics.py` (PC Monitor), `media.py` (Media), `claude.py` (Claude Code) and
`printers.py` (Printer).

`scripts/new-app.py <key>` makes a working app across the firmware, with strings, a simulator scene
(`tests/simulator/scenes/<key>.c`) and host checks (`tests/firmware_host/apps/<key>.c`);
[ADDING-AN-APP.md](ADDING-AN-APP.md) walks through it.

The firmware keeps the original's Codex, Shortcuts, Audio mixer, Screen Pin, plugin and synced-lyrics support. The
host doesn't feed them yet; their wire formats are in [PROTOCOL.md](PROTOCOL.md).

## The Linux host

One asyncio process (`python -m clawpal_linux`, started by `scripts/start.sh`):

- `usb_link.py` finds the display by Espressif's USB vendor ID, opens its port exclusively without touching DTR or RTS
  (lowering DTR while RTS is up resets the display), and multiplexes channels with flow control.
- `__main__.py` runs a session per connection: settings sync, the `/monitor` WebSocket with one `pc.stats` a second,
  acknowledgements, the display's `buddy.control` commands (media), and uploads (`/art` for covers, `/printer-camera`
  for camera stills), one HTTP request at a time (`display_http.py`). It reconnects with backoff, waits for the
  display to be plugged in, and stops cleanly on SIGTERM.
- `metrics.py` reads psutil, NVML (NVIDIA) or amdgpu's sysfs files; `media.py` reads MPRIS players over the session
  D-Bus (dbus-fast) and controls them; `claude.py` reads the session files that `claude_bridge.py` (Claude Code's hooks
  and status line) writes; `printers.py` speaks read-only MQTT to Bambu printers and grabs camera stills with PyAV.
- `config.py` keeps `~/.config/clawpal/linux.json` (mode 0600): the weather's place, Home and switched-off apps,
  printers, live limits.
- `service.py` installs it as a systemd user service with journal logging.

While no display is connected the host waits quietly: printers stay connected so their state is ready, and camera
grabs pause.

## Plugins

Native plugins ([PLUGINS.md](PLUGINS.md)) are ELF files that the display loads into PSRAM with Espressif's
`elf_loader` 2.1.0 and links against a versioned export list (`plugins/sdk/clawpal_exports.h`). They live in six
256 KiB slots of the `storage` partition (0x610000). `firmware/main/plugins/` holds the package and manifest parser
(host-tested and fuzzed), the host that turns slots into apps and asks for trust (shared with the simulator), and the
display backend: flash, NVS (`plugins` namespace: trust pinned to each ELF's SHA-256, the off switch, developer mode;
`pl0`–`pl5` for each plugin's own values), RTC-memory crash recovery with a UI-stall watchdog, loading and HTTP. Uploads
and settings go over the HTTP API ([PROTOCOL.md](PROTOCOL.md#plugins)); trusting an unverified plugin needs a tap on
the display. Plugin HTTP uses the display's own Wi-Fi.

## Diagnostics

`GET /health` includes a `system` object: reset reason, uptime, free and minimum-free internal and PSRAM heap, the
largest internal block, stack low-water marks for the main and HTTP tasks, and `core_dump` (`present`, `none`,
`invalid` or `no_partition`) with the crashed task and program counter. `GET /coredump` returns the raw ELF core dump
for `idf.py coredump-info`; core dumps go to the 256 KiB `coredump` partition. The live log is on the UART port.
