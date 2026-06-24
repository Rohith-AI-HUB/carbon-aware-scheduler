"""
services/simulation_engine/engine.py

SimulationEngine — the master coordinator.

Owns all shared state, instantiates all loops, and manages the
startup/shutdown sequence defined in CONCURRENCY_SPEC section 9.

This is the single object that the FastAPI lifespan context holds.
It exposes:
  - start(): wire everything up and launch all loops
  - stop(): shutdown sequence (ordered cancel + final flush)
  - get_status(): snapshot of current simulation state for API/dashboard
  - carbon_engine: direct access for scheduler cost evaluation
  - node_state_write_lock: for scheduler to acquire during write phase
"""

from __future__ import annotations
import asyncio
import time
from typing import Optional, Dict, Any, List
import structlog

from services.simulation_engine.clock.simulation_clock import SimulationClock
from services.simulation_engine.carbon.carbon_engine import CarbonEngine
from services.simulation_engine.carbon.carbon_updater import CarbonUpdaterLoop
from services.simulation_engine.carbon.api_client import CarbonAwareAPIClient
from services.simulation_engine.nodes.node_state_updater import NodeStateUpdaterLoop
from services.simulation_engine.workload.task_generator import (
    TaskGeneratorLoop, ARRIVAL_QUEUE_MAXSIZE
)
from services.simulation_engine.metrics.metrics_flusher import MetricsFlusherLoop
from services.scheduler.config import settings
from services.scheduler.models.carbon_metric import CarbonMetric
from services.scheduler.models.energy_metric import EnergyMetric

logger = structlog.get_logger(__name__)


