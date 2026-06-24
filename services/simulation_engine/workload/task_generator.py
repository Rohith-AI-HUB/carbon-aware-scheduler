"""
services/simulation_engine/workload/task_generator.py

TaskGeneratorLoop — async loop implementing Poisson task arrivals
with burst injection and backpressure handling.

Arrival model:
  Base process: Poisson with λ = get_arrival_rate(sim_hour, base_rate)
  Burst events: Superimposed deterministic bursts at defined hours
                (see workload_profile.get_iot_burst_periods())

Poisson inter-arrival timing:
  inter_arrival_seconds = -ln(U) / λ_per_second  where U ~ Uniform(0,1)
  This produces the correct exponential inter-arrival distribution.

Per CONCURRENCY_SPEC:
  - WRITES to: tasks table (INSERT only — status=PENDING)
  - WRITES to: task_arrival_queue (asyncio.Queue → SchedulerTickLoop)
  - READS from: SimulationClock (read-only)
  - No DB locks acquired (INSERT on new rows is always conflict-free)
"""

from __future__ import annotations
import asyncio
import math
import random
import time
from typing import List, Optional, Tuple
import structlog

from sqlalchemy.ext.asyncio import AsyncSession

from services.simulation_engine.clock.simulation_clock import SimulationClock
from services.simulation_engine.workload.task_factory import TaskFactory
from services.simulation_engine.workload.workload_profile import (
    get_arrival_rate, get_iot_burst_periods, get_hour_profile
)
from services.scheduler.config import settings
from services.scheduler.db.session import AsyncSessionLocal
from services.scheduler.models.task import Task

logger = structlog.get_logger(__name__)

# Maximum task_arrival_queue size (prevents unbounded memory growth)
ARRIVAL_QUEUE_MAXSIZE = 1000


class TaskGeneratorLoop:
    """
    Runs as a singleton asyncio.Task.

    Each iteration:
      1. Sample next inter-arrival time from Poisson process
      2. Sleep until next task should arrive
      3. Generate Task via TaskFactory
      4. Write Task to DB (INSERT)
      5. Put task.id into task_arrival_queue
      6. Check for burst injection

    Backpressure: if task_arrival_queue is full, generator sleeps
    100ms and retries rather than dropping tasks.
    """

    def __init__(
        self,
        clock: SimulationClock,
        task_arrival_queue: asyncio.Queue,
    ) -> None:
        self._clock = clock
        self._queue = task_arrival_queue
        self._factory = TaskFactory()
        self._task: Optional[asyncio.Task] = None

        # Stats
        self._tasks_generated: int = 0
        self._tasks_class_a: int = 0
        self._tasks_class_b: int = 0
        self._backpressure_events: int = 0

        # Burst tracking: (start_hour, end_hour, multiplier)
        self._burst_periods: List[Tuple[int, int, float]] = get_iot_burst_periods()
        # Tracks whether we've logged burst start/end
        self._active_burst: Optional[Tuple[int, int, float]] = None

    async def start(self) -> None:
        self._task = asyncio.create_task(
            self._run(), name="TaskGeneratorLoop"
        )
        logger.info("task_generator.started",
                    base_rate=settings.simulation.task_arrival_rate_per_sim_hour)

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info(
            "task_generator.stopped",
            total=self._tasks_generated,
            class_a=self._tasks_class_a,
            class_b=self._tasks_class_b,
            backpressure_events=self._backpressure_events,
        )

    async def _run(self) -> None:
        """
        Poisson arrival loop.
        Converts Poisson rate (tasks/sim-hour) to real inter-arrival times.
        """
        while self._clock.is_running:
            sim_hour = self._clock.sim_hour

            # Compute effective arrival rate (tasks per simulated hour)
            base_rate = settings.simulation.task_arrival_rate_per_sim_hour
            rate_per_sim_hour = get_arrival_rate(sim_hour, base_rate)

            # Apply burst multiplier if active
            burst_multiplier = self._get_burst_multiplier(sim_hour)
            effective_rate_per_sim_hour = rate_per_sim_hour * burst_multiplier

            # Convert to real-time rate
            # λ_real = λ_sim / sim_seconds_per_hour
            seconds_per_sim_hour = settings.simulation.sim_seconds_per_hour
            rate_per_real_second = effective_rate_per_sim_hour / seconds_per_sim_hour

            if rate_per_real_second <= 0:
                await asyncio.sleep(0.5)
                continue

            # Poisson inter-arrival: exponential distribution
            # inter_arrival = -ln(U) / λ  where U ~ Uniform(0,1)
            u = random.random()
            if u <= 0:
                u = 1e-10
            inter_arrival_seconds = -math.log(u) / rate_per_real_second

            # Sleep until next arrival
            await asyncio.sleep(inter_arrival_seconds)

            # Skip if simulation ended during sleep
            if not self._clock.is_running:
                break

            # Generate and persist task
            task = self._factory.generate(self._clock.sim_hour)
            await self._persist_and_enqueue(task)

    async def _persist_and_enqueue(self, task: Task) -> None:
        """
        Write task to DB and put its ID on the arrival queue.
        Handles backpressure: if queue is full, waits and retries.
        """
        # Write to DB first (task must exist before scheduler reads it)
        async with AsyncSessionLocal() as session:
            async with session.begin():
                session.add(task)

        # Enqueue with backpressure handling
        max_retries = 10
        for attempt in range(max_retries):
            try:
                self._queue.put_nowait(task.id)
                break
            except asyncio.QueueFull:
                self._backpressure_events += 1
                if attempt == 0:
                    logger.warning(
                        "task_generator.backpressure",
                        queue_size=self._queue.qsize(),
                        task_id=task.id[:8],
                    )
                await asyncio.sleep(0.1)
        else:
            # Queue still full after all retries: task stays in DB as PENDING
            # Scheduler will find it via DB query on next tick
            logger.error(
                "task_generator.queue_full_drop_from_queue",
                task_id=task.id[:8],
                note="Task remains in DB as PENDING; scheduler will find it",
            )

        # Update stats
        self._tasks_generated += 1
        if task.latency_class.value == "class_a":
            self._tasks_class_a += 1
        else:
            self._tasks_class_b += 1

        logger.debug(
            "task_generator.task_created",
            task_id=task.id[:8],
            class_=task.latency_class.value,
            cpu=task.cpu_requirement,
            deadline_ms=task.deadline_ms,
            sim_hour=task.simulated_hour,
            tag=task.workload_profile_tag,
        )

    def _get_burst_multiplier(self, sim_hour: int) -> float:
        """
        Returns the burst multiplier for the current simulated hour.
        Logs burst start/end transitions for the event log.
        """
        for start_h, end_h, multiplier in self._burst_periods:
            if start_h <= sim_hour < end_h:
                if self._active_burst != (start_h, end_h, multiplier):
                    self._active_burst = (start_h, end_h, multiplier)
                    logger.info(
                        "task_generator.burst_started",
                        sim_hour=sim_hour,
                        multiplier=multiplier,
                        burst_window=f"{start_h:02d}:00–{end_h:02d}:00",
                    )
                return multiplier

        # No active burst
        if self._active_burst is not None:
            logger.info(
                "task_generator.burst_ended",
                sim_hour=sim_hour,
                previous_burst=self._active_burst,
            )
            self._active_burst = None

        return 1.0
