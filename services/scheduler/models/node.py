"""
Node ORM model — Patched for Pre-Installment-3 fixes.

Changes from Installment 2:
  - cpu_capacity: Integer → Float  (supports Kubernetes millicores, e.g. 0.5)
  - Added row_version: int column for optimistic locking (Category B fix)
  - Added composite indexes for scheduler hot-path queries
  - Static hardware profile fields annotated clearly vs volatile runtime fields
  - compute_current_power() remains a pure method (no DB side effects)

Node table design philosophy:
  We keep static + volatile fields in one table for MVP.
  The concurrency model (optimistic locking via row_version) makes this safe.
  If write contention becomes a bottleneck post-MVP, volatile fields
  (utilization, queue_depth, power_state) migrate to a Redis hash per node_id.
"""

from __future__ import annotations
from datetime import datetime, timezone
from typing import Optional, List, TYPE_CHECKING
from enum import Enum as PyEnum

from sqlalchemy import (
    String, Float, Integer, Boolean, DateTime,
    Enum, CheckConstraint, Index
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from services.scheduler.db.session import Base

if TYPE_CHECKING:
    from services.scheduler.models.scheduling_decision import SchedulingDecision
    from services.scheduler.models.carbon_metric import CarbonMetric
    from services.scheduler.models.energy_metric import EnergyMetric
    from services.scheduler.models.congestion_event import CongestionEvent


class NodeType(str, PyEnum):
    EDGE = "edge"
    CLOUD = "cloud"


class PowerState(str, PyEnum):
    SLEEPING = "sleeping"
    ACTIVE = "active"
    WAKING = "waking"    # Transient: wake-up energy spike in progress


class Node(Base):
    __tablename__ = "nodes"

    __table_args__ = (
        # Data integrity constraints
        CheckConstraint("cpu_capacity > 0", name="ck_node_cpu_positive"),
        CheckConstraint("memory_capacity_gb > 0", name="ck_node_memory_positive"),
        CheckConstraint(
            "current_utilization >= 0.0 AND current_utilization <= 1.0",
            name="ck_node_utilization_range"
        ),
        CheckConstraint("p_idle_watts > 0", name="ck_node_p_idle_positive"),
        CheckConstraint("p_max_watts > p_idle_watts", name="ck_node_p_max_greater"),

        # ── Category B fix: hot-path composite indexes ──────────────────
        # Index 1: Scheduler reads available nodes of a given type
        # Query pattern: WHERE node_type = ? AND is_available = true
        Index("ix_nodes_type_available", "node_type", "is_available"),

        # Index 2: Sleep manager scans for nodes to wake/sleep
        # Query pattern: WHERE power_state = ? AND node_type = ?
        Index("ix_nodes_power_state_type", "power_state", "node_type"),
    )

    # ── Identity ────────────────────────────────────────────────────────
    id: Mapped[str] = mapped_column(
        String(64), primary_key=True,
        comment="Human-readable: 'edge-node-01', 'cloud-node-us-east'"
    )
    display_name: Mapped[str] = mapped_column(String(128))
    node_type: Mapped[NodeType] = mapped_column(
        Enum(NodeType, name="node_type_enum"),
        nullable=False,
        index=True
    )
    region: Mapped[str] = mapped_column(
        String(64),
        comment="Geographic/logical region: 'us-east', 'eu-west', 'edge-site-1'"
    )

    # ── Static Hardware Profile (never changes after seeding) ───────────
    # PATCH: Float instead of Integer to support Kubernetes millicores
    # e.g. edge IoT node with 1.5 vCPU, cloud node with 64.0 cores
    cpu_capacity: Mapped[float] = mapped_column(
        Float,
        comment="Total CPU cores (Float: supports millicores, e.g. 0.5, 1.5)"
    )
    memory_capacity_gb: Mapped[float] = mapped_column(Float)
    max_queue_depth: Mapped[int] = mapped_column(
        Integer,
        default=100,
        comment="Max queued tasks before congestion penalty saturates"
    )

    # Non-linear cubic power model parameters (Barroso & Hölzle, 2007)
    # P(u) = p_idle_watts + (p_max_watts - p_idle_watts) * u^3
    p_idle_watts: Mapped[float] = mapped_column(
        Float,
        comment="Power draw at 0% utilization"
    )
    p_max_watts: Mapped[float] = mapped_column(
        Float,
        comment="Power draw at 100% utilization"
    )
    wake_up_energy_joules: Mapped[float] = mapped_column(
        Float,
        default=500.0,
        comment="One-time energy cost when node transitions sleeping → active"
    )

    # Network characteristics
    base_latency_ms: Mapped[float] = mapped_column(
        Float,
        comment="Base RTT from node to clients (ms)"
    )
    latency_jitter_ms: Mapped[float] = mapped_column(Float, default=2.0)
    bandwidth_gbps: Mapped[float] = mapped_column(Float, default=1.0)

    # Carbon profile
    renewable_fraction_baseline: Mapped[float] = mapped_column(
        Float,
        default=0.0,
        comment="Baseline renewable fraction before simulation modulation (0–1)"
    )
    grid_region_code: Mapped[str] = mapped_column(
        String(32),
        comment="Carbon monitor lookup key: 'US-CAISO', 'EU-DE', 'EDGE-LOCAL'"
    )

    # ── Volatile Runtime State (updated every scheduler tick) ───────────
    # These fields are protected by row_version optimistic locking.
    current_utilization: Mapped[float] = mapped_column(Float, default=0.0)
    current_queue_depth: Mapped[int] = mapped_column(Integer, default=0)
    current_power_watts: Mapped[float] = mapped_column(Float, default=0.0)
    power_state: Mapped[PowerState] = mapped_column(
        Enum(PowerState, name="power_state_enum"),
        default=PowerState.ACTIVE
    )
    is_available: Mapped[bool] = mapped_column(Boolean, default=True)
    idle_ticks_count: Mapped[int] = mapped_column(
        Integer, default=0,
        comment="Consecutive ticks with zero assignments; triggers sleep transition"
    )
    idle_sleep_threshold_ticks: Mapped[int] = mapped_column(
        Integer, default=10
    )

    # ── Optimistic Locking (Category B fix) ─────────────────────────────
    # Incremented atomically each time volatile state is updated.
    # Scheduler reads row_version during cost evaluation, then checks
    # it still matches before writing the assignment decision.
    # Mismatch means another coroutine modified the node → retry/skip.
    row_version: Mapped[int] = mapped_column(
        Integer,
        default=0,
        nullable=False,
        comment=(
            "Optimistic lock counter. Incremented on every volatile state write. "
            "Scheduler compares value at read-time vs write-time to detect "
            "concurrent modifications without pessimistic locking."
        )
    )

    # ── Cumulative Simulation Stats ──────────────────────────────────────
    total_tasks_completed: Mapped[int] = mapped_column(Integer, default=0)
    total_energy_consumed_kwh: Mapped[float] = mapped_column(Float, default=0.0)
    total_carbon_emitted_gco2: Mapped[float] = mapped_column(Float, default=0.0)

    # ── Timestamps ──────────────────────────────────────────────────────
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc)
    )
    last_updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc)
    )

    # ── Relationships ────────────────────────────────────────────────────
    scheduling_decisions: Mapped[List["SchedulingDecision"]] = relationship(
        "SchedulingDecision", back_populates="node", lazy="select"
    )
    carbon_metrics: Mapped[List["CarbonMetric"]] = relationship(
        "CarbonMetric", back_populates="node", lazy="select"
    )
    energy_metrics: Mapped[List["EnergyMetric"]] = relationship(
        "EnergyMetric", back_populates="node", lazy="select"
    )
    congestion_events: Mapped[List["CongestionEvent"]] = relationship(
        "CongestionEvent", back_populates="node", lazy="select"
    )

    # ── Methods ──────────────────────────────────────────────────────────

    def compute_current_power(self) -> float:
        """
        Non-linear cubic power model (pure computation, no DB side effects).
        Called by simulation engine each tick; result stored in current_power_watts.

        P(u) = P_idle + (P_max - P_idle) × u³
        """
        u = max(0.0, min(1.0, self.current_utilization))  # clamp to [0, 1]
        return self.p_idle_watts + (self.p_max_watts - self.p_idle_watts) * (u ** 3)

    def effective_latency_ms(self, jitter_sample: float = 0.0) -> float:
        """
        Compute actual latency including jitter.
        jitter_sample: a pre-drawn random value (caller controls randomness).
        """
        return self.base_latency_ms + (jitter_sample * self.latency_jitter_ms)

    def congestion_penalty(self, threshold_fraction: float = 0.7) -> float:
        """
        Normalized congestion penalty in [0.0, 1.0].
        Returns 0.0 when queue is below threshold_fraction of capacity.
        Rises linearly from threshold to 1.0 at full capacity.
        """
        fill = self.current_queue_depth / max(1, self.max_queue_depth)
        if fill <= threshold_fraction:
            return 0.0
        return (fill - threshold_fraction) / (1.0 - threshold_fraction)

    def __repr__(self) -> str:
        return (
            f"<Node id={self.id} type={self.node_type.value} "
            f"util={self.current_utilization:.2f} "
            f"state={self.power_state.value} "
            f"v={self.row_version}>"
        )
