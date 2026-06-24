"""
Carbon intensity time-series per node.

Stores both marginal and average carbon intensity at each simulated tick.
Write-batched by the simulation engine (see TimeSeriesConfig) to prevent
per-tick DB writes from degrading throughput.

sim_timestamp is the simulated clock time (not wall clock), enabling
temporal analysis across the 24-hour simulation window.
"""

from __future__ import annotations
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import Float, Integer, String, DateTime, ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column, relationship

from services.scheduler.db.session import Base

if TYPE_CHECKING:
    from services.scheduler.models.node import Node


class CarbonMetric(Base):
    __tablename__ = "carbon_metrics"

    __table_args__ = (
        # Primary scheduler query: latest CI for a given node
        Index("ix_carbon_metrics_node_simts", "node_id", "sim_timestamp"),
        # Dashboard temporal query: CI across all nodes at a given sim_hour
        Index("ix_carbon_metrics_hour", "sim_hour"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    node_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("nodes.id", ondelete="CASCADE"),
        nullable=False
    )

    # ── Carbon Intensity Values ──────────────────────────────────────────
    marginal_ci_gco2_kwh: Mapped[float] = mapped_column(
        Float,
        comment=(
            "Marginal carbon intensity: gCO2/kWh of the next unit of electricity. "
            "Scheduler optimises against this, not average CI."
        )
    )
    average_ci_gco2_kwh: Mapped[float] = mapped_column(
        Float,
        comment="Average grid CI at this timestamp (for reporting and dashboard)"
    )
    renewable_fraction: Mapped[float] = mapped_column(
        Float,
        comment="Renewable energy fraction at node's grid region (0.0–1.0)"
    )
    forecast_ci_1h: Mapped[float] = mapped_column(
        Float, default=0.0,
        comment="Predicted marginal CI 1 simulated hour ahead (batch scheduler hint)"
    )

    # ── Data Source ──────────────────────────────────────────────────────
    source: Mapped[str] = mapped_column(
        String(16), default="synthetic",
        comment="Data source: 'api' for live grid data, 'synthetic' for simulated profile"
    )

    # ── Simulation Clock ─────────────────────────────────────────────────
    sim_timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        comment="Simulated clock time when this reading was taken"
    )
    sim_hour: Mapped[int] = mapped_column(
        Integer,
        comment="Simulated hour of day (0–23); for temporal bucketing queries"
    )
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc)
    )

    node: Mapped["Node"] = relationship("Node", back_populates="carbon_metrics")

    def __repr__(self) -> str:
        return (
            f"<CarbonMetric "
            f"node={self.node_id} "
            f"marginal={self.marginal_ci_gco2_kwh:.1f} "
            f"avg={self.average_ci_gco2_kwh:.1f} "
            f"renewable={self.renewable_fraction:.2f} "
            f"sim_hour={self.sim_hour}>"
        )
