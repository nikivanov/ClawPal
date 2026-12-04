"""PC Monitor reading selection, on made-up sensor data."""
import unittest
from collections import namedtuple

from clawpal_linux import metrics

Temp = namedtuple("Temp", "label current high critical")


class MetricsTests(unittest.TestCase):
    def test_cpu_temperature_prefers_the_package(self):
        intel = {"coretemp": [Temp("Core 0", 50, 100, 100), Temp("Package id 0", 63, 100, 100)], "acpitz": [Temp("", 40, 0, 0)]}
        self.assertEqual(metrics.pick_cpu_temperature(intel), 63)
        amd = {"k10temp": [Temp("Tccd1", 55, 0, 0), Temp("Tctl", 71.5, 0, 0)]}
        self.assertEqual(metrics.pick_cpu_temperature(amd), 71.5)
        cores_only = {"coretemp": [Temp("Core 0", 50, 0, 0), Temp("Core 1", 57, 0, 0)]}
        self.assertEqual(metrics.pick_cpu_temperature(cores_only), 57)
        self.assertIsNone(metrics.pick_cpu_temperature({"nvme": [Temp("Composite", 40, 0, 0)]}))

    def test_monitored_interfaces(self):
        for name in ("enp3s0", "wlp0s20f3", "eth0", "wlan0"):
            self.assertTrue(metrics.monitored_interface(name, True), name)
        for name in ("lo", "docker0", "veth12ab", "br-3f2e", "virbr0", "tailscale0", "wg0"):
            self.assertFalse(metrics.monitored_interface(name, True), name)
        self.assertFalse(metrics.monitored_interface("enp3s0", False))

    def test_cpu_model(self):
        self.assertEqual(metrics.cpu_model("processor\t: 0\nmodel name\t: 12th Gen Intel(R) Core(TM)  i7-12800HX\n"),
                         "12th Gen Intel(R) Core(TM) i7-12800HX")
        self.assertEqual(metrics.cpu_model("Hardware\t: BCM2835\n"), "BCM2835")
        self.assertEqual(metrics.cpu_model(""), "CPU")

    def test_a_live_sample_is_a_valid_message(self):
        sampler = metrics.Metrics()
        try:
            stats = sampler.sample(1)
        finally:
            sampler.close()
        self.assertEqual(stats["type"], "pc.stats")
        self.assertGreater(stats["memory"]["total_mb"], 0)
        self.assertIsInstance(stats["cpu"]["name"], str)


if __name__ == "__main__":
    unittest.main()
