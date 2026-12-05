import asyncio
import json
import shutil
import ssl
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from clawpal_linux import config, printers
from clawpal_linux.printers import (PUSH_ALL, BambuWorker, PrinterConfig, ReadOnlyViolation, from_bambu, item,
                                    merge_report, parse_ssdp, publish_packet, telemetry)

SERIAL = "01P00A123456789"


class ReadOnlyTests(unittest.TestCase):
    def test_only_the_status_request_can_be_published(self):
        packet = publish_packet(f"device/{SERIAL}/request", PUSH_ALL)
        self.assertEqual(packet[0], 0x30)
        for topic, payload in [(f"device/{SERIAL}/request", b'{"print":{"command":"stop"}}'),
                               (f"device/{SERIAL}/request", b'{"print":{"command":"pause","sequence_id":"0"}}'),
                               (f"device/{SERIAL}/report", PUSH_ALL), ("device/x/request", PUSH_ALL),
                               (f"device/{SERIAL}/request/extra", PUSH_ALL)]:
            with self.assertRaises(ReadOnlyViolation):
                publish_packet(topic, payload)

    def test_nothing_else_in_the_module_publishes(self):
        source = Path(printers.__file__).read_text()
        # Every PUBLISH header byte use goes through publish_packet.
        self.assertEqual(source.count("_packet(PUBLISH"), 1)


class ReportTests(unittest.TestCase):
    def status(self, *reports):
        state = {}
        for report in reports:
            self.assertTrue(merge_report(state, json.dumps(report).encode()))
        return from_bambu(state)

    def test_printing_with_partial_updates(self):
        s = self.status({"print": {"gcode_state": "RUNNING", "mc_percent": 41, "mc_remaining_time": 103, "layer_num": 118,
                                   "total_layer_num": 284, "subtask_name": "Desk organizer", "nozzle_temper": 219.6,
                                   "nozzle_target_temper": 220, "bed_temper": 55, "bed_target_temper": 55}},
                        {"print": {"mc_percent": 42}})  # a P1 sends only what changed
        self.assertEqual((s.state, s.progress, s.remaining_s, s.layer, s.layers, s.file, s.nozzle),
                         ("printing", 42, 6180, 118, 284, "Desk organizer", 219.6))

    def test_why_it_stopped(self):
        runout = self.status({"print": {"gcode_state": "PAUSE", "print_error": 0x07008011}})
        self.assertEqual((runout.state, runout.reason, runout.error), ("paused", "filament", "0700_8011"))
        cancelled = self.status({"print": {"gcode_state": "FAILED", "print_error": 0x0300400C}})
        self.assertEqual((cancelled.reason, cancelled.error), ("user", ""))
        by_hand = self.status({"print": {"gcode_state": "PAUSE"}})
        self.assertEqual(by_hand.reason, "user")
        hms = self.status({"print": {"gcode_state": "PAUSE", "hms": [{"attr": 0x07002000, "code": 0x00020001}]}})
        self.assertEqual((hms.reason, hms.error), ("error", "0700_2000_0002_0001"))
        self.assertEqual(self.status({"print": {"gcode_state": "FINISH", "mc_percent": 99}}).progress, 100)
        self.assertEqual(self.status({"print": {"gcode_state": "IDLE", "mc_percent": 55}}).progress, 0)

    def test_h2_packs_each_nozzle(self):
        s = self.status({"print": {"gcode_state": "RUNNING", "device": {"extruder": {"state": 0x10, "info": [
            {"id": 0, "temp": (200 << 16) | 180}, {"id": 1, "temp": (250 << 16) | 245}]}}}})
        self.assertEqual((s.nozzle, s.nozzle_target), (245.0, 250.0))

    def test_odd_reports_are_ignored(self):
        state = {}
        self.assertFalse(merge_report(state, b"not json"))
        self.assertFalse(merge_report(state, b"[1,2]"))
        self.assertTrue(merge_report(state, b'{"info":{}}'))
        self.assertEqual(from_bambu(state).state, "idle")

    def test_telemetry_is_bounded_and_busiest_first(self):
        idle = printers.PrintStatus("idle")
        busy = printers.PrintStatus("printing", progress=150, nozzle=9999.0, file="x" * 100)
        out = telemetry(True, [(1, "Bambu A1", idle), (2, "Bambu P1S", busy), (3, "C", idle), (4, "D", idle), (5, "E", idle)])
        self.assertEqual([p["id"] for p in out["printers"]], [2, 1, 3, 4])
        first = out["printers"][0]
        self.assertEqual((first["progress"], "nozzle" in first, len(first["file"])), (100, False, 63))
        self.assertEqual(item(1, "", idle), {"id": 1, "name": "Printer", "state": "idle"})


