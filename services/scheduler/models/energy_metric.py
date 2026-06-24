"""
Energy consumption time-series per node.

Captures per-tick energy measurements derived from the cubic power model.
Write-batched alongside carbon_metrics (same flush cycle).
"""

from __future__ import annotations
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import Float, Integer, String, DateTime, ForeignKey, Index, Boolean
from sqlalchemy.orm import Mapped, mapped_column, relationship

from services.scheduler.db.session import Base

if TYPE_CHECKING:
    from services.scheduler.models.node import Node


class EnergyMetric(Base):
    __tablename__ = "energy_metrics"

    __table_args__ = (
        Index("ix_energy_metrics_node_simts", "node_id", "sim_timestamp"),
        Index("ix_energy_metrics_hour", "sim_hour"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    node_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("nodes.id", ondelete="CASCADE"),
        nullable=False
    )

    # ── Power & Energy Readings ──────────────────────────────────────────
    current_power_watts: Mapped[float] = mapped_column(
        Float,
        comment="Instantaneous power from cubic model at this tick"
    )
    utilization_at_reading: Mapped[float] = mapped_column(
        Float,
        comment="CPU utilization when power was sampled"
    )
    energy_delta_joules: Mapped[float] = mapped_column(
        Float,
        comment="Energy consumed since last reading: power_watts × elapsed_seconds"
    )
    cumulative_energy_kwh: Mapped[float] = mapped_column(
        Float,
        comment="Running total energy for this node across the simulation"
    )
    is_wake_up_spike: Mapped[bool] = mapped_column(
        Boolean, default=False,
        comment="True if this reading includes the node wake-up energy surge"
    )

    sim_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sim_hour: Mapped[int] = mapped_column(Integer)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc)
    )

    node: Mapped["Node"] = relationship("Node", back_populates="energy_metrics")

    def __repr__(self) -> str:
        return (
            f"<EnergyMetric "
            f"node={self.node_id} "
            f"power={self.current_power_watts:.1f}W "
            f"delta={self.energy_delta_joules:.2f}J "
            f"spike={self.is_wake_up_spike}>"
        )
