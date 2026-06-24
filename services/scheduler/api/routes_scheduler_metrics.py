"""
services/scheduler/api/routes_scheduler_metrics.py

Scheduler runtime performance metrics.

All data is sourced from:
  1. optimization_outputs table  — per-run wall time, hypervolume, mode, fallback_reason
  2. scheduler._tick_count etc.  — in-memory tick counters (getattr with safe defaults)

Routes:
  GET /metrics/scheduler          — aggregate stats across all runs
  GET /metrics/scheduler/history  — hypervolume trend (last N NSGA-II runs)
  GET /metrics/scheduler/ticks    — live in-memory tick counters (lock-free)
"""

from __future__ import annotations

from typing import List, Optional

import structlog
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import Float, Integer, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from services.scheduler.api.schemas import (
    HypervolumeTrendResponse,
    HypervolumePoint,
    SchedulerRuntimeMetricsResponse,
    SchedulerTickStatsResponse,
)
from services.scheduler.db.session import get_db
from services.scheduler.models.optimization_output import OptimizationOutput

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/metrics/scheduler", tags=["Scheduler Metrics"])


# ---------------------------------------------------------------------------
# GET /metrics/scheduler
# ---------------------------------------------------------------------------

@router.get(
    "",
    response_model=SchedulerRuntimeMetricsResponse,
    summary="Scheduler runtime aggregate stats",
    description=(
        "Aggregated view of every optimization run: "
        "wall time percentiles, mode distribution, timeout/fallback/revalidation counts, "
        "hypervolume statistics, and live in-memory tick counters."
    ),
)
async def get_scheduler_metrics(
    request: Request,
    sim_hour: Optional[int] = Query(None, ge=0, le=23, description="Restrict to one simulated hour"),
    session: AsyncSession = Depends(get_db),
) -> SchedulerRuntimeMetricsResponse:
    # ── Base filter ───────────────────────────────────────────────────────
    base_filters = []
    if sim_hour is not None:
        base_filters.append(OptimizationOutput.sim_hour == sim_hour)

    # ── Total runs ────────────────────────────────────────────────────────
    total_stmt = select(func.count(OptimizationOutput.id))
    if base_filters:
        total_stmt = total_stmt.where(*base_filters)
    total_result = await session.execute(total_stmt)
    total_runs: int = total_result.scalar_one() or 0

    # ── Mode distribution ─────────────────────────────────────────────────
    mode_stmt = (
        select(OptimizationOutput.scheduler_mode, func.count(OptimizationOutput.id))
        .group_by(OptimizationOutput.scheduler_mode)
    )
    if base_filters:
        mode_stmt = mode_stmt.where(*base_filters)
    mode_result = await session.execute(mode_stmt)
    mode_counts: dict = {row[0]: row[1] for row in mode_result.all()}

    # ── Fallback / timeout / revalidation counts ──────────────────────────
    fallback_stmt = (
        select(func.count(OptimizationOutput.id))
        .where(OptimizationOutput.fallback_reason.isnot(None))
    )
    if base_filters:
        fallback_stmt = fallback_stmt.where(*base_filters)
    fallback_result = await session.execute(fallback_stmt)
    fallback_count: int = fallback_result.scalar_one() or 0

    timeout_stmt = (
        select(func.count(OptimizationOutput.id))
        .where(OptimizationOutput.fallback_reason.ilike("%timeout%"))
    )
    if base_filters:
        timeout_stmt = timeout_stmt.where(*base_filters)
    timeout_result = await session.execute(timeout_stmt)
    timeout_count: int = timeout_result.scalar_one() or 0

    reval_stmt = (
        select(func.count(OptimizationOutput.id))
        .where(OptimizationOutput.fallback_reason.ilike("%revalidation%"))
    )
    if base_filters:
        reval_stmt = reval_stmt.where(*base_filters)
    reval_result = await session.execute(reval_stmt)
    revalidation_failures: int = reval_result.scalar_one() or 0

    # ── Wall time stats (all runs) ────────────────────────────────────────
    wt_stmt = select(
        func.avg(OptimizationOutput.optimizer_wall_time_ms).label("avg"),
        func.max(OptimizationOutput.optimizer_wall_time_ms).label("max"),
        func.min(OptimizationOutput.optimizer_wall_time_ms).label("min"),
        func.count(OptimizationOutput.id).label("n"),
    )
    if base_filters:
        wt_stmt = wt_stmt.where(*base_filters)
    wt_result = await session.execute(wt_stmt)
    wt_row = wt_result.one()
    avg_wall_time = float(wt_row.avg or 0.0)
    max_wall_time = float(wt_row.max or 0.0)
    min_wall_time = float(wt_row.min or 0.0)

    # P95 wall time: sort and pick the 95th-percentile row
    p95_wall_time = 0.0
    if total_runs > 0:
        p95_offset = max(0, int(total_runs * 0.95) - 1)
        p95_stmt = (
            select(OptimizationOutput.optimizer_wall_time_ms)
            .order_by(OptimizationOutput.optimizer_wall_time_ms)
            .offset(p95_offset)
            .limit(1)
        )
        if base_filters:
            p95_stmt = p95_stmt.where(*base_filters)
        p95_result = await session.execute(p95_stmt)
        p95_val = p95_result.scalar_one_or_none()
        p95_wall_time = float(p95_val or 0.0)

    # ── Hypervolume stats (NSGA-II runs only) ─────────────────────────────
    hv_filters = [
        OptimizationOutput.hypervolume.isnot(None),
        OptimizationOutput.scheduler_mode == "nsga2",
    ]
    if base_filters:
        hv_filters.extend(base_filters)

    hv_stmt = select(
        func.avg(OptimizationOutput.hypervolume).label("avg"),
        func.avg(cast(OptimizationOutput.pareto_front_size, Float)).label("avg_pf"),
    ).where(*hv_filters)
    hv_result = await session.execute(hv_stmt)
    hv_row = hv_result.one()

    # Latest hypervolume
    latest_hv_stmt = (
        select(OptimizationOutput.hypervolume, OptimizationOutput.executed_at)
        .where(*hv_filters)
        .order_by(OptimizationOutput.id.desc())
        .limit(1)
    )
    latest_hv_result = await session.execute(latest_hv_stmt)
    latest_hv_row = latest_hv_result.one_or_none()

    # ── In-memory tick counters (safe getattr) ────────────────────────────
    scheduler = getattr(request.app.state, "scheduler_loop", None)
    tick_count = getattr(scheduler, "_tick_count", 0)
    skipped_ticks = getattr(scheduler, "_skipped_ticks", 0)
    total_assigned = getattr(scheduler, "_total_assigned", 0)
    total_occ_conflicts = getattr(scheduler, "_total_occ_conflicts", 0)

    # Current sim hour
    engine = getattr(request.app.state, "simulation_engine", None)
    current_hour = engine.clock.sim_hour if engine else 0

    return SchedulerRuntimeMetricsResponse(
        total_optimizer_runs=total_runs,
        nsga2_runs=mode_counts.get("nsga2", 0),
        greedy_runs=mode_counts.get("greedy", 0),
        greedy_overload_runs=mode_counts.get("greedy_overload", 0),
        emergency_runs=mode_counts.get("emergency", 0),
        timeout_count=timeout_count,
        fallback_count=fallback_count,
        snapshot_revalidation_failures=revalidation_failures,
        avg_wall_time_ms=round(avg_wall_time, 2),
        max_wall_time_ms=round(max_wall_time, 2),
        min_wall_time_ms=round(min_wall_time, 2),
        p95_wall_time_ms=round(p95_wall_time, 2),
        avg_hypervolume=round(float(hv_row.avg), 4) if hv_row.avg is not None else None,
        latest_hypervolume=(
            round(float(latest_hv_row[0]), 4) if latest_hv_row and latest_hv_row[0] is not None else None
        ),
        latest_hypervolume_at=latest_hv_row[1] if latest_hv_row else None,
        avg_pareto_front_size=(
            round(float(hv_row.avg_pf), 1) if hv_row.avg_pf is not None else None
        ),
        tick_count=tick_count,
        skipped_ticks=skipped_ticks,
        total_assigned=total_assigned,
        total_occ_conflicts=total_occ_conflicts,
        sim_hour=sim_hour if sim_hour is not None else current_hour,
    )


