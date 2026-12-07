# 3D printers

The Printer app shows how your 3D prints are going: how far along it is, the file, the time
left, when the print will be done, the layer and the nozzle and bed temperatures, next to a
pixel-art printer that builds the part slice by slice, or the printer's camera when there is one. With more than
one printer, a switch at the top picks which one is shown. When a print the display has been watching finishes,
fails or pauses for filament or an error, a full-screen alert covers whatever app is open, like the needs-you alert
for Claude Code. While a print runs, the app opens by itself if **automatically open apps** is on.

The Linux host supports **Bambu Lab** printers (X1, P1, A1, H2). Add them with `scripts/start.sh printer find` and
`printer add NAME HOST SERIAL` ([linux/README.md](../linux/README.md)). The display gets the printers through
telemetry ([PROTOCOL.md](PROTOCOL.md#the-printer-object)) and shows up to four; the display side also understands
Klipper, OctoPrint and PrusaLink states, which the original's Windows app sent.

## Read-only and local

ClawPal never controls a printer. It never starts, pauses, stops, heats or moves one, never
sends it G-code or files, and never changes its settings. It needs no Bambu account and no cloud
service, and you don't have to turn on LAN Only or Developer mode.

The host connects to the printer's own MQTT server over TLS on port 8883 as `bblp` with the LAN access code, and
subscribes to `device/<serial>/report`. Printers bound to the cloud still answer here. Once per connection it sends
Bambu's standard full-status request, `{"pushing":{"sequence_id":"0","command":"pushall"}}`, to
`device/<serial>/request`; that is the only message it ever publishes. P1 and A1 printers then send only what
changed, and the host merges those into one state.

This is enforced in code, not just in habit: `publish_packet` in
[printers.py](../linux/clawpal_linux/printers.py) is the only way the host can build an MQTT PUBLISH, and it raises
unless the topic is a printer's request topic and the payload is exactly the full-status request. The tests
([test_printers.py](../linux/tests/test_printers.py)) run the worker against a fake printer and expect only connect,
subscribe, the one status request, pings and disconnect.

One connection per printer, since printers allow only a few clients at once. A printer that is off is retried with
waits growing to a minute; a refused access code waits five minutes, so the printer isn't asked over and over.

## Where secrets live

Printers are saved in `~/.config/clawpal/linux.json` (mode 0600), access code included, in plain text: on Linux there
is no per-account encryption like Windows' DPAPI to lean on, so the file's permissions protect it. The code is never
sent to the display, put into telemetry or written to the log. Remove a printer to delete it.

## The Bambu certificate

Bambu printers use a self-signed certificate. The host pins it: the first time it connects to a printer it saves the
certificate's SHA-256 with that printer (trust on first use), and later connections must show the same certificate,
checked before the access code is sent. A different one stops the connection and the log says the certificate
changed; remove the printer and add it again if you trust the change. The pin belongs to one printer entry, so it is
only ever used for that printer's address. ClawPal does not check the certificate against Bambu's own CA.

## The camera

With **LAN Only Liveview** turned on in the printer's settings (LAN Only Mode isn't needed), the printer serves
RTSPS on port 322 with the same certificate as MQTT, so the same pin covers it. While the printer is online and a
display is connected, the host grabs one frame every 10 seconds (PyAV), scales it to 746 × 480 and sends it as a
baseline JPEG to `POST /printer-camera`. The display shows it in place of the pixel-art printer and full screen when
tapped, and treats a still older than 45 seconds as stale. Camera grabs back off when the stream fails.

## Finding printers

Bambu printers announce themselves with SSDP NOTIFY messages on UDP port 2021; the host listens for a few seconds and
also sends one SSDP M-SEARCH. An announcement counts only when it comes from the address it names, on a private
network.

## What the state means

| Display | Bambu `gcode_state` |
| --- | --- |
| preparing | `PREPARE`, `SLICING`, `INIT` |
| printing | `RUNNING` |
| paused | `PAUSE` |
| finished | `FINISH` |
| failed | `FAILED` |
| idle | `IDLE` and anything else |

A Bambu pause or failure with `print_error` 0300_400C ("the task was canceled") or a pause with
no error counts as your own (no alert). An error ending in 8011 is a filament runout. Any other
`print_error`, or an HMS message of level 1–3, is an error and its code goes to the alert.
