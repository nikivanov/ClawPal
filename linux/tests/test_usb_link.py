"""The USB link against a fake display on a pseudo-terminal: channels, data both ways, close and refusal,
and a display reset."""
import asyncio
import os
import unittest

from clawpal_linux import frame
from clawpal_linux.usb_link import UsbLink


class FakeDisplay:
    """Answers like buddy_usb_link.c: OPENED for port 42171, echoes DATA in upper case."""

    def __init__(self, master: int) -> None:
        self.master = master
        self.decoder = frame.Decoder()
        self.frames = []
        self.refuse = False
        self.read_bytes = 0  # encoded bytes taken from the port, as buddy_usb_link.c counts them
        self.echo = True
        asyncio.get_running_loop().add_reader(master, self._on_read)

    def send(self, frame_type, chan, payload=b""):
        os.write(self.master, frame.encode(frame_type, chan, payload))

    def _on_read(self):
        data = os.read(self.master, 4096)
        self.read_bytes += len(data)
        for f in self.decoder.feed(data):
            self.frames.append(f)
            if f.type == frame.OPEN:
                ok = int.from_bytes(f.payload, "little") == 42171 and not self.refuse
                self.send(frame.OPENED, f.chan, bytes([0 if ok else 1]))
            elif f.type == frame.DATA and self.echo:
                self.send(frame.DATA, f.chan, f.payload.upper())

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
            await asyncio.sleep(0.1)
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

    async def test_writes_wait_for_the_display_to_count_them(self):
        async with UsbLink(os.ttyname(self.slave)) as link:
            sock = await link.open_channel(42171)
            await asyncio.sleep(0.1)
            # Older firmware sends no CREDIT: nothing waits.
            self.display.echo = False
            sock.sendall(b"x" * 8000)
            await asyncio.sleep(0.3)
            self.assertGreater(self.display.read_bytes, 8000)
            # Once the display counts, no more than the window may be outstanding.
            self.display.send(frame.CREDIT, 0, self.display.read_bytes.to_bytes(2, "little"))
            await asyncio.sleep(0.1)
            counted = self.display.read_bytes
            sock.sendall(b"y" * 20000)
            await asyncio.sleep(0.3)
            self.assertLessEqual(self.display.read_bytes - counted, frame.WINDOW)
            self.assertGreater(self.display.read_bytes - counted, frame.WINDOW - 1100)
            # Counting them back lets the rest through.
            for _ in range(20):
                self.display.send(frame.CREDIT, 0, (self.display.read_bytes - counted).to_bytes(2, "little"))
                counted = self.display.read_bytes
                await asyncio.sleep(0.05)
            self.assertGreater(self.display.read_bytes, 28000)
            sock.close()

    async def test_an_answer_before_the_body_ends_reaches_the_reader(self):
        # The display's server can answer (a 401, say) and close without reading a 70 KB body; the
        # reader gets that answer, the writer isn't left waiting, and the rest stays on the PC.
        self.display.echo = False
        async with UsbLink(os.ttyname(self.slave)) as link:
            sock = await link.open_channel(42171)
            chan = next(f.chan for f in self.display.frames if f.type == frame.OPEN)
            self.display.send(frame.DATA, chan, b"HTTP/1.1 401 Unauthorized\r\n\r\n")
            self.display.send(frame.CLOSE, chan)
            reader, writer = await asyncio.open_connection(sock=sock)
            self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"HTTP/1.1 401 Unauthorized\r\n\r\n")
            writer.write(b"x" * 70000)
            await asyncio.wait_for(writer.drain(), 2)
            writer.close()
            await asyncio.sleep(0.2)
            self.assertFalse([f for f in self.display.frames if f.type == frame.DATA and f.chan == chan],
                             "nothing more is sent on a channel the display closed")

    async def test_a_second_host_cannot_share_the_port(self):
        # The service and a host started by hand (or in the dev container) would mix their frames.
        async with UsbLink(os.ttyname(self.slave)):
            with self.assertRaises(OSError):
                async with UsbLink(os.ttyname(self.slave)):
                    pass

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
