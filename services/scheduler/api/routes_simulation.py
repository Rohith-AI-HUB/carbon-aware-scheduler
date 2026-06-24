"""
services/scheduler/api/routes_simulation.py

Simulation control routes — moved out of main.py so they can be mounted
under the /api/v1/ prefix cleanly.

GET   /simulation/status   — clock, queue, tick stats (lock-free)
POST  /simulation/start    — restart clock if stopped
POST  /simulation/stop     — graceful clock stop
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict

import structlog
from fastapi import APIRouter, Request

from services.scheduler.api.schemas import ClockSnapshot, QueueSnapshot, SimulationStatusResponse

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/simulation", tags=["Simulation"])


@router.get(
    "/status",
    response_model=SimulationStatusResponse,
    summary="Current simulation status",
    description=(
        "Returns clock state, queue depths, scheduler tick stats, and "
        "latest carbon intensity per node. Reads lock-free in-memory state — "
        "safe to call at any frequency."
    ),
)
async def simulation_status(request: Request) -> SimulationStatusResponse:
    engine = request.app.state.simulation_engine
    scheduler = request.app.state.scheduler_loop

    status = engine.get_status()
    clock_snap = status.get("clock", {})

    # Queue depths — use correct keys from SchedulerQueue.get_stats()
    ready_count = 0
    deferred_count = 0
    try:
        q_stats = scheduler._queue.get_stats()
        ready_count = q_stats.get("ready", 0)          # key is "ready", not "ready_count"
        deferred_count = q_stats.get("deferred", 0)    # key is "deferred", not "deferred_count"
    except Exception:
        pass

    clock = ClockSnapshot(
        sim_hour=clock_snap.get("sim_hour", 0),
        sim_minute=clock_snap.get("sim_minute", 0),
        sim_elapsed_minutes=clock_snap.get("sim_elapsed_minutes", 0.0),
        is_daytime=engine.clock.is_daytime,           # property on clock, not in snapshot dict
        is_renewable_peak=engine.clock.is_renewable_peak,
        is_running=engine.clock.is_running,
    )

    return SimulationStatusResponse(
        is_running=engine.clock.is_running,
        clock=clock,
        queue=QueueSnapshot(
            ready=ready_count,
            deferred=deferred_count,
            total=ready_count + deferred_count,
        ),
        latest_carbon_intensity=status.get("latest_carbon_intensity", {}),
        real_elapsed_seconds=status.get("real_elapsed_seconds", 0.0),
        tick_count=getattr(scheduler, "_tick_count", 0),
        skipped_ticks=getattr(scheduler, "_skipped_ticks", 0),
        total_assigned=getattr(scheduler, "_total_assigned", 0),
        total_occ_conflicts=getattr(scheduler, "_total_occ_conflicts", 0),
        carbon_buffer_size=status.get("carbon_buffer_size", 0),
        energy_buffer_size=status.get("energy_buffer_size", 0),
    )


@router.post(
    "/start",
    summary="Start or resume the simulation",
    description=(
        "If the simulation clock is not running, restarts it. "
        "Simulation auto-starts on application startup — this is a safety valve "
        "for manual restart after POST /simulation/stop."
    ),
)
async def simulation_start(request: Request) -> Dict[str, Any]:
    engine = request.app.state.simulation_engine
    scheduler = request.app.state.scheduler_loop
    if engine.clock.is_running:
        return {
            "status": "already_running",
            "sim_hour": engine.clock.sim_hour,
        }
    # Stop and restart the scheduler loop so it picks up the fresh clock
    await scheduler.stop()
    scheduler.reset()
    await engine.restart()
    await scheduler.start()
    logger.info("simulation.started_via_api", sim_hour=engine.clock.sim_hour)
    return {"status": "started", "sim_hour": engine.clock.sim_hour}


@router.post(
    "/stop",
    summary="Gracefully stop the simulation",
    description=(
        "Signals the simulation clock to stop. All in-flight scheduler ticks "
        "drain gracefully. Metrics are flushed to DB. "
        "The application process stays alive — restart via POST /simulation/start."
    ),
)
async def simulation_stop(request: Request) -> Dict[str, Any]:
    engine = request.app.state.simulation_engine
    if not engine.clock.is_running:
        return {"status": "already_stopped"}
    await engine.clock.stop()
    logger.info("simulation.stopped_via_api", sim_hour=engine.clock.sim_hour)
    return {
        "status": "stopped",
        "sim_hour": engine.clock.sim_hour,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
