"""Feeds the display over USB: discovery, the signed /monitor WebSocket and one pc.stats a second.

Modelled on companion/Connection.cs RunAsync: PC Monitor, and the Media app from any MPRIS player on the
session D-Bus (clawpal_linux/media.py), whose covers go up with POST /art. Through the signed /settings
endpoint the display's clock also follows this PC (time zone, 12/24-hour) and its weather follows the
place saved with the `location` command.
    python -m clawpal_linux [--port /dev/ttyACM0] [--config ~/.config/clawpal/linux.json] [-v]
    python -m clawpal_linux location "Kraków"        (search, choose, save; the running host sends it)
    python -m clawpal_linux location                 (show the saved place)
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import math
import os
import sys
import time
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from . import config as host_config
from .auth import DeviceAuth
from .clock import host_clock
from .display_http import DisplayError, get_settings, post_art, save_settings
from . import location as places
from .media import Media
from .metrics import Metrics
from .protocol import (DISCOVERY_PORT, MONITOR_PORT, Endpoint, discovery_request, encode_stats, new_nonce,
                       parse_acknowledgement, parse_control, validate_hello)
from .usb_link import LinkClosed, UsbLink, find_display_port

log = logging.getLogger("clawpal_linux")
# The display's limit for pc.stats; Connection.cs counts the PC as unresponsive after this long.
RESPONSE_TIMEOUT_S = 10
MEDIA_ACTIONS = {"play_pause", "next", "previous", "shuffle", "repeat", "seek", "volume", "mute"}
# After a cover upload fails, as Connection.cs waits before trying again.
ART_RETRY_S = 30


async def discover(link: UsbLink, token: str) -> Endpoint:
    for _ in range(5):
        nonce = new_nonce()
        try:
            reply = await link.datagram(DISCOVERY_PORT, discovery_request(nonce))
        except asyncio.TimeoutError:
            continue
        endpoint = validate_hello(reply, token, nonce)
        if endpoint:
            return endpoint
        raise ConnectionError("the display isn't paired with this PC (its hello didn't prove our token); "
                              "run scripts/write-display-settings.py --port <port>")
    raise ConnectionError("the display didn't answer discovery")


def wanted_settings(config_path: Path) -> dict[str, object]:
    """What the display's settings should say: this PC's clock, and the saved place when there is one."""
    wanted = host_clock()
    place = host_config.load_location(config_path)
    if place:
        wanted |= place.settings()
    return wanted


def differs(current: object, wanted: object) -> bool:
    # The display keeps coordinates as doubles and prints them back; a rounding difference isn't a change.
    if isinstance(wanted, float) and isinstance(current, (int, float)) and not isinstance(current, bool):
        return not math.isclose(current, wanted, abs_tol=1e-6)
    return current != wanted


async def sync_settings(link: UsbLink, auth: DeviceAuth, wanted: dict[str, object]) -> bool:
    """Write whatever in `wanted` the display doesn't have yet; True once it has all of it."""
    if not wanted:
        return True
    try:
        settings = await get_settings(link, auth)
        changes = {key: value for key, value in wanted.items() if differs(settings.get(key), value)}
        if changes:
            await save_settings(link, auth, settings | changes)
            log.info("Display settings updated: %s",
                     ", ".join(f"{key} {settings.get(key)!r} -> {value!r}" for key, value in changes.items()))
        return True
    except (OSError, ConnectionError, ValueError, asyncio.TimeoutError) as error:
        log.warning("Couldn't update the display's settings: %s", error)
        return False


