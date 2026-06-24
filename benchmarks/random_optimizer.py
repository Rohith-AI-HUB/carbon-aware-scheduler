"""
benchmarks/random_optimizer.py

RandomAssignmentOptimizer — drop-in replacement for NSGA2Optimizer
used in the "random" benchmark scenario.

Implements the exact same async interface as NSGA2Optimizer.optimise()
so it can be monkey-patched into SchedulerTickLoop:

    scheduler._optimizer = RandomAssignmentOptimizer(experiment_context)

Algorithm:
  For each task in the batch, collect all schedulable nodes that have
  enough CPU and memory, then pick one uniformly at random. Tasks with
  no feasible node are dropped (same behaviour as NSGA-II under overload).
  Carbon, latency, energy — all ignored.
"""

from __future__ import annotations

import random
import time
import uuid
from typing import Dict, List, Tuple

from services.scheduler.core.experiment_context import ExperimentContext
from services.scheduler.core.node_snapshot import SchedulerSnapshot
from services.scheduler.optimization.nsga2_optimizer import SchedulerTelemetry


class RandomAssignmentOptimizer:
    """
    Stateless random-assignment baseline.

    Implements the same coroutine interface as NSGA2Optimizer so that
    SchedulerTickLoop works without modification.
    """

    def __init__(self, experiment_context: ExperimentContext) -> None:
        self._ctx = experiment_context

    async def optimise(
        self,
        tasks: List,                # List[Task] ORM objects
        snapshot: SchedulerSnapshot,
        sim_hour: int,
        queue_depth: int,
    ) -> Tuple[Dict[str, str], SchedulerTelemetry]:
        """
        Randomly assign each task to a feasible node.

        Returns:
            assignments  — dict mapping task.id → node_id
            telemetry    — SchedulerTelemetry tagged with mode='greedy'
                           and fallback_reason='random_assignment'
        """
        t0 = time.monotonic()
        assignments: Dict[str, str] = {}

        # Pre-filter schedulable nodes once
        schedulable = [n for n in snapshot.nodes if n.is_schedulable]

        for task in tasks:
            feasible = [
                n for n in schedulable
                if n.can_fit_task(task.cpu_requirement, task.memory_requirement_gb)
            ]
            if feasible:
                chosen = random.choice(feasible)
                assignments[task.task_id] = chosen.node_id

        wall_ms = (time.monotonic() - t0) * 1000

        telemetry = SchedulerTelemetry(
            run_id               = str(uuid.uuid4()),
            mode                 = "greedy",          # closest DB enum value
            batch_size           = len(tasks),
            n_nodes_evaluated    = len(snapshot.nodes),
            optimizer_wall_time_ms = wall_ms,
            sim_hour             = sim_hour,
            fallback_reason      = "random_assignment",
            total_carbon_cost    = 0.0,
            total_latency_cost   = 0.0,
            total_energy_cost    = 0.0,
            total_congestion_cost= 0.0,
            weighted_cost_sum    = 0.0,
        )
        return assignments, telemetry

    # Required by SchedulerTickLoop for OCC tracking
    def record_occ_conflict(self) -> None:
        pass

    def reset_occ_conflicts(self) -> None:
        pass
