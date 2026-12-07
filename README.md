<p align="center">
  <img src="assets/crab_happy.gif" width="160" alt="ClawPal's pixel crab">
</p>

<h1 align="center">ClawPal for Linux</h1>

<p align="center">
  An animated pixel crab on a touch display that shows your Linux PC's stats, what's playing, Claude Code
  usage, your 3D printer, the weather and the time.
</p>

This is a fork of [ClawPal](https://github.com/Kaayoos/clawpal) by [MinimalPulse](https://minimalpulse.com/),
reworked for Linux. It is not an official ClawPal release and is not maintained or endorsed by MinimalPulse.
What changed from the original:

- **A Linux host instead of the Windows companion.** A small Python program ([linux/](linux/README.md)) reads the
  PC and feeds the display. There is no Windows app, installer or tray.
- **USB instead of Wi-Fi to the PC.** The PC and the display talk only over a USB cable. The display still uses its
  own Wi-Fi for weather and the clock, and you set that up on its screen.
- **One board.** The firmware is built for the Waveshare ESP32-S3-Touch-LCD-4.3 and nothing else.
- **No pairing, update server or signing.** Whoever can plug into the display can flash it anyway, so requests over
  USB aren't signed, and firmware is updated by flashing over USB.

## What it shows

| App | Where it comes from |
| --- | --- |
| **PC Monitor** | CPU, GPU (NVIDIA through NVML, AMD through sysfs), memory and network, from this PC |
| **Media** | Whatever an MPRIS player is playing (Spotify, browsers, VLC and others), with its cover and controls |
| **Claude Code** | Five-hour and weekly limits, and your recent sessions, from Claude Code's hooks and status line |
| **Printer** | Bambu Lab printers on your network, read-only, with a camera still every 10 seconds |
| **Weather** | Fetched by the display from Open-Meteo, for the place you set on the PC |
| **Clock and timer** | In this PC's time zone and 12/24-hour format |
| **Wi-Fi** | Joins the display to your Wi-Fi from its own screen |

The firmware also has Codex, Shortcuts, Audio mixer, Screen Pin, plugin and synced-lyrics support from the
original. Nothing on Linux feeds them yet.

## What you need

- **A Waveshare ESP32-S3-Touch-LCD-4.3** (the one without the B). Its **USB** port carries the link to the PC; its
  **UART** port carries the display's log and can flash it too.
- **A USB data cable.** A charge-only cable won't do.
- **A Linux PC.** Development happens in the devcontainer in `.devcontainer/` (ESP-IDF 5.5.2, Python), and the host
  runs either there or directly on the PC.
- **2.4 GHz Wi-Fi** for the weather and the clock (optional).

## Getting started

In the devcontainer:

```sh
python scripts/build-firmware.py --flash /dev/ttyACM0      # build and flash the display
python scripts/write-display-settings.py --port /dev/ttyACM0 --theme studio   # optional: its look
scripts/start.sh                                            # the host; finds the display by its USB ID
scripts/start.sh location "Kraków"                          # where the weather is for
scripts/start.sh claude connect                             # Claude Code's hooks and status line
scripts/start.sh printer find                               # Bambu printers on your network
```

On the PC itself, `scripts/start.sh service install` runs the host as a systemd user service that starts with your
session. Stop it (`systemctl --user stop clawpal`) before flashing. [linux/README.md](linux/README.md) covers every
command, the media, printer and Claude Code details, and running outside the container.

## What leaves your PC

- **Open-Meteo** gets the name you search for when you set the weather's place; the display then asks it for
  forecasts at those coordinates over its own Wi-Fi.
- **Anthropic** gets a request for your plan's usage limits, only if you turn on live limits
  (`scripts/start.sh claude limits on`). It uses Claude Code's existing sign-in and sends no prompts.
- Your printers are reached on your local network only. Everything else stays between the PC and the display,
  over the USB cable.

## More

- [Linux host](linux/README.md): setup, commands, media, printers, Claude Code, the service
- [Building](docs/BUILDING.md): firmware, the simulator and the tests
- [Architecture](docs/ARCHITECTURE.md) and the [protocol](docs/PROTOCOL.md) between the PC and the display
- [Printers](docs/PRINTERS.md), [Screen and weather settings](docs/SCREEN-AND-WEATHER.md), [Translations](languages/README.md)
- [Adding an app](docs/ADDING-AN-APP.md), [Plugins](docs/PLUGINS.md), [Your first plugin](docs/FIRST-PLUGIN.md)
- [Contributing](CONTRIBUTING.md)

## License and credits

Based on ClawPal by MinimalPulse; the pixel crab is MinimalPulse's too, every frame of it. ClawPal's code,
documentation and crab artwork are GPLv3. The firmware has an [ESP-IDF linking permission](LICENSES/ESP-IDF-exception.txt),
and plugins built against the plugin SDK may use any licence under the [plugin exception](LICENSES/Plugin-exception.txt).
See [LICENSE](LICENSE), [NOTICE](NOTICE), the [branding policy](TRADEMARKS.md) and [third-party credits](THIRD_PARTY_NOTICES.md).

Weather data comes from [Open-Meteo](https://open-meteo.com/) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/),
with GeoNames location data. Set in Archivo (SIL Open Font License). This fork is independent of MinimalPulse,
Spotify, OpenAI, Anthropic, Bambu Lab, Espressif and Waveshare; their marks belong to their owners.
