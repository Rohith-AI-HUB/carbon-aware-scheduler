"""
services/scheduler/core/node_snapshot.py

NodeSnapshot — immutable frozen view of node state at the moment the
scheduler reads it for cost evaluation.

Addresses Tier 1: Formal Snapshot Isolation.

The scheduler NEVER reads Node ORM objects directly during optimisation.
It works exclusively on NodeSnapshot objects produced by a single
consistent read at the start of each tick. This prevents dirty reads
from concurrent NodeStateUpdaterLoop writes during NSGA-II execution.

OCC (Optimistic Concurrency Control) protocol:
  1. Snapshot phase: read all nodes into NodeSnapshot objects,
     recording row_version for each.
  2. Optimisation phase: NSGA-II/greedy runs on snapshots only.
     No DB access during this phase.
  3. Commit phase: before writing each assignment, verify that
     node.row_version still matches snapshot.row_version.
     If mismatch → assignment retried once with fresh snapshot,
     then skipped on second conflict.

NodeSnapshot also carries:
  - current carbon intensity (with optional forecast_error noise injected)
  - computed congestion_penalty (normalised [0,1])
  - is_healthy flag (False if node has failed in FAILURE mode)
  - migration_penalty_ms (extra latency if tasks must be migrated here)
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional, List
import random


@dataclass(frozen=True)
class NodeSnapshot:
    """
    Immutable view of one node's state at snapshot time.

    All fields are primitive types (no ORM objects) to ensure
    this can be safely passed to pymoo's numpy-based optimisation
    without SQLAlchemy lazy-load surprises.
    """
    # Identity
    node_id: str
    node_type: str           # "edge" | "cloud"
    region: str
    display_name: str

    # Hardware capacity
    cpu_capacity: float
    memory_capacity_gb: float
    max_queue_depth: int

    # Power model parameters (needed by cost model)
    p_idle_watts: float
    p_max_watts: float

    # Network
    base_latency_ms: float
    latency_jitter_ms: float

    # Volatile state at snapshot time
    current_utilization: float
    current_queue_depth: int
    current_power_watts: float
    power_state: str         # "active" | "sleeping" | "waking"
    is_available: bool

    # OCC version
    row_version: int

    # Carbon intensity at snapshot time
    marginal_ci_gco2_kwh: float
    renewable_fraction: float
    forecast_ci_1h: float
    congestion_penalty: float = 0.0   # Normalised [0.0, 1.0]
    forecast_confidence: float = 0.8  # Grid forecast reliability [0.0, 1.0]

    # Fields with defaults MUST come after all non-default fields
    is_healthy: bool = True
    migration_penalty_ms: float = 0.0
    snapshot_version_id: str = ""
    snapshot_sim_hour: int = 0

    @property
    def confidence_weighted_forecast_ci(self) -> float:
        """
        Confidence-weighted effective CI for deferred queue decisions.
        When forecast_confidence is low (high-variability grids), the
        scheduler falls back toward current marginal CI rather than
        trusting the uncertain 1h-ahead forecast.

        Used by SchedulerQueue._should_defer() to decide whether it is
        actually safe to defer a task in expectation of a low-carbon window.
        """
        return (
            self.forecast_confidence * self.forecast_ci_1h
            + (1.0 - self.forecast_confidence) * self.marginal_ci_gco2_kwh
        )

    @property
    def is_schedulable(self) -> bool:
        """
        True if this node can accept new task assignments.
        Combines availability, health, and power state.
        """
        return (
            self.is_available
            and self.is_healthy
            and self.power_state in ("active", "waking")
        )

    @property
    def effective_latency_ms(self) -> float:
        """
        Base latency including jitter (deterministic for snapshot).
        Jitter is pre-sampled at snapshot creation time.
        """
        return self.base_latency_ms + self.migration_penalty_ms

    def available_cpu(self) -> float:
        """CPU cores not yet committed by queued tasks."""
        committed = self.current_utilization * self.cpu_capacity
        return max(0.0, self.cpu_capacity - committed)

    def can_fit_task(self, cpu_requirement: float, memory_requirement_gb: float) -> bool:
        """
        Quick feasibility check before cost evaluation.
        Avoids computing cost for clearly infeasible assignments.
        """
        if not self.is_schedulable:
            return False
        if self.available_cpu() < cpu_requirement:
            return False
        # Queue depth check (rough memory proxy via queue capacity)
        if self.current_queue_depth >= self.max_queue_depth:
            return False
        return True


@dataclass
class SchedulerSnapshot:
    """
    Complete frozen state of the scheduling environment for one tick.

    Contains:
      - All node snapshots (indexed by node_id for O(1) lookup)
      - Normalisation bounds (min/max per objective for Min-Max scaling)
      - snapshot_version_id: used for OCC verification

    The normalisation bounds are computed from the current snapshot,
    not from historical data, ensuring the cost function always
    spans [0,1] regardless of absolute CI/latency values.
    """
    snapshot_version_id: str
    sim_hour: int
    nodes: List[NodeSnapshot]
    node_index: dict = field(default_factory=dict)   # node_id → NodeSnapshot

    # Normalisation bounds (computed by NormalisationEngine)
    ci_min: float = 0.0
    ci_max: float = 1.0
    latency_min: float = 0.0
    latency_max: float = 1.0
    energy_min: float = 0.0
    energy_max: float = 1.0
    congestion_min: float = 0.0
    congestion_max: float = 1.0

    def __post_init__(self) -> None:
        self.node_index = {n.node_id: n for n in self.nodes}

    @property
    def schedulable_nodes(self) -> List[NodeSnapshot]:
        return [n for n in self.nodes if n.is_schedulable]

    def get_node(self, node_id: str) -> Optional[NodeSnapshot]:
        return self.node_index.get(node_id)
