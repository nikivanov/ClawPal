"""Auth and protocol messages. The first vectors are the firmware's own (tests/firmware_host/test_auth.c),
which buddy_auth_verify() accepts there; the rest were computed independently with openssl."""
import json
import unittest

from clawpal_linux import auth, protocol

FIRMWARE_TOKEN = "a" * 64
CHALLENGE = "0123456789abcdef0123456789abcdef"
OPENSSL_TOKEN = "ab" * 32


class AuthTests(unittest.TestCase):
    def test_firmware_vectors(self):
        signer = auth.DeviceAuth(FIRMWARE_TOKEN, CHALLENGE)
        self.assertEqual(signer.authorization("GET", "/settings"),
                         f"ClawPal-HMAC c={CHALLENGE},n=1,s=7572b295b456924266bca3396a16c3008767057b3535fbe493523fc42a88a11c")
        body = auth.body_hash(b'{"action":"wifi"}')
        self.assertEqual(body, "82e9ccc751483310ef92e697844b03dcdb459ea5ebeb57bbfd0264b7a3450482")
        self.assertEqual(auth.signature(FIRMWARE_TOKEN, "POST", "/confirm", CHALLENGE, 7, body),
                         "d9da15113a88771cdffded553fb8a99c00f3136e092280bc26c062351d8dd04c")
        self.assertEqual(protocol.hello_proof(FIRMWARE_TOKEN, "fedcba9876543210fedcba9876543210", "001122334455", CHALLENGE),
                         "d6c75188c12b1d1a23ef825dd6941504cab7c94a30df0dce5eaf47918743709a")

    def test_openssl_vectors_and_counter(self):
        signer = auth.DeviceAuth(OPENSSL_TOKEN, CHALLENGE)
        self.assertTrue(signer.authorization("GET", "/monitor").endswith(
            ",n=1,s=06809589c71e48bbd293a564629fd324ac77c602a326c810486e2048088d9455"))
        self.assertTrue(signer.authorization("POST", "/settings", auth.body_hash(b"hello")).endswith(
            ",n=2,s=798fd40b4802c2e75a16807c1c12f7427d60e0f61ccc265bf404184bb0e52728"))
        self.assertEqual(auth.body_hash(b""), auth.EMPTY_BODY_HASH)


class HelloTests(unittest.TestCase):
    NONCE = "00112233445566778899aabbccddeeff"
    ID = "a1b2c3d4e5f6"
    PROOF = "35e18452facc86e9d2b198a9a67416608a917b31c29ddda883c8bca72aad9749"

    def hello(self, **changes):
        message = {"type": "buddy.hello", "v": 2, "id": self.ID, "name": "ClawPal", "port": 42171,
                   "nonce": self.NONCE, "challenge": CHALLENGE, "proof": self.PROOF}
        message.update(changes)
        return json.dumps(message).encode()

    def test_valid_hello(self):
        self.assertEqual(protocol.hello_proof(OPENSSL_TOKEN, self.NONCE, self.ID, CHALLENGE), self.PROOF)
        self.assertEqual(protocol.validate_hello(self.hello(), OPENSSL_TOKEN, self.NONCE), protocol.Endpoint(self.ID, CHALLENGE))

    def test_rejected_hellos(self):
        for changes in ({"proof": "0" * 64}, {"nonce": "f" * 32}, {"v": 1}, {"port": 80}, {"id": "XYZ"}, {"type": "x"}):
            self.assertIsNone(protocol.validate_hello(self.hello(**changes), OPENSSL_TOKEN, self.NONCE), changes)
        self.assertIsNone(protocol.validate_hello(self.hello(), "cd" * 32, self.NONCE), "another PC's token")
        self.assertIsNone(protocol.validate_hello(b"not json", OPENSSL_TOKEN, self.NONCE))
        self.assertIsNone(protocol.validate_hello(self.hello(), OPENSSL_TOKEN, self.NONCE, expected_id="000000000000"))

    def test_discovery_request_has_the_firmwares_length(self):
        # buddy_network.c's discovery_task: the prefix and exactly 32 hex characters.
        nonce = protocol.new_nonce()
        self.assertEqual(protocol.discovery_request(nonce), b"BUDDYOS_DISCOVER_V1 " + nonce.encode())
        self.assertTrue(protocol.is_lower_hex(nonce, 32))


class MessageTests(unittest.TestCase):
    def test_acknowledgement(self):
        self.assertEqual(protocol.parse_acknowledgement('{"type":"buddy.ack","v":1,"seq":42}'), 42)
        for bad in ('{"type":"buddy.ack","v":2,"seq":1}', '{"type":"x","v":1,"seq":1}', '{"type":"buddy.ack","v":1,"seq":-1}',
                    '{"type":"buddy.ack","v":1,"seq":"1"}', "nope", "{}"):
            self.assertIsNone(protocol.parse_acknowledgement(bad), bad)

    def test_limit_text(self):
        self.assertEqual(protocol.limit_text("a\tb\u2028c"), "a b c")
        self.assertEqual(protocol.limit_text("ż" * 60), "ż" * 47)  # two bytes each, whole characters only
        self.assertEqual(protocol.limit_text(None), "")

    def test_pc_stats_shape(self):
        stats = protocol.pc_stats(
            7, "desk", 1796256000000, 3600,
            protocol.CpuStats(12.345, None, "Intel(R) Core(TM) i7-12800HX"),
            protocol.GpuStats(None, None, None, None, "GPU unavailable"),
            protocol.MemoryStats(1000.04, 32000, 3.1), protocol.NetworkStats(1500.55, 0))
        self.assertEqual(stats["type"], "pc.stats")
        self.assertEqual(stats["v"], 1)
        self.assertEqual(stats["cpu"], {"usage": 12.3, "temperature": None, "name": "Intel(R) Core(TM) i7-12800HX"})
        self.assertEqual(set(stats["gpu"]), {"usage", "temperature", "vram_used_mb", "vram_total_mb", "name"})
        self.assertEqual(stats["memory"], {"used_mb": 1000.0, "total_mb": 32000, "usage": 3.1})
        self.assertNotIn("music", stats)
        self.assertFalse(stats["auto_open_apps"])
        text = protocol.encode_stats(stats)
        self.assertEqual(json.loads(text), stats)
        self.assertLessEqual(len(text.encode()), protocol.MAX_STATS_BYTES)


if __name__ == "__main__":
    unittest.main()
