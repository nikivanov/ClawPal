"""Feeds the display over USB: the /monitor WebSocket and one pc.stats a second.

Ported from the Windows companion's Connection.cs (since removed): PC Monitor, and the Media app from any MPRIS player on the
session D-Bus (clawpal_linux/media.py), whose covers go up with POST /art. Through the /settings
endpoint the display's clock also follows this PC (time zone, 12/24-hour) and its weather follows the
place saved with the `location` command.
    python -m clawpal_linux [--port /dev/ttyACM0] [--config ~/.config/clawpal/linux.json] [-v]
    python -m clawpal_linux location "Kraków"        (search, choose, save; the running host sends it)
    python -m clawpal_linux location                 (show the saved place)
    python -m clawpal_linux claude connect           (Claude Code's hooks and status line feed the Claude app)
    python -m clawpal_linux claude disconnect | status | limits on|off
    python -m clawpal_linux dim 5 | off | default    (Home dims to the darkest after 5 minutes untouched)
    python -m clawpal_linux printer find | add NAME HOST SERIAL | list | remove NAME | alerts on|off
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import math
import os
import signal
import sys
import time
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from . import config as host_config
from .clock import host_clock
from .display_http import DisplayError, get_settings, post_art, post_printer_camera, save_settings
from . import location as places
from . import claude_bridge
from .claude import Claude
from .media import Media
from . import printers as bambu
from . import service
from .metrics import Metrics
from .protocol import (MONITOR_PORT, encode_stats,
                       parse_acknowledgement, parse_control)
from .usb_link import LinkClosed, UsbLink, find_display_port

log = logging.getLogger("clawpal_linux")
# The display counts a PC that hasn't answered for this long as unresponsive.
RESPONSE_TIMEOUT_S = 10
MEDIA_ACTIONS = {"play_pause", "next", "previous", "shuffle", "repeat", "seek", "volume", "mute"}
# After a cover upload fails, the wait before trying again.
ART_RETRY_S = 30


def wanted_settings(config_path: Path) -> dict[str, object]:
    """What the display's settings should say: this PC's clock, the saved place, and Home's apps, the
    apps switched off and Home's dimming when they are set here."""
    wanted = host_clock()
    place = host_config.load_location(config_path)
    if place:
        wanted |= place.settings()
    home_order, apps_off = host_config.load_apps(config_path)
    if home_order is not None:
        wanted["home_order"] = home_order
    if apps_off is not None:
        wanted["apps_off"] = apps_off
    home_dim = host_config.load_home_dim(config_path)
    if home_dim is not None:
        wanted["home_dim_seconds"] = home_dim * 60
    return wanted


def differs(current: object, wanted: object) -> bool:
    # The display keeps coordinates as doubles and prints them back; a rounding difference isn't a change.
    if isinstance(wanted, float) and isinstance(current, (int, float)) and not isinstance(current, bool):
        return not math.isclose(current, wanted, abs_tol=1e-6)
    return current != wanted


async def sync_settings(link: UsbLink, wanted: dict[str, object]) -> bool:
    """Write whatever in `wanted` the display doesn't have yet; True once it has all of it."""
    if not wanted:
        return True
    try:
        settings = await get_settings(link)
        changes = {key: value for key, value in wanted.items() if differs(settings.get(key), value)}
        if changes:
            merged = settings | changes
            # The display refuses a switched-off app on Home, so one switched off here leaves Home too.
            if isinstance(merged.get("home_order"), list) and isinstance(merged.get("apps_off"), list):
                merged["home_order"] = [key for key in merged["home_order"] if key not in merged["apps_off"]]
            await save_settings(link, merged)
            log.info("Display settings updated: %s",
                     ", ".join(f"{key} {settings.get(key)!r} -> {value!r}" for key, value in changes.items()))
        return True
    except (OSError, ConnectionError, ValueError, asyncio.TimeoutError) as error:
        log.warning("Couldn't update the display's settings: %s", error)
        return False


