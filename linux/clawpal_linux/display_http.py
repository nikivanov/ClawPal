"""Signed HTTP requests to the display's own server, through a USB link channel.

The display's server (firmware/main/network/buddy_network.c) answers with a Content-Length, so one
request per channel is read to exactly that length; closing the socket closes the channel.
"""
from __future__ import annotations

import asyncio
import json

from .auth import BODY_HASH_HEADER, EMPTY_BODY_HASH, DeviceAuth, body_hash
from .protocol import MONITOR_PORT
from .usb_link import UsbLink

TIMEOUT_S = 10
MAX_RESPONSE = 16384


class DisplayError(ConnectionError):
    def __init__(self, status: int, body: bytes) -> None:
        super().__init__(f"HTTP {status}: {body[:200].decode('utf-8', 'replace')}")
        self.status = status


async def request(link: UsbLink, auth: DeviceAuth, method: str, path: str, body: bytes | None = None,
                  content_type: str = "application/json", headers: dict[str, str] | None = None) -> bytes:
    """Send one signed request and return the response body; any status but 200 raises DisplayError."""
    async with auth.lock:
        return await _request(link, auth, method, path, body, content_type, headers)


async def _request(link: UsbLink, auth: DeviceAuth, method: str, path: str, body: bytes | None,
                   content_type: str, headers: dict[str, str] | None) -> bytes:
    sock = await link.open_channel(MONITOR_PORT)
    reader, writer = await asyncio.open_connection(sock=sock)
    try:
        digest = body_hash(body) if body is not None else EMPTY_BODY_HASH
        lines = [f"{method} {path} HTTP/1.1", "Host: clawpal", f"Authorization: {auth.authorization(method, path, digest)}"]
        if body is not None:
            lines += [f"Content-Type: {content_type}", f"Content-Length: {len(body)}", f"{BODY_HASH_HEADER}: {digest}"]
        lines += [f"{name}: {value}" for name, value in (headers or {}).items()]
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode() + (body or b""))
        await writer.drain()
        try:
            return await asyncio.wait_for(_response(reader), TIMEOUT_S)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError) as error:
            # The display closed the channel without an answer, or sent too much of one.
            raise ConnectionError(f"{method} {path}: the display closed the connection without answering") from error
    finally:
        writer.close()


async def _response(reader: asyncio.StreamReader) -> bytes:
    head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
    status_line = head[0].split(" ", 2)
    if len(status_line) < 2 or not status_line[0].startswith("HTTP/") or not status_line[1].isdigit():
        raise ConnectionError(f"not an HTTP response: {head[0][:80]!r}")
    headers = {name.strip().lower(): value.strip() for name, _, value in (line.partition(":") for line in head[1:] if line)}
    length = int(headers.get("content-length", "0"))
    if not 0 <= length <= MAX_RESPONSE:
        raise ConnectionError(f"response too large ({length} bytes)")
    body = await reader.readexactly(length)
    if int(status_line[1]) != 200:
        raise DisplayError(int(status_line[1]), body)
    return body


async def get_settings(link: UsbLink, auth: DeviceAuth) -> dict:
    """GET /settings: the display's saved settings, plus read-only facts (version, model, Wi-Fi name)."""
    return json.loads(await request(link, auth, "GET", "/settings"))


async def save_settings(link: UsbLink, auth: DeviceAuth, settings: dict) -> dict:
    """POST /settings: the full settings object, as GET returned it, with the read-only facts left out."""
    body = {key: value for key, value in settings.items() if key not in ("version", "wifi_ssid", "model")}
    return json.loads(await request(link, auth, "POST", "/settings", json.dumps(body, separators=(",", ":")).encode()))


async def post_art(link: UsbLink, auth: DeviceAuth, art_id: int, size: int, pixels: bytes) -> None:
    """POST /art: the album cover as `size` x `size` RGB565, little-endian (MusicContract.Rgb565)."""
    await request(link, auth, "POST", "/art", pixels, "application/octet-stream",
                  {"X-ClawPal-Art-Id": str(art_id), "X-ClawPal-Art-Size": str(size)})


async def post_printer_camera(link: UsbLink, auth: DeviceAuth, printer_id: int, jpeg: bytes) -> None:
    """POST /printer-camera: one printer's latest camera still, a small baseline JPEG."""
    await request(link, auth, "POST", "/printer-camera", jpeg, "image/jpeg", {"X-ClawPal-Printer-Id": str(printer_id)})
