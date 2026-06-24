"""
services/scheduler/core/emergency_scheduler.py

EmergencyScheduler — fast latency-first heuristic for degraded conditions.

Triggered when (any condition):
  - NSGA-II timeout exceeded
  - Queue overload (already handled by greedy_overload)
  - Multiple simultaneous node failures (>= 50% of nodes unavailable)
  - Scheduler tick loop detects repeated OCC conflicts (>= 3 in one tick)

Design philosophy:
  In an emergency, SLA violations are imminent. The primary goal is
  to clear Class A tasks as fast as possible regardless of carbon cost.
  Class B tasks are either assigned to any available node or re-queued.

Algorithm (O(N) per task — guaranteed < 5ms for MVP scale):
  1. Sort all Class A tasks by deadline (EDF)
  2. For each Class A task: assign to the node with minimum latency
     that can fit the task (no carbon consideration)
  3. For each Class B task: assign to the node with most available CPU
     (fast bin-packing, no carbon consideration)
  4. Return assignments + emergency telemetry

The emergency scheduler NEVER defers tasks. Carbon savings are
sacrificed entirely during emergencies to preserve SLA compliance.

Activation logging:
  Every emergency activation is logged as a SYSTEM_ALERT with:
  - trigger reason
  - number of unavailable nodes
  - tasks in queue
  This data appears in the dashboard as a red alert banner.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
import time
import structlog

from services.scheduler.core.node_snapshot import NodeSnapshot, SchedulerSnapshot
from services.scheduler.core.scheduler_queue import QueuedTask

logger = structlog.get_logger(__name__)


@dataclass
class EmergencyTelemetry:
    """Telemetry for one emergency scheduling run."""
    trigger_reason: str
    tasks_scheduled: int
    tasks_dropped: int
    unavailable_nodes: int
    total_nodes: int
    wall_time_ms: float
    class_a_scheduled: int
    class_b_scheduled: int
    sim_hour: int


class EmergencyScheduler:
    """
    Stateless latency-first scheduler for degraded conditions.
    All methods are pure functions of their inputs.
    """

    # Fraction of nodes unavailable to trigger emergency mode automatically
    EMERGENCY_NODE_FAILURE_THRESHOLD = 0.5

    @classmethod
    def should_activate(
        cls,
        snapshot: SchedulerSnapshot,
        consecutive_occ_conflicts: int = 0,
    ) -> Tuple[bool, str]:
        """
        Determine if emergency scheduler should activate.

        Returns (should_activate, reason_string).
        Called by SchedulerTickLoop before each optimisation attempt.
        """
        total = len(snapshot.nodes)
        if total == 0:
            return True, "no_nodes_registered"

        unavailable = sum(1 for n in snapshot.nodes if not n.is_schedulable)
        failure_fraction = unavailable / total

        if failure_fraction >= cls.EMERGENCY_NODE_FAILURE_THRESHOLD:
            return True, (
                f"node_failure_threshold: {unavailable}/{total} nodes unavailable "
                f"({failure_fraction:.0%})"
            )

        if consecutive_occ_conflicts >= 3:
            return True, (
                f"repeated_occ_conflicts: {consecutive_occ_conflicts} conflicts "
                f"in single tick"
            )

        return False, ""

    def schedule(
        self,
        tasks: List[QueuedTask],
        snapshot: SchedulerSnapshot,
        sim_hour: int,
        trigger_reason: str,
    ) -> Tuple[Dict[str, str], EmergencyTelemetry]:
        """
        Assign tasks using latency-first heuristic.

        Returns (assignments, telemetry).
        Logs a SYSTEM_ALERT for dashboard visibility.
        """
        start_time = time.monotonic()

        schedulable = snapshot.schedulable_nodes
        if not schedulable:
            logger.error(
                "emergency_scheduler.no_nodes",
                reason=trigger_reason,
                task_count=len(tasks),
            )
            return {}, EmergencyTelemetry(
                trigger_reason=trigger_reason,
                tasks_scheduled=0,
                tasks_dropped=len(tasks),
                unavailable_nodes=len(snapshot.nodes),
                total_nodes=len(snapshot.nodes),
                wall_time_ms=0.0,
                class_a_scheduled=0,
                class_b_scheduled=0,
                sim_hour=sim_hour,
            )

        logger.warning(
            "emergency_scheduler.SYSTEM_ALERT",
            trigger_reason=trigger_reason,
            task_count=len(tasks),
            schedulable_nodes=len(schedulable),
            total_nodes=len(snapshot.nodes),
            sim_hour=sim_hour,
        )

        # Sort nodes by latency (ascending) — used for Class A
        nodes_by_latency = sorted(schedulable, key=lambda n: n.effective_latency_ms)
        # Sort nodes by available CPU (descending) — used for Class B
        nodes_by_cpu = sorted(
            schedulable,
            key=lambda n: n.available_cpu(),
            reverse=True
        )

        # Separate and sort tasks
        class_a = sorted(
            [t for t in tasks if t.latency_class == "class_a"],
            key=lambda t: t.deadline_ms  # EDF
        )
        class_b = sorted(
            [t for t in tasks if t.latency_class == "class_b"],
            key=lambda t: -t.aging_factor  # Most aged first
        )

        # Track per-node CPU committed in this batch
        node_committed_cpu: Dict[str, float] = {n.node_id: 0.0 for n in schedulable}

        assignments: Dict[str, str] = {}

        # ── Class A: latency-first ────────────────────────────────────
        for task in class_a:
            assigned = self._assign_latency_first(
                task, nodes_by_latency, node_committed_cpu
            )
            if assigned:
                assignments[task.task_id] = assigned
                node_committed_cpu[assigned] = (
                    node_committed_cpu.get(assigned, 0.0) + task.cpu_requirement
                )

        # ── Class B: max-CPU-first ────────────────────────────────────
        for task in class_b:
            assigned = self._assign_cpu_first(
                task, nodes_by_cpu, node_committed_cpu
            )
            if assigned:
                assignments[task.task_id] = assigned
                node_committed_cpu[assigned] = (
                    node_committed_cpu.get(assigned, 0.0) + task.cpu_requirement
                )

        wall_ms = (time.monotonic() - start_time) * 1000.0
        class_a_sched = sum(
            1 for tid in assignments if any(t.task_id == tid and t.latency_class == "class_a"
                                           for t in class_a)
        )

        telemetry = EmergencyTelemetry(
            trigger_reason=trigger_reason,
            tasks_scheduled=len(assignments),
            tasks_dropped=len(tasks) - len(assignments),
            unavailable_nodes=sum(1 for n in snapshot.nodes if not n.is_schedulable),
            total_nodes=len(snapshot.nodes),
            wall_time_ms=round(wall_ms, 2),
            class_a_scheduled=class_a_sched,
            class_b_scheduled=len(assignments) - class_a_sched,
            sim_hour=sim_hour,
        )

        logger.warning(
            "emergency_scheduler.completed",
            assigned=len(assignments),
            dropped=telemetry.tasks_dropped,
            wall_ms=round(wall_ms, 2),
        )

        return assignments, telemetry

    # ------------------------------------------------------------------
    # Private assignment helpers
    # ------------------------------------------------------------------

    def _assign_latency_first(
        self,
        task: QueuedTask,
        nodes_by_latency: List[NodeSnapshot],
        committed_cpu: Dict[str, float],
    ) -> Optional[str]:
        """
        Assign task to lowest-latency feasible node.
        Feasibility: latency < deadline AND available CPU >= requirement.
        """
        for node in nodes_by_latency:
            # Latency check for Class A
            if node.effective_latency_ms >= task.deadline_ms:
                continue   # All subsequent nodes will be slower (sorted)

            available = node.available_cpu() - committed_cpu.get(node.node_id, 0.0)
            if available >= task.cpu_requirement:
                return node.node_id

        # No feasible node found: assign to absolute lowest latency
        # even if it means slight overload (better than SLA miss)
        for node in nodes_by_latency:
            if node.effective_latency_ms < task.deadline_ms:
                return node.node_id

        # Total failure: return first schedulable node
        return nodes_by_latency[0].node_id if nodes_by_latency else None

    def _assign_cpu_first(
        self,
        task: QueuedTask,
        nodes_by_cpu: List[NodeSnapshot],
        committed_cpu: Dict[str, float],
    ) -> Optional[str]:
        """
        Assign Class B task to node with most available CPU.
        No latency constraint for Class B in emergency mode.
        """
        for node in nodes_by_cpu:
            available = node.available_cpu() - committed_cpu.get(node.node_id, 0.0)
            if available >= task.cpu_requirement:
                return node.node_id

        # Fallback: first schedulable node
        return nodes_by_cpu[0].node_id if nodes_by_cpu else None
