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

## 4. Delete everything this fork no longer uses

Everything Windows-related and anything else unused, for example:

- The Windows companion (`companion/`, its tests, the .NET solution and `global.json`) and the PowerShell
  scripts (`scripts/*.ps1`).
- The installer, release and update pieces that only served Windows or Wi-Fi updates: packaging into
  `payload/`, release signing and the update feed (`docs/UPDATES.md`), firmware signing, the Wi-Fi setup
  hotspot and setup page.
- The devcontainer's .NET parts: the SDK, the NuGet volume, `EnableWindowsTargeting`, the PowerShell
  feature, the C# extensions and the `dotnet restore` in `post-create.sh`.
- Docs that describe only Windows (`docs/CLAUDE.md`'s Windows paths, BUILDING.md's Windows sections), and the
  README's Windows instructions.
- Afterwards, check that the firmware, the host tests, the firmware host tests and the simulator still
  build and pass, and update `scripts/check-publication.py`'s list of folders.