async def monitor_session(link: UsbLink, token: str, metrics: Metrics, media: Media, config_path: Path) -> None:
    endpoint = await discover(link, token)
    auth = DeviceAuth(token, endpoint.challenge)
    # Before the WebSocket, so its requests' counters stay in order; then once a minute if the PC's clock
    # or the saved place changes.
    wanted = wanted_settings(config_path)
    synced = wanted if await sync_settings(link, auth, wanted) else None
    sock = await link.open_channel(MONITOR_PORT)
    headers = {"Authorization": auth.authorization("GET", "/monitor")}
    # The display's HTTP server answers WebSocket pings, like the companion's 5-second keepalive.
    async with connect("ws://clawpal/monitor", sock=sock, additional_headers=headers, compression=None,
                       open_timeout=5, ping_interval=5, ping_timeout=10, max_size=8192) as socket:
        log.info("Connected to display %s over USB", endpoint.device_id)
        last_response = time.monotonic()
        acknowledged = 0
        commands: set[asyncio.Task] = set()
        art_task: asyncio.Task | None = None
        uploaded_art, art_retry_at, art_supported = 0, 0.0, True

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

        async def upload_art(art_id: int, size: int, pixels: bytes) -> bool | None:
            """True when the display took the cover, None when its firmware has no /art."""
            try:
                await post_art(link, auth, art_id, size, pixels)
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
                if sequence % 60 == 0:
                    log.info("Sent %d frames, display acknowledged up to %d", sequence, acknowledged)
                    if (wanted := wanted_settings(config_path)) != synced and await sync_settings(link, auth, wanted):
                        synced = wanted
                if time.monotonic() - last_response > RESPONSE_TIMEOUT_S:
                    raise ConnectionError("the display stopped acknowledging frames")
                await asyncio.sleep(max(0.0, 1.0 - (time.monotonic() - started)))
            receiver.result()
        finally:
            receiver.cancel()
            for task in [*commands, art_task]:
                if task:
                    task.cancel()


async def run(port: str | None, token: str, config_path: Path) -> None:
    metrics = Metrics()
    log.info("GPU source: %s", metrics.gpu_source)
    media = Media()
    if await media.start():
        log.info("Media: MPRIS players on the session D-Bus")
    retry = 1
    try:
        while True:
            device = port or find_display_port()
            if not device:
                log.info("Waiting for the display on USB")
                await asyncio.sleep(2)
                continue
            try:
                async with UsbLink(device) as link:
                    while not link.closed.done():
                        try:
                            await monitor_session(link, token, metrics, media, config_path)
                        except (OSError, ConnectionError, WebSocketException, asyncio.TimeoutError) as error:
                            if link.closed.done():
                                break
                            log.warning("Display connection ended: %s", error)
                            await asyncio.sleep(retry)
                            retry = min(retry * 2, 10)
                        else:
                            retry = 1
            except (OSError, LinkClosed) as error:
                log.warning("USB port %s unavailable: %s", device, error)
            await asyncio.sleep(retry)
            retry = min(retry * 2, 10)
    finally:
        metrics.close()
        media.close()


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


def main() -> None:
    parser = argparse.ArgumentParser(prog="clawpal-linux", description="Feed the ClawPal display over its USB port.")
    parser.add_argument("--port", help="the display's USB serial port (default: the first Espressif device)")
    parser.add_argument("--config", type=Path, default=host_config.DEFAULT_PATH, help="config with the pairing token")
    parser.add_argument("-v", "--verbose", action="store_true")
    commands = parser.add_subparsers(dest="command")
    where = commands.add_parser("location", help="set the place the display's weather is for (Open-Meteo search)")
    where.add_argument("name", nargs="?", help="a town or city; with --coordinates, the name the display shows")
    where.add_argument("--pick", type=int, help="take this search result (1 is the first) without asking")
    where.add_argument("--coordinates", type=float, nargs=2, metavar=("LAT", "LON"), help="skip the search")
    where.add_argument("--clear", action="store_true", help="forget the saved place")
    args = parser.parse_args()
    if args.command == "location":
        try:
            location_command(args)
        except host_config.ConfigError as error:
            sys.exit(str(error))
        return
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        settings = host_config.load(args.config)
    except host_config.ConfigError as error:
        sys.exit(str(error))
    try:
        asyncio.run(run(args.port or settings.port, settings.token, args.config))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
