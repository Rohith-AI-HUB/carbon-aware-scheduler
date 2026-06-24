"""
services/scheduler/main.py

FastAPI application entry point — Installment 5 (improved).

Changes from initial Installment 5:
  - ALL API routes mounted under /api/v1/ prefix (versioned)
  - Rate limiting on POST /api/v1/tasks (30/min per IP via RateLimiter)
  - Simulation control routes extracted to routes_simulation.py
  - Scheduler runtime metrics routes added (routes_scheduler_metrics.py)
  - Component health checks added (health.py)
  - Bug fix: queue stat keys "ready"/"deferred" (not "ready_count"/"deferred_count")
  - Bug fix: is_daytime / is_renewable_peak read from clock property, not snapshot dict

Startup sequence (ORDER CRITICAL — matches blueprint §5 exactly):
  1. init_db()
  2. seed_nodes() if nodes table empty
  3. experiment_ctx = ExperimentContext.from_settings(SimulationMode.RESEARCH)
  4. engine = SimulationEngine()
  5. engine.register_nodes(NODE_CONFIGS)
  6. await engine.start()
  7. scheduler = SchedulerTickLoop(...)
  8. await scheduler.start()
  9. ws_broadcaster = asyncio.create_task(run_broadcaster)

Shutdown (reverse order per CONCURRENCY_SPEC §9):
  1. Cancel ws_broadcaster
  2. await scheduler.stop()
  3. await engine.stop()
  4. await close_db()

Route layout:
  /                         root info
  /docs                     OpenAPI UI
  /health                   basic liveness
  /health/database          DB component health
  /health/scheduler         scheduler component health
  /health/carbon            carbon engine health
  /health/simulation        full simulation readiness
  /api/v1/tasks             task CRUD
  /api/v1/nodes             node state
  /api/v1/metrics/carbon    carbon intensity
  /api/v1/metrics/energy    energy consumption
  /api/v1/metrics/sla       SLA violations
  /api/v1/metrics/scheduler scheduler runtime metrics (NEW)
  /api/v1/metrics/scheduler/history hypervolume trend (NEW)
  /api/v1/metrics/scheduler/ticks   live tick counters (NEW)
  /api/v1/schedule/decisions
  /api/v1/schedule/optimization
  /api/v1/simulation/status
  /api/v1/simulation/start
  /api/v1/simulation/stop
  /ws/live                  WebSocket (kept at root — standard for WS)
"""

from __future__ import annotations

import asyncio
import os
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List

import structlog
from fastapi import APIRouter, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select

from services.scheduler.api.health import router as health_router
from services.scheduler.api.rate_limit import task_submit_limiter
from services.scheduler.api.routes_metrics import router as metrics_router
from services.scheduler.api.routes_nodes import router as nodes_router
from services.scheduler.api.routes_schedule import router as schedule_router
from services.scheduler.api.routes_scheduler_metrics import router as scheduler_metrics_router
from services.scheduler.api.routes_simulation import router as simulation_router
from services.scheduler.api.routes_tasks import router as tasks_router
from services.scheduler.api.websocket import ConnectionManager, router as ws_router
from services.scheduler.api.websocket import run_broadcaster
from services.scheduler.config import settings
from services.scheduler.core.experiment_context import ExperimentContext, SimulationMode
from services.scheduler.core.scheduler_engine import SchedulerTickLoop
from services.scheduler.db.session import AsyncSessionLocal, close_db, init_db
from services.scheduler.logging_config import configure_logging
from services.scheduler.metrics import get_metrics_output
from services.scheduler.middleware import register_middleware_and_handlers
from services.scheduler.models.node import Node
from services.simulation_engine.engine import SimulationEngine

# ── Configure structlog BEFORE any logger calls ──────────────────────────────
configure_logging()

logger = structlog.get_logger(__name__)

# ---------------------------------------------------------------------------
# Node configs — must match scripts/seed_nodes.py exactly
# ---------------------------------------------------------------------------

NODE_CONFIGS: List[Dict[str, str]] = [
    {"node_id": "edge-node-01",        "grid_region_code": "EDGE-LOCAL-SOLAR"},
    {"node_id": "edge-node-02",        "grid_region_code": "GB-NATIONAL"},
    {"node_id": "edge-node-03",        "grid_region_code": "DE-TENNET"},
    {"node_id": "edge-node-04",        "grid_region_code": "FR-RTE"},
    {"node_id": "edge-node-05",        "grid_region_code": "NL-TENNET"},
    {"node_id": "cloud-node-us-east",  "grid_region_code": "US-PJM"},
    {"node_id": "cloud-node-eu-west",  "grid_region_code": "IE-EIRGRID"},
    {"node_id": "cloud-node-ap-south", "grid_region_code": "IN-GRID"},
]


