"""
services/scheduler/api/routes_metrics.py

Metrics routes:

GET /metrics/carbon    — latest carbon intensity reading per node
GET /metrics/energy    — energy consumption summary per node
GET /metrics/sla       — SLA violation counts (aggregated)

All routes are READ-ONLY. Metrics are written exclusively by the
simulation engine loops (CarbonUpdaterLoop / NodeStateUpdaterLoop /
MetricsFlusherLoop).

For carbon and energy, the "latest" reading is the most recent entry
per node. For SLA, counts are aggregated for the current or specified
simulated hour.
"""

from __future__ import annotations

from typing import List, Optional

import structlog
from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from services.scheduler.api.schemas import (
    CarbonMetricResponse,
    EnergyMetricSummaryResponse,
    EnergyNodeSummary,
    SLASummaryResponse,
)
from services.scheduler.db.session import get_db
from services.scheduler.models.carbon_metric import CarbonMetric
from services.scheduler.models.energy_metric import EnergyMetric
from services.scheduler.models.node import Node
from services.scheduler.models.sla_violation import SLAViolation, ViolationSeverity, ViolationType
from services.scheduler.models.task import Task, TaskStatus

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/metrics", tags=["Metrics"])


# ---------------------------------------------------------------------------
# GET /metrics/carbon
# ---------------------------------------------------------------------------

@router.get(
    "/carbon",
    response_model=List[CarbonMetricResponse],
    summary="Latest carbon intensity per node",
    description=(
        "Returns the most recent CarbonMetric record for each node. "
        "Optionally filter to a specific simulated hour with ?sim_hour=N."
    ),
)
async def get_carbon_metrics(
    sim_hour: Optional[int] = Query(None, ge=0, le=23, description="Filter to specific simulated hour"),
    node_id: Optional[str] = Query(None, description="Filter to a single node"),
    session: AsyncSession = Depends(get_db),
) -> List[CarbonMetricResponse]:
    """
    For each node, return the single latest CarbonMetric row.
    Uses a correlated subquery: WHERE id = (SELECT MAX(id) FROM carbon_metrics WHERE node_id = ?)
    which leverages the (node_id, sim_timestamp) composite index.
    """
    # Subquery: latest id per node_id
    subq = (
        select(func.max(CarbonMetric.id))
        .group_by(CarbonMetric.node_id)
        .scalar_subquery()
    )

    stmt = select(CarbonMetric).where(CarbonMetric.id.in_(subq))

    if sim_hour is not None:
        stmt = stmt.where(CarbonMetric.sim_hour == sim_hour)
    if node_id is not None:
        stmt = stmt.where(CarbonMetric.node_id == node_id)

    stmt = stmt.order_by(CarbonMetric.node_id)
    result = await session.execute(stmt)
    records = result.scalars().all()
    return [CarbonMetricResponse.model_validate(r) for r in records]


# ---------------------------------------------------------------------------
# GET /metrics/energy
# ---------------------------------------------------------------------------

@router.get(
    "/energy",
    response_model=EnergyMetricSummaryResponse,
    summary="Energy consumption summary per node",
    description=(
        "Returns aggregated energy stats per node: total kWh, average power, "
        "number of wake-up spikes, and total reading count. "
        "Includes overall fleet total."
    ),
)
async def get_energy_metrics(
    sim_hour: Optional[int] = Query(None, ge=0, le=23, description="Restrict aggregation to one hour"),
    session: AsyncSession = Depends(get_db),
) -> EnergyMetricSummaryResponse:
    # Current sim_hour from latest energy record (fallback to 0)
    latest_hour_result = await session.execute(
        select(func.max(EnergyMetric.sim_hour))
    )
    current_sim_hour: int = latest_hour_result.scalar_one() or 0

    # Aggregate per node
    agg_stmt = (
        select(
            EnergyMetric.node_id,
            func.sum(EnergyMetric.energy_delta_joules).label("total_joules"),
            func.avg(EnergyMetric.current_power_watts).label("avg_power"),
            func.sum(
                case((EnergyMetric.is_wake_up_spike == True, 1), else_=0)
            ).label("spike_count"),
            func.count(EnergyMetric.id).label("reading_count"),
        )
        .group_by(EnergyMetric.node_id)
    )
    if sim_hour is not None:
        agg_stmt = agg_stmt.where(EnergyMetric.sim_hour == sim_hour)

    agg_result = await session.execute(agg_stmt)
    rows = agg_result.all()

    # Fetch node display names in one query
    node_ids = [r.node_id for r in rows]
    node_map: dict = {}
    if node_ids:
        node_result = await session.execute(
            select(Node.id, Node.display_name, Node.grid_region_code).where(
                Node.id.in_(node_ids)
            )
        )
        for n in node_result.all():
            node_map[n.id] = (n.display_name, n.grid_region_code)

    summaries: List[EnergyNodeSummary] = []
    fleet_total_kwh = 0.0
    for r in rows:
        total_joules = float(r.total_joules or 0.0)
        total_kwh = total_joules / 3_600_000.0
        fleet_total_kwh += total_kwh
        display_name, grid_region = node_map.get(r.node_id, (r.node_id, "unknown"))
        summaries.append(
            EnergyNodeSummary(
                node_id=r.node_id,
                display_name=display_name,
                grid_region_code=grid_region,
                total_energy_kwh=round(total_kwh, 6),
                avg_power_watts=round(float(r.avg_power or 0.0), 2),
                wake_up_spikes=int(r.spike_count or 0),
                reading_count=int(r.reading_count or 0),
            )
        )

    summaries.sort(key=lambda s: s.node_id)
    return EnergyMetricSummaryResponse(
        nodes=summaries,
        total_energy_kwh=round(fleet_total_kwh, 6),
        sim_hour=sim_hour if sim_hour is not None else current_sim_hour,
    )


