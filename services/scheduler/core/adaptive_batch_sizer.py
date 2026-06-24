"""
services/scheduler/core/adaptive_batch_sizer.py

AdaptiveBatchSizer — replaces static batch thresholds with dynamic
sizing that responds to current queue and carbon conditions.

Tier 1 requirement: "High queue congestion should trigger shorter,
greedy intervals; low load allows larger optimization windows."

Sizing logic:
  The batch size is a function of:
    1. Current queue depth (more tasks → smaller batch to prevent latency)
    2. Current sim hour (daytime peak → tighter batches; overnight → larger)
    3. Fraction of tasks that are Class A (more Class A → tighter batches)

  Three operating regimes:
    OVERLOAD:  queue > task_threshold → minimal batch (flush Class A only)
    NORMAL:    queue between 0.3×threshold and threshold → standard batch
    IDLE:      queue < 0.3×threshold → allow larger NSGA-II windows

  Tick interval is also adjusted:
    OVERLOAD:  shorten tick to half (faster scheduling cadence)
    IDLE:      allow tick up to 2× standard (saves CPU for other loops)
"""

from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
from typing import Optional
import structlog

logger = structlog.get_logger(__name__)


class QueueRegime(str, Enum):
    OVERLOAD = "overload"
    NORMAL = "normal"
    IDLE = "idle"


@dataclass(frozen=True)
class BatchDecision:
    """
    Output of AdaptiveBatchSizer.decide().
    Tells the SchedulerTickLoop how to configure this tick.
    """
    regime: QueueRegime
    max_batch_size: int
    effective_tick_seconds: float
    use_nsga2: bool        # False → use greedy regardless of batch size
    reason: str


class AdaptiveBatchSizer:
    """
    Stateless decision engine for batch sizing.
    All methods are pure functions of their inputs.
    """

    def __init__(self, experiment_context) -> None:
        self._ctx = experiment_context

    def decide(
        self,
        queue_depth: int,
        ready_count: int,
        deferred_count: int,
        class_a_fraction_in_queue: float,
        sim_hour: int,
        base_tick_seconds: float,
    ) -> BatchDecision:
        """
        Determine batch size, tick interval, and algorithm for this tick.

        Args:
          queue_depth:              Total pending tasks (ready + deferred)
          ready_count:              Tasks ready for immediate scheduling
          deferred_count:           Tasks in carbon-deferred queue
          class_a_fraction_in_queue: Fraction of ready tasks that are Class A
          sim_hour:                 Current simulated hour
          base_tick_seconds:        Configured scheduler_tick_seconds
        """
        task_threshold = self._ctx.nsga2_task_threshold
        min_batch = self._ctx.nsga2_min_batch

        # ── Determine queue regime ────────────────────────────────────────
        overload_threshold = task_threshold
        idle_threshold = int(task_threshold * 0.3)

        if queue_depth > overload_threshold:
            regime = QueueRegime.OVERLOAD
        elif queue_depth < idle_threshold:
            regime = QueueRegime.IDLE
        else:
            regime = QueueRegime.NORMAL

        # ── Batch size ───────────────────────────────────────────────────
        if regime == QueueRegime.OVERLOAD:
            # Clear as much as possible but prioritise throughput over quality
            max_batch_size = min(ready_count, task_threshold)
            use_nsga2 = False
            effective_tick = base_tick_seconds * 0.5   # Faster cadence

        elif regime == QueueRegime.IDLE:
            # Allow larger NSGA-II windows during quiet periods
            # Cap at 3× min_batch for overnight batch processing
            overnight_boost = 3 if (0 <= sim_hour < 6 or 22 <= sim_hour < 24) else 1
            max_batch_size = min(
                ready_count,
                min_batch * overnight_boost * 2,
            )
            max_batch_size = max(max_batch_size, min_batch)
            use_nsga2 = ready_count >= min_batch
            effective_tick = base_tick_seconds * 1.5   # Slower cadence during idle

        else:  # NORMAL
            # Standard operation
            max_batch_size = min(
                ready_count,
                int(task_threshold * 0.6),
            )
            max_batch_size = max(max_batch_size, min_batch)
            use_nsga2 = ready_count >= min_batch
            effective_tick = base_tick_seconds

        # ── Class A override: if >50% Class A, always use greedy for speed ──
        if class_a_fraction_in_queue > 0.5 and regime != QueueRegime.IDLE:
            use_nsga2 = False
            reason = (
                f"regime={regime.value} batch={max_batch_size} "
                f"class_a_heavy={class_a_fraction_in_queue:.1%}_→_greedy"
            )
        else:
            reason = f"regime={regime.value} batch={max_batch_size}"

        decision = BatchDecision(
            regime=regime,
            max_batch_size=max(1, max_batch_size),
            effective_tick_seconds=effective_tick,
            use_nsga2=use_nsga2,
            reason=reason,
        )

        if regime != QueueRegime.NORMAL:
            logger.info(
                "adaptive_batch_sizer.non_normal_regime",
                regime=regime.value,
                queue_depth=queue_depth,
                batch_size=decision.max_batch_size,
                use_nsga2=use_nsga2,
                tick_s=round(effective_tick, 2),
            )

        return decision
