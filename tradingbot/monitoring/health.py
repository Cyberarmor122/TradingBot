"""System health monitoring — RAM, CPU, disk, connectivity."""

import logging

import psutil

from tradingbot.core.event_bus import EventBus, HEALTH_WARNING

logger = logging.getLogger(__name__)

# Thresholds
RAM_WARN_PCT = 80.0
CPU_WARN_PCT = 85.0
DISK_WARN_PCT = 85.0


class HealthMonitor:
    def __init__(self, event_bus: EventBus):
        self._bus = event_bus

    async def check(self) -> dict:
        """Run all health checks and publish warnings for any failures."""
        report = {}

        # RAM
        mem = psutil.virtual_memory()
        ram_pct = mem.percent
        report["ram_pct"] = ram_pct
        if ram_pct >= RAM_WARN_PCT:
            await self._warn("system", f"High RAM usage: {ram_pct:.1f}%")

        # CPU (1-second sample)
        cpu_pct = psutil.cpu_percent(interval=1)
        report["cpu_pct"] = cpu_pct
        if cpu_pct >= CPU_WARN_PCT:
            await self._warn("system", f"High CPU usage: {cpu_pct:.1f}%")

        # Disk
        disk = psutil.disk_usage("/")
        disk_pct = disk.percent
        report["disk_pct"] = disk_pct
        if disk_pct >= DISK_WARN_PCT:
            await self._warn("disk", f"Low disk space: {100 - disk_pct:.1f}% free")

        logger.debug("Health: RAM=%.1f%% CPU=%.1f%% Disk=%.1f%%", ram_pct, cpu_pct, disk_pct)
        return report

    async def _warn(self, component: str, message: str) -> None:
        logger.warning("[Health] %s: %s", component, message)
        await self._bus.publish(HEALTH_WARNING, {"component": component, "message": message})
