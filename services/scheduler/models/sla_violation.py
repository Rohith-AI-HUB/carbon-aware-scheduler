"""
SLA violation records — Patched for Pre-Installment-3 fixes.

Changes from Installment 2:
  - task_id ForeignKey: ondelete="CASCADE" → ondelete="SET NULL"
    Reason: SLA violation records are research metrics. If a Task row is
    purged after the simulation, the violation count, severity, and timing
    data must survive for benchmark scoring. The task_id field becomes NULL
    but overshoot_ms, severity, violation_type, and sim_hour are preserved.

  - Added composite index (violation_type, sim_hour) for dashboard
    time-bucketed SLA violation charts.
"""

from __future__ import annotations
from datetime import datetime, timezone
from typing import Optional, TYPE_CHECKING
from enum import Enum as PyEnum

from sqlalchemy import (
    Float, Integer, String, DateTime, ForeignKey,
    Enum, Index
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from services.scheduler.db.session import Base

if TYPE_CHECKING:
    from services.scheduler.models.task import Task


class ViolationType(str, PyEnum):
    DEADLINE_MISS = "deadline_miss"      # actual_latency > deadline
    STARVATION = "starvation"            # Class B never started in time
    NODE_OVERLOAD = "node_overload"      # Task dropped (queue saturated)


class ViolationSeverity(str, PyEnum):
    LOW = "low"         # 0–25% over deadline
    MEDIUM = "medium"   # 25–100% over deadline
    HIGH = "high"       # >100% over deadline, or starvation


class SLAViolation(Base):
    __tablename__ = "sla_violations"

    __table_args__ = (
        # Dashboard query: violations by type per hour
        Index("ix_sla_violations_type_hour", "violation_type", "sim_hour"),
        # Benchmark query: total violations by severity
        Index("ix_sla_violations_severity", "severity"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # PATCH: ondelete="SET NULL" (was CASCADE)
    task_id: Mapped[Optional[str]] = mapped_column(
        String(64),
        ForeignKey("tasks.id", ondelete="SET NULL"),
        nullable=True,    # Nullable to survive Task row deletion
        index=True,
        comment="NULL if originating Task has been purged; violation record preserved"
    )
    node_id: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True,
        comment="Node where violation occurred; NULL if task was never assigned"
    )
    latency_class: Mapped[Optional[str]] = mapped_column(
        String(16), nullable=True,
        comment="Denormalised from Task at creation time (survives Task deletion)"
    )

    violation_type: Mapped[ViolationType] = mapped_column(
        Enum(ViolationType, name="violation_type_enum")
    )
    severity: Mapped[ViolationSeverity] = mapped_column(
        Enum(ViolationSeverity, name="violation_severity_enum")
    )

    deadline_ms: Mapped[float] = mapped_column(
        Float,
        comment="Denormalised from Task.deadline_ms at violation time"
    )
    actual_latency_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    overshoot_ms: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True,
        comment="actual_latency_ms - deadline_ms (positive = violation)"
    )
    overshoot_pct: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True,
        comment="(overshoot_ms / deadline_ms) × 100"
    )

    sim_hour: Mapped[int] = mapped_column(Integer)
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc)
    )

    task: Mapped[Optional["Task"]] = relationship(
        "Task", back_populates="sla_violations"
    )

    @staticmethod
    def compute_severity(overshoot_pct: float) -> ViolationSeverity:
        """
        Classify severity from overshoot percentage.
        Static method so it can be called before the object is persisted.
        """
        if overshoot_pct <= 25.0:
            return ViolationSeverity.LOW
        elif overshoot_pct <= 100.0:
            return ViolationSeverity.MEDIUM
        else:
            return ViolationSeverity.HIGH

    def __repr__(self) -> str:
        return (
            f"<SLAViolation "
            f"task={self.task_id[:8] if self.task_id else 'NULL'}... "
            f"type={self.violation_type.value} "
            f"severity={self.severity.value} "
            f"overshoot={self.overshoot_pct:.1f}%>"
        )
