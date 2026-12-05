"""The display's USB port as a transport; the PC side of firmware/main/network/buddy_usb_link.c.

Each channel is a TCP connection to the display's own HTTP server, which the display opens over its
loopback interface; `open_channel` returns one end of a socketpair bridged to it, so ordinary socket
code (the websockets library, http.client) runs over USB unchanged. `datagram` carries discovery.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import os
import socket

import serial
from serial.tools import list_ports

from .frame import CLOSE, CREDIT, DATA, DGRAM, MAX_PAYLOAD, OPEN, OPENED, RESET, WINDOW, Decoder, Frame, encode

log = logging.getLogger(__name__)
ESPRESSIF_VID = 0x303A
OPEN_TIMEOUT_S = 3


# A display with bytes outstanding that counts none back for this long has stopped reading.
CREDIT_TIMEOUT_S = 10


class LinkClosed(ConnectionError):
    pass


def find_display_port() -> str | None:
    """The first USB serial port of an ESP32-S3's built-in USB (Espressif's vendor ID)."""
    for port in sorted(list_ports.comports(), key=lambda p: p.device):
        if port.vid == ESPRESSIF_VID:
            return port.device
    return None


class _Channel:
    def __init__(self, loop: asyncio.AbstractEventLoop, chan: int) -> None:
        self.chan = chan
        self.opened: asyncio.Future[int] = loop.create_future()
        self.inbound: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.sock: socket.socket | None = None
        self.tasks: list[asyncio.Task] = []


class UsbLink:
    def __init__(self, port: str) -> None:
        self.port = port
        self._serial: serial.Serial | None = None
        self._channels: dict[int, _Channel] = {}
        self._next_chan = 0
        self._datagram: asyncio.Future[bytes] | None = None
        self._decoder = Decoder()
        # Flow control: bytes written that the display hasn't counted back yet. Its USB driver drops
        # whatever arrives while its receive buffer is full, so writing waits while WINDOW are out.
        # A display that never sends CREDIT (older firmware) is written to without waiting.
        self._in_flight = 0
        self._counted = False
        self._credit: asyncio.Event | None = None

    async def __aenter__(self) -> "UsbLink":
        self._loop = asyncio.get_running_loop()
        self.closed: asyncio.Future[BaseException] = self._loop.create_future()
        # pyserial's defaults leave DTR and RTS asserted, as the kernel set them. Lowering DTR while RTS
        # is up resets the display, and toggling both enters its download mode (that is how esptool works).
        self._serial = serial.Serial(self.port, timeout=0)
        self._fd = self._serial.fileno()
        self._tx: asyncio.Queue[bytes] = asyncio.Queue()
        # Writes can block while the display catches up; one thread of their own does them in order,
        # rather than the event loop's shared pool growing a thread per waiting write.
        self._write_thread = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="usb-write")
        self._credit = asyncio.Event()
        self._writer = asyncio.create_task(self._write_loop())
        self._loop.add_reader(self._fd, self._on_readable)
        self._send(RESET, 0)
        log.info("USB link open on %s", self.port)
        return self

    async def __aexit__(self, *exc_info) -> None:
        self._fail(LinkClosed("link closed"))
        self._writer.cancel()
        self._write_thread.shutdown(wait=False, cancel_futures=True)

    # -- sending -------------------------------------------------------------------------------
    def _send(self, frame_type: int, chan: int, payload: bytes = b"") -> None:
        if not self.closed.done():
            self._tx.put_nowait(encode(frame_type, chan, payload))

    async def _write_loop(self) -> None:
        while True:
            data = await self._tx.get()
            while self._counted and self._in_flight + len(data) > WINDOW:
                self._credit.clear()
                try:
                    await asyncio.wait_for(self._credit.wait(), CREDIT_TIMEOUT_S)
                except asyncio.TimeoutError:
                    self._fail(LinkClosed("the display stopped reading the USB port"))
                    return
            self._in_flight += len(data)
            try:
                await self._loop.run_in_executor(self._write_thread, self._serial.write, data)
            except (OSError, serial.SerialException) as error:
                self._fail(error)
                return

    # -- receiving -----------------------------------------------------------------------------
    def _on_readable(self) -> None:
        try:
            data = os.read(self._fd, 4096)
        except OSError as error:
            self._fail(error)
            return
        if not data:
            self._fail(LinkClosed("the USB port went away"))
            return
        for frame in self._decoder.feed(data):
            self._dispatch(frame)

    def _dispatch(self, frame: Frame) -> None:
        channel = self._channels.get(frame.chan)
        if frame.type == CREDIT and len(frame.payload) == 2:
            if not self._counted:
                log.debug("Display counts what it reads: writing at most %d bytes ahead", WINDOW)
            self._counted = True
            self._in_flight = max(0, self._in_flight - int.from_bytes(frame.payload, "little"))
            self._credit.set()
        elif frame.type == RESET:
            log.info("Display reset the link")
            # It restarted: whatever it hadn't read is gone with its buffer.
            self._in_flight = 0
            self._credit.set()
            for chan in list(self._channels):
                self._remote_closed(chan)
        elif frame.type == OPENED and channel and not channel.opened.done():
            channel.opened.set_result(frame.payload[0] if frame.payload else 1)
        elif frame.type == DATA and channel:
            channel.inbound.put_nowait(frame.payload)
        elif frame.type == CLOSE:
            self._remote_closed(frame.chan)
        elif frame.type == DGRAM and self._datagram and not self._datagram.done() and len(frame.payload) >= 2:
            self._datagram.set_result(frame.payload[2:])

    def _remote_closed(self, chan: int) -> None:
        channel = self._channels.get(chan)
        if not channel:
            return
        if not channel.opened.done():
            channel.opened.set_result(1)
        channel.inbound.put_nowait(None)

    def _fail(self, error: BaseException) -> None:
        if self.closed.done():
            return
        log.info("USB link closed: %s", error)
        self.closed.set_result(error)
        self._loop.remove_reader(self._fd)
        for chan in list(self._channels):
            self._remote_closed(chan)
        if self._datagram and not self._datagram.done():
            self._datagram.set_exception(LinkClosed(str(error)))
        try:
            self._serial.close()
        except (OSError, serial.SerialException):
            pass

    # -- channels ------------------------------------------------------------------------------
    def _allocate(self) -> int:
        for _ in range(256):
            chan, self._next_chan = self._next_chan, (self._next_chan + 1) % 256
            if chan not in self._channels:
                return chan
        raise ConnectionError("no free USB link channel")

    async def open_channel(self, port: int) -> socket.socket:
        """A connected socket to TCP `port` on the display. Close it to close the channel."""
        if self.closed.done():
            raise LinkClosed(str(self.closed.result()))
        channel = _Channel(self._loop, self._allocate())
        self._channels[channel.chan] = channel
        self._send(OPEN, channel.chan, port.to_bytes(2, "little"))
        try:
            status = await asyncio.wait_for(channel.opened, OPEN_TIMEOUT_S)
        except asyncio.TimeoutError:
            self._channels.pop(channel.chan, None)
            self._send(CLOSE, channel.chan)
            raise ConnectionError("the display didn't answer the channel request") from None
        if status != 0:
            self._channels.pop(channel.chan, None)
            raise ConnectionRefusedError(f"the display refused a channel to port {port}")
        ours, theirs = socket.socketpair()
        ours.setblocking(False)
        channel.sock = ours
        channel.tasks = [asyncio.create_task(self._to_display(channel)), asyncio.create_task(self._from_display(channel))]
        return theirs

    async def _to_display(self, channel: _Channel) -> None:
        """Bytes written to the socket go to the display as DATA; its closing sends CLOSE."""
        try:
            while data := await self._loop.sock_recv(channel.sock, MAX_PAYLOAD):
                self._send(DATA, channel.chan, data)
        except OSError:
            pass
        self._send(CLOSE, channel.chan)
        channel.inbound.put_nowait(None)
        await asyncio.gather(channel.tasks[1], return_exceptions=True)
        channel.sock.close()
        if self._channels.get(channel.chan) is channel:
            del self._channels[channel.chan]

    async def _from_display(self, channel: _Channel) -> None:
        """The display's DATA goes into the socket; its CLOSE ends the stream for the reader."""
        try:
            while (data := await channel.inbound.get()) is not None:
                await self._loop.sock_sendall(channel.sock, data)
            channel.sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    # -- datagrams -----------------------------------------------------------------------------
    async def datagram(self, port: int, payload: bytes, timeout: float = 2.0) -> bytes:
        """Sends one UDP datagram to `port` on the display and returns its reply."""
        if self.closed.done():
            raise LinkClosed(str(self.closed.result()))
        self._datagram = self._loop.create_future()
        self._send(DGRAM, 0, port.to_bytes(2, "little") + payload)
        return await asyncio.wait_for(self._datagram, timeout)
