"""USB link framing. The byte vectors are the same as tests/firmware_host/test_usb_frame.c, so the
Python and firmware sides must agree on the wire."""
import random
import unittest

from clawpal_linux import frame

RESET_VECTOR = bytes([0x02, 0x01, 0x03, 0x3E, 0x2E, 0x00])
OPEN_VECTOR = bytes([0x07, 0x02, 0x03, 0xBB, 0xA4, 0x61, 0x07, 0x00])
DATA_VECTOR = bytes([0x03, 0x04, 0x01, 0x02, 0x61, 0x03, 0xA5, 0xD6, 0x00])


class FrameTests(unittest.TestCase):
    def test_crc_check_value(self):
        self.assertEqual(frame.crc16(b"123456789"), 0x29B1)

    def test_shared_vectors(self):
        self.assertEqual(frame.encode(frame.RESET, 0), RESET_VECTOR)
        self.assertEqual(frame.encode(frame.OPEN, 3, (42171).to_bytes(2, "little")), OPEN_VECTOR)
        self.assertEqual(frame.encode(frame.DATA, 1, b"\x00a\x00"), DATA_VECTOR)
        self.assertEqual(frame.Decoder().feed(DATA_VECTOR), [frame.Frame(frame.DATA, 1, b"\x00a\x00")])

    def test_every_length_round_trips(self):
        decoder = frame.Decoder()
        for length in range(frame.MAX_PAYLOAD + 1):
            payload = bytes(0 if (i * 7 + length) % 5 == 0 else (0xFF if i % 3 else i % 256) for i in range(length))
            encoded = frame.encode(frame.DATA, length % 256, payload)
            self.assertNotIn(0, encoded[:-1])
            self.assertEqual(encoded[-1], 0)
            self.assertEqual(decoder.feed(encoded), [frame.Frame(frame.DATA, length % 256, payload)])

    def test_boot_text_and_partial_frames_are_skipped(self):
        decoder = frame.Decoder()
        hello = frame.encode(frame.DATA, 2, b"hello")
        stream = b"ESP-ROM:esp32s3-20210327\r\nrst:0x15\r\n\x00" + hello[3:] + hello + hello
        self.assertEqual(decoder.feed(stream), [frame.Frame(frame.DATA, 2, b"hello")] * 2)

    def test_corruption_is_dropped(self):
        encoded = bytearray(frame.encode(frame.DATA, 2, b"hello"))
        encoded[2] ^= 0x10
        self.assertEqual(frame.Decoder().feed(bytes(encoded)), [])

    def test_bytes_arriving_one_at_a_time(self):
        decoder = frame.Decoder()
        frames = [f for byte in OPEN_VECTOR + RESET_VECTOR for f in decoder.feed(bytes([byte]))]
        self.assertEqual([f.type for f in frames], [frame.OPEN, frame.RESET])

    def test_refuses_invalid_frames(self):
        with self.assertRaises(ValueError):
            frame.encode(frame.DATA, 0, b"x" * (frame.MAX_PAYLOAD + 1))
        with self.assertRaises(ValueError):
            frame.encode(9, 0)
        with self.assertRaises(ValueError):
            frame.encode(6, 0)  # the retired DGRAM

    def test_endless_frame_recovers(self):
        decoder = frame.Decoder()
        self.assertEqual(decoder.feed(b"A" * 5000 + b"\x00"), [])
        self.assertEqual(len(decoder.feed(RESET_VECTOR)), 1)

    def test_random_bytes(self):
        rng = random.Random(1)
        decoder = frame.Decoder()
        for _ in range(200):
            for f in decoder.feed(bytes(rng.choice((0, rng.randrange(256))) for _ in range(500))):
                self.assertTrue(f.type in frame.TYPES and len(f.payload) <= frame.MAX_PAYLOAD)


if __name__ == "__main__":
    unittest.main()
