"""
services/simulation_engine/carbon/carbon_updater.py

CarbonUpdaterLoop — async loop that drives the carbon engine on the
simulation clock and populates the in-memory metric buffer for batch
DB writes.

Ownership per CONCURRENCY_SPEC:
  - WRITES to: carbon_metrics (via MetricsFlusherLoop buffer)
  - READS from: SimulationClock (read-only)
  - DOES NOT acquire any DB locks

Update interval: every carbon_update_interval_sim_minutes simulated minutes.
At default settings (5 sim-min interval, 10s/hour), this fires every ~0.83
real seconds — fast enough for responsive dashboard updates.
"""

from __future__ import annotations
import asyncio
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional
import structlog

from services.simulation_engine.clock.simulation_clock import SimulationClock
from services.simulation_engine.carbon.carbon_engine import CarbonEngine, CarbonReading
from services.simulation_engine.carbon.api_client import CarbonAwareAPIClient
from services.scheduler.config import settings
from services.scheduler.models.carbon_metric import CarbonMetric

logger = structlog.get_logger(__name__)


class CarbonUpdaterLoop:
    """
    Runs as a singleton asyncio.Task.
    Periodically calls CarbonEngine.get_all_readings() and appends
    CarbonMetric ORM objects to the shared metric buffer.

    The MetricsFlusherLoop owns the buffer and handles DB writes.
    This loop only appends — it never flushes.
    """

    def __init__(
        self,
        clock: SimulationClock,
        carbon_engine: CarbonEngine,
        metric_buffer: List[CarbonMetric],
        metric_buffer_lock: asyncio.Lock,
        api_client: Optional[CarbonAwareAPIClient] = None,
    ) -> None:
        self._clock = clock
        self._engine = carbon_engine
        self._buffer = metric_buffer
        self._buffer_lock = metric_buffer_lock
        self._api_client = api_client
        self._task: Optional[asyncio.Task] = None

        # Track last update minute to enforce update interval
        self._last_update_sim_minute: int = -1
        self._update_count: int = 0

    async def start(self) -> None:
        self._task = asyncio.create_task(
            self._run(), name="CarbonUpdaterLoop"
        )
        logger.info("carbon_updater.started")

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("carbon_updater.stopped", update_count=self._update_count)

    async def _run(self) -> None:
        """
        Main loop. Wakes up every real second and checks whether
        enough simulated time has passed to warrant a carbon update.

        Using a sleep-based poll rather than clock events because carbon
        updates are frequent and lightweight — event overhead not worth it.
        """
        update_interval_sim_minutes = (
            settings.simulation.carbon_update_interval_sim_minutes
        )

        while self._clock.is_running:
            current_sim_minute = self._clock.sim_elapsed_minutes

            # Check if we've advanced by at least one update interval
            if (
                current_sim_minute != self._last_update_sim_minute
                and current_sim_minute % update_interval_sim_minutes == 0
            ):
                await self._do_update(
                    sim_hour=self._clock.sim_hour,
                    sim_minute=self._clock.sim_minute,
                )
                self._last_update_sim_minute = current_sim_minute

            # Sleep a fraction of a real second (avoids busy-waiting)
            await asyncio.sleep(
                settings.simulation.real_seconds_per_sim_minute * 0.5
            )

        # Final update at simulation end
        await self._do_update(
            sim_hour=self._clock.sim_hour,
            sim_minute=self._clock.sim_minute,
        )
        logger.info("carbon_updater.final_update_complete")

    async def _do_update(self, sim_hour: int, sim_minute: int) -> None:
        """
        Compute carbon readings for all nodes and append to metric buffer.
        Protected by metric_buffer_lock.

        If an API client is configured and enabled, tries the live API first
        and falls back to synthetic data for nodes the API didn't cover.
        """
        now_utc = datetime.now(timezone.utc)

        # Phase 1: Fetch live API readings where available
        api_readings: Dict[str, CarbonReading] = {}
        if self._api_client:
            api_readings = await self._api_client.fetch_all_readings(
                self._engine.node_region_map, sim_hour, sim_minute
            )

        # Phase 2: Build complete readings (API + synthetic fallback)
        all_readings: Dict[str, CarbonReading] = {}
        for node_id in self._engine.registered_node_ids:
            if node_id in api_readings:
                all_readings[node_id] = api_readings[node_id]
            else:
                all_readings[node_id] = self._engine.get_reading(
                    node_id, sim_hour, sim_minute
                )

        # Phase 3: Inject into engine state so scheduler sees live data
        for node_id, reading in all_readings.items():
            self._engine.set_latest_reading(node_id, reading)

        # Phase 4: Build CarbonMetrics with source tracking
        carbon_metrics = [
            CarbonMetric(
                node_id=reading.node_id,
                marginal_ci_gco2_kwh=reading.marginal_ci_gco2_kwh,
                average_ci_gco2_kwh=reading.average_ci_gco2_kwh,
                renewable_fraction=reading.renewable_fraction,
                forecast_ci_1h=reading.forecast_ci_1h,
                sim_timestamp=now_utc,
                sim_hour=sim_hour,
                recorded_at=now_utc,
                source="api" if node_id in api_readings else "synthetic",
            )
            for node_id, reading in all_readings.items()
        ]

        async with self._buffer_lock:
            self._buffer.extend(carbon_metrics)

        self._update_count += 1
        logger.debug(
            "carbon_updater.readings_computed",
            sim_time=f"{sim_hour:02d}:{sim_minute:02d}",
            node_count=len(all_readings),
            api_sources=len(api_readings),
            synthetic_sources=len(all_readings) - len(api_readings),
            sample_marginal={
                node_id: round(r.marginal_ci_gco2_kwh, 1)
                for node_id, r in list(all_readings.items())[:3]
            },
        )
