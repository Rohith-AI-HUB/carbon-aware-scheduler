"""
services/simulation_engine/nodes/node_state_updater.py

NodeStateUpdaterLoop — async loop responsible for the ONLY writes
to Node volatile state fields.

Per CONCURRENCY_SPEC, this loop is the single writer to:
  - nodes.current_utilization
  - nodes.current_power_watts
  - nodes.current_queue_depth
  - nodes.power_state
  - nodes.idle_ticks_count
  - nodes.row_version  (incremented on every write)
  - nodes.total_energy_consumed_kwh
  - nodes.total_carbon_emitted_gco2

It uses SELECT ... FOR UPDATE to lock rows during writes, preventing
concurrent modifications. The scheduler's optimistic lock check
detects if this loop ran between the scheduler's read and write phases.

Tick cadence: fires once per scheduler tick (settings.scheduler_tick_seconds).
This is synchronised by sharing the same sleep duration — not a hard lock.
The node updater runs slightly before the scheduler tick to ensure
fresh node state is available for cost evaluation.
"""

from __future__ import annotations
import asyncio
import time
from datetime import datetime, timezone
from typing import List, Dict, Optional
import structlog

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from services.simulation_engine.clock.simulation_clock import SimulationClock
from services.simulation_engine.nodes.power_model import PowerModel, PowerSample
from services.simulation_engine.carbon.carbon_engine import CarbonEngine
from services.scheduler.config import settings
from services.scheduler.db.session import AsyncSessionLocal
from services.scheduler.models.node import Node, PowerState
from services.scheduler.models.energy_metric import EnergyMetric

logger = structlog.get_logger(__name__)


