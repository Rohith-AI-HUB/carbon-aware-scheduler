"""
services/simulation_engine/clock/simulation_clock.py

Authoritative simulation time source.

Every loop in the system reads from ONE instance of SimulationClock.
No loop advances the clock except the internal _tick coroutine.

Time model:
  - 1 simulated hour = settings.simulation.sim_seconds_per_hour real seconds
  - 1 simulated minute = sim_seconds_per_hour / 60 real seconds
  - Clock runs from hour=0,minute=0 to hour=23,minute=59 then stops

The clock emits discrete events via asyncio.Event objects so that
loops can await a specific condition rather than polling:
  - on_hour_change: fired when sim_hour increments
  - on_sim_complete: fired when hour=23,minute=59 is reached
"""

from __future__ import annotations
import asyncio
import time
from dataclasses import dataclass, field
from typing import Optional
import structlog

from services.scheduler.config import settings

logger = structlog.get_logger(__name__)


@dataclass
class SimulationClock:
    """
    Shared simulation time state.

    All fields except is_running are set by the internal _tick loop.
    External code is READ-ONLY on all fields.

    sim_elapsed_minutes: total simulated minutes elapsed (0 to 1439 for 24h)
    real_start_time: wall-clock seconds when simulation started
    """
    sim_hour: int = 0
    sim_minute: int = 0
    sim_elapsed_minutes: int = 0
    real_elapsed_seconds: float = 0.0
    real_start_time: float = field(default_factory=time.monotonic)
    is_running: bool = False

    # asyncio Events for loop synchronisation (set after __post_init__)
    on_hour_change: asyncio.Event = field(default_factory=asyncio.Event)
    on_sim_complete: asyncio.Event = field(default_factory=asyncio.Event)

    # Internal task reference (managed by start/stop)
    _tick_task: Optional[asyncio.Task] = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.real_start_time = time.monotonic()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def sim_time_str(self) -> str:
        """Human-readable simulated time: 'Day 1 — 14:35'"""
        return f"Day 1 — {self.sim_hour:02d}:{self.sim_minute:02d}"

    @property
    def is_daytime(self) -> bool:
        """True during simulated 06:00–20:00 (renewable generation window)."""
        return 6 <= self.sim_hour < 20

    @property
    def is_renewable_peak(self) -> bool:
        """True during simulated 10:00–16:00 (solar generation peak)."""
        return 10 <= self.sim_hour < 16

    @property
    def real_seconds_per_sim_minute(self) -> float:
        return settings.simulation.sim_seconds_per_hour / 60.0

    def get_snapshot(self) -> dict:
        """Thread-safe snapshot of current time state for logging."""
        return {
            "sim_hour": self.sim_hour,
            "sim_minute": self.sim_minute,
            "sim_elapsed_minutes": self.sim_elapsed_minutes,
            "real_elapsed_seconds": round(self.real_elapsed_seconds, 2),
            "sim_time_str": self.sim_time_str,
        }

    def reset(self) -> None:
        """Reset counters for a fresh simulation run."""
        self.sim_hour = 0
        self.sim_minute = 0
        self.sim_elapsed_minutes = 0
        self.real_elapsed_seconds = 0.0

    async def start(self) -> None:
        """Spawn the internal tick coroutine."""
        if self.is_running:
            logger.warning("simulation_clock.already_running")
            return
        self.reset()
        self.is_running = True
        self.real_start_time = time.monotonic()
        self._tick_task = asyncio.create_task(
            self._tick_loop(), name="SimulationClock"
        )
        logger.info("simulation_clock.started", config=self.get_snapshot())

    async def stop(self) -> None:
        """Cancel the tick coroutine gracefully."""
        self.is_running = False
        if self._tick_task and not self._tick_task.done():
            self._tick_task.cancel()
            try:
                await self._tick_task
            except asyncio.CancelledError:
                pass
        logger.info("simulation_clock.stopped", final_time=self.sim_time_str)

    # ------------------------------------------------------------------
    # Internal tick loop
    # ------------------------------------------------------------------

    async def _tick_loop(self) -> None:
        """
        Advances simulation time one minute per iteration.

        Sleep duration = real_seconds_per_sim_minute
        At the end of each simulated hour, fires on_hour_change.
        At the end of the simulation, fires on_sim_complete.
        """
        total_sim_minutes = settings.simulation.total_sim_hours * 60

        while self.is_running and self.sim_elapsed_minutes < total_sim_minutes:
            sleep_duration = self.real_seconds_per_sim_minute
            await asyncio.sleep(sleep_duration)

            # Advance simulated time
            self.sim_elapsed_minutes += 1
            self.sim_hour = (self.sim_elapsed_minutes // 60) % 24
            self.sim_minute = self.sim_elapsed_minutes % 60
            self.real_elapsed_seconds = time.monotonic() - self.real_start_time

            # Fire hour-change event
            if self.sim_minute == 0:
                self.on_hour_change.set()
                self.on_hour_change.clear()   # Reset immediately for edge handlers
                logger.info(
                    "simulation_clock.new_hour",
                    sim_hour=self.sim_hour,
                    real_elapsed=round(self.real_elapsed_seconds, 1),
                )

        # Simulation complete
        self.is_running = False
        self.on_sim_complete.set()
        logger.info(
            "simulation_clock.complete",
            total_sim_minutes=self.sim_elapsed_minutes,
            real_elapsed=round(self.real_elapsed_seconds, 1),
        )
