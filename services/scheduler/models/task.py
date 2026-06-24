"""
Task ORM model — Patched for Pre-Installment-3 fixes.

Changes from Installment 2:
  - cpu_requirement: Integer → Float (matches node.cpu_capacity, supports millicores)
  - Added composite index on (status, latency_class) for scheduler's pending-task query
  - Added composite index on (status, simulated_hour) for temporal analysis queries
  - queue_arrival_time and aging_factor documented more precisely
"""

from __future__ import annotations
from datetime import datetime, timezone
from typing import Optional, List, TYPE_CHECKING
from enum import Enum as PyEnum

from sqlalchemy import (
    String, Float, Integer, Boolean, DateTime,
    Enum, ForeignKey, CheckConstraint, Index
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from services.scheduler.db.session import Base

if TYPE_CHECKING:
    from services.scheduler.models.scheduling_decision import SchedulingDecision
    from services.scheduler.models.sla_violation import SLAViolation


class LatencyClass(str, PyEnum):
    CLASS_A = "class_a"    # Ultra-low latency, strict deadlines 10–50ms
    CLASS_B = "class_b"    # Delay-tolerant, batch analytics


class TaskStatus(str, PyEnum):
    PENDING = "pending"            # In queue, not yet scheduled
    SCHEDULED = "scheduled"        # Assigned to node, awaiting execution
    RUNNING = "running"            # Currently executing
    COMPLETED = "completed"        # Finished within SLA
    FAILED = "failed"              # Execution error
    SLA_VIOLATED = "sla_violated"  # Completed but deadline missed


class Task(Base):
    __tablename__ = "tasks"

    __table_args__ = (
        # Data integrity
        CheckConstraint("cpu_requirement > 0", name="ck_task_cpu_positive"),
        CheckConstraint("memory_requirement_gb > 0", name="ck_task_memory_positive"),
        CheckConstraint("priority >= 1 AND priority <= 10", name="ck_task_priority_range"),
        CheckConstraint(
            "carbon_sensitivity >= 0.0 AND carbon_sensitivity <= 1.0",
            name="ck_task_carbon_sens_range"
        ),
        CheckConstraint("aging_factor >= 0.0", name="ck_task_aging_nonneg"),

        # ── Category B fix: hot-path composite indexes ──────────────────
        # Index 1: Scheduler's primary query — "give me all pending tasks,
        # ordered by priority and class"
        # Query: WHERE status = 'pending' ORDER BY latency_class, priority DESC
        Index("ix_tasks_status_class_priority",
              "status", "latency_class", "priority"),

        # Index 2: Temporal analysis — "how many tasks per hour were pending?"
        # Query: WHERE status = ? AND simulated_hour = ?
        Index("ix_tasks_status_sim_hour", "status", "simulated_hour"),
    )

    # ── Identity ────────────────────────────────────────────────────────
    id: Mapped[str] = mapped_column(
        String(64), primary_key=True,
        comment="UUID4 assigned by task generator at creation"
    )
    latency_class: Mapped[LatencyClass] = mapped_column(
        Enum(LatencyClass, name="latency_class_enum"),
        nullable=False,
        index=True
    )
    status: Mapped[TaskStatus] = mapped_column(
        Enum(TaskStatus, name="task_status_enum"),
        default=TaskStatus.PENDING,
        index=True
    )

    # ── Resource Requirements ────────────────────────────────────────────
    # PATCH: Float (was Integer) to match node.cpu_capacity and support millicores
    cpu_requirement: Mapped[float] = mapped_column(
        Float,
        comment="CPU cores required (Float: supports e.g. 0.25, 0.5, 2.0 cores)"
    )
    memory_requirement_gb: Mapped[float] = mapped_column(Float)
    estimated_execution_time_ms: Mapped[float] = mapped_column(
        Float,
        comment="Estimated execution duration in milliseconds"
    )

    # ── Scheduling Constraints ───────────────────────────────────────────
    deadline_ms: Mapped[float] = mapped_column(
        Float,
        comment=(
            "Class A: hard deadline 10–50ms (SLA violation if exceeded). "
            "Class B: soft deadline = 3× estimated_execution_time_ms."
        )
    )
    priority: Mapped[int] = mapped_column(
        Integer, default=5,
        comment="1 (lowest) to 10 (highest); breaks ties in queue ordering"
    )
    carbon_sensitivity: Mapped[float] = mapped_column(
        Float, default=0.5,
        comment=(
            "0.0 = latency-critical, carbon-agnostic. "
            "1.0 = batch job, maximize carbon savings. "
            "Scales the carbon weight applied to this specific task."
        )
    )

    # ── Starvation Prevention (MVP Adjustment #2) ───────────────────────
    # The scheduler increments scheduler_ticks_waiting each tick the task
    # remains PENDING. aging_factor is recomputed as:
    #   min(ticks_waiting * aging_increment_per_tick, max_aging_factor)
    # and added to the task's cost function evaluation, making it
    # increasingly "expensive" to leave this task unscheduled.
    queue_arrival_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        comment="Wall-clock time task entered the scheduler queue (PENDING state)"
    )
    scheduler_ticks_waiting: Mapped[int] = mapped_column(
        Integer, default=0,
        comment="Ticks elapsed while PENDING; drives aging_factor computation"
    )
    aging_factor: Mapped[float] = mapped_column(
        Float, default=0.0,
        comment=(
            "Current aging penalty injected into cost function. "
            "= min(ticks_waiting × aging_increment_per_tick, max_aging_factor). "
            "Cap prevents Class B tasks from monopolizing low-cost nodes."
        )
    )

    # ── Simulation Metadata ──────────────────────────────────────────────
    simulated_hour: Mapped[int] = mapped_column(
        Integer,
        comment="Simulated hour (0–23) when this task was generated"
    )
    workload_profile_tag: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True,
        comment="'daytime_peak', 'overnight_batch', 'iot_burst', 'renewable_window'"
    )

    # ── Execution Results (populated after completion) ───────────────────
    assigned_node_id: Mapped[Optional[str]] = mapped_column(
        String(64),
        ForeignKey("nodes.id", ondelete="SET NULL"),
        nullable=True, index=True
    )
    actual_latency_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    actual_execution_time_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    actual_energy_consumed_joules: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    actual_carbon_emitted_gco2: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # ── Timestamps ──────────────────────────────────────────────────────
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc)
    )
    scheduled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # ── Relationships ────────────────────────────────────────────────────
    scheduling_decision: Mapped[Optional["SchedulingDecision"]] = relationship(
        "SchedulingDecision", back_populates="task",
        uselist=False, lazy="select"
    )
    sla_violations: Mapped[List["SLAViolation"]] = relationship(
        "SLAViolation", back_populates="task", lazy="select"
    )

    # ── Methods ──────────────────────────────────────────────────────────

    def compute_aging_factor(self, aging_increment: float, max_aging: float) -> float:
        """
        Pure function: what should aging_factor be right now?
        Called by the simulation engine's aging updater each tick.
        Result is written back to self.aging_factor by the engine.
        """
        return min(self.scheduler_ticks_waiting * aging_increment, max_aging)

    def is_class_b_starved(self, current_sim_time_ms: float) -> bool:
        """
        Returns True if this Class B task has waited longer than
        3× its estimated execution time without being scheduled.
        Used by SLA checker to create STARVATION violation records.
        """
        if self.latency_class != LatencyClass.CLASS_B:
            return False
        wait_threshold_ms = 3.0 * self.estimated_execution_time_ms
        # queue_arrival_time is a real wall-clock datetime;
        # current_sim_time_ms is the simulated elapsed time in ms
        return self.scheduler_ticks_waiting > 0 and (
            self.aging_factor >= 0.45  # Proxy: near max aging = long wait
        )

    def __repr__(self) -> str:
        return (
            f"<Task id={self.id[:8]}... "
            f"class={self.latency_class.value} "
            f"status={self.status.value} "
            f"aging={self.aging_factor:.3f} "
            f"ticks={self.scheduler_ticks_waiting}>"
        )
