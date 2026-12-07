# To do

## 1. ~~Finish profiling the Linux host and make sure nothing leaks~~ (done 2026-12-05)

Measured on the PC (i7-12800HX) with everything on: PC Monitor, media, Claude Code, the H2S and its camera.

| | CPU (one core) | Memory | Threads |
| --- | --- | --- | --- |
| Everything | 1.9-2.0% | 95-141 MB, flat | 5 |
| Without the camera | 0.9% | 63 MB | 4 |

No disk I/O. Fixed on the way: ffmpeg's image conversion started a thread per CPU core on every camera grab and
those never exited (15 more threads every 10 s, memory growing with them): it now converts on one thread
(`grab_still`). Camera grabs and USB writes have one thread each instead of the event loop's shared pool,
which had grown to 28 threads, each with its own memory arena (the slow growth of about 1 MB a minute).

## 2. ~~Album cover and camera uploads fail after the host has run a while~~ (fixed 2026-12-05)

The display forgets a signing challenge ten minutes after handing it out, and the host signed every
upload with the one it got at connect, so from minute 10 on every signed request was refused (the
stats WebSocket, signed once at the start, kept going). Request signing is now gone from USB-link
builds altogether (no pairing token, discovery or challenges; see "Over USB" in docs/PROTOCOL.md),
since whoever holds the USB port can reflash the display anyway.

The refusal looked like "closed without answering" because the display closed with the body unread,
which makes lwIP reset the connection and throw away the rest of the answer. Refusals (still possible:
a `403` waiting for confirmation) now read and drop a body of up to 128 KB first (`discard_body`), the
USB link passes on what the server answered before it closed, and the host stops sending a body on a
channel the display has closed. Checked on the board: 13 minutes, about 78 camera stills, no failures.

## 3. ~~Run the Linux host as a daemon~~ (done 2026-12-05)

`scripts/start.sh service install` on the PC writes a systemd user unit (`clawpal.service`) that runs
`scripts/start.sh`, starts with the session (which has the session D-Bus for media and the user's
access to the USB port) and restarts after a crash; `service remove` takes it away. It logs to the
journal with syslog priorities (`journalctl --user -u clawpal -p warning`) and stops cleanly on SIGTERM.
With the display unplugged it waits and logs that once; printers stay connected, cameras pause. The
port is opened exclusively, so a second host waits instead of mixing frames. See linux/README.md.

## 4. ~~Delete everything this fork no longer uses~~ (done 2026-12-06)

Gone: the Windows companion and its tests, the PowerShell scripts, the installer, release, update feed and
signing, the payload and license packaging, the .NET and PowerShell parts of the devcontainer, the Windows-only
docs, licenses and README images, and the companion's strings. The firmware is USB-link only (no Wi-Fi mode,
setup hotspot, discovery, request signing, HTTP firmware updates, approval prompt or install screen, demo feed or
update slots) and supports one board, the Waveshare 4.3 (no board catalog, other boards' drivers or their vendored
panel and touch drivers). The simulator and its runner are Linux-native (`tests/simulator/run.py`), and CI builds
the one board and tests the host. Kept on purpose: Codex, Shortcuts, Audio, Screen Pin, plugins and synced lyrics,
for porting later.

## 5. Install plugins over USB

`plugins/sdk/plugin.py` builds plugins, but `run`, `install`, `list` and `remove` went through the Windows app's
Wi-Fi pairing and now only say they aren't available. The display's endpoints (`/plugins`, `/plugin`,
`/plugin-remove`, `/plugin-open`, `/plugin-settings`) work over the USB link unchanged. The host holds the USB port
exclusively, so the tool has to go through the running host (a local socket, say) or ask for it to be stopped.

## Later: feed the remaining apps from Linux

Codex, Shortcuts, the Audio mixer (PipeWire/Pulse), Screen Pin and synced lyrics (LRCLIB) have their display side but
nothing on Linux sending them. The UI still has the original's layouts for 480 × 480 and 320 × 240 screens, unused
with one board.
