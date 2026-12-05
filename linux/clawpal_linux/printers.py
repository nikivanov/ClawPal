"""The Printer app's PC side, for Bambu Lab printers: each printer's own MQTT server on the local
network, read-only. A port of the Bambu parts of companion/PrinterMqtt.cs, PrinterContract.cs,
PrinterClients.cs and PrinterDiscovery.cs; docs/PRINTERS.md describes the design.

ClawPal never controls a printer. The only MQTT PUBLISH this module can build is Bambu's full-status
request on a printer's own request topic (`publish_packet` refuses anything else), sent once per
connection. Everything else is CONNECT, SUBSCRIBE to the report topic, PINGREQ and DISCONNECT.

The printer's certificate is self-signed, so it is pinned: the first connection keeps its SHA-256 with
that printer, and a later connection that shows a different one stops before the access code is sent.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import json
import logging
import re
import secrets
import socket
import ssl
import time
from dataclasses import dataclass, field
from pathlib import Path

from .protocol import limit_text

log = logging.getLogger(__name__)

PORT = 8883
USER = "bblp"
# The standard full-status request Bambu's own apps send. Its only effect is a full report.
PUSH_ALL = b'{"pushing":{"sequence_id":"0","command":"pushall"}}'
MAX_PRINTERS = 4
MAX_REPORT = 512 * 1024
KEEP_ALIVE_S, SILENCE_S = 30, 90
RETRY_S, MAX_RETRY_S, REFUSED_S, BUSY_S = 5, 60, 300, 30
STATES = ("offline", "idle", "preparing", "printing", "paused", "finished", "failed")
ACTIVE = ("preparing", "printing", "paused")
CANCELLED = 0x0300400C  # "the task was canceled": someone stopped the print on purpose


def report_topic(serial: str) -> str:
    return f"device/{serial}/report"


def request_topic(serial: str) -> str:
    return f"device/{serial}/request"


def valid_serial(serial: str | None) -> bool:
    return isinstance(serial, str) and 8 <= len(serial) <= 32 and serial.isascii() and serial.isalnum()


def valid_access_code(code: str | None) -> bool:
    return isinstance(code, str) and len(code) == 8 and code.isascii() and code.isalnum()


def valid_host(host: str | None) -> bool:
    """An IPv4 address or host name, nothing else (no scheme, port, path or user)."""
    return (isinstance(host, str) and 0 < len(host) <= 253 and
            re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", host) is not None)


# ---- MQTT 3.1.1: only the packets a read-only subscriber needs ----

CONNECT, CONNACK, PUBLISH, SUBSCRIBE, PINGREQ, DISCONNECT = 0x10, 0x20, 0x30, 0x82, 0xC0, 0xE0


class ReadOnlyViolation(Exception):
    pass


def _length(n: int) -> bytes:
    out = bytearray()
    while True:
        digit, n = n % 128, n // 128
        out.append(digit | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _string(value: str) -> bytes:
    data = value.encode()
    if len(data) > 0xFFFF:
        raise ValueError("MQTT string too long")
    return len(data).to_bytes(2, "big") + data


def _packet(header: int, body: bytes) -> bytes:
    return bytes([header]) + _length(len(body)) + body


def connect_packet(client_id: str, user: str, password: str, keep_alive: int) -> bytes:
    body = _string("MQTT") + bytes([4, 0b1100_0010]) + keep_alive.to_bytes(2, "big")  # 3.1.1; user, password, clean
    return _packet(CONNECT, body + _string(client_id) + _string(user) + _string(password))


def subscribe_packet(packet_id: int, topic: str) -> bytes:
    return _packet(SUBSCRIBE, packet_id.to_bytes(2, "big") + _string(topic) + b"\x00")  # QoS 0


def publish_packet(topic: str, payload: bytes) -> bytes:
    """The only way to build a PUBLISH: the full-status request on a printer's request topic, nothing else."""
    serial = topic[len("device/"):-len("/request")] if topic.startswith("device/") and topic.endswith("/request") else ""
    if not valid_serial(serial) or payload != PUSH_ALL:
        raise ReadOnlyViolation(f"ClawPal only asks printers for their status; refused to publish to {topic}")
    return _packet(PUBLISH, _string(topic) + payload)  # QoS 0: no packet id


