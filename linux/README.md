# ClawPal Linux host

Feeds the display over its USB port instead of Wi-Fi. USB is only a transport: the display runs the
same HTTP server, signed requests and `pc.stats` WebSocket as with the Windows companion, and this
process reaches them through a small multiplexing tunnel (`clawpal_linux/usb_link.py` here,
`firmware/main/network/buddy_usb_link.c` on the display). So far it sends PC Monitor readings
(CPU, GPU, memory and network), and keeps the display's clock in this PC's time zone and 12/24-hour
format (`clawpal_linux/clock.py`, from `/etc/localtime` or `$TZ`, and the `LC_TIME`/`LANG` locale),
checked on connecting and once a minute after that.

## Setup

Flash firmware built with `--usb-link`, pair the display, then start the host:

```sh
python scripts/build-firmware.py --board <exact-id> --usb-link --flash /dev/ttyACM0   # add --waveshare-4.3 for that board
python scripts/write-display-settings.py --port /dev/ttyACM0                           # writes the pairing token
linux/.venv/bin/python -m clawpal_linux                                                # finds the display by its USB ID
```

The pairing token is saved in `~/.config/clawpal/linux.json`, which both commands read. The
devcontainer creates `linux/.venv`; elsewhere run `python3 -m venv linux/.venv && linux/.venv/bin/pip install -e linux`.

The display fetches its weather itself, over its own Wi-Fi (set up in its Wi-Fi app), for the place
saved here:

```sh
linux/.venv/bin/python -m clawpal_linux location "Kraków"     # search Open-Meteo, choose, save
linux/.venv/bin/python -m clawpal_linux location              # show the saved place
```

`--pick N` takes a result without asking, `--coordinates LAT LON` skips the search and `--clear`
forgets the place. The running host gives a new place to the display within a minute.

With `--usb-link` firmware, the display's log goes to its UART port, not the USB port.

## Tests

```sh
cd linux && .venv/bin/python -m unittest discover -s tests
```

The frame and signature vectors match `tests/firmware_host`, so both ends are checked against the same bytes.
