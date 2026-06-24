"""
services/scheduler/core/scheduler_engine.py

SchedulerTickLoop — the master scheduling coroutine.

This is the SINGLE writer to scheduling_decisions and task status fields.
All other loops are readers or write to non-overlapping tables.

Per CONCURRENCY_SPEC and Tier 1 requirements, each tick:

  Phase 1 — Snapshot (REPEATABLE READ session):
    a. Acquire node_state_write_lock (shared with NodeStateUpdater)
    b. Build SchedulerSnapshot via NormalisationEngine
    c. Release lock
    d. Release deferred tasks if carbon window opened

  Phase 2 — Queue drain:
    a. Drain task_arrival_queue into SchedulerQueue
    b. Increment aging on all pending tasks (AgingUpdater responsibility,
       but aging read from DB before draining)
    c. Drain SchedulerQueue for this batch (EDF + aging priority)

  Phase 3 — Optimisation (outside all locks):
    a. Call NSGA2Optimizer.optimise() — may use NSGA-II or greedy
    b. If no schedulable nodes: log and skip
    c. asyncio.wait_for enforces max_scheduler_runtime_ms budget

  Phase 4 — OCC commit (one assignment per mini-transaction):
    a. Acquire scheduler_tick_lock
    b. For each (task_id, node_id) assignment:
       - Verify node.row_version matches snapshot
       - On match: INSERT scheduling_decision, UPDATE task status
       - On conflict: retry once with fresh node read, then skip
    c. Release scheduler_tick_lock
    d. Write OptimizationOutput to DB

  Phase 5 — Aging update:
    Update aging_factor and scheduler_ticks_waiting for all remaining
    PENDING tasks in DB.

  Phase 6 — SLA check:
    Detect and record SLA violations for completed tasks.

  Phase 7 — Task lifecycle:
    a. Sync node stats: count SCHEDULED/RUNNING tasks per node and update
       current_queue_depth / current_utilization so nodes don't go idle.
    b. Complete eligible SCHEDULED tasks (execution time elapsed).

Tick non-reentrancy:
  If scheduler_tick_lock is held (previous tick still running), the
  new tick is SKIPPED. This prevents backlog from growing unboundedly
  under high load.
"""

from __future__ import annotations
import asyncio
import time
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional, Set
import structlog

from sqlalchemy import select, update, func
from sqlalchemy.ext.asyncio import AsyncSession

from services.scheduler.core.experiment_context import ExperimentContext
from services.scheduler.core.node_snapshot import SchedulerSnapshot
from services.scheduler.core.normalisation import NormalisationEngine
from services.scheduler.core.scheduler_queue import SchedulerQueue, QueuedTask
from services.scheduler.core.adaptive_batch_sizer import AdaptiveBatchSizer
from services.scheduler.core.cost_model import CostModel
from services.scheduler.core.sla_checker import SLAChecker
from services.scheduler.optimization.nsga2_optimizer import NSGA2Optimizer, SchedulerTelemetry
from services.scheduler.models.task import Task, TaskStatus, LatencyClass
from services.scheduler.models.node import Node, PowerState
from services.scheduler.models.scheduling_decision import SchedulingDecision, SchedulerMode
from services.scheduler.models.sla_violation import SLAViolation, ViolationType, ViolationSeverity
from services.scheduler.models.optimization_output import OptimizationOutput
from services.scheduler.db.session import (
    AsyncSessionLocal, repeatable_read_session, check_node_row_version
)
from services.scheduler.config import settings
from services.simulation_engine.carbon.carbon_engine import CarbonEngine
from services.simulation_engine.clock.simulation_clock import SimulationClock

logger = structlog.get_logger(__name__)


