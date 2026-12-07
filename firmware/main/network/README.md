# The display's network service

`buddy_network_start()` starts the HTTP server the PC talks to, the USB link that is the PC's only way to it, and
the display's own Wi-Fi. The application initializes NVS first. State and stats callbacks run on network tasks;
their arguments must be copied before the callback returns.

## The USB link and the server

[docs/PROTOCOL.md](../../../docs/PROTOCOL.md) is the full reference for these messages.

- `buddy_usb_link.c` carries the PC's channels over the USB port (USB-Serial-JTAG), COBS-framed with a CRC and
  credit-based flow control (`buddy_usb_frame.h`). Each channel is a loopback TCP connection to the HTTP server on
  port 42171, which accepts loopback connections only (`loopback_only`). Nothing is signed: the cable is the trust.
- A new `/monitor` WebSocket replaces the previous one. Ten seconds without valid telemetry closes the session and
  marks the PC offline.
- Stats must be an unfragmented JSON text frame <=6144 bytes (<=4096 without Claude data), version 1 and type
  `pc.stats`, with the agreed nested CPU/GPU/memory/network fields. Numeric values have finite bounds; unavailable
  sensors become `NAN`. Nesting >8, embedded NULs, invalid field types and malformed data close the connection.
- Every valid telemetry frame receives `{"type":"buddy.ack","v":1,"seq":<same sequence>}` on its WebSocket. The PC
  uses this acknowledgement to detect a stalled connection.
- WebSocket Ping/Pong/Close frames are handled explicitly, including empty unsolicited Pong keepalives. Ping
  receives a matching Pong; Close receives its close response. Control frames must be final and <=125 bytes, and do
  not extend the valid-telemetry timeout.
- `buddy.control` sends only allowlisted actions the latest telemetry advertises (media, focus, shortcut, mixer,
  pins). Commands are bound to the current session, expire after three seconds while queued, and are never replayed
  after reconnection. No remote shell or arbitrary command execution is provided.
- Shortcuts taps send `shortcut` with the deck revision and slot only; the display never holds or sends a path,
  address, key combination or command. Audio faders send `mixer_volume` or `mixer_mute` with a channel ID and a
  level or mute state.
- Optional `game` telemetry carries an active flag, a bounded window title, nullable measured FPS and status.

## The display's Wi-Fi

`buddy_wifi.c` is for the display's own internet only (weather, SNTP time, plugin HTTP): station mode, the saved
network (`ssid`/`password` in the `buddy` namespace) joined at start and rejoined with backoff, and scanning and
joining for the Wi-Fi app, which saves a network only once it gives the display an address. There is no setup
hotspot.

## Diagnostics

- `GET /health`: JSON device ID, connection-state enum, selected app (including Home), game activity/nullable FPS,
  music availability and countdown timer state. `ui.dimmed` reports the software shade, `ui.screen_off` the last
  applied hardware backlight-off state, `ui.night_hours` the night interval, and `ui.display_idle_ms` idle time.
  The `system` object has reset reason, uptime, heap and stack low-water marks and the last crash.
- The top-level `weather` health object reports current-cache availability, staleness, fetch failure, age in
  seconds, Celsius temperature, WMO code and day/night. See `../weather/README.md`.
- `GET /snapshot`: current LVGL screen, raw RGB565 little-endian bytes; headers `X-Width`, `X-Height`,
  `X-Format: RGB565-LE`. Intended for occasional visual QA.
- `GET /coredump`: the last crash's ELF core dump. The live log is on the board's UART port.

Build requirements: `board esp_wifi esp_netif esp_event esp_http_server nvs_flash json mbedtls lwip esp_timer
esp_hw_support esp_driver_usb_serial_jtag`; enable `CONFIG_HTTPD_WS_SUPPORT`, `CONFIG_HTTPD_WS_PRE_HANDSHAKE_CB_SUPPORT`
and `CONFIG_LV_USE_SNAPSHOT`.