class FindTests(unittest.TestCase):
    def test_announcements(self):
        notify = ("NOTIFY * HTTP/1.1\r\nHOST: 239.255.255.250:1990\r\nNT: urn:bambulab-com:device:3dprinter:1\r\n"
                  f"USN: {SERIAL}\r\nLocation: 192.168.1.50\r\nDevModel.bambu.com: C12\r\nDevName.bambu.com: Workshop\r\n\r\n")
        self.assertEqual(parse_ssdp(notify, "192.168.1.50"),
                         {"host": "192.168.1.50", "serial": SERIAL, "name": "Workshop", "model": "P1S"})
        self.assertIsNone(parse_ssdp(notify, "192.168.1.66"))   # announcing someone else's address
        self.assertIsNone(parse_ssdp(notify.replace("192.168.1.50", "8.8.8.8"), "8.8.8.8"))  # not local
        self.assertIsNone(parse_ssdp(notify.replace("bambulab-com", "other"), "192.168.1.50"))


class ConfigTests(unittest.TestCase):
    def test_saved_printers_and_pins(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "linux.json"
            path.write_text(json.dumps({"token": "ab" * 32}))
            config.save_printers([PrinterConfig(1, "P1S", "192.168.1.50", SERIAL, "12345678")], path)
            config.save_printer_pin(1, "aa" * 32, path)
            config.save_printer_pin(1, "bb" * 32, path)  # a pin is learned once, never replaced
            alerts, saved = config.load_printers(path)
            self.assertEqual((alerts, saved[0].pin, json.loads(path.read_text())["token"]), (True, "aa" * 32, "ab" * 32))
            config.save_value("printer_alerts", False, path)
            self.assertFalse(config.load_printers(path)[0])


class CameraTests(unittest.IsolatedAsyncioTestCase):
    def test_still_is_a_baseline_jpeg_of_the_slot(self):
        from PIL import Image
        jpeg = printers.still_jpeg(Image.new("RGB", (1680, 1080), (90, 120, 30)))
        self.assertTrue(jpeg.startswith(b"\xff\xd8") and b"\xff\xc0" in jpeg and b"\xff\xc2" not in jpeg)  # SOF0, not progressive
        with Image.open(__import__("io").BytesIO(jpeg)) as image:
            self.assertEqual(image.size, printers.CAMERA_SIZE)
        self.assertLessEqual(len(jpeg), printers.CAMERA_MAX_BYTES)
        # Even noise, the hardest picture to compress, fits what the display takes.
        noise = Image.effect_noise((1680, 1080), 100).convert("RGB")
        self.assertLessEqual(len(printers.still_jpeg(noise)), printers.CAMERA_MAX_BYTES)

    async def test_grabs_only_while_printing_and_survives_failures(self):
        config = PrinterConfig(1, "P1S", "192.168.1.50", SERIAL, "12345678", "aa" * 32)
        worker = BambuWorker(config)
        calls = []

        def grab(host, code, pin):
            calls.append(host)
            if len(calls) == 1:
                raise OSError(f"rtsps://bblp:{code}@{host}:322 refused")  # the code must not be logged
            return b"jpeg%d" % len(calls)

        camera = printers.Camera(worker, grab)
        with unittest.mock.patch.object(printers, "CAMERA_EVERY_S", 0.05), \
                unittest.mock.patch.object(printers, "CAMERA_RETRY_S", (0.05,)), \
                self.assertLogs("clawpal_linux.printers", "INFO") as logs:
            task = asyncio.create_task(camera.run())
            await asyncio.sleep(0.2)
            self.assertEqual(calls, [])  # not connected to the printer yet: nothing to watch
            worker.link, worker.status = "online", printers.PrintStatus("idle")
            for _ in range(40):
                if camera.seq >= 2:
                    break
                await asyncio.sleep(0.05)
            task.cancel()
        self.assertGreaterEqual(camera.seq, 2)
        self.assertTrue(camera.still.startswith(b"jpeg"))
        self.assertTrue(all("12345678" not in line for line in logs.output))

    async def test_no_grabs_without_a_display(self):
        # The host may run for hours with the display unplugged: the camera waits, and drops its last
        # still so the next display doesn't take an old one for new.
        config = PrinterConfig(1, "P1S", "192.168.1.50", SERIAL, "12345678", "aa" * 32)
        worker = BambuWorker(config)
        worker.link, worker.status = "online", printers.PrintStatus("idle")
        calls, watching = [], [False]
        camera = printers.Camera(worker, lambda *args: calls.append(1) or b"jpeg", wanted=lambda: watching[0])
        camera.still = b"old"
        with unittest.mock.patch.object(printers, "CAMERA_EVERY_S", 0.05):
            task = asyncio.create_task(camera.run())
            await asyncio.sleep(0.2)
            self.assertEqual((calls, camera.still), ([], None))
            watching[0] = True
            for _ in range(40):
                if camera.seq:
                    break
                await asyncio.sleep(0.05)
            task.cancel()
        self.assertEqual(camera.still, b"jpeg")

    def test_printers_watch_only_while_told(self):
        group = printers.Printers(lambda: (True, []), lambda *args: None)
        self.assertFalse(group.watching)


@unittest.skipUnless(shutil.which("openssl"), "needs openssl for the fake printer's certificate")
class FakePrinterTests(unittest.IsolatedAsyncioTestCase):
    """The worker against a fake Bambu printer: a TLS server speaking just enough MQTT."""

    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        key, cert = Path(self.folder.name) / "key.pem", Path(self.folder.name) / "cert.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert,
                        "-days", "1", "-subj", "/CN=fake-printer"], check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self.received, self.code = [], "12345678"
        self.server = await asyncio.start_server(self.printer, "127.0.0.1", 0, ssl=context)
        self.port = self.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        self.folder.cleanup()

    async def printer(self, reader, writer):
        try:
            header, body = await printers.read_packet(reader, 4096)
            self.received.append((header, body))
            password = body.rsplit(b"\x00\x08", 1)[-1].decode()
            writer.write(bytes([0x20, 2, 0, 0 if password == self.code else 5]))
            await writer.drain()
            while True:
                header, body = await printers.read_packet(reader, 4096)
                self.received.append((header, body))
                if header & 0xF0 == 0x30:  # the status request: answer with a report
                    payload = json.dumps({"print": {"gcode_state": "RUNNING", "mc_percent": 7}}).encode()
                    topic = f"device/{SERIAL}/report".encode()
                    body = len(topic).to_bytes(2, "big") + topic + payload
                    writer.write(bytes([0x30]) + printers._length(len(body)) + body)
                    await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass

    def worker(self, code="12345678", pin=None):
        pins = []
        opener = lambda host: printers.open_tls(host, self.port)
        config = PrinterConfig(1, "Fake P1S", "127.0.0.1", SERIAL, code, pin)
        return BambuWorker(config, on_pin=lambda i, p: pins.append(p), opener=opener), pins

    async def test_connects_reads_and_pins(self):
        worker, pins = self.worker()
        task = asyncio.create_task(worker.run())
        for _ in range(100):
            if worker.status.state == "printing":
                break
            await asyncio.sleep(0.05)
        task.cancel()
        self.assertEqual((worker.status.state, worker.status.progress, worker.link), ("printing", 7, "online"))
        self.assertEqual(len(pins), 1)
        kinds = [header & 0xF0 for header, _ in self.received]
        self.assertEqual(kinds[:3], [0x10, 0x80, 0x30])  # CONNECT, SUBSCRIBE, the one PUBLISH
        published = [body for header, body in self.received if header & 0xF0 == 0x30]
        self.assertEqual(published, [len(f"device/{SERIAL}/request").to_bytes(2, "big") + f"device/{SERIAL}/request".encode() + PUSH_ALL])

    async def test_a_different_certificate_gets_nothing(self):
        worker, _ = self.worker(pin="00" * 32)
        with self.assertRaises(printers.CertificateChanged):
            await worker._session()
        await asyncio.sleep(0.1)
        self.assertEqual(self.received, [])  # not even the CONNECT, so never the access code

    async def test_a_refused_code(self):
        worker, pins = self.worker(code="87654321")
        with self.assertRaises(printers.Refused):
            await worker._session()
        self.assertEqual(pins, [])  # nothing is pinned until the printer accepts us


if __name__ == "__main__":
    unittest.main()