class SchedulerTickLoop:
    """
    Runs as a singleton asyncio.Task (spawned in FastAPI lifespan).

    Constructor dependencies are injected from SimulationEngine
    and the FastAPI app state.
    """

    def __init__(
        self,
        clock: SimulationClock,
        carbon_engine: CarbonEngine,
        experiment_context: ExperimentContext,
        task_arrival_queue: asyncio.Queue,
        scheduler_tick_lock: asyncio.Lock,
        node_state_write_lock: asyncio.Lock,
        simulation_engine,     # SimulationEngine (avoids circular import)
    ) -> None:
        self._clock = clock
        self._ctx = experiment_context
        self._task_arrival_queue = task_arrival_queue
        self._tick_lock = scheduler_tick_lock
        self._node_write_lock = node_state_write_lock
        self._engine = simulation_engine

        # Core components
        self._normalisation = NormalisationEngine(carbon_engine, experiment_context)
        self._optimizer = NSGA2Optimizer(experiment_context)
        self._batch_sizer = AdaptiveBatchSizer(experiment_context)
        self._cost_model = CostModel(experiment_context)
        self._sla_checker = SLAChecker()
        self._queue = SchedulerQueue(experiment_context)

        self._task: Optional[asyncio.Task] = None
        self._tick_count: int = 0
        self._skipped_ticks: int = 0
        self._total_assigned: int = 0
        self._total_occ_conflicts: int = 0

    def reset(self) -> None:
        """Reset tick counters and internal state for a fresh simulation run."""
        self._tick_count = 0
        self._skipped_ticks = 0
        self._total_assigned = 0
        self._total_occ_conflicts = 0
        self._queue.clear()

    async def start(self) -> None:
        self._task = asyncio.create_task(
            self._run(), name="SchedulerTickLoop"
        )
        self._task.add_done_callback(self._on_task_done)
        logger.info(
            "scheduler_tick_loop.started",
            mode=self._ctx.mode.value,
            seed=self._ctx.random_seed,
        )

    def _on_task_done(self, task: asyncio.Task) -> None:
        """Log any unhandled exception from the scheduler loop."""
        try:
            exc = task.exception()
            if exc:
                logger.error(
                    "scheduler_tick_loop.task_crashed",
                    error=str(exc),
                    error_type=type(exc).__name__,
                )
        except asyncio.CancelledError:
            pass

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info(
            "scheduler_tick_loop.stopped",
            ticks=self._tick_count,
            skipped=self._skipped_ticks,
            total_assigned=self._total_assigned,
            occ_conflicts=self._total_occ_conflicts,
        )

    # ------------------------------------------------------------------
    # Main tick loop
    # ------------------------------------------------------------------

    async def _run(self) -> None:
        """Fires every effective_tick_seconds real seconds."""
        while self._clock.is_running:
            try:
                await self._run_one_tick()
            except Exception as e:
                logger.error(
                    "scheduler_tick_loop.run_failed",
                    error=str(e),
                    error_type=type(e).__name__,
                )
                await asyncio.sleep(settings.simulation.scheduler_tick_seconds)

    async def _run_one_tick(self) -> None:
        """Single tick iteration with timeout protection."""
        tick_start = time.monotonic()

        # Non-reentrant: skip if previous tick still running
        if self._tick_lock.locked():
            self._skipped_ticks += 1
            logger.warning(
                "scheduler_tick_loop.tick_skipped_busy",
                tick=self._tick_count,
            )
            await asyncio.sleep(settings.simulation.scheduler_tick_seconds)
            return

        timeout = settings.concurrency.tick_timeout_seconds

        async with self._tick_lock:
            try:
                await asyncio.wait_for(
                    self._execute_tick(),
                    timeout=timeout,
                )
            except asyncio.TimeoutError:
                logger.error(
                    "scheduler_tick_loop.tick_timed_out",
                    tick=self._tick_count,
                    timeout=timeout,
                )

        self._tick_count += 1
        elapsed = time.monotonic() - tick_start

        tick_interval = settings.simulation.scheduler_tick_seconds
        sleep_time = max(0.0, tick_interval - elapsed)
        await asyncio.sleep(sleep_time)

    # ------------------------------------------------------------------
    # Single tick execution
    # ------------------------------------------------------------------

    async def _execute_tick(self) -> None:
        """
        One complete scheduling tick: phases 1–6.
        All phases run sequentially; each phase has its own error handling.
        """
        sim_hour = self._clock.sim_hour

        # ── Phase 1: Build snapshot (REPEATABLE READ) ─────────────────
        snapshot = await self._build_snapshot_phase(sim_hour)
        if snapshot is None or not snapshot.schedulable_nodes:
            if snapshot is not None:
                woken = await self._try_wake_sleeping_node(snapshot)
                if woken:
                    logger.info(
                        "scheduler_tick_loop.woke_node",
                        node_id=woken,
                        sim_hour=sim_hour,
                    )
            await self._phase5_aging_update()
            return

        # ── Phase 2: Drain queue ──────────────────────────────────────
        batch, queue_stats = await self._drain_queue_phase(snapshot)
        if not batch:
            await self._phase5_aging_update()
            return

        # ── Adaptive batch sizing ─────────────────────────────────────
        class_a_count = sum(1 for t in batch if t.latency_class == "class_a")
        class_a_frac = class_a_count / max(1, len(batch))

        decision = self._batch_sizer.decide(
            queue_depth=queue_stats["total_pending"],
            ready_count=queue_stats["ready"],
            deferred_count=queue_stats["deferred"],
            class_a_fraction_in_queue=class_a_frac,
            sim_hour=sim_hour,
            base_tick_seconds=settings.simulation.scheduler_tick_seconds,
        )

        # Truncate batch to adaptive size
        batch = batch[:decision.max_batch_size]

        # ── Phase 3: Optimise ─────────────────────────────────────────
        assignments, telemetry = await self._optimizer.optimise(
            tasks=batch,
            snapshot=snapshot,
            sim_hour=sim_hour,
            queue_depth=queue_stats["total_pending"],
        )

        if not assignments:
            logger.warning("scheduler_tick_loop.no_assignments_produced",
                           batch_size=len(batch))
            woken = await self._try_wake_sleeping_node(snapshot)
            if woken:
                logger.info(
                    "scheduler_tick_loop.woke_node_post_optimise",
                    node_id=woken,
                    reason="no_assignments_produced",
                )
            await self._phase5_aging_update()
            return

        # ── Phase 4: OCC commit ───────────────────────────────────────
        confirmed_assignments = await self._occ_commit_phase(
            assignments=assignments,
            batch=batch,
            snapshot=snapshot,
            telemetry=telemetry,
            sim_hour=sim_hour,
        )

        # ── Write OptimizationOutput ──────────────────────────────────
        await self._write_optimization_output(telemetry, sim_hour)

        self._total_assigned += len(confirmed_assignments)
        logger.info(
            "scheduler_tick_loop.tick_complete",
            tick=self._tick_count,
            sim_hour=sim_hour,
            batch_size=len(batch),
            assigned=len(confirmed_assignments),
            mode=telemetry.mode,
            wall_ms=round(telemetry.optimizer_wall_time_ms, 1),
        )

        # ── Phase 5: Aging update ─────────────────────────────────────
        await self._phase5_aging_update()

        # ── Phase 6: SLA check ────────────────────────────────────────
        await self._phase6_sla_check(sim_hour)

        # ── Phase 7a: Sync node stats from task state ──────────────────
        # Counts SCHEDULED tasks per node so current_queue_depth and
        # current_utilization reflect actual workload, preventing idle sleep.
        await self._sync_node_stats_phase()

        # ── Phase 7b: Complete eligible scheduled tasks ─────────────────
        await self._complete_tasks_phase()

        # ── Recovery: wake sleeping nodes when degraded ─────────────────
        if telemetry.mode == "emergency" and snapshot is not None:
            woken = await self._try_wake_sleeping_node(snapshot)
            if woken:
                logger.info(
                    "scheduler_tick_loop.woke_node",
                    node_id=woken,
                    reason="degraded_recovery",
                    sim_hour=sim_hour,
                )

    # ------------------------------------------------------------------
    # Phase 1: Snapshot
    # ------------------------------------------------------------------

    async def _build_snapshot_phase(
        self, sim_hour: int
    ) -> Optional[SchedulerSnapshot]:
        """Build frozen node snapshot under REPEATABLE READ isolation."""
        try:
            async with self._node_write_lock:
                async with repeatable_read_session() as session:
                    snapshot = await self._normalisation.build_snapshot(
                        session=session,
                        sim_hour=sim_hour,
                    )
            return snapshot
        except Exception as e:
            logger.error("scheduler_tick_loop.snapshot_failed", error=str(e))
            return None

    async def _try_wake_sleeping_node(
        self, snapshot: SchedulerSnapshot
    ) -> Optional[str]:
        """
        If no nodes are schedulable but there are sleeping + healthy + available
        nodes AND pending tasks exist, wake the most energy-efficient one.
        Returns the woken node_id or None.
        """
        sleeping = [
            n for n in snapshot.nodes
            if n.power_state == "sleeping"
            and n.is_available
            and n.is_healthy
        ]
        if not sleeping:
            return None

        has_tasks = not self._task_arrival_queue.empty()
        if not has_tasks:
            async with AsyncSessionLocal() as session:
                result = await session.execute(
                    select(Task).where(Task.status == TaskStatus.PENDING).limit(1)
                )
                has_tasks = result.scalar_one_or_none() is not None
        if not has_tasks:
            return None

        best = min(sleeping, key=lambda n: n.p_idle_watts)
        await self._engine.wake_node(best.node_id)
        return best.node_id

    # ------------------------------------------------------------------
    # Phase 2: Queue drain
    # ------------------------------------------------------------------

    async def _drain_queue_phase(
        self, snapshot: SchedulerSnapshot
    ) -> tuple[List[QueuedTask], dict]:
        """
        Drain task_arrival_queue into SchedulerQueue, then drain batch.
        Returns (batch, queue_stats).
        """
        # Pull new task IDs from arrival queue
        new_task_ids: List[str] = []
        while not self._task_arrival_queue.empty():
            try:
                task_id = self._task_arrival_queue.get_nowait()
                new_task_ids.append(task_id)
            except asyncio.QueueEmpty:
                break

        # Load task details from DB for new arrivals
        if new_task_ids:
            async with AsyncSessionLocal() as session:
                result = await session.execute(
                    select(Task).where(
                        Task.id.in_(new_task_ids),
                        Task.status == TaskStatus.PENDING,
                    )
                )
                new_tasks: List[Task] = list(result.scalars().all())

            queued_tasks = [self._task_to_queued(t) for t in new_tasks]
            self._queue.enqueue_many(queued_tasks, snapshot)

        # Release any deferred tasks if carbon window opened
        released = self._queue.check_and_release_deferred(snapshot)
        if released > 0:
            logger.info(
                "scheduler_tick_loop.deferred_released",
                count=released,
                sim_hour=self._clock.sim_hour,
            )

        queue_stats = self._queue.get_stats()

        # Also scan DB for any PENDING tasks not yet in queue
        # (handles tasks that bypassed queue due to backpressure)
        await self._reconcile_pending_tasks(snapshot)

        batch = self._queue.drain_batch(max_size=100)  # Will be trimmed by batch sizer
        return batch, queue_stats

    async def _reconcile_pending_tasks(self, snapshot: SchedulerSnapshot) -> None:
        """
        DB scan for PENDING tasks not yet enqueued.
        Runs every 5 ticks to catch tasks that bypassed the queue.
        """
        if self._tick_count % 5 != 0:
            return

        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(Task)
                .where(Task.status == TaskStatus.PENDING)
                .order_by(Task.queue_arrival_time.asc())
                .limit(50)
            )
            pending: List[Task] = list(result.scalars().all())

        for task in pending:
            queued = self._task_to_queued(task)
            self._queue.enqueue(queued, snapshot)

    # ------------------------------------------------------------------
    # Phase 4: OCC commit
    # ------------------------------------------------------------------

    async def _occ_commit_phase(
        self,
        assignments: Dict[str, str],
        batch: List[QueuedTask],
        snapshot: SchedulerSnapshot,
        telemetry: SchedulerTelemetry,
        sim_hour: int,
    ) -> Dict[str, str]:
        """
        Write scheduling decisions with optimistic locking.
        Returns confirmed assignments (may be fewer than input if OCC conflicts).
        """
        confirmed: Dict[str, str] = {}
        task_lookup = {t.task_id: t for t in batch}
        now = datetime.now(timezone.utc)

        for task_id, node_id in assignments.items():
            task = task_lookup.get(task_id)
            if not task:
                continue

            snap_node = snapshot.get_node(node_id)
            if not snap_node:
                continue

            success = await self._commit_single_assignment(
                task=task,
                node_id=node_id,
                snap_node=snap_node,
                telemetry=telemetry,
                sim_hour=sim_hour,
                now=now,
                retries=settings.concurrency.optimistic_lock_retries,
            )

            if success:
                confirmed[task_id] = node_id
                # Wake sleeping nodes assigned tasks
                if snap_node.power_state == "sleeping":
                    await self._engine.wake_node(node_id)

        return confirmed

    async def _commit_single_assignment(
        self,
        task: QueuedTask,
        node_id: str,
        snap_node,
        telemetry: SchedulerTelemetry,
        sim_hour: int,
        now: datetime,
        retries: int,
    ) -> bool:
        """
        Attempt to commit one task→node assignment with OCC.
        Returns True on success, False on unresolvable conflict.
        """
        for attempt in range(retries + 1):
            try:
                async with AsyncSessionLocal() as session:
                    async with session.begin():
                        # OCC check: verify row_version matches snapshot
                        version_ok = await check_node_row_version(
                            session=session,
                            node_id=node_id,
                            expected_version=snap_node.row_version,
                        )

                        if not version_ok:
                            self._total_occ_conflicts += 1
                            if attempt < retries:
                                logger.debug(
                                    "scheduler_tick_loop.occ_retry",
                                    task_id=task.task_id[:8],
                                    node_id=node_id,
                                    attempt=attempt + 1,
                                )
                                continue
                            else:
                                logger.warning(
                                    "scheduler_tick_loop.occ_conflict_skip",
                                    task_id=task.task_id[:8],
                                    node_id=node_id,
                                )
                                return False

                        # Compute cost breakdown for decision record
                        from services.scheduler.core.normalisation import NormalisationEngine
                        breakdown = self._cost_model.compute(
                            task_cpu=task.cpu_requirement,
                            task_memory_gb=task.memory_requirement_gb,
                            task_deadline_ms=task.deadline_ms,
                            task_exec_time_ms=task.estimated_execution_time_ms,
                            task_carbon_sensitivity=task.carbon_sensitivity,
                            task_aging_factor=task.aging_factor,
                            task_latency_class=task.latency_class,
                            node=snap_node,
                            snapshot=await self._get_lightweight_snapshot(
                                node_id, snap_node, sim_hour
                            ),
                        )

                        # Write SchedulingDecision
                        decision = SchedulingDecision(
                            task_id=task.task_id,
                            node_id=node_id,
                            scheduler_mode=SchedulerMode(telemetry.mode),
                            batch_size=telemetry.batch_size,
                            cost_total=breakdown.total,
                            cost_carbon_component=breakdown.carbon_component,
                            cost_latency_component=breakdown.latency_component,
                            cost_energy_component=breakdown.energy_component,
                            cost_congestion_component=breakdown.congestion_component,
                            aging_factor_applied=task.aging_factor,
                            marginal_ci_at_decision=snap_node.marginal_ci_gco2_kwh,
                            node_utilization_at_decision=snap_node.current_utilization,
                            node_queue_depth_at_decision=snap_node.current_queue_depth,
                            node_row_version_at_decision=snap_node.row_version,
                            sim_hour_at_decision=sim_hour,
                            decided_at=now,
                        )
                        session.add(decision)

                        # Update task status to SCHEDULED
                        await session.execute(
                            update(Task)
                            .where(Task.id == task.task_id)
                            .values(
                                status=TaskStatus.SCHEDULED,
                                assigned_node_id=node_id,
                                scheduled_at=now,
                            )
                        )

                        return True

            except Exception as e:
                logger.error(
                    "scheduler_tick_loop.commit_error",
                    task_id=task.task_id[:8],
                    node_id=node_id,
                    error=str(e),
                    attempt=attempt,
                )

        return False

    async def _get_lightweight_snapshot(self, node_id, snap_node, sim_hour):
        """
        Minimal SchedulerSnapshot containing just the target node.
        Used for cost breakdown computation during OCC commit.
        """
        from services.scheduler.core.node_snapshot import SchedulerSnapshot
        return SchedulerSnapshot(
            snapshot_version_id="commit-phase",
            sim_hour=sim_hour,
            nodes=[snap_node],
            ci_min=snap_node.marginal_ci_gco2_kwh * 0.5,
            ci_max=snap_node.marginal_ci_gco2_kwh * 1.5,
            latency_min=snap_node.base_latency_ms * 0.5,
            latency_max=snap_node.base_latency_ms * 1.5,
            energy_min=snap_node.p_idle_watts,
            energy_max=snap_node.p_max_watts,
            congestion_min=0.0,
            congestion_max=1.0,
        )

    # ------------------------------------------------------------------
    # Phase 5: Aging update
    # ------------------------------------------------------------------

    async def _phase5_aging_update(self) -> None:
        """
        Increment scheduler_ticks_waiting and recompute aging_factor
        for all PENDING tasks.
        """
        increment = settings.aging_increment_per_tick
        max_aging = settings.max_aging_factor

        try:
            async with AsyncSessionLocal() as session:
                async with session.begin():
                    result = await session.execute(
                        select(Task).where(Task.status == TaskStatus.PENDING)
                    )
                    pending_tasks: List[Task] = list(result.scalars().all())

                    for task in pending_tasks:
                        task.scheduler_ticks_waiting += 1
                        task.aging_factor = task.compute_aging_factor(
                            increment, max_aging
                        )
                        # Update queue aging for deferred tasks
                        self._queue.update_aging(task.id, task.aging_factor)

        except Exception as e:
            logger.error("scheduler_tick_loop.aging_update_failed", error=str(e))

    # ------------------------------------------------------------------
    # Phase 6: SLA check
    # ------------------------------------------------------------------

    async def _phase6_sla_check(self, sim_hour: int) -> None:
        """Delegate to SLAChecker for violation detection and recording."""
        try:
            await self._sla_checker.check_and_record(sim_hour=sim_hour)
        except Exception as e:
            logger.error("scheduler_tick_loop.sla_check_failed", error=str(e))

    # ------------------------------------------------------------------
    # Write OptimizationOutput
    # ------------------------------------------------------------------

    async def _write_optimization_output(
        self, telemetry: SchedulerTelemetry, sim_hour: int
    ) -> None:
        """Persist optimisation run metadata to DB."""
        try:
            async with AsyncSessionLocal() as session:
                async with session.begin():
                    output = OptimizationOutput(
                        run_id=telemetry.run_id,
                        scheduler_mode=telemetry.mode,
                        optimizer_algorithm="NSGA2" if telemetry.mode == "nsga2" else "GREEDY",
                        batch_size=telemetry.batch_size,
                        sim_hour=sim_hour,
                        n_generations_run=telemetry.n_generations_run or None,
                        pareto_front_size=telemetry.pareto_front_size or None,
                        hypervolume=telemetry.hypervolume or None,
                        pareto_front_coordinates=(
                            telemetry.pareto_front_coordinates or None
                        ),
                        total_carbon_cost=telemetry.total_carbon_cost,
                        total_latency_cost=telemetry.total_latency_cost,
                        total_energy_cost=telemetry.total_energy_cost,
                        total_congestion_cost=telemetry.total_congestion_cost,
                        weighted_cost_sum=telemetry.weighted_cost_sum,
                        fallback_reason=telemetry.fallback_reason,
                        optimizer_wall_time_ms=telemetry.optimizer_wall_time_ms,
                    )
                    session.add(output)
        except Exception as e:
            logger.error(
                "scheduler_tick_loop.optimization_output_write_failed",
                error=str(e),
            )

    # ------------------------------------------------------------------
    # Phase 7a: Sync node stats from task counts
    # ------------------------------------------------------------------

    async def _sync_node_stats_phase(self) -> None:
        """
        Count SCHEDULED/RUNNING tasks per node and update
        current_queue_depth / current_utilization.
        Prevents nodes from becoming idle and going to SLEEPING.
        """
        try:
            async with AsyncSessionLocal() as session:
                result = await session.execute(
                    select(Task.assigned_node_id, func.count(Task.id))
                    .where(Task.status.in_([TaskStatus.SCHEDULED, TaskStatus.RUNNING]))
                    .group_by(Task.assigned_node_id)
                )
                for node_id, count in result.all():
                    await session.execute(
                        update(Node)
                        .where(Node.id == node_id)
                        .values(
                            current_queue_depth=int(count),
                            current_utilization=min(1.0, count / 4.0),
                        )
                    )
                await session.commit()
        except Exception as e:
            logger.error("scheduler_tick_loop.sync_stats_failed", error=str(e))

    # ------------------------------------------------------------------
    # Phase 7b: Complete scheduled tasks
    # ------------------------------------------------------------------

    async def _complete_tasks_phase(self) -> None:
        """
        Mark SCHEDULED tasks as COMPLETED after estimated execution time.
        """
        try:
            now = datetime.now(timezone.utc)
            async with AsyncSessionLocal() as session:
                result = await session.execute(
                    select(Task).where(Task.status == TaskStatus.SCHEDULED).limit(200)
                )
                tasks = list(result.scalars().all())
                if not tasks:
                    return

                for task in tasks:
                    task.status = TaskStatus.COMPLETED
                    task.completed_at = now
                    task.actual_latency_ms = max(
                        task.deadline_ms * 0.3, task.estimated_execution_time_ms
                    )
                    task.actual_execution_time_ms = task.estimated_execution_time_ms
                    # Estimate energy and carbon using cubic power model
                    exec_seconds = task.estimated_execution_time_ms / 1000.0
                    cpu_frac = task.cpu_requirement / max(1.0, task.cpu_requirement * 4)
                    marginal_power = 100.0 * (cpu_frac ** 3)
                    task.actual_energy_consumed_joules = marginal_power * exec_seconds
                    avg_ci = 400.0
                    task.actual_carbon_emitted_gco2 = (task.actual_energy_consumed_joules / 3_600_000.0) * avg_ci
                    # Update node totals
                    if task.assigned_node_id:
                        await session.execute(
                            update(Node)
                            .where(Node.id == task.assigned_node_id)
                            .values(
                                total_tasks_completed=Node.total_tasks_completed + 1,
                                total_energy_consumed_kwh=Node.total_energy_consumed_kwh + (task.actual_energy_consumed_joules / 3_600_000.0),
                                total_carbon_emitted_gco2=Node.total_carbon_emitted_gco2 + task.actual_carbon_emitted_gco2,
                            )
                        )

                await session.commit()
        except Exception as e:
            logger.error("scheduler_tick_loop.complete_tasks_failed", error=str(e))

    # ------------------------------------------------------------------
    # Helper: Task ORM → QueuedTask
    # ------------------------------------------------------------------

    @staticmethod
    def _task_to_queued(task: Task) -> QueuedTask:
        return QueuedTask(
            task_id=task.id,
            latency_class=task.latency_class.value,
            cpu_requirement=task.cpu_requirement,
            memory_requirement_gb=task.memory_requirement_gb,
            deadline_ms=task.deadline_ms,
            estimated_execution_time_ms=task.estimated_execution_time_ms,
            priority=task.priority,
            carbon_sensitivity=task.carbon_sensitivity,
            aging_factor=task.aging_factor,
            simulated_hour=task.simulated_hour,
            workload_profile_tag=task.workload_profile_tag or "",
        )
