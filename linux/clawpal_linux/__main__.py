"""Feeds the display over USB: discovery, the signed /monitor WebSocket and one pc.stats a second.

Modelled on companion/Connection.cs RunAsync, PC Monitor only for now. The display's clock also follows
this PC: its time zone and 12/24-hour setting are written through the signed /settings endpoint.
    python -m clawpal_linux [--port /dev/ttyACM0] [--config ~/.config/clawpal/linux.json] [-v]
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from . import config as host_config
from .auth import DeviceAuth
from .clock import host_clock
from .display_http import get_settings, save_settings
from .metrics import Metrics
from .protocol import (DISCOVERY_PORT, MONITOR_PORT, Endpoint, discovery_request, encode_stats, new_nonce,
                       parse_acknowledgement, validate_hello)
from .usb_link import LinkClosed, UsbLink, find_display_port

log = logging.getLogger("clawpal_linux")
# The display's limit for pc.stats; Connection.cs counts the PC as unresponsive after this long.
RESPONSE_TIMEOUT_S = 10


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


async def sync_clock(link: UsbLink, auth: DeviceAuth, wanted: dict[str, object]) -> bool:
    """Give the display this PC's time zone and 12/24-hour time; True once it has them."""
    if not wanted:
        log.info("This PC's time zone and time format are unknown; the display's clock is left as it is")
        return True
    try:
        settings = await get_settings(link, auth)
        changes = {key: value for key, value in wanted.items() if settings.get(key) != value}
        if changes:
            await save_settings(link, auth, settings | changes)
            log.info("Display clock set to match this PC: %s",
                     ", ".join(f"{key} {settings.get(key)!r} -> {value!r}" for key, value in changes.items()))
        return True
    except (OSError, ConnectionError, ValueError, asyncio.TimeoutError) as error:
        log.warning("Couldn't set the display's clock: %s", error)
        return False


async def monitor_session(link: UsbLink, token: str, metrics: Metrics) -> None:
    endpoint = await discover(link, token)
    auth = DeviceAuth(token, endpoint.challenge)
    # Before the WebSocket, so its requests' counters stay in order; then once a minute if the PC changes.
    clock = host_clock()
    synced = clock if await sync_clock(link, auth, clock) else None
    sock = await link.open_channel(MONITOR_PORT)
    headers = {"Authorization": auth.authorization("GET", "/monitor")}
    # The display's HTTP server answers WebSocket pings, like the companion's 5-second keepalive.
    async with connect("ws://clawpal/monitor", sock=sock, additional_headers=headers, compression=None,
                       open_timeout=5, ping_interval=5, ping_timeout=10, max_size=8192) as socket:
        log.info("Connected to display %s over USB", endpoint.device_id)
        last_response = time.monotonic()
        acknowledged = 0

        async def receive() -> None:
            nonlocal last_response, acknowledged
            async for message in socket:
                last_response = time.monotonic()
                sequence = parse_acknowledgement(message)
                if sequence is not None:
                    acknowledged = sequence
                # Music, focus and shortcut controls come this way too; PC Monitor needs none yet.

        receiver = asyncio.create_task(receive())
        sequence = 0
        try:
            while not receiver.done():
                started = time.monotonic()
                sequence += 1
                await socket.send(encode_stats(metrics.sample(sequence)))
                if sequence % 60 == 0:
                    log.info("Sent %d frames, display acknowledged up to %d", sequence, acknowledged)
                    if (clock := host_clock()) != synced and await sync_clock(link, auth, clock):
                        synced = clock
                if time.monotonic() - last_response > RESPONSE_TIMEOUT_S:
                    raise ConnectionError("the display stopped acknowledging frames")
                await asyncio.sleep(max(0.0, 1.0 - (time.monotonic() - started)))
            receiver.result()
        finally:
            receiver.cancel()


async def run(port: str | None, token: str) -> None:
    metrics = Metrics()
    log.info("GPU source: %s", metrics.gpu_source)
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
                            await monitor_session(link, token, metrics)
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


def main() -> None:
    parser = argparse.ArgumentParser(description="Feed the ClawPal display over its USB port.")
    parser.add_argument("--port", help="the display's USB serial port (default: the first Espressif device)")
    parser.add_argument("--config", type=Path, default=host_config.DEFAULT_PATH, help="config with the pairing token")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        settings = host_config.load(args.config)
    except host_config.ConfigError as error:
        sys.exit(str(error))
    try:
        asyncio.run(run(args.port or settings.port, settings.token))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
