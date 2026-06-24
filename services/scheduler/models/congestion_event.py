"""
Congestion event log.

Records burst detection, queue saturation, thundering-herd triggers,
and workload redistribution events. Written immediately (not batched)
since congestion events are low-frequency but high-importance signals.
"""

from __future__ import annotations
from datetime import datetime, timezone
from enum import Enum as PyEnum

from sqlalchemy import Float, Integer, String, DateTime, ForeignKey, Enum, Index
from sqlalchemy.orm import Mapped, mapped_column, relationship
from typing import Optional, TYPE_CHECKING

from services.scheduler.db.session import Base

if TYPE_CHECKING:
    from services.scheduler.models.node import Node


class CongestionEventType(str, PyEnum):
    BURST_DETECTED = "burst_detected"
    QUEUE_SATURATED = "queue_saturated"
    THUNDERING_HERD = "thundering_herd"
    WORKLOAD_REDISTRIBUTED = "workload_redistributed"


class CongestionEvent(Base):
    __tablename__ = "congestion_events"

    __table_args__ = (
        Index("ix_congestion_events_node_hour", "node_id", "sim_hour"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    node_id: Mapped[Optional[str]] = mapped_column(
        String(64),
        ForeignKey("nodes.id", ondelete="SET NULL"),
        nullable=True,
        index=True
    )
    event_type: Mapped[CongestionEventType] = mapped_column(
        Enum(CongestionEventType, name="congestion_event_type_enum")
    )

    queue_depth_at_event: Mapped[int] = mapped_column(Integer)
    utilization_at_event: Mapped[float] = mapped_column(Float)
    tasks_rerouted: Mapped[int] = mapped_column(
        Integer, default=0,
        comment="Tasks redirected away from this node as a result"
    )
    congestion_penalty_applied: Mapped[float] = mapped_column(
        Float,
        comment="Penalty value injected into the cost function at this event"
    )

    sim_hour: Mapped[int] = mapped_column(Integer)
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc)
    )

    node: Mapped[Optional["Node"]] = relationship("Node", back_populates="congestion_events")

    def __repr__(self) -> str:
        return (
            f"<CongestionEvent "
            f"node={self.node_id} "
            f"type={self.event_type.value} "
            f"q={self.queue_depth_at_event} "
            f"rerouted={self.tasks_rerouted}>"
        )