PING = bytes([PINGREQ, 0])
BYE = bytes([DISCONNECT, 0])


async def read_packet(reader: asyncio.StreamReader, limit: int) -> tuple[int, bytes]:
    header = (await reader.readexactly(1))[0]
    length, shift = 0, 0
    while True:
        byte = (await reader.readexactly(1))[0]
        length |= (byte & 0x7F) << shift
        if not byte & 0x80:
            break
        shift += 7
        if shift > 21:
            raise ConnectionError("malformed MQTT length")
    if length > limit:
        raise ConnectionError("MQTT packet too large")
    return header, await reader.readexactly(length)


def parse_publish(header: int, body: bytes) -> tuple[str, bytes]:
    if len(body) < 2:
        raise ConnectionError("short MQTT publish")
    size = int.from_bytes(body[:2], "big")
    offset = 2 + size + (2 if (header >> 1) & 3 else 0)
    if offset > len(body):
        raise ConnectionError("short MQTT publish")
    return body[2:2 + size].decode("utf-8", "replace"), body[offset:]


# ---- Reports to status ----

def merge(state: dict, patch: dict) -> None:
    """P1 and A1 printers send only what changed, X1 and H2 everything; both end in one state."""
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(state.get(key), dict):
            merge(state[key], value)
        else:
            state[key] = value


def merge_report(state: dict, payload: bytes) -> bool:
    """Takes a report into the state; False for anything that isn't a JSON object."""
    if not payload or len(payload) > MAX_REPORT:
        return False
    try:
        report = json.loads(payload)
    except ValueError:
        return False
    if not isinstance(report, dict):
        return False
    if isinstance(report.get("print"), dict):
        merge(state.setdefault("print", {}), report["print"])
    return True


