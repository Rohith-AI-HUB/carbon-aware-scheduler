"""
benchmarks/collector.py

BenchmarkMetrics dataclass + async collector that queries the DB
after a simulation run completes.

All queries run in a single READ COMMITTED session (no writes).
Percentile calculations that require PostgreSQL-specific functions
(PERCENTILE_CONT) are computed in Python to keep this compatible
with both production PostgreSQL and any future test database.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from services.scheduler.models.node import Node
from services.scheduler.models.optimization_output import OptimizationOutput
from services.scheduler.models.scheduling_decision import SchedulingDecision
from services.scheduler.models.sla_violation import SLAViolation, ViolationType
from services.scheduler.models.task import LatencyClass, Task, TaskStatus


@dataclass
class SLABreakdown:
    """SLA violation rates split by latency class."""
    class_a_violation_rate_pct: float = 0.0
    class_b_violation_rate_pct: float = 0.0
    class_a_total_tasks: int = 0
    class_b_total_tasks: int = 0
    class_a_violations: int = 0
    class_b_violations: int = 0
    total_violation_rate_pct: float = 0.0


@dataclass
class LatencyStats:
    """Latency statistics split by latency class."""
    class_a_mean_ms: float = 0.0
    class_b_mean_ms: float = 0.0
    class_a_p95_ms: float = 0.0
    class_b_p95_ms: float = 0.0
    class_a_p99_ms: float = 0.0
    class_b_p99_ms: float = 0.0
    overall_mean_ms: float = 0.0


@dataclass
class SchedulerOverhead:
    """Per-mode optimizer wall-time statistics."""
    nsga2_mean_ms: float = 0.0
    nsga2_p95_ms: float = 0.0
    nsga2_max_ms: float = 0.0
    greedy_mean_ms: float = 0.0
    nsga2_run_count: int = 0
    greedy_run_count: int = 0
    timeout_count: int = 0
    fallback_count: int = 0


@dataclass
class NodeUtilisation:
    """Utilisation distribution across all 8 nodes at end of run."""
    mean: float = 0.0
    std: float = 0.0
    min: float = 0.0
    max: float = 0.0
    per_node: Dict[str, float] = field(default_factory=dict)


@dataclass
class BenchmarkMetrics:
    """
    Complete metrics for one benchmark run.
    Collected by querying the DB after the simulation completes.
    """
    scenario_name:      str = ""
    scenario_label:     str = ""

    # ── Primary research metrics ────────────────────────────────────
    total_carbon_gco2:      float = 0.0   # total gCO₂ emitted by all tasks
    total_energy_kwh:       float = 0.0   # total kWh consumed by all nodes
    total_tasks_completed:  int   = 0
    total_tasks_failed:     int   = 0
    throughput_per_hour:    float = 0.0   # completed tasks / sim hour

    # ── SLA ──────────────────────────────────────────────────────────
    sla: SLABreakdown = field(default_factory=SLABreakdown)

    # ── Latency ──────────────────────────────────────────────────────
    latency: LatencyStats = field(default_factory=LatencyStats)

    # ── Scheduler internals ──────────────────────────────────────────
    overhead: SchedulerOverhead = field(default_factory=SchedulerOverhead)

    # ── Node utilisation ─────────────────────────────────────────────
    utilisation: NodeUtilisation = field(default_factory=NodeUtilisation)

    # ── NSGA-II quality (only meaningful for carbon_aware) ───────────
    hypervolume_mean:   Optional[float] = None
    hypervolume_final:  Optional[float] = None
    hypervolume_series: List[Tuple[int, float]] = field(default_factory=list)  # [(sim_hour, hv)]

    # ── Hourly time series (for trend charts) ────────────────────────
    throughput_by_hour:     Dict[int, int]   = field(default_factory=dict)  # hour → tasks
    carbon_by_hour:         Dict[int, float] = field(default_factory=dict)  # hour → gCO₂
    avg_latency_by_hour:    Dict[int, float] = field(default_factory=dict)  # hour → ms


async def collect(session: AsyncSession, scenario_name: str, scenario_label: str, sim_hours: int) -> BenchmarkMetrics:
    """
    Query the database and populate a BenchmarkMetrics object.
    Call this AFTER the simulation has fully stopped and metrics flushed.
    """
    m = BenchmarkMetrics(scenario_name=scenario_name, scenario_label=scenario_label)

    # ── Carbon ─────────────────────────────────────────────────────
    carbon_result = await session.execute(
        select(func.coalesce(func.sum(Task.actual_carbon_emitted_gco2), 0.0))
        .where(Task.status.in_([TaskStatus.COMPLETED, TaskStatus.SLA_VIOLATED]))
    )
    m.total_carbon_gco2 = float(carbon_result.scalar_one() or 0.0)

    # ── Energy ─────────────────────────────────────────────────────
    energy_result = await session.execute(
        select(func.coalesce(func.sum(Node.total_energy_consumed_kwh), 0.0))
    )
    m.total_energy_kwh = float(energy_result.scalar_one() or 0.0)

    # ── Task counts ────────────────────────────────────────────────
    counts_result = await session.execute(
        select(Task.status, func.count(Task.id)).group_by(Task.status)
    )
    counts = {row[0]: row[1] for row in counts_result.all()}
    m.total_tasks_completed = counts.get(TaskStatus.COMPLETED, 0) + counts.get(TaskStatus.SLA_VIOLATED, 0)
    m.total_tasks_failed    = counts.get(TaskStatus.FAILED, 0)
    m.throughput_per_hour   = round(m.total_tasks_completed / max(sim_hours, 1), 2)

    # ── SLA violations ──────────────────────────────────────────────
    m.sla = await _collect_sla(session)

    # ── Latency stats (computed in Python for portability) ──────────
    m.latency = await _collect_latency(session)

    # ── Scheduler overhead ──────────────────────────────────────────
    m.overhead = await _collect_overhead(session)

    # ── Node utilisation ────────────────────────────────────────────
    m.utilisation = await _collect_utilisation(session)

    # ── Hypervolume ─────────────────────────────────────────────────
    hv_result = await session.execute(
        select(OptimizationOutput.sim_hour, OptimizationOutput.hypervolume)
        .where(
            OptimizationOutput.hypervolume.isnot(None),
            OptimizationOutput.scheduler_mode == "nsga2",
        )
        .order_by(OptimizationOutput.id)
    )
    hv_rows = hv_result.all()
    if hv_rows:
        hvs = [float(r[1]) for r in hv_rows]
        m.hypervolume_series = [(int(r[0]), float(r[1])) for r in hv_rows]
        m.hypervolume_mean   = round(statistics.mean(hvs), 4)
        m.hypervolume_final  = round(hvs[-1], 4)

    # ── Hourly time series ──────────────────────────────────────────
    m.throughput_by_hour  = await _collect_throughput_by_hour(session)
    m.carbon_by_hour      = await _collect_carbon_by_hour(session)
    m.avg_latency_by_hour = await _collect_latency_by_hour(session)

    return m


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

async def _collect_sla(session: AsyncSession) -> SLABreakdown:
    s = SLABreakdown()

    for lc, attr_total, attr_viol in [
        (LatencyClass.CLASS_A, "class_a_total_tasks", "class_a_violations"),
        (LatencyClass.CLASS_B, "class_b_total_tasks", "class_b_violations"),
    ]:
        total_r = await session.execute(
            select(func.count(Task.id))
            .where(
                Task.latency_class == lc,
                Task.status.in_([TaskStatus.COMPLETED, TaskStatus.SLA_VIOLATED, TaskStatus.FAILED]),
            )
        )
        total = int(total_r.scalar_one() or 0)
        setattr(s, attr_total, total)

        viol_r = await session.execute(
            select(func.count(SLAViolation.id))
            .where(
                SLAViolation.latency_class == lc.value,
                SLAViolation.violation_type == ViolationType.DEADLINE_MISS,
            )
        )
        viols = int(viol_r.scalar_one() or 0)
        setattr(s, attr_viol, viols)

    s.class_a_violation_rate_pct = (
        round(s.class_a_violations / s.class_a_total_tasks * 100, 2)
        if s.class_a_total_tasks > 0 else 0.0
    )
    s.class_b_violation_rate_pct = (
        round(s.class_b_violations / s.class_b_total_tasks * 100, 2)
        if s.class_b_total_tasks > 0 else 0.0
    )
    total_tasks = s.class_a_total_tasks + s.class_b_total_tasks
    total_viols = s.class_a_violations + s.class_b_violations
    s.total_violation_rate_pct = (
        round(total_viols / total_tasks * 100, 2) if total_tasks > 0 else 0.0
    )
    return s


async def _collect_latency(session: AsyncSession) -> LatencyStats:
    ls = LatencyStats()

    for lc, mean_attr, p95_attr, p99_attr in [
        (LatencyClass.CLASS_A, "class_a_mean_ms", "class_a_p95_ms", "class_a_p99_ms"),
        (LatencyClass.CLASS_B, "class_b_mean_ms", "class_b_p95_ms", "class_b_p99_ms"),
    ]:
        r = await session.execute(
            select(Task.actual_latency_ms)
            .where(
                Task.latency_class == lc,
                Task.actual_latency_ms.isnot(None),
            )
        )
        vals = [float(row[0]) for row in r.all()]
        if vals:
            vals.sort()
            setattr(ls, mean_attr, round(statistics.mean(vals), 2))
            setattr(ls, p95_attr,  round(_percentile(vals, 0.95), 2))
            setattr(ls, p99_attr,  round(_percentile(vals, 0.99), 2))

    all_r = await session.execute(
        select(func.avg(Task.actual_latency_ms))
        .where(Task.actual_latency_ms.isnot(None))
    )
    ls.overall_mean_ms = round(float(all_r.scalar_one() or 0.0), 2)
    return ls


async def _collect_overhead(session: AsyncSession) -> SchedulerOverhead:
    o = SchedulerOverhead()

    mode_r = await session.execute(
        select(OptimizationOutput.scheduler_mode, OptimizationOutput.optimizer_wall_time_ms)
    )
    rows = mode_r.all()

    nsga2_times  = [float(r[1]) for r in rows if r[0] == "nsga2"]
    greedy_times = [float(r[1]) for r in rows if r[0] in ("greedy", "greedy_overload")]

    if nsga2_times:
        nsga2_times.sort()
        o.nsga2_mean_ms    = round(statistics.mean(nsga2_times), 2)
        o.nsga2_p95_ms     = round(_percentile(nsga2_times, 0.95), 2)
        o.nsga2_max_ms     = round(max(nsga2_times), 2)
        o.nsga2_run_count  = len(nsga2_times)

    if greedy_times:
        o.greedy_mean_ms   = round(statistics.mean(greedy_times), 2)
        o.greedy_run_count = len(greedy_times)

    # Fallback / timeout counts
    fb_r = await session.execute(
        select(func.count(OptimizationOutput.id))
        .where(OptimizationOutput.fallback_reason.isnot(None))
    )
    o.fallback_count = int(fb_r.scalar_one() or 0)

    to_r = await session.execute(
        select(func.count(OptimizationOutput.id))
        .where(OptimizationOutput.fallback_reason.ilike("%timeout%"))
    )
    o.timeout_count = int(to_r.scalar_one() or 0)
    return o


async def _collect_utilisation(session: AsyncSession) -> NodeUtilisation:
    nu = NodeUtilisation()
    r  = await session.execute(select(Node.id, Node.current_utilization))
    rows = r.all()
    if not rows:
        return nu
    nu.per_node = {row[0]: round(float(row[1]), 4) for row in rows}
    vals = list(nu.per_node.values())
    nu.mean = round(statistics.mean(vals), 4)
    nu.std  = round(statistics.stdev(vals) if len(vals) > 1 else 0.0, 4)
    nu.min  = round(min(vals), 4)
    nu.max  = round(max(vals), 4)
    return nu


async def _collect_throughput_by_hour(session: AsyncSession) -> Dict[int, int]:
    r = await session.execute(
        select(Task.simulated_hour, func.count(Task.id))
        .where(Task.status == TaskStatus.COMPLETED)
        .group_by(Task.simulated_hour)
        .order_by(Task.simulated_hour)
    )
    return {int(row[0]): int(row[1]) for row in r.all()}


async def _collect_carbon_by_hour(session: AsyncSession) -> Dict[int, float]:
    r = await session.execute(
        select(Task.simulated_hour, func.sum(Task.actual_carbon_emitted_gco2))
        .where(
            Task.status.in_([TaskStatus.COMPLETED, TaskStatus.SLA_VIOLATED]),
            Task.actual_carbon_emitted_gco2.isnot(None),
        )
        .group_by(Task.simulated_hour)
        .order_by(Task.simulated_hour)
    )
    return {int(row[0]): round(float(row[1] or 0.0), 4) for row in r.all()}


async def _collect_latency_by_hour(session: AsyncSession) -> Dict[int, float]:
    r = await session.execute(
        select(Task.simulated_hour, func.avg(Task.actual_latency_ms))
        .where(Task.actual_latency_ms.isnot(None))
        .group_by(Task.simulated_hour)
        .order_by(Task.simulated_hour)
    )
    return {int(row[0]): round(float(row[1] or 0.0), 2) for row in r.all()}


def _percentile(sorted_vals: list, p: float) -> float:
    """Linear interpolation percentile (same as numpy.percentile default)."""
    if not sorted_vals:
        return 0.0
    n   = len(sorted_vals)
    idx = p * (n - 1)
    lo  = int(idx)
    hi  = min(lo + 1, n - 1)
    frac = idx - lo
    return sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo])