class NodeStateUpdaterLoop:
    """
    Runs as a singleton asyncio.Task.

    Each tick:
      1. Load all nodes (FOR UPDATE)
      2. For each node: compute new power from cubic model
      3. Handle sleeping ↔ active transitions
      4. Compute energy delta since last tick
      5. Update node row (increments row_version)
      6. Append EnergyMetric to buffer for batch write

    Sleep state machine:
      active → sleeping: when idle_ticks_count >= idle_sleep_threshold_ticks
      sleeping → waking:  when a task is assigned (triggered by SchedulerTickLoop
                          calling wake_node(node_id))
      waking → active:    on the NEXT tick after waking (one-tick transition)
    """

    def __init__(
        self,
        clock: SimulationClock,
        carbon_engine: CarbonEngine,
        energy_buffer: List[EnergyMetric],
        energy_buffer_lock: asyncio.Lock,
        node_state_write_lock: asyncio.Lock,
    ) -> None:
        self._clock = clock
        self._carbon_engine = carbon_engine
        self._energy_buffer = energy_buffer
        self._energy_buffer_lock = energy_buffer_lock
        self._node_state_write_lock = node_state_write_lock

        # Tracks last tick time for energy delta calculation
        self._last_tick_real_time: float = time.monotonic()

        # Tracks which nodes need wake-up next tick
        # Written by SchedulerTickLoop via wake_node(); read here
        self._pending_wakeups: asyncio.Queue[str] = asyncio.Queue()

        self._task: Optional[asyncio.Task] = None
        self._tick_count: int = 0

    async def start(self) -> None:
        self._last_tick_real_time = time.monotonic()
        self._task = asyncio.create_task(
            self._run(), name="NodeStateUpdaterLoop"
        )
        logger.info("node_state_updater.started")

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("node_state_updater.stopped", ticks=self._tick_count)

    async def wake_node(self, node_id: str) -> None:
        """
        Called by SchedulerTickLoop when a sleeping node is assigned a task.
        Queues the node for WAKING state transition on the next updater tick.
        Non-blocking (uses asyncio.Queue.put_nowait).
        """
        try:
            self._pending_wakeups.put_nowait(node_id)
        except asyncio.QueueFull:
            logger.warning("node_state_updater.wakeup_queue_full", node_id=node_id)

    async def _run(self) -> None:
        """Main tick loop."""
        tick_interval = settings.simulation.scheduler_tick_seconds

        while self._clock.is_running:
            tick_start = time.monotonic()

            async with self._node_state_write_lock:
                await self._process_tick()

            self._tick_count += 1
            self._last_tick_real_time = tick_start

            # Sleep for remainder of tick interval
            elapsed = time.monotonic() - tick_start
            sleep_time = max(0.0, tick_interval - elapsed)
            await asyncio.sleep(sleep_time)

    async def _process_tick(self) -> None:
        """
        Single tick: update all node states in one DB transaction.
        Uses SELECT ... FOR UPDATE to prevent concurrent writes.
        """
        now = time.monotonic()
        elapsed_seconds = now - self._last_tick_real_time
        elapsed_seconds = max(0.01, min(elapsed_seconds, 10.0))  # Sanity clamp

        # Drain pending wakeup requests
        pending_wakeups: set[str] = set()
        while not self._pending_wakeups.empty():
            try:
                pending_wakeups.add(self._pending_wakeups.get_nowait())
            except asyncio.QueueEmpty:
                break

        async with AsyncSessionLocal() as session:
            async with session.begin():
                # Lock all node rows for this transaction
                result = await session.execute(
                    select(Node).with_for_update()
                )
                nodes: List[Node] = list(result.scalars().all())

                new_energy_metrics: List[EnergyMetric] = []
                now_utc = datetime.now(timezone.utc)

                for node in nodes:
                    # Get latest carbon reading for emission calculation
                    carbon_reading = self._carbon_engine.get_latest_reading(node.id)
                    marginal_ci = (
                        carbon_reading.marginal_ci_gco2_kwh
                        if carbon_reading else 200.0  # Fallback if no reading yet
                    )

                    # --- Handle wakeup requests ---
                    if node.id in pending_wakeups and node.power_state == PowerState.SLEEPING:
                        node.power_state = PowerState.WAKING
                        logger.info("node_state_updater.node_waking", node_id=node.id)

                    # --- Power state machine ---
                    is_wake_up_spike = False

                    if node.power_state == PowerState.WAKING:
                        # Transition: waking → active (one-tick transition)
                        node.power_state = PowerState.ACTIVE
                        node.idle_ticks_count = 0
                        is_wake_up_spike = True

                        # Compute wake-up energy spike sample
                        sample = PowerModel.compute_wake_up_sample(
                            wake_up_energy_joules=node.wake_up_energy_joules,
                            p_idle_watts=node.p_idle_watts,
                            p_max_watts=node.p_max_watts,
                            elapsed_seconds=elapsed_seconds,
                        )
                        logger.info(
                            "node_state_updater.wake_up_spike",
                            node_id=node.id,
                            spike_joules=round(sample.energy_delta_joules, 1),
                        )

                    elif node.power_state == PowerState.ACTIVE:
                        # Check idle → sleep transition
                        if (
                            node.current_queue_depth == 0
                            and node.current_utilization < 0.01
                        ):
                            node.idle_ticks_count += 1
                        else:
                            node.idle_ticks_count = 0

                        if node.idle_ticks_count >= node.idle_sleep_threshold_ticks:
                            node.power_state = PowerState.SLEEPING
                            node.idle_ticks_count = 0
                            logger.info(
                                "node_state_updater.node_sleeping",
                                node_id=node.id,
                            )
                            # Sleeping nodes draw near-zero power
                            # (standby mode: ~1W for management controller)
                            sample = PowerSample(
                                utilization=0.0,
                                power_watts=1.0,
                                energy_delta_joules=1.0 * elapsed_seconds,
                                is_wake_up_spike=False,
                            )
                        else:
                            # Normal active power computation
                            power = PowerModel.compute_power(
                                node.current_utilization,
                                node.p_idle_watts,
                                node.p_max_watts,
                            )
                            energy_delta = PowerModel.compute_energy_delta(
                                power, elapsed_seconds
                            )
                            sample = PowerSample(
                                utilization=node.current_utilization,
                                power_watts=power,
                                energy_delta_joules=energy_delta,
                                is_wake_up_spike=False,
                            )

                    elif node.power_state == PowerState.SLEEPING:
                        # Sleeping: 1W standby draw
                        sample = PowerSample(
                            utilization=0.0,
                            power_watts=1.0,
                            energy_delta_joules=1.0 * elapsed_seconds,
                            is_wake_up_spike=False,
                        )
                    else:
                        # Fallback (should not happen)
                        sample = PowerSample(0.0, node.p_idle_watts, 0.0, False)

                    # --- Update node volatile state ---
                    node.current_power_watts = sample.power_watts
                    energy_kwh_delta = PowerModel.joules_to_kwh(sample.energy_delta_joules)
                    node.total_energy_consumed_kwh += energy_kwh_delta

                    # Carbon emission for this tick
                    carbon_gco2 = PowerModel.compute_carbon_emission(
                        sample.energy_delta_joules, marginal_ci
                    )
                    node.total_carbon_emitted_gco2 += carbon_gco2

                    # Increment optimistic lock version
                    node.row_version += 1
                    node.last_updated_at = now_utc

                    # --- Build energy metric record ---
                    new_energy_metrics.append(EnergyMetric(
                        node_id=node.id,
                        current_power_watts=sample.power_watts,
                        utilization_at_reading=sample.utilization,
                        energy_delta_joules=sample.energy_delta_joules,
                        cumulative_energy_kwh=node.total_energy_consumed_kwh,
                        is_wake_up_spike=is_wake_up_spike,
                        sim_timestamp=now_utc,
                        sim_hour=self._clock.sim_hour,
                        recorded_at=now_utc,
                    ))

                # All nodes updated; session commits on context exit

        # Append energy metrics to buffer (outside DB transaction)
        async with self._energy_buffer_lock:
            self._energy_buffer.extend(new_energy_metrics)

        logger.debug(
            "node_state_updater.tick_complete",
            tick=self._tick_count,
            nodes_updated=len(nodes),
            energy_metrics_buffered=len(new_energy_metrics),
        )