class SimulationEngine:
    """
    Wires together all simulation loops per the CONCURRENCY_SPEC.

    Lifecycle:
      1. __init__: create shared state objects (no asyncio yet)
      2. start(): register nodes, spawn all asyncio Tasks
      3. stop(): ordered shutdown (see CONCURRENCY_SPEC §9)

    Shared state (all owned here, passed by reference to loops):
      clock:               SimulationClock — authoritative time
      carbon_engine:       CarbonEngine — stateful CI computation
      task_arrival_queue:  asyncio.Queue — TaskGenerator → SchedulerTick
      carbon_buffer:       List[CarbonMetric] — append-only by CarbonUpdater
      energy_buffer:       List[EnergyMetric] — append-only by NodeStateUpdater
      metric_buffer_lock:  asyncio.Lock — protects both metric buffers
      node_state_write_lock: asyncio.Lock — protects node volatile state writes
    """

    def __init__(self) -> None:
        # --- Shared state (created here; no async until start()) ---
        self.clock = SimulationClock()
        self.carbon_engine = CarbonEngine()

        # IPC queue (TaskGenerator → SchedulerTickLoop)
        self.task_arrival_queue: asyncio.Queue[str] = asyncio.Queue(
            maxsize=ARRIVAL_QUEUE_MAXSIZE
        )

        # Metric write buffers
        self.carbon_buffer: List[CarbonMetric] = []
        self.energy_buffer: List[EnergyMetric] = []

        # Locks (per CONCURRENCY_SPEC §3)
        self.scheduler_tick_lock = asyncio.Lock()
        self.node_state_write_lock = asyncio.Lock()
        self.metric_buffer_lock = asyncio.Lock()

        # Loop instances (created in start())
        self._carbon_updater: Optional[CarbonUpdaterLoop] = None
        self._node_state_updater: Optional[NodeStateUpdaterLoop] = None
        self._task_generator: Optional[TaskGeneratorLoop] = None
        self._metrics_flusher: Optional[MetricsFlusherLoop] = None

        # Optional live API client (created in start() if enabled)
        self._carbon_api_client: Optional[CarbonAwareAPIClient] = None

        self._started = False
        self._start_time: float = 0.0

    async def restart(self) -> None:
        """
        Gracefully stop the simulation and start a fresh run.
        Resets clock counters, clears metric buffers, and re-launches
        all loops.  Called via POST /api/v1/simulation/start after a
        completed (or stopped) simulation.
        """
        logger.info("simulation_engine.restarting")
        await self.stop()
        # Clear buffered metrics from previous run
        self.carbon_buffer.clear()
        self.energy_buffer.clear()
        # Drain the arrival queue
        while not self.task_arrival_queue.empty():
            try:
                self.task_arrival_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        # Reset _started flag so start() re-enters the loop creation
        self._started = False
        await self.start()
        logger.info("simulation_engine.restart_complete")

    # ------------------------------------------------------------------
    # Node registration
    # ------------------------------------------------------------------

    def register_nodes(self, node_configs: List[Dict[str, str]]) -> None:
        """
        Register all nodes with the carbon engine.
        Must be called before start().

        Args:
            node_configs: List of {"node_id": str, "grid_region_code": str}
        """
        for config in node_configs:
            self.carbon_engine.register_node(
                node_id=config["node_id"],
                grid_region_code=config["grid_region_code"],
            )
        logger.info(
            "simulation_engine.nodes_registered",
            count=len(node_configs),
            nodes=[c["node_id"] for c in node_configs],
        )

    # ------------------------------------------------------------------
    # Startup
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """
        Launch all simulation loops.

        Startup order (important — each loop may depend on prior ones):
          1. SimulationClock       — time source must exist first
          2. CarbonUpdaterLoop     — populates carbon readings
          3. NodeStateUpdaterLoop  — needs carbon readings for emission calc
          4. TaskGeneratorLoop     — needs DB tables ready
          5. MetricsFlusherLoop    — starts after producers are up
        """
        if self._started:
            logger.warning("simulation_engine.already_started")
            return

        logger.info("simulation_engine.starting")
        self._start_time = time.monotonic()

        # 1. Clock
        await self.clock.start()

        # 2a. Optional live API client
        if settings.carbon_api.enabled:
            self._carbon_api_client = CarbonAwareAPIClient(settings.carbon_api)
            logger.info("simulation_engine.carbon_api_client_created")
        else:
            logger.info("simulation_engine.carbon_api_disabled_synthetic_only")

        # 2b. Carbon updater
        self._carbon_updater = CarbonUpdaterLoop(
            clock=self.clock,
            carbon_engine=self.carbon_engine,
            metric_buffer=self.carbon_buffer,
            metric_buffer_lock=self.metric_buffer_lock,
            api_client=self._carbon_api_client,
        )
        await self._carbon_updater.start()

        # Seed initial carbon readings (before any scheduler ticks)
        initial_readings = self.carbon_engine.get_all_readings(
            sim_hour=0, sim_minute=0
        )
        logger.info(
            "simulation_engine.initial_carbon_readings",
            readings={
                node_id: round(r.marginal_ci_gco2_kwh, 1)
                for node_id, r in initial_readings.items()
            }
        )

        # 3. Node state updater
        self._node_state_updater = NodeStateUpdaterLoop(
            clock=self.clock,
            carbon_engine=self.carbon_engine,
            energy_buffer=self.energy_buffer,
            energy_buffer_lock=self.metric_buffer_lock,
            node_state_write_lock=self.node_state_write_lock,
        )
        await self._node_state_updater.start()

        # 4. Task generator
        self._task_generator = TaskGeneratorLoop(
            clock=self.clock,
            task_arrival_queue=self.task_arrival_queue,
        )
        await self._task_generator.start()

        # 5. Metrics flusher
        self._metrics_flusher = MetricsFlusherLoop(
            clock=self.clock,
            carbon_buffer=self.carbon_buffer,
            energy_buffer=self.energy_buffer,
            metric_buffer_lock=self.metric_buffer_lock,
        )
        await self._metrics_flusher.start()

        self._started = True
        logger.info("simulation_engine.all_loops_running")

    # ------------------------------------------------------------------
    # Shutdown (CONCURRENCY_SPEC §9 — ordered)
    # ------------------------------------------------------------------

    async def stop(self) -> None:
        """
        Ordered shutdown sequence.
        Guarantees no in-flight DB transactions are abandoned and
        all buffered metrics are flushed.
        """
        logger.info("simulation_engine.stopping")

        # 1. Stop clock (signals all loops via is_running=False)
        await self.clock.stop()

        # 2. Stop task generator first (stop producing new tasks)
        if self._task_generator:
            await self._task_generator.stop()

        # 3. Drain arrival queue (up to 5s timeout)
        try:
            await asyncio.wait_for(
                self._drain_arrival_queue(), timeout=5.0
            )
        except asyncio.TimeoutError:
            logger.warning("simulation_engine.queue_drain_timeout")

        # 4. Stop node state updater
        if self._node_state_updater:
            await self._node_state_updater.stop()

        # 5. Stop carbon updater
        if self._carbon_updater:
            await self._carbon_updater.stop()

        # 6. Stop metrics flusher LAST (forced flush on stop)
        if self._metrics_flusher:
            await self._metrics_flusher.stop()

        # 7. Close API client (if enabled)
        if self._carbon_api_client:
            await self._carbon_api_client.close()
            logger.info("simulation_engine.carbon_api_client_closed")

        elapsed = time.monotonic() - self._start_time
        logger.info(
            "simulation_engine.stopped",
            real_elapsed_seconds=round(elapsed, 1),
        )

    async def _drain_arrival_queue(self) -> None:
        """Wait until task_arrival_queue is empty."""
        while not self.task_arrival_queue.empty():
            await asyncio.sleep(0.1)

    # ------------------------------------------------------------------
    # Wake node (called by SchedulerTickLoop for sleeping nodes)
    # ------------------------------------------------------------------

    async def wake_node(self, node_id: str) -> None:
        """Proxy to NodeStateUpdaterLoop.wake_node()."""
        if self._node_state_updater:
            await self._node_state_updater.wake_node(node_id)

    # ------------------------------------------------------------------
    # Status snapshot (for API and dashboard)
    # ------------------------------------------------------------------

    def get_status(self) -> Dict[str, Any]:
        """
        Returns current simulation state snapshot.
        Safe to call from any async context (no DB access, no locks).
        """
        latest_ci = {
            node_id: round(r.marginal_ci_gco2_kwh, 1)
            for node_id, r in self.carbon_engine.get_latest_all().items()
        }

        return {
            "clock": self.clock.get_snapshot(),
            "is_running": self.clock.is_running,
            "latest_carbon_intensity": latest_ci,
            "queue_size": self.task_arrival_queue.qsize(),
            "carbon_buffer_size": len(self.carbon_buffer),
            "energy_buffer_size": len(self.energy_buffer),
            "real_elapsed_seconds": (
                round(time.monotonic() - self._start_time, 1)
                if self._started else 0.0
            ),
        }