# ---------------------------------------------------------------------------
# GET /metrics/scheduler/history
# ---------------------------------------------------------------------------

@router.get(
    "/history",
    response_model=HypervolumeTrendResponse,
    summary="Hypervolume trend (NSGA-II runs only)",
    description=(
        "Returns the last N NSGA-II runs with hypervolume, Pareto front size, "
        "and wall time. Useful for plotting convergence over simulated time. "
        "Trend classification: 'improving' if last-10 avg > first-10 avg by >5%, "
        "'degrading' if worse by >5%, otherwise 'stable'."
    ),
)
async def get_hypervolume_history(
    limit: int = Query(50, ge=5, le=500, description="Number of most recent NSGA-II runs"),
    sim_hour: Optional[int] = Query(None, ge=0, le=23),
    session: AsyncSession = Depends(get_db),
) -> HypervolumeTrendResponse:
    filters = [
        OptimizationOutput.hypervolume.isnot(None),
        OptimizationOutput.scheduler_mode == "nsga2",
    ]
    if sim_hour is not None:
        filters.append(OptimizationOutput.sim_hour == sim_hour)

    stmt = (
        select(
            OptimizationOutput.run_id,
            OptimizationOutput.sim_hour,
            OptimizationOutput.hypervolume,
            OptimizationOutput.pareto_front_size,
            OptimizationOutput.optimizer_wall_time_ms,
            OptimizationOutput.executed_at,
        )
        .where(*filters)
        .order_by(OptimizationOutput.id.desc())
        .limit(limit)
    )
    result = await session.execute(stmt)
    rows = result.all()

    # Reverse to chronological order for trend display
    rows = list(reversed(rows))

    points = [
        HypervolumePoint(
            run_id=r.run_id,
            sim_hour=r.sim_hour,
            hypervolume=round(float(r.hypervolume), 4),
            pareto_front_size=r.pareto_front_size or 0,
            wall_time_ms=round(float(r.optimizer_wall_time_ms), 2),
            executed_at=r.executed_at,
        )
        for r in rows
    ]

    avg_hv = sum(p.hypervolume for p in points) / len(points) if points else 0.0

    # Trend: compare first-10 vs last-10 averages
    trend = "stable"
    if len(points) >= 20:
        first_avg = sum(p.hypervolume for p in points[:10]) / 10
        last_avg = sum(p.hypervolume for p in points[-10:]) / 10
        if first_avg > 0:
            delta_pct = (last_avg - first_avg) / first_avg * 100
            if delta_pct > 5:
                trend = "improving"
            elif delta_pct < -5:
                trend = "degrading"

    return HypervolumeTrendResponse(
        points=points,
        count=len(points),
        avg_hypervolume=round(avg_hv, 4),
        trend=trend,
    )


