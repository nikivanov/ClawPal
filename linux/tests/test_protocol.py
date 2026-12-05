"""Protocol messages: acknowledgements, control commands and pc.stats."""
import json
import unittest

from clawpal_linux import protocol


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
