"""
services/scheduler/core/scheduler_queue.py

SchedulerQueue — priority queue with EDF, aging fairness, and
carbon-deferred execution for Class B tasks.

Tier 2 requirements addressed:
  - Class A: Earliest Deadline First (EDF) with priority boost
  - Class B: aging_factor fairness via modified priority scoring
  - Carbon-Aware Deferred Queue: holds Class B tasks whose
    carbon_sensitivity >= threshold until forecast_ci_1h drops
    below experiment_context.deferred_ci_threshold_gco2

Queue architecture:
  ready_queue:    Tasks cleared for immediate scheduling.
                  Sorted by (latency_class, effective_priority_score).
                  Class A always before Class B (EDF within class).

  deferred_queue: Class B tasks waiting for a low-carbon window.
                  Released to ready_queue when ANY schedulable node
                  has forecast_ci_1h < deferred_ci_threshold.

Effective priority score (lower = higher urgency):
  Class A: deadline_ms / (priority × 10)
           → shorter deadline AND higher priority → lower score → first
  Class B: (deadline_ms × 0.1) / (priority × aging_factor_bonus)
           → aging increases bonus → rises in queue over time

Deferred queue decision:
  A Class B task is deferred if ALL of:
    1. deferred_queue_enabled is True
    2. task.carbon_sensitivity >= 0.7  (strongly carbon-sensitive)
    3. ALL schedulable nodes have forecast_ci_1h > deferred_ci_threshold
    4. task.aging_factor < 0.3  (not yet near starvation — don't defer old tasks)

  Condition 4 ensures deferred tasks are eventually released even if
  carbon conditions never improve sufficiently.
"""

from __future__ import annotations
import heapq
from dataclasses import dataclass, field
from typing import List, Optional, Tuple, Dict
import structlog

from services.scheduler.core.node_snapshot import SchedulerSnapshot
from services.scheduler.core.experiment_context import ExperimentContext

logger = structlog.get_logger(__name__)

# Carbon sensitivity threshold above which Class B tasks enter deferred queue
DEFER_CARBON_SENSITIVITY_THRESHOLD = 0.7

# Aging factor above which deferred tasks are force-released to ready queue
DEFER_FORCE_RELEASE_AGING = 0.3


@dataclass
class QueuedTask:
    """
    Lightweight task descriptor for queue operations.
    Uses primitive types only (no ORM objects) for heap compatibility.
    """
    task_id: str
    latency_class: str          # "class_a" | "class_b"
    cpu_requirement: float
    memory_requirement_gb: float
    deadline_ms: float
    estimated_execution_time_ms: float
    priority: int
    carbon_sensitivity: float
    aging_factor: float
    simulated_hour: int
    workload_profile_tag: str

    # Computed at enqueue time; drives heap ordering
    priority_score: float = field(default=0.0)

    def compute_priority_score(self) -> float:
        """
        Lower score = higher urgency = dequeued first.

        Class A (EDF with priority boost):
          score = deadline_ms / (priority × 10)
          Range: (10ms deadline, priority=10) → 0.1  (most urgent)
                 (50ms deadline, priority=6)  → 0.83 (less urgent)

        Class B (aging fairness):
          score = (deadline_ms × 0.001) / (priority × max(aging_bonus, 0.1))
          Aging bonus = 1 + aging_factor × 2.0
          As aging_factor → 0.5: bonus → 2.0, score halves → rises in queue
        """
        if self.latency_class == "class_a":
            return self.deadline_ms / (self.priority * 10.0)
        else:
            aging_bonus = 1.0 + self.aging_factor * 2.0
            return (self.deadline_ms * 0.001) / (self.priority * aging_bonus)

    def __lt__(self, other: "QueuedTask") -> bool:
        """Heap comparison: lower priority_score = higher urgency."""
        if self.latency_class != other.latency_class:
            # Class A always before Class B
            return self.latency_class == "class_a"
        return self.priority_score < other.priority_score