async def monitor_session(link: UsbLink, metrics: Metrics, media: Media, claude: Claude,
                          printers: bambu.Printers, config_path: Path) -> None:
    # Before the WebSocket, then once a minute if the PC's clock or the saved place changes.
    wanted = wanted_settings(config_path)
    synced = wanted if await sync_settings(link, wanted) else None
    sock = await link.open_channel(MONITOR_PORT)
    # The display's HTTP server answers WebSocket pings, like the companion's 5-second keepalive.
    async with connect("ws://clawpal/monitor", sock=sock, compression=None,
                       open_timeout=5, ping_interval=5, ping_timeout=10, max_size=8192) as socket:
        log.info("Connected to the display over USB")
        last_response = time.monotonic()
        acknowledged = 0
        commands: set[asyncio.Task] = set()
        art_task: asyncio.Task | None = None
        uploaded_art, art_retry_at, art_supported = 0, 0.0, True
        camera_task: asyncio.Task | None = None
        camera_sent: dict[int, int] = {}  # printer id: the still number the display has
        camera_supported = True

        async def receive() -> None:
            nonlocal last_response, acknowledged
            async for message in socket:
                last_response = time.monotonic()
                sequence = parse_acknowledgement(message)
                if sequence is not None:
                    acknowledged = sequence
                    continue
                control = parse_control(message)
                if control and control.action in MEDIA_ACTIONS:
                    log.debug("Display asks for %s (%s)", control.action, control.value)
                    task = asyncio.create_task(media.control(control.id, control.action, control.value))
                    commands.add(task)
                    task.add_done_callback(commands.discard)
                # Mixer, shortcut, focus and pin commands need objects this host doesn't send yet.

        async def upload_still(printer_id: int, jpeg: bytes) -> bool | None:
            """True when the display took the camera still, None when its firmware has no /printer-camera."""
            try:
                await post_printer_camera(link, printer_id, jpeg)
                return True
            except DisplayError as error:
                if error.status in (404, 405):
                    return None
                log.info("Camera still refused: %s", error)
                return False
            except (OSError, ConnectionError, asyncio.TimeoutError) as error:
                log.info("Camera still upload failed: %s", error)
                return False

        async def upload_art(art_id: int, size: int, pixels: bytes) -> bool | None:
            """True when the display took the cover, None when its firmware has no /art."""
            try:
                await post_art(link, art_id, size, pixels)
                return True
            except DisplayError as error:
                return None if error.status in (404, 405) else False
            except (OSError, ConnectionError, asyncio.TimeoutError) as error:
                log.info("Album cover upload failed: %s", error)
                return False

        receiver = asyncio.create_task(receive())
        sequence = 0
        try:
            while not receiver.done():
                started = time.monotonic()
                sequence += 1
                stats = metrics.sample(sequence)
                music = await media.sample()
                if music is not None:
                    stats["music"] = music
                agents = claude.sample()
                if agents is not None:
                    stats["claude"] = agents
                printing = printers.sample()
                if printing is not None:
                    stats["printer"] = printing
                await socket.send(encode_stats(stats))
                # The cover goes up once the frame naming it has gone out, one at a time.
                if art_task and art_task.done():
                    uploaded = art_task.result()
                    if uploaded is None:
                        art_supported = False
                    elif not uploaded:
                        uploaded_art, art_retry_at = 0, time.monotonic() + ART_RETRY_S
                    art_task = None
                cover = media.cover
                if (art_task is None and art_supported and cover and music and music.get("art_id") == cover.id
                        and cover.id != uploaded_art and time.monotonic() >= art_retry_at):
                    uploaded_art = cover.id
                    art_task = asyncio.create_task(upload_art(cover.id, cover.size, cover.pixels))
                # Each printer's newest camera still, one upload at a time, once the frame naming the
                # printer has gone out; a still the display missed is simply replaced by the next.
                if camera_task and camera_task.done():
                    if camera_task.result() is None:
                        camera_supported = False
                        log.info("This display's firmware has no printer camera; not sending stills")
                    camera_task = None
                if camera_task is None and camera_supported and printing is not None:
                    for printer_id, seq, jpeg in printers.stills():
                        if camera_sent.get(printer_id) != seq:
                            camera_sent[printer_id] = seq
                            camera_task = asyncio.create_task(upload_still(printer_id, jpeg))
                            break
                if sequence % 60 == 0:
                    log.info("Sent %d frames, display acknowledged up to %d", sequence, acknowledged)
                    if (wanted := wanted_settings(config_path)) != synced and await sync_settings(link, wanted):
                        synced = wanted
                if time.monotonic() - last_response > RESPONSE_TIMEOUT_S:
                    raise ConnectionError("the display stopped acknowledging frames")
                await asyncio.sleep(max(0.0, 1.0 - (time.monotonic() - started)))
            receiver.result()
        finally:
            receiver.cancel()
            for task in [*commands, art_task, camera_task]:
                if task:
                    task.cancel()


