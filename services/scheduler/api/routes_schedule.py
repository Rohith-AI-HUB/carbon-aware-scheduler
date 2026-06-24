"""
services/scheduler/api/routes_schedule.py

Scheduling decision and optimisation history routes.

GET /schedule/decisions      — recent scheduling decisions (audit log)
GET /schedule/optimization   — NSGA-II / greedy run history

Both are read-only. The scheduler tick loop is the sole writer.
"""

from __future__ import annotations

from typing import List, Optional

import structlog
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from services.scheduler.api.schemas import (
    OptimizationOutputResponse,
    SchedulingDecisionResponse,
)
from services.scheduler.db.session import get_db
from services.scheduler.models.optimization_output import OptimizationOutput
from services.scheduler.models.scheduling_decision import SchedulingDecision, SchedulerMode

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/schedule", tags=["Scheduling"])


# ---------------------------------------------------------------------------
# GET /schedule/decisions
# ---------------------------------------------------------------------------

@router.get(
    "/decisions",
    response_model=List[SchedulingDecisionResponse],
    summary="Recent scheduling decisions",
    description=(
        "Returns the audit log of scheduling decisions in reverse chronological order. "
        "Filter by node_id, scheduler mode, or simulated hour. "
        "Default limit is 100 records."
    ),
)
async def list_decisions(
    node_id: Optional[str] = Query(None, description="Filter to a single node"),
    mode: Optional[str] = Query(None, description="nsga2 | greedy | greedy_overload"),
    sim_hour: Optional[int] = Query(None, ge=0, le=23),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_db),
) -> List[SchedulingDecisionResponse]:
    filters = []
    if node_id:
        filters.append(SchedulingDecision.node_id == node_id)
    if mode:
        try:
            filters.append(SchedulingDecision.scheduler_mode == SchedulerMode(mode))
        except ValueError:
            pass  # Silently ignore invalid mode — returns all
    if sim_hour is not None:
        filters.append(SchedulingDecision.sim_hour_at_decision == sim_hour)

    stmt = (
        select(SchedulingDecision)
        .order_by(SchedulingDecision.decided_at.desc())
        .offset(offset)
        .limit(limit)
    )
    if filters:
        stmt = stmt.where(*filters)

    result = await session.execute(stmt)
    decisions = result.scalars().all()
    return [SchedulingDecisionResponse.model_validate(d) for d in decisions]


# ---------------------------------------------------------------------------
# GET /schedule/optimization
# ---------------------------------------------------------------------------

@router.get(
    "/optimization",
    response_model=List[OptimizationOutputResponse],
    summary="NSGA-II / greedy run history",
    description=(
        "Returns optimization run audit records in reverse chronological order. "
        "Each record captures hypervolume, Pareto front size, wall time, and "
        "the full Pareto front coordinates for plotting trade-off surfaces."
    ),
)
async def list_optimization_outputs(
    sim_hour: Optional[int] = Query(None, ge=0, le=23),
    mode: Optional[str] = Query(None, description="nsga2 | greedy | greedy_overload"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_db),
) -> List[OptimizationOutputResponse]:
    filters = []
    if sim_hour is not None:
        filters.append(OptimizationOutput.sim_hour == sim_hour)
    if mode:
        filters.append(OptimizationOutput.scheduler_mode == mode)

    stmt = (
        select(OptimizationOutput)
        .order_by(OptimizationOutput.id.desc())
        .offset(offset)
        .limit(limit)
    )
    if filters:
        stmt = stmt.where(*filters)

    result = await session.execute(stmt)
    outputs = result.scalars().all()
    return [OptimizationOutputResponse.model_validate(o) for o in outputs]