class SchedulerQueue:
    """
    Manages two logical queues:
      ready_heap:    min-heap of QueuedTask, ordered by priority_score
      deferred_list: list of QueuedTask waiting for low-carbon windows

    Thread safety: designed for single-coroutine access (SchedulerTickLoop).
    No locking needed — asyncio is cooperative.
    """

    def __init__(self, experiment_context: ExperimentContext) -> None:
        self._ctx = experiment_context
        self._ready_heap: List[QueuedTask] = []    # heapq min-heap
        self._deferred_list: List[QueuedTask] = []
        self._task_ids_in_queue: set[str] = set()  # Deduplication guard

        # Stats
        self._total_enqueued: int = 0
        self._total_deferred: int = 0
        self._total_released: int = 0
        self._total_force_released: int = 0

    # ------------------------------------------------------------------
    # Enqueue
    # ------------------------------------------------------------------

    def enqueue(self, task: QueuedTask, snapshot: Optional[SchedulerSnapshot] = None) -> str:
        """
        Add a task to the appropriate queue.

        Returns: "ready" | "deferred" indicating which queue received it.
        """
        if task.task_id in self._task_ids_in_queue:
            logger.debug("scheduler_queue.duplicate_skip", task_id=task.task_id[:8])
            return "duplicate"

        task.priority_score = task.compute_priority_score()
        self._task_ids_in_queue.add(task.task_id)
        self._total_enqueued += 1

        # Determine if task should be deferred
        if self._should_defer(task, snapshot):
            self._deferred_list.append(task)
            self._total_deferred += 1
            logger.debug(
                "scheduler_queue.task_deferred",
                task_id=task.task_id[:8],
                carbon_sensitivity=task.carbon_sensitivity,
                latency_class=task.latency_class,
            )
            return "deferred"

        heapq.heappush(self._ready_heap, task)
        return "ready"

    def enqueue_many(
        self,
        tasks: List[QueuedTask],
        snapshot: Optional[SchedulerSnapshot] = None,
    ) -> Dict[str, int]:
        """Batch enqueue. Returns {"ready": n, "deferred": n}."""
        counts = {"ready": 0, "deferred": 0, "duplicate": 0}
        for task in tasks:
            result = self.enqueue(task, snapshot)
            counts[result] = counts.get(result, 0) + 1
        return counts

    # ------------------------------------------------------------------
    # Release deferred tasks
    # ------------------------------------------------------------------

    def check_and_release_deferred(self, snapshot: SchedulerSnapshot) -> int:
        """
        Check if any deferred tasks should be released to ready queue.

        Release conditions (either):
          A. Any schedulable node has confidence_weighted_forecast_ci < deferred_ci_threshold
             AND task is still low-aging (haven't waited too long)
             Using confidence-weighted CI means high-variability grids
             (IE-EIRGRID) won't trigger spurious releases on uncertain forecasts.
          B. Task aging_factor >= DEFER_FORCE_RELEASE_AGING
             (starvation prevention: release regardless of carbon conditions)

        Returns: number of tasks released.
        """
        if not self._deferred_list:
            return 0

        # Use confidence-weighted forecast CI for release decision (Fix #4)
        # This prevents releasing tasks based on unreliable wind-grid forecasts
        min_confidence_weighted_ci = min(
            (n.confidence_weighted_forecast_ci for n in snapshot.schedulable_nodes),
            default=float("inf"),
        )
        low_carbon_window_open = (
            min_confidence_weighted_ci < self._ctx.deferred_ci_threshold_gco2
        )

        still_deferred = []
        released_count = 0

        for task in self._deferred_list:
            force_release = task.aging_factor >= DEFER_FORCE_RELEASE_AGING
            carbon_release = low_carbon_window_open

            if force_release or carbon_release:
                # Update priority score (aging may have increased since deferral)
                task.priority_score = task.compute_priority_score()
                heapq.heappush(self._ready_heap, task)
                released_count += 1

                if force_release:
                    self._total_force_released += 1
                    logger.info(
                        "scheduler_queue.force_released_aging",
                        task_id=task.task_id[:8],
                        aging_factor=task.aging_factor,
                    )
                else:
                    self._total_released += 1
                    logger.debug(
                        "scheduler_queue.released_low_carbon",
                        task_id=task.task_id[:8],
                        min_forecast_ci=round(min_confidence_weighted_ci, 1),
                        threshold=self._ctx.deferred_ci_threshold_gco2,
                    )
            else:
                still_deferred.append(task)

        self._deferred_list = still_deferred
        return released_count

    # ------------------------------------------------------------------
    # Drain (used by SchedulerTickLoop)
    # ------------------------------------------------------------------

    def drain_batch(self, max_size: int) -> List[QueuedTask]:
        """
        Dequeue up to max_size tasks for scheduling.

        Order: Class A (EDF) first, then Class B (aging-adjusted priority).
        All Class A tasks are drained before any Class B task is taken,
        regardless of max_size — Class A is mission-critical.

        If there are more Class A tasks than max_size, only Class A
        tasks are returned (latency-critical tasks take full batch).
        """
        batch: List[QueuedTask] = []

        # First pass: drain all Class A tasks (up to max_size)
        class_a_tasks = []
        class_b_overflow = []

        while self._ready_heap and len(class_a_tasks) < max_size:
            task = heapq.heappop(self._ready_heap)
            if task.latency_class == "class_a":
                class_a_tasks.append(task)
            else:
                class_b_overflow.append(task)
                break  # Stop at first Class B — collect remaining Class A first

        # Collect any remaining Class A tasks
        temp_b = list(class_b_overflow)
        while self._ready_heap and len(class_a_tasks) < max_size:
            task = heapq.heappop(self._ready_heap)
            if task.latency_class == "class_a":
                class_a_tasks.append(task)
            else:
                temp_b.append(task)

        batch.extend(class_a_tasks)

        # Push Class B overflow back into heap
        for t in temp_b:
            heapq.heappush(self._ready_heap, t)

        # Second pass: fill remaining batch slots with Class B
        remaining_slots = max_size - len(batch)
        while self._ready_heap and remaining_slots > 0:
            task = heapq.heappop(self._ready_heap)
            batch.append(task)
            remaining_slots -= 1

        # Remove drained tasks from deduplication set
        for task in batch:
            self._task_ids_in_queue.discard(task.task_id)

        return batch

    def update_aging(self, task_id: str, new_aging_factor: float) -> None:
        """
        Update aging_factor for a task in the deferred queue.
        Called by AgingUpdaterLoop each tick.
        Note: ready_heap tasks are re-scored on next drain — this only
        updates deferred tasks where aging drives release decisions.
        """
        for task in self._deferred_list:
            if task.task_id == task_id:
                task.aging_factor = new_aging_factor
                task.priority_score = task.compute_priority_score()
                return

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def ready_count(self) -> int:
        return len(self._ready_heap)

    @property
    def deferred_count(self) -> int:
        return len(self._deferred_list)

    @property
    def total_pending(self) -> int:
        return self.ready_count + self.deferred_count

    def clear(self) -> None:
        """Drop all pending tasks and reset stats for a fresh run."""
        self._ready_heap.clear()
        self._deferred_list.clear()
        self._task_ids_in_queue.clear()
        self._total_enqueued = 0
        self._total_deferred = 0
        self._total_released = 0
        self._total_force_released = 0

    def get_stats(self) -> dict:
        return {
            "ready": self.ready_count,
            "deferred": self.deferred_count,
            "total_pending": self.total_pending,
            "total_enqueued": self._total_enqueued,
            "total_deferred": self._total_deferred,
            "total_released": self._total_released,
            "total_force_released": self._total_force_released,
        }

    # ------------------------------------------------------------------
    # Private
    # ------------------------------------------------------------------

    def _should_defer(
        self,
        task: QueuedTask,
        snapshot: Optional[SchedulerSnapshot],
    ) -> bool:
        """
        Decision function for deferred queue placement.
        Returns True only if all deferral conditions are met.
        """
        if not self._ctx.deferred_queue_enabled:
            return False
        if task.latency_class == "class_a":
            return False   # Never defer Class A
        if task.carbon_sensitivity < DEFER_CARBON_SENSITIVITY_THRESHOLD:
            return False   # Not carbon-sensitive enough to defer
        if task.aging_factor >= DEFER_FORCE_RELEASE_AGING:
            return False   # Already aged out — schedule immediately

        if snapshot is None:
            return False   # No snapshot → can't assess carbon conditions

        # Use confidence-weighted CI — prevents deferring based on low-confidence
        # forecasts from high-variability grids (Fix #4)
        min_confidence_weighted_ci = min(
            (n.confidence_weighted_forecast_ci for n in snapshot.schedulable_nodes),
            default=float("inf"),
        )
        if min_confidence_weighted_ci < self._ctx.deferred_ci_threshold_gco2:
            return False   # Confident low-carbon window already open — schedule now

        return True