def _number(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value == value and abs(value) != float("inf"):
        return round(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _real(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        value = float(value)
    elif isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    else:
        return None
    return value if value == value and abs(value) != float("inf") else None


def error_code(error: int) -> str:
    return f"{(error >> 16) & 0xFFFF:04X}_{error & 0xFFFF:04X}"


def hms_code(attr: int, code: int) -> str:
    return f"{(attr >> 16) & 0xFFFF:04X}_{attr & 0xFFFF:04X}_{(code >> 16) & 0xFFFF:04X}_{code & 0xFFFF:04X}"


@dataclass(frozen=True)
class PrintStatus:
    state: str
    reason: str = ""
    progress: int = 0
    remaining_s: int = 0
    layer: int = 0
    layers: int = 0
    file: str = ""
    nozzle: float | None = None
    nozzle_target: float | None = None
    bed: float | None = None
    bed_target: float | None = None
    error: str = ""


OFFLINE = PrintStatus("offline")


def from_bambu(state: dict) -> PrintStatus:
    """What a printer's merged reports say (PrinterContract.FromBambu)."""
    p = state.get("print")
    if not isinstance(p, dict):
        return PrintStatus("idle")
    gcode = str(p.get("gcode_state") or "").upper()
    status = {"RUNNING": "printing", "PREPARE": "preparing", "SLICING": "preparing", "INIT": "preparing",
              "PAUSE": "paused", "FINISH": "finished", "FAILED": "failed"}.get(gcode, "idle")
    error = _number(p.get("print_error")) or 0
    code = error_code(error) if error else ""
    serious = False
    for entry in p.get("hms") if isinstance(p.get("hms"), list) else []:
        attr = _number(entry.get("attr")) if isinstance(entry, dict) else None
        value = _number(entry.get("code")) if isinstance(entry, dict) else None
        if not attr and not value:
            continue
        if 1 <= ((value or 0) >> 16) & 0xFFFF <= 3:  # HMS level 1-3 of 4 is worth a look
            serious = True
            code = code or hms_code(attr or 0, value or 0)
            break
    reason = ""
    if status in ("paused", "failed"):
        reason = ("user" if error == CANCELLED else "filament" if error and (error & 0xFFFF) == 0x8011 else
                  "error" if error or serious else "user" if status == "paused" else "")
    if reason == "user" and error == CANCELLED:
        code = ""
    file = str(p.get("subtask_name") or "")
    if not file:
        name = str(p.get("gcode_file") or "").replace("\\", "/").split("/")[-1]
        file = name.rsplit(".", 1)[0] if "." in name else name
    nozzle, nozzle_target = _real(p.get("nozzle_temper")), _real(p.get("nozzle_target_temper"))
    # H2 printers with two nozzles pack each extruder's temperature as (target << 16) | current.
    extruder = (p.get("device") or {}).get("extruder") if isinstance(p.get("device"), dict) else None
    if nozzle is None and isinstance(extruder, dict) and isinstance(extruder.get("info"), list) and extruder["info"]:
        active = ((_number(extruder.get("state")) or 0) >> 4) & 0xF
        info = next((e for e in extruder["info"] if isinstance(e, dict) and _number(e.get("id")) == active), extruder["info"][0])
        packed = _number(info.get("temp")) if isinstance(info, dict) else None
        if packed is not None:
            nozzle, nozzle_target = float(packed & 0xFFFF), float((packed >> 16) & 0xFFFF)
    working = status in ACTIVE or status in ("finished", "failed")
    return PrintStatus(
        status, reason,
        100 if status == "finished" else min(max(_number(p.get("mc_percent")) or 0, 0), 100) if working else 0,
        max(_number(p.get("mc_remaining_time")) or 0, 0) * 60 if status in ACTIVE else 0,
        max(_number(p.get("layer_num")) or 0, 0) if working else 0,
        max(_number(p.get("total_layer_num")) or 0, 0) if working else 0,
        file if working else "", nozzle, nozzle_target, _real(p.get("bed_temper")), _real(p.get("bed_target_temper")),
        code if status in ("paused", "failed") else "")


def _temperature(value: float | None, low: float, high: float) -> float | None:
    return round(value, 1) if value is not None and low <= value <= high else None


def item(printer_id: int, name: str, status: PrintStatus) -> dict:
    """One printer for telemetry, every value within what the display accepts (PrinterContract.Item)."""
    label, file, error = limit_text(name, 31), limit_text(status.file, 63), limit_text(status.error, 31)
    out = {"id": min(max(printer_id, 1), 255), "name": label or "Printer",
           "state": status.state if status.state in STATES else "idle"}
    if status.reason in ("filament", "error", "user"):
        out["reason"] = status.reason
    numbers = {"progress": min(max(status.progress, 0), 100), "remaining_s": min(max(status.remaining_s, 0), 2592000),
               "layer": min(max(status.layer, 0), 1_000_000), "layers": min(max(status.layers, 0), 1_000_000)}
    out |= {key: value for key, value in numbers.items() if value}
    if file:
        out["file"] = file
    temperatures = {"nozzle": _temperature(status.nozzle, -50, 600), "nozzle_target": _temperature(status.nozzle_target, -50, 600),
                    "bed": _temperature(status.bed, -50, 300), "bed_target": _temperature(status.bed_target, -50, 300)}
    out |= {key: value for key, value in temperatures.items() if value is not None}
    if error:
        out["error"] = error
    return out


def telemetry(alerts: bool, printers: list[tuple[int, str, PrintStatus]]) -> dict:
    """The `printer` object: at most four printers, busiest first."""
    rank = {"printing": 0, "paused": 0, "preparing": 0, "failed": 1, "finished": 1, "idle": 2}
    items = sorted((item(*p) for p in printers), key=lambda i: (rank.get(i["state"], 3), i["id"]))
    return {"alerts": alerts, "printers": items[:MAX_PRINTERS]}


# ---- One printer's connection ----

@dataclass
class PrinterConfig:
    id: int
    name: str
    host: str
    serial: str
    access_code: str
    pin: str | None = None


class CertificateChanged(ConnectionError):
    pass


class Refused(ConnectionError):
    pass


class Busy(ConnectionError):
    pass


async def open_tls(host: str, port: int = PORT) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    # The printer's certificate is self-signed: no chain to verify, so it is pinned instead (BambuWorker).
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return await asyncio.wait_for(asyncio.open_connection(host, port, ssl=context, limit=MAX_REPORT + 1024), 10)


@dataclass
class BambuWorker:
    config: PrinterConfig
    on_pin: object = None   # called with a newly learned pin, to save it
    opener: object = open_tls
    status: PrintStatus = OFFLINE
    link: str = "connecting"  # connecting, online, unreachable, refused, certificate, busy
    _state: dict = field(default_factory=dict)

    async def run(self) -> None:
        wait, logged = RETRY_S, None
        while True:
            try:
                await self._session()
                delay, wait = RETRY_S, RETRY_S
            except asyncio.CancelledError:
                raise
            except Refused:
                self.status, self.link, delay = OFFLINE, "refused", REFUSED_S
            except CertificateChanged:
                self.status, self.link, delay = OFFLINE, "certificate", REFUSED_S
            except Busy:
                self.status, self.link, delay = OFFLINE, "busy", BUSY_S
            except (OSError, ConnectionError, asyncio.TimeoutError, asyncio.IncompleteReadError, ssl.SSLError) as error:
                self.status, self.link, delay = OFFLINE, "unreachable", wait
                wait = min(wait * 2, MAX_RETRY_S)
                if logged != "unreachable":
                    log.info("Printer %s unreachable: %s; logged again only when it answers", self.config.name, type(error).__name__)
            if self.link != logged and self.link in ("refused", "certificate", "busy"):
                log.warning("Printer %s: %s", self.config.name, {
                    "refused": "the access code was refused", "certificate": "its certificate changed; not connecting "
                    "(remove the printer and add it again if you trust the change)",
                    "busy": "no free connection on the printer"}[self.link])
            logged = self.link
            await asyncio.sleep(delay)

    async def _session(self) -> None:
        config = self.config
        self.link = "connecting"
        reader, writer = await self.opener(config.host)
        greeted = False
        try:
            certificate = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
            seen = hashlib.sha256(certificate).hexdigest() if certificate else ""
            # Checked before anything is sent, so a different printer never gets the access code.
            if not seen or (config.pin and seen != config.pin):
                raise CertificateChanged()
            writer.write(connect_packet(f"clawpal-{secrets.token_hex(4)}", USER, config.access_code, KEEP_ALIVE_S * 2))
            greeted = True
            await writer.drain()
            header, body = await asyncio.wait_for(read_packet(reader, 64), 10)
            if header & 0xF0 != CONNACK or len(body) < 2:
                raise ConnectionError("the printer didn't accept the MQTT connection")
            if body[1] in (4, 5):
                raise Refused()
            if body[1] == 3:
                raise Busy()
            if body[1]:
                raise ConnectionError(f"the printer refused the connection ({body[1]})")
            if not config.pin:
                config.pin = seen
                if callable(self.on_pin):
                    self.on_pin(config.id, seen)
            writer.write(subscribe_packet(1, report_topic(config.serial)))
            # A fresh connection asks once for everything; then the printer sends changes by itself.
            writer.write(publish_packet(request_topic(config.serial), PUSH_ALL))
            await writer.drain()
            if self.link != "online":
                log.info("Printer %s connected", config.name)
            self.link = "online"
            self._state = {}
            last_ping = time.monotonic()
            while True:
                try:
                    header, body = await asyncio.wait_for(read_packet(reader, MAX_REPORT), KEEP_ALIVE_S)
                except asyncio.TimeoutError:
                    header = None
                now = time.monotonic()
                if now - last_ping >= KEEP_ALIVE_S:
                    writer.write(PING)
                    await writer.drain()
                    last_ping = now
                if header is None:
                    # Nothing for a whole keep-alive; a second quiet stretch means the printer is gone.
                    header, body = await asyncio.wait_for(read_packet(reader, MAX_REPORT), SILENCE_S - KEEP_ALIVE_S)
                if header & 0xF0 != PUBLISH:
                    continue
                topic, payload = parse_publish(header, body)
                if topic == report_topic(config.serial) and merge_report(self._state, payload):
                    self.status = from_bambu(self._state)
        finally:
            try:
                if greeted:
                    writer.write(BYE)
                writer.close()
            except (OSError, RuntimeError):
                pass


class Printers:
    """One worker per saved printer; `sample()` gives the `printer` object, or None with no printer saved.
    Printers added or removed with `clawpal-linux printer` are picked up within a few seconds. Printers
    stay connected while no display is (their state is ready when one comes); cameras grab only while
    `watching`."""

    def __init__(self, load, save_pin, camera: bool = True) -> None:
        self._load, self._save_pin, self._camera = load, save_pin, camera
        self._workers: dict[int, tuple[BambuWorker, asyncio.Task, tuple]] = {}
        self._cameras: dict[int, tuple[Camera, asyncio.Task]] = {}
        self._alerts = True
        self._checked = 0.0
        self.watching = False

    def close(self) -> None:
        for _, task, _ in self._workers.values():
            task.cancel()
        for _, task in self._cameras.values():
            task.cancel()
        self._workers.clear()
        self._cameras.clear()

    def stills(self) -> list[tuple[int, int, bytes]]:
        """(printer id, still number, JPEG) for each printer with a camera still."""
        return [(printer_id, camera.seq, camera.still) for printer_id, (camera, _) in self._cameras.items() if camera.still]

    def _reconcile(self) -> None:
        self._alerts, configs = self._load()
        wanted = {c.id: c for c in configs}
        for printer_id in list(self._workers):
            worker, task, key = self._workers[printer_id]
            config = wanted.get(printer_id)
            if config is None or (config.name, config.host, config.serial, config.access_code) != key:
                task.cancel()
                del self._workers[printer_id]
                if printer_id in self._cameras:
                    self._cameras.pop(printer_id)[1].cancel()
        for config in configs:
            if config.id not in self._workers:
                worker = BambuWorker(config, on_pin=self._save_pin)
                key = (config.name, config.host, config.serial, config.access_code)
                self._workers[config.id] = (worker, asyncio.create_task(worker.run()), key)
                if self._camera:
                    camera = Camera(worker, wanted=lambda: self.watching)
                    self._cameras[config.id] = (camera, asyncio.create_task(camera.run()))

    def sample(self) -> dict | None:
        if time.monotonic() - self._checked >= 5:
            self._checked = time.monotonic()
            self._reconcile()
        if not self._workers:
            return None
        return telemetry(self._alerts, [(w.config.id, w.config.name, w.status) for w, _, _ in self._workers.values()])


# ---- Finding printers ----

SSDP_PORT = 2021
SSDP_TARGET = "urn:bambulab-com:device:3dprinter:1"
MODELS = {"BL-P001": "X1 Carbon", "BL-P002": "X1", "C13": "X1E", "C11": "P1P", "C12": "P1S", "N2S": "A1",
          "N1": "A1 mini", "O1D": "H2D"}


def is_lan(address: str) -> bool:
    try:
        parts = [int(p) for p in address.split(".")]
    except ValueError:
        return False
    return len(parts) == 4 and (parts[0] == 10 or (parts[0] == 172 and 16 <= parts[1] <= 31) or
                                parts[:2] == [192, 168] or parts[:2] == [169, 254])


def parse_ssdp(message: str, sender: str) -> dict | None:
    """A Bambu printer's announcement (or M-SEARCH reply): its address, serial, name and model."""
    headers = {}
    for line in message.replace("\r", "").split("\n")[1:]:
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    if SSDP_TARGET not in (headers.get("nt"), headers.get("st")) or not valid_serial(headers.get("usn")):
        return None
    # The announced address has to be the sender's own, on the local network.
    if headers.get("location", sender) != sender or not is_lan(sender):
        return None
    model = MODELS.get(headers.get("devmodel.bambu.com", ""), headers.get("devmodel.bambu.com", ""))
    name = limit_text(headers.get("devname.bambu.com", ""), 31)
    return {"host": sender, "serial": headers["usn"], "name": name or (f"Bambu {model}" if model else "Bambu Lab"), "model": model}


def find(seconds: float = 6.0) -> list[dict]:
    """Listens for Bambu printers' announcements, asking once with an SSDP M-SEARCH."""
    found: dict[str, dict] = {}
    sockets = []
    try:
        listen = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        listen.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listen.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            listen.bind(("", SSDP_PORT))
            sockets.append(listen)
        except OSError:
            listen.close()
        search = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        search.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        search.bind(("", 0))
        sockets.append(search)
        question = (f"M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1990\r\nMAN: \"ssdp:discover\"\r\nMX: 3\r\n"
                    f"ST: {SSDP_TARGET}\r\n\r\n").encode()
        for target in (("255.255.255.255", SSDP_PORT), ("239.255.255.250", 1990)):
            try:
                search.sendto(question, target)
            except OSError:
                pass
        end = time.monotonic() + seconds
        import select
        while (left := end - time.monotonic()) > 0:
            ready, _, _ = select.select(sockets, [], [], left)
            for sock in ready:
                data, (address, _) = sock.recvfrom(4096)
                printer = parse_ssdp(data.decode("utf-8", "replace"), address)
                if printer:
                    found.setdefault(printer["serial"], printer)
    finally:
        for sock in sockets:
            sock.close()
    return sorted(found.values(), key=lambda p: p["name"])


# ---- The camera: one still every few seconds while a printer is online, idle or printing (as Bambu Handy's liveview) ----

CAMERA_PORT = 322
# The screen's height at the camera's 14:9 (Bambu's 1680 x 1080): shown whole when the display's camera
# thumbnail is tapped, and shrunk by the display for the thumbnail (buddy_printer_camera.c).
CAMERA_SIZE = (746, 480)
# What the display takes (BUDDY_PRINTER_CAMERA_MAX_BYTES), with room to spare.
CAMERA_MAX_BYTES = 90 * 1024
CAMERA_EVERY_S = 10
# After a failed grab (LAN Only Liveview off, the camera busy with other viewers): wait longer each time.
CAMERA_RETRY_S = (30, 60, 300)
# Frames to wait for a key frame, so a still is never a half-drawn picture.
CAMERA_MAX_FRAMES = 90


def check_camera_certificate(host: str, pin: str, port: int = CAMERA_PORT) -> None:
    """The camera shows the printer's own certificate, pinned by the MQTT connection; anything else gets
    nothing, so the access code only ever goes to that printer."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, port), timeout=10) as raw, context.wrap_socket(raw) as tls:
        certificate = tls.getpeercert(binary_form=True)
    if not certificate or hashlib.sha256(certificate).hexdigest() != pin:
        raise CertificateChanged()


def still_jpeg(image, size: tuple[int, int] = CAMERA_SIZE) -> bytes:
    """The display's still: the picture filling `size`, cropped in the middle, as a baseline JPEG
    (what the display's decoder reads)."""
    import io
    from PIL import Image, ImageOps
    fitted = ImageOps.fit(image.convert("RGB"), size, Image.Resampling.LANCZOS)
    # A busy picture compresses less: lower the quality until it fits what the display takes.
    for quality in (80, 70, 60, 50, 40):
        out = io.BytesIO()
        fitted.save(out, "JPEG", quality=quality, progressive=False, optimize=False)
        if out.tell() <= CAMERA_MAX_BYTES:
            break
    return out.getvalue()


def grab_still(host: str, access_code: str, pin: str) -> bytes:
    """One frame of the printer's LAN liveview (RTSP over TLS on port 322; the printer's LAN Only
    Liveview setting must be on), as the display's still. Blocking: run it in a thread."""
    import av
    check_camera_certificate(host, pin)
    url = f"rtsps://{USER}:{access_code}@{host}:{CAMERA_PORT}/streaming/live/1"
    # The certificate was checked just above; ffmpeg can't pin, so it doesn't verify it again.
    options = {"rtsp_transport": "tcp", "tls_verify": "0", "timeout": "10000000"}
    picture = None
    with av.open(url, options=options, timeout=(10, 10)) as container:
        stream = container.streams.video[0]
        # One frame every few seconds needs no parallel decoding. ffmpeg would otherwise start a
        # thread per CPU core for each grab, and a decoder still running when its stream closes
        # never stops them (they piled up, with their frames, in the host).
        stream.codec_context.thread_count = 1
        frames = container.decode(stream)
        for count, frame in enumerate(frames):
            if frame.key_frame or count >= CAMERA_MAX_FRAMES:
                # The conversion to RGB too: ffmpeg's scaler starts a thread per core unless told
                # otherwise, and those threads outlived the grab in the host (15 more every 10 s).
                picture = frame.reformat(format="rgb24", threads=1).to_image()
                break
        frames.close()  # done decoding before the stream closes
    if picture is None:
        raise ConnectionError("the camera sent no picture")
    return still_jpeg(picture)


# Grabs take 3-5 seconds; they get one thread of their own, so the event loop's shared pool (which the
# USB link writes with) doesn't grow a thread for each one.
_GRABBER = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="camera")


class Camera:
    """Keeps the latest still of one printer while it is online and `wanted()` (a display is connected
    to show it). `seq` grows with each new still."""

    def __init__(self, worker: BambuWorker, grab=grab_still, wanted=lambda: True) -> None:
        self.worker, self._grab, self._wanted = worker, grab, wanted
        self.still: bytes | None = None
        self.seq = 0

    async def run(self) -> None:
        failures, logged = 0, False
        while True:
            config, status = self.worker.config, self.worker.status
            if not (self.worker.link == "online" and status.state != "offline" and config.pin):
                failures = 0
                await asyncio.sleep(2)
                continue
            if not self._wanted():
                # Nobody to show it to: no grabbing (half the host's CPU), and no old still for the next
                # display to take for a new one.
                self.still = None
                await asyncio.sleep(2)
                continue
            started = time.monotonic()
            try:
                grab = asyncio.get_running_loop().run_in_executor(_GRABBER, self._grab, config.host, config.access_code, config.pin)
                still = await asyncio.wait_for(grab, 40)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # an unreachable or busy camera, a closed port, a broken frame
                failures += 1
                if not logged:
                    # The stream's address holds the access code; it never reaches the log.
                    reason = str(error).replace(config.access_code, "<code>") or type(error).__name__
                    log.info("Printer %s camera unavailable (is LAN Only Liveview on?): %s", config.name, reason)
                    logged = True
                await asyncio.sleep(CAMERA_RETRY_S[min(failures, len(CAMERA_RETRY_S)) - 1])
                continue
            if logged:
                log.info("Printer %s camera back", config.name)
            failures, logged = 0, False
            self.still, self.seq = still, self.seq + 1
            await asyncio.sleep(max(0.0, CAMERA_EVERY_S - (time.monotonic() - started)))