async def run(port: str | None, config_path: Path, claude_live_limits: bool = False) -> None:
    metrics = Metrics()
    log.info("GPU source: %s", metrics.gpu_source)
    media = Media()
    if await media.start():
        log.info("Media: MPRIS players on the session D-Bus")
    claude = Claude(claude_live_limits)
    # Printers connect from the start, so their state is ready when the display is.
    printers = bambu.Printers(lambda: host_config.load_printers(config_path),
                              lambda printer_id, pin: host_config.save_printer_pin(printer_id, pin, config_path),
                              camera=host_config.printer_camera(config_path))
    printers.sample()
    log.info("Claude Code: %s%s", "connected" if claude_bridge.connected() else
             "not connected (run: clawpal-linux claude connect)", ", live limits on" if claude_live_limits else "")
    # systemd stops a service with SIGTERM: end like Ctrl+C, closing the printers and the port.
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    retry = 1
    problem = ""

    def note(text: str, level: int = logging.INFO) -> None:
        # The host may wait for hours (a service with the display unplugged): each state is logged once.
        nonlocal problem
        if text != problem:
            log.log(level, "%s", text)
            problem = text

    try:
        while True:
            device = port or find_display_port()
            if not device:
                note("Waiting for the display on USB")
                await asyncio.sleep(2)
                continue
            try:
                async with UsbLink(device) as link:
                    problem = ""
                    while not link.closed.done():
                        printers.watching = True
                        try:
                            await monitor_session(link, metrics, media, claude, printers, config_path)
                        except (OSError, ConnectionError, WebSocketException, asyncio.TimeoutError) as error:
                            if link.closed.done():
                                break
                            log.warning("Display connection ended: %s", error)
                            await asyncio.sleep(retry)
                            retry = min(retry * 2, 10)
                        else:
                            retry = 1
                        finally:
                            printers.watching = False
            except (OSError, LinkClosed) as error:
                note(f"USB port {device} unavailable: {error}", logging.WARNING)
            await asyncio.sleep(retry)
            retry = min(retry * 2, 10)
    finally:
        metrics.close()
        media.close()
        claude.close()
        printers.close()


def choose(found: list[places.Place], pick: int | None) -> places.Place | None:
    """The place to save: --pick, the only result, or the user's choice at a terminal."""
    if pick is not None:
        if not 1 <= pick <= len(found):
            sys.exit(f"--pick must be 1 to {len(found)}")
        return found[pick - 1]
    if len(found) == 1:
        return found[0]
    for number, place in enumerate(found, 1):
        print(f"  {number}. {place.label()}")
    sys.stdout.flush()
    if not sys.stdin.isatty():
        sys.exit("Several places match; run again with --pick N")
    answer = input(f"Choose 1-{len(found)} [1]: ").strip() or "1"
    if not answer.isdigit() or not 1 <= int(answer) <= len(found):
        sys.exit("No place chosen")
    return found[int(answer) - 1]


def location_command(args: argparse.Namespace) -> None:
    if args.clear:
        host_config.save_location(None, args.config)
        print("Weather place cleared; the display keeps the one it has.")
        return
    if args.coordinates:
        latitude, longitude = args.coordinates
        if not places.valid_coordinates(latitude, longitude):
            sys.exit("Latitude must be -90 to 90 and longitude -180 to 180")
        place = places.Place(args.name or "Weather", latitude, longitude)
    elif args.name:
        language = "pl" if os.environ.get("LANG", "").startswith("pl") else "en"
        try:
            found = places.search(args.name, language)
        except (OSError, ValueError) as error:
            sys.exit(f"Location search is unavailable: {error}")
        if not found:
            sys.exit("No match; try a nearby town")
        place = choose(found, args.pick)
    else:
        current = host_config.load_location(args.config)
        print(f"Weather place: {current.label()}" if current else "No weather place saved; the display keeps its own.")
        return
    host_config.save_location(place, args.config)
    print(f"Saved {place.label()}. The running host gives it to the display within a minute.")


