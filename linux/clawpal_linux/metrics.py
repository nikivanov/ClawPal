"""PC Monitor readings on Linux, ported from the Windows companion's Metrics.cs (since removed).

CPU, memory and network come from psutil (/proc), temperatures from hwmon, the GPU from NVIDIA's
NVML or AMD's sysfs files. A reading that isn't available is None, which the display shows as such.
"""
from __future__ import annotations

import logging
import socket
import time
from pathlib import Path

import psutil

from .protocol import CpuStats, GpuStats, MemoryStats, NetworkStats, pc_stats

log = logging.getLogger(__name__)

# hwmon drivers and sensor labels for the CPU package, best first: Intel, AMD, then the generic
# thermal zone some laptops only expose.
_CPU_SENSORS = (("coretemp", "Package id 0"), ("k10temp", "Tctl"), ("k10temp", "Tdie"), ("zenpower", "Tdie"),
                ("x86_pkg_temp", None), ("cpu_thermal", None))
# Interfaces whose traffic isn't the PC's own: loopback and container or VM plumbing.
_VIRTUAL_PREFIXES = ("lo", "docker", "veth", "br-", "virbr", "vnet", "tun", "tap", "wg", "zt", "tailscale")


def pick_cpu_temperature(sensors: dict) -> float | None:
    """The package temperature from psutil.sensors_temperatures(), or None."""
    for driver, label in _CPU_SENSORS:
        for reading in sensors.get(driver, []):
            if (label is None or reading.label == label) and reading.current:
                return float(reading.current)
    # Some Intel systems only label the cores: take the hottest.
    cores = [r.current for r in sensors.get("coretemp", []) if r.label.startswith("Core") and r.current]
    return float(max(cores)) if cores else None


def monitored_interface(name: str, is_up: bool) -> bool:
    return is_up and not name.startswith(_VIRTUAL_PREFIXES)


def cpu_model(cpuinfo: str) -> str:
    for line in cpuinfo.splitlines():
        key, _, value = line.partition(":")
        if key.strip() in ("model name", "Model", "Hardware") and value.strip():
            return " ".join(value.split())
    return "CPU"


class _Nvml:
    """The first NVIDIA GPU through NVML (nvidia-ml-py), as the Windows companion did."""

    def __init__(self) -> None:
        import pynvml
        self._nvml = pynvml
        pynvml.nvmlInit()
        self._device = pynvml.nvmlDeviceGetHandleByIndex(0)
        name = pynvml.nvmlDeviceGetName(self._device)
        self.name = name.decode() if isinstance(name, bytes) else name

    def sample(self) -> GpuStats:
        nvml = self._nvml
        def read(call):
            try:
                return call()
            except nvml.NVMLError:
                return None
        usage = read(lambda: float(nvml.nvmlDeviceGetUtilizationRates(self._device).gpu))
        temperature = read(lambda: float(nvml.nvmlDeviceGetTemperature(self._device, nvml.NVML_TEMPERATURE_GPU)))
        memory = read(lambda: nvml.nvmlDeviceGetMemoryInfo(self._device))
        return GpuStats(usage, temperature, memory.used / 1048576 if memory else None,
                        memory.total / 1048576 if memory else None, self.name)

    def close(self) -> None:
        self._nvml.nvmlShutdown()


class _AmdSysfs:
    """An AMD GPU's amdgpu sysfs files."""

    def __init__(self, device: Path) -> None:
        self._device = device
        self.name = "AMD GPU"

    @staticmethod
    def find() -> "_AmdSysfs | None":
        for card in sorted(Path("/sys/class/drm").glob("card[0-9]*")):
            device = card / "device"
            try:
                if (device / "vendor").read_text().strip() == "0x1002" and (device / "gpu_busy_percent").exists():
                    return _AmdSysfs(device)
            except OSError:
                continue
        return None

    def _number(self, name: str) -> float | None:
        try:
            return float((self._device / name).read_text())
        except (OSError, ValueError):
            return None

    def sample(self) -> GpuStats:
        temperature = None
        for sensor in self._device.glob("hwmon/hwmon*/temp1_input"):
            try:
                temperature = float(sensor.read_text()) / 1000
            except (OSError, ValueError):
                pass
        used, total = self._number("mem_info_vram_used"), self._number("mem_info_vram_total")
        return GpuStats(self._number("gpu_busy_percent"), temperature, used / 1048576 if used is not None else None,
                        total / 1048576 if total is not None else None, self.name)

    def close(self) -> None:
        pass


class Metrics:
    def __init__(self) -> None:
        try:
            self._cpu_name = cpu_model(Path("/proc/cpuinfo").read_text())
        except OSError:
            self._cpu_name = "CPU"
        self._gpu = None
        try:
            self._gpu = _Nvml()
        except Exception as error:  # no driver, no library, no device: try AMD, then go without
            log.debug("NVML unavailable: %s", error)
            self._gpu = _AmdSysfs.find()
        self.gpu_source = "NVIDIA NVML" if isinstance(self._gpu, _Nvml) else "AMD sysfs" if self._gpu else "unavailable"
        psutil.cpu_percent(None)  # the first call only starts the measurement
        self._network = self._network_totals()
        self._network_at = time.monotonic()

    @staticmethod
    def _network_totals() -> dict[str, tuple[int, int]]:
        stats = psutil.net_if_stats()
        return {name: (c.bytes_recv, c.bytes_sent) for name, c in psutil.net_io_counters(pernic=True).items()
                if monitored_interface(name, name in stats and stats[name].isup)}

    def _cpu_temperature(self) -> float | None:
        try:
            return pick_cpu_temperature(psutil.sensors_temperatures())
        except (AttributeError, OSError):
            return None

    def sample(self, seq: int) -> dict:
        now = time.monotonic()
        elapsed = max(now - self._network_at, 1e-3)
        totals = self._network_totals()
        rx = tx = 0.0
        for name, (received, sent) in totals.items():
            if name in self._network:
                before_rx, before_tx = self._network[name]
                # Counters can restart (a re-plugged adapter); a negative step counts as nothing.
                rx += max(received - before_rx, 0) / elapsed
                tx += max(sent - before_tx, 0) / elapsed
        self._network, self._network_at = totals, now
        memory = psutil.virtual_memory()
        used_mb = (memory.total - memory.available) / 1048576
        total_mb = memory.total / 1048576
        gpu = self._gpu.sample() if self._gpu else GpuStats(None, None, None, None, "GPU unavailable")
        return pc_stats(
            seq, socket.gethostname(), int(time.time() * 1000), int(time.time() - psutil.boot_time()),
            CpuStats(psutil.cpu_percent(None), self._cpu_temperature(), self._cpu_name), gpu,
            MemoryStats(used_mb, total_mb, used_mb / total_mb * 100 if total_mb else 0.0),
            NetworkStats(rx, tx))

    def close(self) -> None:
        if self._gpu:
            self._gpu.close()
