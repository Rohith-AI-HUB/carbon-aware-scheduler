"""
services/scheduler/api/health.py

Component-level health check routes.

GET /health           — basic liveness (kept for backwards compat, still in main.py)
GET /health/database  — DB reachability + table row counts
GET /health/scheduler — tick loop liveness + OCC conflict rate
GET /health/carbon    — carbon engine coverage + stale-reading detection
GET /health/simulation — full simulation readiness

All endpoints return:
  {
    "status": "healthy" | "degraded" | "unhealthy",
    "component": "<name>",
    "details": { ... component-specific dict ... },
    "timestamp": "<ISO8601>"
  }

HTTP status codes:
  200 — healthy
  200 — degraded   (running but with warnings; do NOT use 503 so load balancers keep routing)
  503 — unhealthy  (component is down; load balancer should stop routing)
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict

import structlog
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text

from services.scheduler.db.session import AsyncSessionLocal
from services.scheduler.models.carbon_metric import CarbonMetric
from services.scheduler.models.congestion_event import CongestionEvent
from services.scheduler.models.energy_metric import EnergyMetric
from services.scheduler.models.node import Node
from services.scheduler.models.optimization_output import OptimizationOutput
from services.scheduler.models.scheduling_decision import SchedulingDecision
from services.scheduler.models.sla_violation import SLAViolation
from services.scheduler.models.task import Task

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/health", tags=["Health"])


# ── Helpers ───────────────────────────────────────────────────────────────

def _response(status: str, component: str, details: Dict[str, Any]) -> JSONResponse:
    http_code = 503 if status == "unhealthy" else 200
    return JSONResponse(
        status_code=http_code,
        content={
            "status": status,
            "component": component,
            "details": details,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )


# ── /health/database ──────────────────────────────────────────────────────

@router.get(
    "/database",
    summary="Database health",
    description=(
        "Checks DB connectivity and returns row counts for all 8 tables. "
        "Status is 'degraded' if nodes table is empty (simulation not seeded). "
        "Status is 'unhealthy' if DB is unreachable."
    ),
)
async def health_database() -> JSONResponse:
    component = "database"
    try:
        async with AsyncSessionLocal() as session:
            # Connectivity check
            await session.execute(text("SELECT 1"))

            # Row counts per table
            counts: Dict[str, int] = {}
            for model, label in [
                (Node,                 "nodes"),
                (Task,                 "tasks"),
                (CarbonMetric,         "carbon_metrics"),
                (EnergyMetric,         "energy_metrics"),
                (SchedulingDecision,   "scheduling_decisions"),
                (SLAViolation,         "sla_violations"),
                (CongestionEvent,      "congestion_events"),
                (OptimizationOutput,   "optimization_outputs"),
            ]:
                result = await session.execute(select(func.count(model.id)))
                counts[label] = result.scalar_one() or 0

        node_count = counts["nodes"]
        if node_count == 0:
            return _response("degraded", component, {
                "message": "Nodes table is empty — seed_nodes has not run yet.",
                "table_counts": counts,
            })

        return _response("healthy", component, {
            "connection": "ok",
            "table_counts": counts,
        })

    except Exception as e:
        logger.error("health.database.failed", error=str(e))
        return _response("unhealthy", component, {
            "error": str(e),
            "message": "Cannot connect to PostgreSQL.",
        })


# ── /health/scheduler ─────────────────────────────────────────────────────

@router.get(
    "/scheduler",
    summary="Scheduler tick loop health",
    description=(
        "Checks that the SchedulerTickLoop is alive and ticking. "
        "Status is 'degraded' if OCC conflict rate > 20% of ticks "
        "or skip rate > 10% of ticks."
    ),
)
async def health_scheduler(request: Request) -> JSONResponse:
    component = "scheduler"
    scheduler = getattr(request.app.state, "scheduler_loop", None)

    if scheduler is None:
        return _response("unhealthy", component, {
            "message": "SchedulerTickLoop not initialised.",
        })

    task = getattr(scheduler, "_task", None)
    task_alive = task is not None and not task.done()

    tick_count: int = getattr(scheduler, "_tick_count", 0)
    skipped: int = getattr(scheduler, "_skipped_ticks", 0)
    occ_conflicts: int = getattr(scheduler, "_total_occ_conflicts", 0)
    total_assigned: int = getattr(scheduler, "_total_assigned", 0)

    skip_rate = (skipped / tick_count) if tick_count > 0 else 0.0
    occ_rate = (occ_conflicts / tick_count) if tick_count > 0 else 0.0

    details = {
        "task_alive": task_alive,
        "tick_count": tick_count,
        "skipped_ticks": skipped,
        "skip_rate_pct": round(skip_rate * 100, 1),
        "total_occ_conflicts": occ_conflicts,
        "occ_conflict_rate_pct": round(occ_rate * 100, 1),
        "total_assigned": total_assigned,
    }

    if not task_alive:
        return _response("unhealthy", component, {
            **details,
            "message": "Scheduler asyncio.Task has stopped unexpectedly.",
        })

    if skip_rate > 0.10 or occ_rate > 0.20:
        return _response("degraded", component, {
            **details,
            "message": (
                f"High skip rate ({skip_rate*100:.1f}%) or "
                f"OCC conflict rate ({occ_rate*100:.1f}%)."
            ),
        })

    return _response("healthy", component, details)


# ── /health/carbon ────────────────────────────────────────────────────────

@router.get(
    "/carbon",
    summary="Carbon engine health",
    description=(
        "Checks that the CarbonEngine has readings for all 8 registered nodes "
        "and that readings are not stale (more than 2 simulated hours behind). "
        "Status is 'degraded' if fewer than 8 nodes have readings."
    ),
)
async def health_carbon(request: Request) -> JSONResponse:
    component = "carbon"
    engine = getattr(request.app.state, "simulation_engine", None)

    if engine is None:
        return _response("unhealthy", component, {
            "message": "SimulationEngine not initialised.",
        })

    try:
        latest_all = engine.carbon_engine.get_latest_all()
        current_sim_hour = engine.clock.sim_hour

        node_readings: Dict[str, Any] = {}
        stale_nodes: list = []

        for node_id, reading in latest_all.items():
            age_hours = abs(current_sim_hour - reading.sim_hour)
            is_stale = age_hours > 2
            if is_stale:
                stale_nodes.append(node_id)
            node_readings[node_id] = {
                "marginal_ci_gco2_kwh": round(reading.marginal_ci_gco2_kwh, 1),
                "renewable_fraction": round(reading.renewable_fraction, 2),
                "forecast_confidence": round(reading.forecast_confidence, 2),
                "sim_hour": reading.sim_hour,
                "age_hours": age_hours,
                "stale": is_stale,
            }

        covered = len(latest_all)
        details = {
            "nodes_covered": covered,
            "nodes_registered": 8,
            "current_sim_hour": current_sim_hour,
            "stale_nodes": stale_nodes,
            "readings": node_readings,
        }

        if covered < 8 or stale_nodes:
            return _response("degraded", component, {
                **details,
                "message": (
                    f"Only {covered}/8 nodes have carbon readings. "
                    f"Stale nodes: {stale_nodes or 'none'}."
                ),
            })

        return _response("healthy", component, details)

    except Exception as e:
        logger.error("health.carbon.failed", error=str(e))
        return _response("unhealthy", component, {
            "error": str(e),
            "message": "Failed to read from CarbonEngine.",
        })


# ── /health/simulation ────────────────────────────────────────────────────

@router.get(
    "/simulation",
    summary="Full simulation readiness",
    description=(
        "Checks the complete simulation stack: clock running, all 8 loops alive, "
        "DB reachable, and carbon engine populated. "
        "This is the most comprehensive check — use it for readiness probes. "
        "Status is 'degraded' if simulation is not running but process is healthy."
    ),
)
async def health_simulation(request: Request) -> JSONResponse:
    component = "simulation"
    engine = getattr(request.app.state, "simulation_engine", None)
    scheduler = getattr(request.app.state, "scheduler_loop", None)

    if engine is None or scheduler is None:
        return _response("unhealthy", component, {
            "message": "SimulationEngine or SchedulerTickLoop not initialised.",
        })

    # Check all async task loops
    loop_health: Dict[str, bool] = {}
    for attr, label in [
        ("_carbon_updater",   "carbon_updater"),
        ("_node_state_updater", "node_state_updater"),
        ("_task_generator",   "task_generator"),
        ("_metrics_flusher",  "metrics_flusher"),
    ]:
        loop_obj = getattr(engine, attr, None)
        if loop_obj is None:
            loop_health[label] = False
        else:
            task = getattr(loop_obj, "_task", None)
            loop_health[label] = task is not None and not task.done()

    scheduler_task = getattr(scheduler, "_task", None)
    loop_health["scheduler_tick"] = scheduler_task is not None and not scheduler_task.done()

    ws_task = getattr(request.app.state, "ws_broadcaster_task", None)
    loop_health["ws_broadcaster"] = ws_task is not None and not ws_task.done()

    # DB ping
    db_ok = False
    try:
        async with AsyncSessionLocal() as session:
            await session.execute(text("SELECT 1"))
            db_ok = True
    except Exception:
        pass

    dead_loops = [name for name, alive in loop_health.items() if not alive]
    clock_running = engine.clock.is_running

    details = {
        "clock_running": clock_running,
        "sim_hour": engine.clock.sim_hour,
        "db_reachable": db_ok,
        "loops": loop_health,
        "dead_loops": dead_loops,
        "queue_size": engine.task_arrival_queue.qsize(),
        "carbon_nodes_covered": len(engine.carbon_engine.get_latest_all()),
        "is_running": engine.clock.is_running,
    }

    if not db_ok or dead_loops:
        return _response("unhealthy", component, {
            **details,
            "message": (
                ("DB unreachable. " if not db_ok else "") +
                (f"Dead loops: {dead_loops}" if dead_loops else "")
            ).strip(),
        })

    if not clock_running:
        return _response("degraded", component, {
            **details,
            "message": "Process healthy but simulation clock is not running.",
        })

    return _response("healthy", component, details)