def apps_command(args: argparse.Namespace) -> None:
    """`home` and `apps`: Home's rows and the apps switched off, kept here and given to the display."""
    home_order, apps_off = host_config.load_apps(args.config)
    if args.command == "home":
        if not args.keys:
            print("Home: " + (", ".join(home_order) if home_order is not None else "as the display has it"))
            return
        home_order = list(args.keys)
        # Putting an app on Home switches it back on.
        if apps_off is not None:
            apps_off = [key for key in apps_off if key not in home_order]
    elif args.action is None:
        print("Switched off: " + (", ".join(apps_off) or "none" if apps_off is not None else "as the display has it"))
        return
    elif args.action == "off":
        apps_off = list(dict.fromkeys((apps_off or []) + args.keys))
        if home_order is not None:
            home_order = [key for key in home_order if key not in args.keys]
    else:
        apps_off = [key for key in (apps_off or []) if key not in args.keys]
    host_config.check_apps(home_order, apps_off)
    host_config.save_value("home_order", home_order, args.config)
    host_config.save_value("apps_off", apps_off, args.config)
    print(f"Home: {', '.join(home_order) if home_order is not None else 'as the display has it'}. "
          f"Switched off: {', '.join(apps_off) or 'none' if apps_off is not None else 'as the display has it'}. "
          "The running host gives it to the display within a minute.")


def dim_command(args: argparse.Namespace) -> None:
    """`dim`: how long Home waits untouched before it dims to the darkest, kept here and given to the display."""
    if args.minutes is None:
        minutes = host_config.load_home_dim(args.config)
        print("Home dims: " + ("as the display has it (5 minutes unless changed)" if minutes is None else
                               "never" if minutes == 0 else f"after {minutes} minute{'s' if minutes != 1 else ''} untouched"))
        return
    value = args.minutes.strip().lower()
    if value in ("off", "never"):
        minutes = 0
    elif value == "default":
        minutes = None
    else:
        try:
            minutes = int(value)
        except ValueError:
            raise host_config.ConfigError(f"Not a number of minutes: {args.minutes}") from None
        if minutes == 0:
            raise host_config.ConfigError("Use 'dim off' to stop Home dimming")
        host_config.check_home_dim(minutes)
    host_config.save_value("home_dim_minutes", minutes, args.config)
    if minutes is None:
        print("Home's dimming is left to the display; it keeps what it was last given (5 minutes on a new display).")
    else:
        print(("Home won't dim" if minutes == 0 else f"Home dims after {minutes} minute{'s' if minutes != 1 else ''} untouched")
              + ". The running host gives it to the display within a minute.")


