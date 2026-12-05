"""The companion protocol, ported from companion/Protocol.cs (the parts this host uses so far).

Discovery: the PC sends "BUDDYOS_DISCOVER_V1 <nonce>" to UDP 42170 and the display answers with a
signed `buddy.hello` that carries the challenge for later requests. Telemetry: one `pc.stats` JSON
text frame a second over the WebSocket at /monitor on TCP 42171, each acknowledged with `buddy.ack`.
Over USB these ports are reached through the link (usb_link.py); the bytes are unchanged.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import unicodedata
from dataclasses import dataclass

DISCOVERY_PORT = 42170
MONITOR_PORT = 42171
# The display's limit for a pc.stats frame without the Claude section (Connection.cs).
MAX_STATS_BYTES = 4096
# Claude Code's object may take a frame up to this (docs/PROTOCOL.md).
MAX_STATS_BYTES_WITH_CLAUDE = 6144
# Names fill a 96-byte buffer on the display, which rejects the whole frame when one doesn't fit.
MAX_NAME_BYTES = 95

_HEX = re.compile(r"[0-9a-f]+")


def is_lower_hex(value: object, length: int) -> bool:
    return isinstance(value, str) and len(value) == length and _HEX.fullmatch(value) is not None


def new_nonce() -> str:
    return secrets.token_hex(16)


def discovery_request(nonce: str) -> bytes:
    return b"BUDDYOS_DISCOVER_V1 " + nonce.encode("ascii")


def hello_proof(token: str, nonce: str, device_id: str, challenge: str) -> str:
    message = f"{nonce}|{device_id}|{MONITOR_PORT}|{challenge}"
    return hmac.new(token.encode(), message.encode(), hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class Endpoint:
    device_id: str
    challenge: str


def validate_hello(payload: bytes, token: str, nonce: str, expected_id: str = "") -> Endpoint | None:
    """A protocol 2 hello that proves the display holds our token, or None.

    Protocol.ValidateHello also requires a LAN sender address; over USB there is none, and the
    link only reaches this one display, so that check has no equivalent here."""
    if len(payload) > 1024:
        return None
    try:
        hello = json.loads(payload)
        device_id, proof, challenge = hello["id"], hello["proof"], hello["challenge"]
        if (hello["type"] != "buddy.hello" or hello["v"] != 2 or hello["port"] != MONITOR_PORT
                or hello["nonce"] != nonce or not is_lower_hex(device_id, 12) or not is_lower_hex(challenge, 32)
                or not is_lower_hex(proof, 64) or (expected_id and device_id != expected_id)):
            return None
    except (ValueError, KeyError, TypeError):
        return None
    if not hmac.compare_digest(proof, hello_proof(token, nonce, device_id, challenge)):
        return None
    return Endpoint(device_id, challenge)


def parse_acknowledgement(payload: str | bytes) -> int | None:
    if len(payload) > 4096:
        return None
    try:
        message = json.loads(payload)
        sequence = message["seq"]
        if message["type"] != "buddy.ack" or message["v"] != 1 or not isinstance(sequence, int) or sequence < 0:
            return None
        return sequence
    except (ValueError, KeyError, TypeError):
        return None


@dataclass(frozen=True)
class Control:
    id: int
    action: str
    value: int | None


def parse_control(payload: str | bytes) -> Control | None:
    """A `buddy.control` frame from the display (a tap): at most 512 bytes, a positive id, an action and
    maybe an integer value (docs/PROTOCOL.md, "Display to PC")."""
    if len(payload) > 512:
        return None
    try:
        message = json.loads(payload)
        command_id, action, value = message["id"], message["action"], message.get("value")
        if (message["type"] != "buddy.control" or message["v"] != 1 or not isinstance(command_id, int) or command_id <= 0
                or isinstance(command_id, bool) or not isinstance(action, str) or not 0 < len(action) <= 32
                or (value is not None and (not isinstance(value, int) or isinstance(value, bool)))):
            return None
        return Control(command_id, action, value)
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def limit_text(text: str | None, max_utf8_bytes: int = MAX_NAME_BYTES) -> str:
    """MusicContract.LimitText: control characters become spaces, then whole characters up to the byte limit."""
    result, used = [], 0
    for char in text or "":
        if unicodedata.category(char) == "Cc" or char in "\u2028\u2029":
            char = " "
        size = len(char.encode("utf-8"))
        if used + size > max_utf8_bytes:
            break
        result.append(char)
        used += size
    return "".join(result)


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


@dataclass(frozen=True)
class CpuStats:
    usage: float | None
    temperature: float | None
    name: str


@dataclass(frozen=True)
class GpuStats:
    usage: float | None
    temperature: float | None
    vram_used_mb: float | None
    vram_total_mb: float | None
    name: str


@dataclass(frozen=True)
class MemoryStats:
    used_mb: float
    total_mb: float
    usage: float


@dataclass(frozen=True)
class NetworkStats:
    rx_bps: float
    tx_bps: float


def pc_stats(seq: int, hostname: str, timestamp_ms: int, uptime_s: int, cpu: CpuStats, gpu: GpuStats,
             memory: MemoryStats, network: NetworkStats) -> dict:
    """A `pc.stats` message as Protocol.PcStats serializes it (snake_case, nulls for unknown readings).

    Sections this host doesn't offer yet (music, Claude, Codex...) are left out, which the display
    reads as "this PC doesn't offer that app". Apps don't open by themselves."""
    return {
        "type": "pc.stats", "v": 1, "seq": seq, "hostname": limit_text(hostname), "timestamp": timestamp_ms,
        "cpu": {"usage": _round(cpu.usage), "temperature": _round(cpu.temperature), "name": limit_text(cpu.name)},
        "gpu": {"usage": _round(gpu.usage), "temperature": _round(gpu.temperature), "vram_used_mb": _round(gpu.vram_used_mb),
                "vram_total_mb": _round(gpu.vram_total_mb), "name": limit_text(gpu.name)},
        "memory": {"used_mb": _round(memory.used_mb), "total_mb": _round(memory.total_mb), "usage": _round(memory.usage)},
        "network": {"rx_bps": _round(network.rx_bps), "tx_bps": _round(network.tx_bps)},
        "uptime_s": uptime_s,
        "auto_open_apps": False,
    }


def encode_stats(stats: dict) -> str:
    text = json.dumps(stats, ensure_ascii=False, separators=(",", ":"))
    if len(text.encode("utf-8")) > (MAX_STATS_BYTES_WITH_CLAUDE if "claude" in stats else MAX_STATS_BYTES):
        raise ValueError("pc.stats exceeds the display's message limit")
    return text
