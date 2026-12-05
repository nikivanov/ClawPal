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

## 2. Album cover uploads fail again after the host has run a while

Seen 2026-12-05: after about 23 minutes (frame 1380), every `POST /art` ends with "the display closed the
connection without answering", including each retry 31 seconds later, while the stats frames keep being
acknowledged. The startup failure fixed on 2026-12-04 (USB flow control, CREDIT frames) is a different
case: that one failed only right after connecting, and this one doesn't recover.

- On 2026-12-05 the camera stills (`POST /printer-camera`, about 70 KB every 10 s) failed the same way after
  10 minutes of a host run, every one after that; in the next 9-minute run (display not restarted) none
  failed. So it is the display, it can come on faster with the camera's traffic, and it isn't steady.
- Reproduce with the frame trace (`trace_host`-style wrapper logging link frames per channel) to see who
  closes the channel and after how many bytes, and whether the camera stills (`POST /printer-camera`
  every 10 s, about 70 KB) still go through at the same time.
- Suspects: the display running short of PSRAM or fragmenting it (each camera still is decoded to about
  830 KB, and a 70 KB body and 51 KB cover are allocated on every upload); the web server's 7 sockets with
  least-recently-used purging closing the cover's connection; link channels or slots not being freed on
  one side; the host's own leak (item 1). The board's log (UART port) would show the reason, so plug it in
  for this one.

## 3. Run the Linux host as a daemon

Start it with the session and restart it when it stops, for example a systemd user service running
`scripts/start.sh`, plus a way to see its log (`journalctl --user -u ...`). It needs the user's session for
D-Bus (media) and access to the display's USB port. Decide what it does while the display is unplugged
(it already waits for it).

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