# ---------------------------------------------------------------------------
# Seed helper
# ---------------------------------------------------------------------------

async def _seed_if_empty() -> None:
    """
    Seed the 8 nodes if the nodes table is empty.
    Delegates to scripts/seed_nodes.seed_nodes() which uses merge() — idempotent.
    """
    async with AsyncSessionLocal() as session:
        result = await session.execute(select(Node).limit(1))
        if result.scalar_one_or_none() is None:
            logger.info("main.seeding_nodes")
            # Ensure scripts/ directory is importable regardless of working dir
            project_root = os.path.dirname(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            )
            if project_root not in sys.path:
                sys.path.insert(0, project_root)
            from scripts.seed_nodes import seed_nodes  # type: ignore[import]
            await seed_nodes()
            logger.info("main.nodes_seeded")
        else:
            logger.info("main.nodes_already_seeded")


# ---------------------------------------------------------------------------
# Lifespan context manager
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI lifespan. Startup before yield, shutdown after."""
    logger.info("main.startup_begin", app=settings.app_name, version=settings.app_version)

    # ── Step 1 ─────────────────────────────────────────────────────────
    await init_db()
    logger.info("main.db_initialised")

    # ── Step 2 ─────────────────────────────────────────────────────────
    await _seed_if_empty()

    # ── Step 3 ─────────────────────────────────────────────────────────
    experiment_ctx = ExperimentContext.from_settings(SimulationMode.RESEARCH)
    app.state.experiment_ctx = experiment_ctx
    logger.info(
        "main.experiment_context_created",
        mode=experiment_ctx.mode.value,
        run_id=experiment_ctx.run_id,
    )

    # ── Step 4 ─────────────────────────────────────────────────────────
    engine = SimulationEngine()
    app.state.simulation_engine = engine

    # ── Step 5 ─────────────────────────────────────────────────────────
    engine.register_nodes(NODE_CONFIGS)

    # ── Step 6 ─────────────────────────────────────────────────────────
    await engine.start()
    logger.info("main.simulation_engine_started")

    # ── Step 7 ─────────────────────────────────────────────────────────
    scheduler = SchedulerTickLoop(
        clock=engine.clock,
        carbon_engine=engine.carbon_engine,
        experiment_context=experiment_ctx,
        task_arrival_queue=engine.task_arrival_queue,
        scheduler_tick_lock=engine.scheduler_tick_lock,
        node_state_write_lock=engine.node_state_write_lock,
        simulation_engine=engine,
    )
    app.state.scheduler_loop = scheduler

    # ── Step 8 ─────────────────────────────────────────────────────────
    await scheduler.start()
    logger.info("main.scheduler_started")

    # ── Step 9 ─────────────────────────────────────────────────────────
    app.state.ws_manager = ConnectionManager()
    broadcaster_task = asyncio.create_task(run_broadcaster(app), name="WsBroadcaster")
    app.state.ws_broadcaster_task = broadcaster_task
    logger.info("main.ws_broadcaster_started")

    logger.info("main.startup_complete")
    yield

    # ── SHUTDOWN ───────────────────────────────────────────────────────
    logger.info("main.shutdown_begin")

    broadcaster_task.cancel()
    try:
        await broadcaster_task
    except asyncio.CancelledError:
        pass

    await scheduler.stop()
    logger.info("main.scheduler_stopped")

    await engine.stop()
    logger.info("main.simulation_engine_stopped")

    await close_db()
    logger.info("main.shutdown_complete")


# ---------------------------------------------------------------------------
# Application factory
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Carbon-Aware Dynamic Task Scheduler",
    description=(
        "Research-grade simulation framework scheduling computational tasks across "
        "edge nodes and cloud datacenters while minimising carbon emissions, energy "
        "consumption, latency violations, and congestion using NSGA-II multi-objective "
        "optimisation.\n\n"
        "All API routes are versioned under `/api/v1/`. "
        "Health checks are at `/health/*`. "
        "Real-time data via WebSocket at `/ws/live`."
    ),
    version=settings.app_version,
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],   # Tighten in production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Production middleware: Request ID + Prometheus HTTP metrics ───────────
# Exception handlers (validation, HTTP, unhandled) are also registered here.
register_middleware_and_handlers(app)

# ---------------------------------------------------------------------------
# Rate limiting middleware
# ---------------------------------------------------------------------------

@app.middleware("http")
async def rate_limit_post_tasks(request: Request, call_next):
    """
    Apply rate limit to POST /api/v1/tasks only.
    All other routes pass through without rate-limit overhead.
    """
    if request.method == "POST" and request.url.path.endswith("/tasks"):
        try:
            await task_submit_limiter.check(request)
        except Exception as exc:
            # Re-raise FastAPI HTTPException (429) as JSONResponse
            from fastapi.exceptions import HTTPException as FastHTTPException
            if isinstance(exc, FastHTTPException):
                return JSONResponse(
                    status_code=exc.status_code,
                    content=exc.detail,
                    headers=dict(exc.headers or {}),
                )
            raise
    return await call_next(request)


# ---------------------------------------------------------------------------
# Versioned API router  — all /api/v1/* routes go through here
# ---------------------------------------------------------------------------

api_v1 = APIRouter(prefix="/api/v1")

api_v1.include_router(tasks_router)               # /api/v1/tasks
api_v1.include_router(nodes_router)               # /api/v1/nodes
api_v1.include_router(metrics_router)             # /api/v1/metrics/carbon|energy|sla
api_v1.include_router(scheduler_metrics_router)   # /api/v1/metrics/scheduler
api_v1.include_router(schedule_router)            # /api/v1/schedule/decisions|optimization
api_v1.include_router(simulation_router)          # /api/v1/simulation/status|start|stop

app.include_router(api_v1)

# Health checks — deliberately NOT versioned (convention: health at root level)
app.include_router(health_router)   # /health/database|scheduler|carbon|simulation

# WebSocket — kept at root for simplicity (no version in WS path)
app.include_router(ws_router)       # /ws/live


# ---------------------------------------------------------------------------
# Basic liveness — root health (backwards compat)
# ---------------------------------------------------------------------------

@app.get(
    "/health",
    tags=["Health"],
    summary="Basic application liveness",
    description=(
        "Fast liveness probe. Returns 200 when the process is alive and DB is reachable. "
        "For detailed component checks use /health/database, /health/scheduler, etc."
    ),
)
async def health_check(request: Request) -> JSONResponse:
    try:
        engine = getattr(request.app.state, "simulation_engine", None)
        if engine is None:
            return JSONResponse(
                status_code=503,
                content={
                    "status": "unhealthy",
                    "reason": "simulation_engine_not_initialised",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )
        async with AsyncSessionLocal() as session:
            await session.execute(select(Node).limit(1))

        return JSONResponse(content={
            "status": "healthy",
            "sim_running": engine.clock.is_running,
            "sim_hour": engine.clock.sim_hour,
            "version": settings.app_version,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "links": {
                "database":   "/health/database",
                "scheduler":  "/health/scheduler",
                "carbon":     "/health/carbon",
                "simulation": "/health/simulation",
            },
        })
    except Exception as e:
        logger.error("health_check.failed", error=str(e))
        return JSONResponse(
            status_code=503,
            content={
                "status": "unhealthy",
                "reason": str(e),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )


# ---------------------------------------------------------------------------
# Root redirect
# ---------------------------------------------------------------------------

@app.get("/", include_in_schema=False)
async def root() -> JSONResponse:
    return JSONResponse({
        "service": settings.app_name,
        "version": settings.app_version,
        "api_base": "/api/v1",
        "docs": "/docs",
        "health": "/health",
        "metrics": "/metrics",
        "websocket": "ws://host/ws/live",
        "endpoints": {
            "tasks":              "/api/v1/tasks",
            "nodes":              "/api/v1/nodes",
            "metrics":            "/api/v1/metrics/carbon|energy|sla|scheduler",
            "schedule":           "/api/v1/schedule/decisions|optimization",
            "simulation":         "/api/v1/simulation/status|start|stop",
            "health_components":  "/health/database|scheduler|carbon|simulation",
        },
    })


# ── Prometheus metrics scrape endpoint ────────────────────────────────────
@app.get(
    "/metrics",
    tags=["Observability"],
    summary="Prometheus metrics",
    description=(
        "Prometheus text-format metrics for scraping by Prometheus, Grafana Agent, "
        "or any OpenMetrics-compatible collector. "
        "All metrics use the `cas_` prefix (Carbon-Aware Scheduler)."
    ),
    include_in_schema=True,
)
async def prometheus_metrics() -> Response:
    body, content_type = get_metrics_output()
    return Response(content=body, media_type=content_type)
