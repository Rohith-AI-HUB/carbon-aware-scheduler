"""
Scheduling decision audit log — Patched for Pre-Installment-3 fixes.

Changes from Installment 2:
  - task_id ForeignKey: ondelete="CASCADE" → ondelete="SET NULL"
    Reason: deleting a completed Task must NOT destroy the cost breakdown,
    scheduler mode, and carbon snapshot stored here. This table is the
    primary evidence for benchmark analysis and IEEE-style reporting.
    When a Task is purged, task_id becomes NULL but the decision record
    survives with all its metric columns intact.

  - unique=True removed from task_id since NULL is not unique in PostgreSQL
    (multiple NULLs are allowed). A partial unique index is added instead
    to enforce uniqueness only for non-NULL task_ids.
"""

from __future__ import annotations
from datetime import datetime, timezone
from typing import Optional, TYPE_CHECKING
from enum import Enum as PyEnum

from sqlalchemy import (
    Float, Integer, String, DateTime, ForeignKey,
    Enum, Text, Index, UniqueConstraint, text
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from services.scheduler.db.session import Base

if TYPE_CHECKING:
    from services.scheduler.models.task import Task
    from services.scheduler.models.node import Node


class SchedulerMode(str, PyEnum):
    NSGA2 = "nsga2"                      # Full multi-objective NSGA-II run
    GREEDY = "greedy"                    # Small batch weighted-sum fallback
    GREEDY_OVERLOAD = "greedy_overload"  # Forced greedy (queue > threshold)
    EMERGENCY = "emergency"              # Emergency greedy fallback (≥75% nodes unavailable)


class SchedulingDecision(Base):
    __tablename__ = "scheduling_decisions"

    __table_args__ = (
        # Partial unique index: enforce one-decision-per-task for non-NULL task_ids.
        # Standard UniqueConstraint would block multiple NULLs in PostgreSQL.
        Index(
            "uix_scheduling_decisions_task_id_nonnull",
            "task_id",
            unique=True,
            postgresql_where=text("task_id IS NOT NULL"),
        ),
        # Hot-path: "give me all decisions for a given node in sim_hour range"
        Index("ix_sched_decisions_node_hour", "node_id", "sim_hour_at_decision"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # ── Core Assignment ──────────────────────────────────────────────────
    # PATCH: ondelete="SET NULL" (was CASCADE)
    # task_id becomes NULL when the Task row is deleted; decision record survives.
    task_id: Mapped[Optional[str]] = mapped_column(
        String(64),
        ForeignKey("tasks.id", ondelete="SET NULL"),
        nullable=True,    # Must be nullable to support SET NULL behaviour
        index=True,
        comment="NULL if the originating Task row has been deleted (audit preserved)"
    )
    node_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("nodes.id", ondelete="SET NULL"),
        nullable=True,    # SET NULL if node is decommissioned
        index=True
    )

    # ── Scheduler Mode ───────────────────────────────────────────────────
    scheduler_mode: Mapped[SchedulerMode] = mapped_column(
        Enum(SchedulerMode, name="scheduler_mode_enum"),
        nullable=False,
        comment=(
            "NSGA2: pymoo multi-objective batch run. "
            "GREEDY: small-batch weighted-sum. "
            "GREEDY_OVERLOAD: forced greedy, queue exceeded nsga2_task_threshold."
        )
    )
    batch_size: Mapped[int] = mapped_column(
        Integer,
        comment="Total tasks in the batch this decision was part of"
    )

    # ── Cost Breakdown at Decision Time ─────────────────────────────────
    # Denormalised here for query performance (avoids joining 4 metric tables
    # every time the dashboard or benchmark script wants to plot cost breakdown).
    cost_total: Mapped[float] = mapped_column(Float)
    cost_carbon_component: Mapped[float] = mapped_column(Float)
    cost_latency_component: Mapped[float] = mapped_column(Float)
    cost_energy_component: Mapped[float] = mapped_column(Float)
    cost_congestion_component: Mapped[float] = mapped_column(Float)
    aging_factor_applied: Mapped[float] = mapped_column(
        Float, default=0.0,
        comment="Aging penalty that was active for this task at scheduling time"
    )

    # ── Context Snapshot ─────────────────────────────────────────────────
    marginal_ci_at_decision: Mapped[float] = mapped_column(
        Float,
        comment="Node's marginal carbon intensity at decision time (gCO2/kWh)"
    )
    node_utilization_at_decision: Mapped[float] = mapped_column(Float)
    node_queue_depth_at_decision: Mapped[int] = mapped_column(Integer)
    node_row_version_at_decision: Mapped[int] = mapped_column(
        Integer, default=0,
        comment=(
            "Node row_version read during cost evaluation. "
            "If node.row_version != this at write time, optimistic lock conflict detected."
        )
    )
    sim_hour_at_decision: Mapped[int] = mapped_column(Integer)

    # ── Pareto Metadata (NSGA-II decisions only) ─────────────────────────
    pareto_rank: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True,
        comment="Pareto front rank of chosen solution (1 = non-dominated)"
    )
    pareto_crowding_distance: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True
    )

    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc)
    )

    # ── Relationships ────────────────────────────────────────────────────
    task: Mapped[Optional["Task"]] = relationship(
        "Task", back_populates="scheduling_decision"
    )
    node: Mapped[Optional["Node"]] = relationship(
        "Node", back_populates="scheduling_decisions"
    )

    def __repr__(self) -> str:
        return (
            f"<SchedulingDecision "
            f"task={self.task_id[:8] if self.task_id else 'NULL'}... "
            f"node={self.node_id} "
            f"mode={self.scheduler_mode.value} "
            f"cost={self.cost_total:.4f}>"
        )
