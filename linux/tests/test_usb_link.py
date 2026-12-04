"""The USB link against a fake display on a pseudo-terminal: channels, data both ways, close and refusal,
datagrams, and a display reset."""
import asyncio
import os
import unittest

from clawpal_linux import frame
from clawpal_linux.usb_link import UsbLink


class FakeDisplay:
    """Answers like buddy_usb_link.c: OPENED for port 42171, echoes DATA in upper case, answers datagrams."""

    def __init__(self, master: int) -> None:
        self.master = master
        self.decoder = frame.Decoder()
        self.frames = []
        self.refuse = False
        asyncio.get_running_loop().add_reader(master, self._on_read)

    def send(self, frame_type, chan, payload=b""):
        os.write(self.master, frame.encode(frame_type, chan, payload))

    def _on_read(self):
        for f in self.decoder.feed(os.read(self.master, 4096)):
            self.frames.append(f)
            if f.type == frame.OPEN:
                ok = int.from_bytes(f.payload, "little") == 42171 and not self.refuse
                self.send(frame.OPENED, f.chan, bytes([0 if ok else 1]))
            elif f.type == frame.DATA:
                self.send(frame.DATA, f.chan, f.payload.upper())
            elif f.type == frame.DGRAM:
                self.send(frame.DGRAM, 0, f.payload[:2] + b"pong:" + f.payload[2:])

    def close(self):
        asyncio.get_running_loop().remove_reader(self.master)


class UsbLinkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.master, self.slave = os.openpty()
        self.display = FakeDisplay(self.master)

    async def asyncTearDown(self):
        self.display.close()
        os.close(self.master)
        os.close(self.slave)

    async def test_link(self):
        async with UsbLink(os.ttyname(self.slave)) as link:
            reply = await link.datagram(42170, b"ping")
            self.assertEqual(reply, b"pong:ping")
            self.assertEqual(self.display.frames[0].type, frame.RESET, "the link starts with RESET")

            sock = await link.open_channel(42171)
            reader, writer = await asyncio.open_connection(sock=sock)
            writer.write(b"hello" * 300)  # more than one frame's payload
            await writer.drain()
            self.assertEqual(await asyncio.wait_for(reader.readexactly(1500), 2), b"HELLO" * 300)

            # The display closing the channel ends the stream for the reader.
            chan = next(f.chan for f in self.display.frames if f.type == frame.OPEN)
            self.display.send(frame.CLOSE, chan)
            self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")
            writer.close()

            # Closing on the PC side tells the display.
            sock = await link.open_channel(42171)
            sock.close()
            await asyncio.sleep(0.2)
            self.assertTrue(any(f.type == frame.CLOSE for f in self.display.frames))

            self.display.refuse = True
            with self.assertRaises(ConnectionRefusedError):
                await link.open_channel(42171)

    async def test_display_reset_ends_open_channels(self):
        async with UsbLink(os.ttyname(self.slave)) as link:
            sock = await link.open_channel(42171)
            reader, writer = await asyncio.open_connection(sock=sock)
            self.display.send(frame.RESET, 0)
            self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")
            writer.close()
            self.assertFalse(link.closed.done(), "a display reset ends channels, not the link")


if __name__ == "__main__":
    unittest.main()
