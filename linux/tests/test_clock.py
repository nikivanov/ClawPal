import asyncio
import json
import socket
import tempfile
import unittest
from pathlib import Path

from clawpal_linux import display_http
from clawpal_linux.clock import host_timezone, posix_tz_from_tzif, uses_24_hour

ZONEINFO = Path("/usr/share/zoneinfo")


class TimeZoneTests(unittest.TestCase):
    @unittest.skipUnless((ZONEINFO / "Europe/Warsaw").is_file(), "needs tzdata")
    def test_zone_files_give_posix_rules(self):
        self.assertEqual(host_timezone("Europe/Warsaw"), "CET-1CEST,M3.5.0,M10.5.0/3")
        self.assertEqual(host_timezone(":America/New_York"), "EST5EDT,M3.2.0,M11.1.0")
        self.assertEqual(host_timezone(str(ZONEINFO / "Etc/UTC")), "UTC0")

    def test_localtime_when_tz_is_unset(self):
        with tempfile.TemporaryDirectory() as folder:
            localtime = Path(folder) / "localtime"
            localtime.write_bytes(b"TZif2" + bytes(39) + b"\nJST-9\n")
            self.assertEqual(host_timezone("", localtime=localtime), "JST-9")
            self.assertIsNone(host_timezone("", localtime=Path(folder) / "missing"))

    def test_posix_strings_pass_through_and_unknown_names_do_not(self):
        self.assertEqual(host_timezone("CET-1CEST,M3.5.0,M10.5.0/3"), "CET-1CEST,M3.5.0,M10.5.0/3")
        self.assertIsNone(host_timezone("Not/AZone"))

    def test_footer(self):
        self.assertEqual(posix_tz_from_tzif(b"TZif3....\n<+0545>-5:45\n"), "<+0545>-5:45")
        self.assertIsNone(posix_tz_from_tzif(b"TZif\0....\nUTC0\n"))  # version 1 has no footer
        self.assertIsNone(posix_tz_from_tzif(b"TZif2....\n\n"))  # no rule
        self.assertIsNone(posix_tz_from_tzif(b"TZif2....\nbad zone!\n"))


class TimeFormatTests(unittest.TestCase):
    def test_locale_formats(self):
        self.assertFalse(uses_24_hour("%r"))  # en_US
        self.assertFalse(uses_24_hour("%I:%M:%S %p"))
        self.assertFalse(uses_24_hour("%l:%M:%S %p"))
        self.assertTrue(uses_24_hour("%T"))  # en_GB, pl_PL, de_DE
        self.assertTrue(uses_24_hour("%H:%M:%S"))
        self.assertTrue(uses_24_hour("%OH:%OM:%OS"))
        self.assertIsNone(uses_24_hour(""))


class FakeLink:
    """Hands out socket pairs; `serve` plays the display's side of each channel."""

    def __init__(self, serve):
        self.serve = serve
        self.tasks = []
        self.requests = asyncio.Lock()

    async def open_channel(self, port):
        ours, theirs = socket.socketpair()
        self.tasks.append(asyncio.create_task(self.serve(*await asyncio.open_connection(sock=ours))))
        return theirs


class DisplayHttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_settings_round_trip(self):
        saved = {"schema": 14, "timezone": "UTC0", "use_24h": True, "city": "Weather",
                 "version": "0.9.1", "model": "Waveshare", "wifi_ssid": ""}
        seen = []

        async def serve(reader, writer):
            head = (await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
            method, path, _ = head[0].split(" ")
            headers = {k.lower(): v for k, _, v in (line.partition(": ") for line in head[1:] if line)}
            body = await reader.readexactly(int(headers.get("content-length", "0")))
            # Over USB nothing is signed (docs/PROTOCOL.md).
            self.assertNotIn("authorization", headers)
            self.assertNotIn("x-clawpal-body-sha256", headers)
            seen.append((method, path, json.loads(body) if body else None))
            reply = json.dumps(saved if method == "GET" else {"saved": True}).encode()
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n%s" % (len(reply), reply))
            await writer.drain()
            writer.close()

        link = FakeLink(serve)
        settings = await display_http.get_settings(link)
        await display_http.save_settings(link, settings | {"timezone": "CET-1CEST,M3.5.0,M10.5.0/3"})
        self.assertEqual([(m, p) for m, p, _ in seen], [("GET", "/settings"), ("POST", "/settings")])
        posted = seen[1][2]
        self.assertEqual(posted["timezone"], "CET-1CEST,M3.5.0,M10.5.0/3")
        self.assertNotIn("version", posted)
        self.assertNotIn("model", posted)

    async def test_refusal_raises(self):
        async def serve(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 7\r\n\r\ninvalid")
            await writer.drain()
            writer.close()

        with self.assertRaises(display_http.DisplayError) as caught:
            await display_http.get_settings(FakeLink(serve))
        self.assertEqual(caught.exception.status, 400)


if __name__ == "__main__":
    unittest.main()