# ---------------------------------------------------------------------------
# GET /metrics/scheduler/ticks
# ---------------------------------------------------------------------------

@router.get(
    "/ticks",
    response_model=SchedulerTickStatsResponse,
    summary="Live in-memory tick counters",
    description=(
        "Lock-free read of in-memory counters from the SchedulerTickLoop. "
        "These reset on process restart and are not persisted to DB. "
        "For persistent stats, use GET /metrics/scheduler."
    ),
)
async def get_tick_stats(request: Request) -> SchedulerTickStatsResponse:
    scheduler = getattr(request.app.state, "scheduler_loop", None)
    engine = getattr(request.app.state, "simulation_engine", None)
    return SchedulerTickStatsResponse(
        tick_count=getattr(scheduler, "_tick_count", 0),
        skipped_ticks=getattr(scheduler, "_skipped_ticks", 0),
        total_assigned=getattr(scheduler, "_total_assigned", 0),
        total_occ_conflicts=getattr(scheduler, "_total_occ_conflicts", 0),
        queue_ready=_safe_queue_stat(scheduler, "ready"),
        queue_deferred=_safe_queue_stat(scheduler, "deferred"),
        queue_total_enqueued=_safe_queue_stat(scheduler, "total_enqueued"),
        queue_total_deferred=_safe_queue_stat(scheduler, "total_deferred"),
        queue_total_released=_safe_queue_stat(scheduler, "total_released"),
        queue_total_force_released=_safe_queue_stat(scheduler, "total_force_released"),
        sim_hour=engine.clock.sim_hour if engine else 0,
        is_running=engine.clock.is_running if engine else False,
    )


def _safe_queue_stat(scheduler, key: str) -> int:
    """Read a single key from scheduler._queue.get_stats() safely."""
    try:
        return scheduler._queue.get_stats().get(key, 0)
    except Exception:
        return 0