# ---------------------------------------------------------------------------
# GET /metrics/sla
# ---------------------------------------------------------------------------

@router.get(
    "/sla",
    response_model=SLASummaryResponse,
    summary="SLA violation counts",
    description=(
        "Aggregated violation counts. Filter by ?sim_hour=N to see a single hour. "
        "violation_rate_pct = total_violations / total_completed_tasks × 100."
    ),
)
async def get_sla_metrics(
    sim_hour: Optional[int] = Query(None, ge=0, le=23),
    session: AsyncSession = Depends(get_db),
) -> SLASummaryResponse:
    # Current sim hour
    latest_hour_result = await session.execute(
        select(func.max(SLAViolation.sim_hour))
    )
    current_sim_hour: int = latest_hour_result.scalar_one() or 0

    # Build violation filter
    v_filters = []
    if sim_hour is not None:
        v_filters.append(SLAViolation.sim_hour == sim_hour)

    # Total violations
    total_stmt = select(func.count(SLAViolation.id))
    if v_filters:
        total_stmt = total_stmt.where(*v_filters)
    total_result = await session.execute(total_stmt)
    total_violations = total_result.scalar_one() or 0

    # By violation_type
    type_stmt = (
        select(SLAViolation.violation_type, func.count(SLAViolation.id))
        .group_by(SLAViolation.violation_type)
    )
    if v_filters:
        type_stmt = type_stmt.where(*v_filters)
    type_result = await session.execute(type_stmt)
    type_counts: dict = {row[0]: row[1] for row in type_result.all()}

    # By severity
    sev_stmt = (
        select(SLAViolation.severity, func.count(SLAViolation.id))
        .group_by(SLAViolation.severity)
    )
    if v_filters:
        sev_stmt = sev_stmt.where(*v_filters)
    sev_result = await session.execute(sev_stmt)
    sev_counts: dict = {row[0]: row[1] for row in sev_result.all()}

    # Total completed tasks (denominator for violation rate)
    completed_stmt = select(func.count(Task.id)).where(
        Task.status.in_([TaskStatus.COMPLETED, TaskStatus.SLA_VIOLATED, TaskStatus.FAILED])
    )
    completed_result = await session.execute(completed_stmt)
    total_completed = completed_result.scalar_one() or 0

    violation_rate = (
        round(total_violations / total_completed * 100, 2)
        if total_completed > 0
        else 0.0
    )

    return SLASummaryResponse(
        total_violations=total_violations,
        deadline_misses=type_counts.get(ViolationType.DEADLINE_MISS, 0),
        starvation_events=type_counts.get(ViolationType.STARVATION, 0),
        node_overloads=type_counts.get(ViolationType.NODE_OVERLOAD, 0),
        low_severity=sev_counts.get(ViolationSeverity.LOW, 0),
        medium_severity=sev_counts.get(ViolationSeverity.MEDIUM, 0),
        high_severity=sev_counts.get(ViolationSeverity.HIGH, 0),
        violation_rate_pct=violation_rate,
        sim_hour=sim_hour if sim_hour is not None else current_sim_hour,
    )
