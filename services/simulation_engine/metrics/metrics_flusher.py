"""
services/simulation_engine/metrics/metrics_flusher.py

MetricsFlusherLoop — the sole writer to carbon_metrics and energy_metrics tables.

Per CONCURRENCY_SPEC, all other loops APPEND to in-memory buffers.
This loop owns the flush cycle: it wakes up periodically and bulk-inserts
whatever has accumulated in the buffers.

Flush triggers (either condition):
  (a) Buffer size >= timeseries.metric_flush_batch_size
  (b) Real seconds since last flush >= timeseries.metric_flush_interval_seconds

Shutdown: forced flush regardless of buffer size (called by lifespan cleanup).
"""

from __future__ import annotations
import asyncio
import time
from typing import List, Optional
import structlog

from services.simulation_engine.clock.simulation_clock import SimulationClock
from services.scheduler.config import settings
from services.scheduler.db.session import AsyncSessionLocal, bulk_insert_metrics
from services.scheduler.models.carbon_metric import CarbonMetric
from services.scheduler.models.energy_metric import EnergyMetric

logger = structlog.get_logger(__name__)


class MetricsFlusherLoop:
    """
    Runs as a singleton asyncio.Task.

    Buffers are passed in by reference from the simulation engine's
    shared state object. This loop holds the sole flusher role.
    """

    def __init__(
        self,
        clock: SimulationClock,
        carbon_buffer: List[CarbonMetric],
        energy_buffer: List[EnergyMetric],
        metric_buffer_lock: asyncio.Lock,
    ) -> None:
        self._clock = clock
        self._carbon_buffer = carbon_buffer
        self._energy_buffer = energy_buffer
        self._lock = metric_buffer_lock
        self._task: Optional[asyncio.Task] = None

        # Stats
        self._carbon_rows_written: int = 0
        self._energy_rows_written: int = 0
        self._flush_count: int = 0
        self._last_flush_time: float = time.monotonic()

    async def start(self) -> None:
        self._last_flush_time = time.monotonic()
        self._task = asyncio.create_task(
            self._run(), name="MetricsFlusherLoop"
        )
        logger.info("metrics_flusher.started")

    async def stop(self) -> None:
        """Cancel the loop then do one final forced flush."""
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        # Final flush: persist anything still in buffers
        await self._flush(forced=True)
        logger.info(
            "metrics_flusher.stopped",
            total_carbon_rows=self._carbon_rows_written,
            total_energy_rows=self._energy_rows_written,
            flush_count=self._flush_count,
        )

    async def _run(self) -> None:
        """
        Poll loop: wakes every flush_interval_seconds and checks triggers.
        """
        flush_interval = settings.timeseries.metric_flush_interval_seconds
        batch_size = settings.timeseries.metric_flush_batch_size

        while self._clock.is_running:
            await asyncio.sleep(flush_interval * 0.5)  # Poll at 2× flush rate

            now = time.monotonic()
            time_trigger = (now - self._last_flush_time) >= flush_interval

            # Check buffer sizes (read without lock for triggering — safe because
            # len() is atomic in CPython and we don't mutate here)
            size_trigger = (
                len(self._carbon_buffer) >= batch_size
                or len(self._energy_buffer) >= batch_size
            )

            # Emergency trigger: prevent unbounded memory growth
            overflow_trigger = (
                len(self._carbon_buffer) >= settings.timeseries.metric_buffer_max_size
                or len(self._energy_buffer) >= settings.timeseries.metric_buffer_max_size
            )

            if time_trigger or size_trigger or overflow_trigger:
                if overflow_trigger:
                    logger.warning(
                        "metrics_flusher.buffer_overflow_trigger",
                        carbon_buffer_size=len(self._carbon_buffer),
                        energy_buffer_size=len(self._energy_buffer),
                    )
                await self._flush()

    async def _flush(self, forced: bool = False) -> None:
        """
        Snapshot both buffers, clear them, then bulk-insert to DB.
        Lock is held only for the snapshot+clear phase (microseconds).
        The actual DB write happens outside the lock.
        """
        # --- Snapshot and clear under lock ---
        async with self._lock:
            if not self._carbon_buffer and not self._energy_buffer:
                return  # Nothing to flush

            carbon_snapshot = list(self._carbon_buffer)
            energy_snapshot = list(self._energy_buffer)
            self._carbon_buffer.clear()
            self._energy_buffer.clear()
        # Lock released — producers can append again immediately

        # --- Bulk insert outside lock ---
        carbon_written = 0
        energy_written = 0

        if carbon_snapshot or energy_snapshot:
            async with AsyncSessionLocal() as session:
                async with session.begin():
                    if carbon_snapshot:
                        carbon_written = await bulk_insert_metrics(
                            session, carbon_snapshot
                        )
                    if energy_snapshot:
                        energy_written = await bulk_insert_metrics(
                            session, energy_snapshot
                        )

        self._carbon_rows_written += carbon_written
        self._energy_rows_written += energy_written
        self._flush_count += 1
        self._last_flush_time = time.monotonic()

        logger.debug(
            "metrics_flusher.flush_complete",
            carbon_rows=carbon_written,
            energy_rows=energy_written,
            flush_count=self._flush_count,
            forced=forced,
        )