def printer_command(args: argparse.Namespace) -> None:
    """`printer`: Bambu Lab printers on this network, read-only (clawpal_linux/printers.py)."""
    alerts, printers = host_config.load_printers(args.config)
    if args.action == "find":
        print(f"Listening for Bambu printers for {args.seconds:g} seconds...")
        found = bambu.find(args.seconds)
        for printer in found:
            print(f"  {printer['name']}  {printer['host']}  serial {printer['serial']}"
                  + (f"  ({printer['model']})" if printer["model"] else ""))
        if not found:
            print("None answered. Add one by hand: printer add NAME HOST SERIAL (the serial and access code are in the "
                  "printer's settings, under Network / LAN).")
        return
    if args.action == "list":
        for printer in printers:
            print(f"  {printer.id}. {printer.name}  {printer.host}  serial {printer.serial}"
                  f"  certificate {'pinned' if printer.pin else 'not seen yet'}")
        print(("" if printers else "No printers. ") + f"Alerts on the display: {'on' if alerts else 'off'}. "
              f"Camera stills: {'on' if host_config.printer_camera(args.config) else 'off'}.")
        return
    if args.action == "camera":
        if args.args not in (["on"], ["off"]):
            sys.exit("printer camera on|off")
        host_config.save_value("printer_camera", None if args.args == ["on"] else False, args.config)
        print(f"Printer camera stills {args.args[0]} (restart the host). They need the printer's LAN Only Liveview on.")
        return
    if args.action == "alerts":
        if args.args not in (["on"], ["off"]):
            sys.exit("printer alerts on|off")
        host_config.save_value("printer_alerts", None if args.args == ["on"] else False, args.config)
        print(f"Print alerts {args.args[0]}.")
        return
    if args.action == "remove":
        if len(args.args) != 1:
            sys.exit("printer remove NAME (or its number from printer list)")
        kept = [p for p in printers if p.name != args.args[0] and str(p.id) != args.args[0]]
        if len(kept) == len(printers):
            sys.exit(f"No printer called {args.args[0]}")
        host_config.save_printers(kept, args.config)
        print(f"Removed {args.args[0]}; its access code and certificate pin are gone too.")
        return
    # add NAME HOST SERIAL
    if len(args.args) != 3:
        sys.exit("printer add NAME HOST SERIAL  (the access code is asked for, or give --code)")
    name, host, serial = args.args[0].strip(), args.args[1].strip(), args.args[2].strip().upper()
    if not name or len(name.encode()) > 31:
        sys.exit("The name needs 1 to 31 bytes")
    if not bambu.valid_host(host):
        sys.exit("HOST is the printer's IP address or host name, nothing else")
    if not bambu.valid_serial(serial):
        sys.exit("The serial is 8 to 32 letters and digits (printer settings, or printer find)")
    if len(printers) >= bambu.MAX_PRINTERS:
        sys.exit(f"The display shows up to {bambu.MAX_PRINTERS} printers")
    if any(p.serial == serial or p.host == host or p.name == name for p in printers):
        sys.exit("That printer (name, address or serial) is already saved")
    code = args.code
    if code is None:
        if not sys.stdin.isatty():
            sys.exit("Give the access code with --code (no terminal to ask in)")
        import getpass
        code = getpass.getpass("LAN access code (printer settings, Network / LAN): ").strip()
    if not bambu.valid_access_code(code):
        sys.exit("The access code is 8 letters and digits")
    printer_id = next(n for n in range(1, 256) if all(p.id != n for p in printers))
    host_config.save_printers(printers + [bambu.PrinterConfig(printer_id, name, host, serial, code)], args.config)
    print(f"Added {name}. The running host connects to it within a few seconds; its certificate is pinned on the "
          "first connection. ClawPal only reads it: it never starts, stops or changes a print.")


def claude_command(args: argparse.Namespace) -> None:
    try:
        if args.action == "connect":
            changed = claude_bridge.connect()
            print("Claude Code connected: its hooks and status line now feed the display's Claude app."
                  if changed else "Claude Code was already connected.")
            print("Restart running Claude Code sessions to pick up the hooks.")
        elif args.action == "disconnect":
            changed = claude_bridge.disconnect()
            print("Claude Code disconnected; its own status line is back." if changed else "Claude Code wasn't connected.")
        elif args.action == "limits":
            if args.value is None:
                sys.exit("limits needs on or off")
            host_config.save_value("claude_live_limits", True if args.value == "on" else None, args.config)
            print("Live Claude limits " + ("on: the host reads your Claude Code sign-in and asks Anthropic for your plan's "
                                          "limits (restart the host)." if args.value == "on" else "off (restart the host)."))
        else:
            config = host_config.load(args.config) if args.config.exists() else None
            print(f"Claude Code: {'connected' if claude_bridge.connected() else 'not connected'} "
                  f"({claude_bridge.claude_dir() / 'settings.json'})")
            print(f"Live limits: {'on' if config and config.claude_live_limits else 'off'}")
    except claude_bridge.SettingsError as error:
        sys.exit(f"Claude Code settings unchanged: {error}")


def service_command(args: argparse.Namespace) -> None:
    try:
        if args.action == "install":
            path = service.install()
            print(f"Installed {path} and started it; it starts with your session from now on.\n"
                  f"  log:     journalctl --user -u {service.NAME} -f\n"
                  f"  stop:    systemctl --user stop {service.NAME}   (before flashing the display)\n"
                  f"  remove:  scripts/start.sh service remove")
        else:
            path = service.remove()
            print(f"Stopped and removed {path}" if path else "The service wasn't installed")
    except service.ServiceError as error:
        sys.exit(str(error))


