"""The USB link's frames; the PC side of firmware/main/network/buddy_usb_frame.h, which has the details.

One frame is  type u8 | chan u8 | payload | CRC-16/CCITT-FALSE u16 little-endian,  COBS-encoded and
followed by a 0x00 delimiter. Bytes that don't form a valid frame (the chip's boot text, a frame cut
short) are dropped at the next delimiter.
"""
from __future__ import annotations

from typing import NamedTuple

RESET, OPEN, OPENED, DATA, CLOSE = 1, 2, 3, 4, 5
# 6 was DGRAM, which carried discovery; over USB there is none, and the type is refused.
# Display to PC: encoded bytes it has read since its last CREDIT (u16 LE). Its USB driver drops what
# arrives while the receive buffer is full, so at most WINDOW bytes may be unaccounted for.
CREDIT = 7
TYPES = frozenset((RESET, OPEN, OPENED, DATA, CLOSE, CREDIT))
WINDOW = 6144
MAX_PAYLOAD = 1024
_MAX_RAW = 2 + MAX_PAYLOAD + 2
_MAX_ENCODED = _MAX_RAW + _MAX_RAW // 254 + 2


class Frame(NamedTuple):
    type: int
    chan: int
    payload: bytes


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def encode(frame_type: int, chan: int, payload: bytes = b"") -> bytes:
    if frame_type not in TYPES or not 0 <= chan <= 255 or len(payload) > MAX_PAYLOAD:
        raise ValueError("not a valid USB link frame")
    raw = bytes((frame_type, chan)) + payload
    raw += crc16(raw).to_bytes(2, "little")
    out = bytearray(b"\x00")
    code_at, code = 0, 1
    for byte in raw:
        if byte == 0:
            out[code_at] = code
            code_at, code = len(out), 1
            out.append(0)
        else:
            out.append(byte)
            code += 1
            if code == 0xFF:
                out[code_at] = code
                code_at, code = len(out), 1
                out.append(0)
    out[code_at] = code
    out.append(0)
    return bytes(out)


def _decode(encoded: bytes) -> Frame | None:
    raw = bytearray()
    i = 0
    while i < len(encoded):
        code = encoded[i]
        i += 1
        if code == 0 or i + code - 1 > len(encoded):
            return None
        raw += encoded[i:i + code - 1]
        i += code - 1
        if code != 0xFF and i < len(encoded):
            raw.append(0)
    if len(raw) < 4 or raw[0] not in TYPES or len(raw) > _MAX_RAW:
        return None
    if int.from_bytes(raw[-2:], "little") != crc16(bytes(raw[:-2])):
        return None
    return Frame(raw[0], raw[1], bytes(raw[2:-2]))


class Decoder:
    """Turns a byte stream into frames, skipping anything that isn't one."""

    def __init__(self) -> None:
        self._pending = bytearray()
        self._overflow = False

    def feed(self, data: bytes) -> list[Frame]:
        frames = []
        for byte in data:
            if byte:
                if len(self._pending) < _MAX_ENCODED:
                    self._pending.append(byte)
                else:
                    self._overflow = True
                continue
            if self._pending and not self._overflow:
                frame = _decode(bytes(self._pending))
                if frame:
                    frames.append(frame)
            self._pending.clear()
            self._overflow = False
        return frames