def main() -> None:
    parser = argparse.ArgumentParser(prog="clawpal-linux", description="Feed the ClawPal display over its USB port.")
    parser.add_argument("--port", help="the display's USB serial port (default: the first Espressif device)")
    parser.add_argument("--config", type=Path, default=host_config.DEFAULT_PATH, help="the host's config file")
    parser.add_argument("-v", "--verbose", action="store_true")
    commands = parser.add_subparsers(dest="command")
    where = commands.add_parser("location", help="set the place the display's weather is for (Open-Meteo search)")
    where.add_argument("name", nargs="?", help="a town or city; with --coordinates, the name the display shows")
    where.add_argument("--pick", type=int, help="take this search result (1 is the first) without asking")
    where.add_argument("--coordinates", type=float, nargs=2, metavar=("LAT", "LON"), help="skip the search")
    where.add_argument("--clear", action="store_true", help="forget the saved place")
    home = commands.add_parser("home", help="the apps on Home, in order (up to 5)")
    home.add_argument("keys", nargs="*", metavar="APP", help=", ".join(host_config.APP_KEYS))
    apps = commands.add_parser("apps", help="switch apps off (or back on) everywhere on the display")
    apps.add_argument("action", nargs="?", choices=["off", "on"])
    apps.add_argument("keys", nargs="*", metavar="APP")
    dim = commands.add_parser("dim", help="dim Home to the darkest after MINUTES untouched (default 5)")
    dim.add_argument("minutes", nargs="?", metavar="MINUTES|off|default",
                     help=f"1 to {host_config.HOME_DIM_MAX_MINUTES}; off never dims; default leaves it to the display")
    printer = commands.add_parser("printer", help="Bambu Lab printers for the Printer app (read-only)")
    printer.add_argument("action", choices=["find", "add", "list", "remove", "alerts", "camera"])
    printer.add_argument("args", nargs="*", help="add: NAME HOST SERIAL; remove: NAME; alerts: on|off")
    printer.add_argument("--code", help="the LAN access code (asked for when left out)")
    printer.add_argument("--seconds", type=float, default=6, help="find: how long to listen")
    daemon = commands.add_parser("service", help="run the host as a systemd user service (start with the session)")
    daemon.add_argument("action", choices=["install", "remove"])
    agent = commands.add_parser("claude", help="connect Claude Code to the display's Claude app")
    agent.add_argument("action", choices=["connect", "disconnect", "status", "limits"])
    agent.add_argument("value", nargs="?", choices=["on", "off"], help="for limits: read live account limits or not")
    args = parser.parse_args()
    if args.command in ("home", "apps"):
        if args.command == "apps" and args.action and not args.keys:
            sys.exit(f"apps {args.action} needs at least one app")
        try:
            apps_command(args)
        except host_config.ConfigError as error:
            sys.exit(str(error))
        return
    if args.command == "dim":
        try:
            dim_command(args)
        except host_config.ConfigError as error:
            sys.exit(str(error))
        return
    if args.command == "printer":
        try:
            printer_command(args)
        except host_config.ConfigError as error:
            sys.exit(str(error))
        return
    if args.command == "claude":
        try:
            claude_command(args)
        except host_config.ConfigError as error:
            sys.exit(str(error))
        return
    if args.command == "location":
        try:
            location_command(args)
        except host_config.ConfigError as error:
            sys.exit(str(error))
        return
    if args.command == "service":
        service_command(args)
        return
    level = logging.DEBUG if args.verbose else logging.INFO
    if service.under_journal():
        handler = logging.StreamHandler()
        handler.setFormatter(service.JournalFormatter())
        logging.basicConfig(level=level, handlers=[handler])
    else:
        logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(message)s")
    try:
        settings = host_config.load(args.config)
    except host_config.ConfigError as error:
        sys.exit(str(error))
    try:
        asyncio.run(run(args.port or settings.port, args.config, settings.claude_live_limits))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass  # Ctrl+C, or systemd stopping the service (SIGTERM)


if __name__ == "__main__":
    main()
