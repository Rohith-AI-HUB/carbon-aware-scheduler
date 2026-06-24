"""
services/scheduler/api/websocket.py

WebSocket /ws/live — real-time dashboard broadcast.

Broadcasts a WebSocketMessage JSON payload every 2 real seconds to all
connected clients. Clients use this to update the dashboard without
polling individual HTTP endpoints.

Broadcast payload includes:
  - Simulation clock state
  - All node states (utilization, CI, power)
  - Scheduler queue depths (ready + deferred)
  - Last 10 scheduling decisions
  - SLA violations in the current simulated hour
  - Latest NSGA-II hypervolume
  - Emergency mode active flag
  - Scheduler mode distribution counts (nsga2 / greedy / emergency)

Connection lifecycle:
  - Client connects → immediately receives the first broadcast
  - Then receives updates every BROADCAST_INTERVAL_SECONDS
  - Disconnects (WebSocketDisconnect) are handled silently
  - The broadcaster task is a singleton asyncio.Task registered in
    app.state.ws_broadcaster_task during lifespan startup

Thread safety:
  - All state read is lock-free (reads from engine.get_status() which
    is safe, and DB reads via AsyncSession per broadcast cycle)
  - Connected-clients set is mutated only from the single event loop
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Optional, Set

import structlog
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from services.scheduler.api.schemas import (
    ClockSnapshot,
    NodeBroadcastItem,
    QueueSnapshot,
    RecentDecisionItem,
    WebSocketMessage,
)
from services.scheduler.db.session import AsyncSessionLocal
from services.scheduler.models.carbon_metric import CarbonMetric
from services.scheduler.models.node import Node
from services.scheduler.models.optimization_output import OptimizationOutput
from services.scheduler.models.scheduling_decision import SchedulingDecision
from services.scheduler.models.sla_violation import SLAViolation

logger = structlog.get_logger(__name__)
router = APIRouter(tags=["WebSocket"])

BROADCAST_INTERVAL_SECONDS = 2.0
MAX_RECENT_DECISIONS = 10


# ---------------------------------------------------------------------------
# Connection manager (singleton, lives in app.state)
# ---------------------------------------------------------------------------

class ConnectionManager:
    """
    Thread-safe set of active WebSocket connections.
    All operations run in the single asyncio event loop — no locking needed.
    """

    def __init__(self) -> None:
        self._active: Set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._active.add(ws)
        logger.info("ws.client_connected", total=len(self._active))

    def disconnect(self, ws: WebSocket) -> None:
        self._active.discard(ws)
        logger.info("ws.client_disconnected", total=len(self._active))

    async def broadcast(self, payload: str) -> None:
        """
        Send payload to all connected clients.
        Dead connections are removed on first send failure.
        """
        dead: Set[WebSocket] = set()
        for ws in list(self._active):
            try:
                await ws.send_text(payload)
            except Exception:
                dead.add(ws)
        for ws in dead:
            self._active.discard(ws)

    @property
    def connection_count(self) -> int:
        return len(self._active)


# ---------------------------------------------------------------------------
# WebSocket endpoint
# ---------------------------------------------------------------------------

@router.websocket("/ws/live")
async def ws_live(websocket: WebSocket) -> None:
    """
    Real-time dashboard feed.
    The client connects and receives state_update messages every 2 seconds.
    """
    manager: ConnectionManager = websocket.app.state.ws_manager
    await manager.connect(websocket)
    try:
        while True:
            # Keep-alive: read any client messages (pings) without blocking broadcast
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=0.1)
            except asyncio.TimeoutError:
                pass
            except WebSocketDisconnect:
                break
    finally:
        manager.disconnect(websocket)


# ---------------------------------------------------------------------------
# Broadcaster task (singleton asyncio.Task)
# ---------------------------------------------------------------------------

async def _build_broadcast_payload(app) -> Optional[str]:
    """
    Assemble the WebSocketMessage from:
      1. engine.get_status()  — lock-free, in-memory
      2. DB queries           — async, own session

    Returns JSON string or None if the engine isn't ready yet.
    """
    engine = getattr(app.state, "simulation_engine", None)
    scheduler = getattr(app.state, "scheduler_loop", None)
    if engine is None:
        return None

    # 1. Engine snapshot (lock-free)
    status = engine.get_status()
    clock_snap = status.get("clock", {})
    latest_ci: dict = status.get("latest_carbon_intensity", {})

    clock = ClockSnapshot(
        sim_hour=clock_snap.get("sim_hour", 0),
        sim_minute=clock_snap.get("sim_minute", 0),
        sim_elapsed_minutes=clock_snap.get("sim_elapsed_minutes", 0.0),
        # is_daytime / is_renewable_peak are @property on SimulationClock, not in get_snapshot()
        is_daytime=engine.clock.is_daytime,
        is_renewable_peak=engine.clock.is_renewable_peak,
        is_running=status.get("is_running", False),
    )

    # 2. Scheduler queue depths (from in-memory queue object)
    # Keys from SchedulerQueue.get_stats() are "ready" and "deferred" — not "ready_count"
    ready_count = 0
    deferred_count = 0
    if scheduler is not None:
        try:
            q_stats = scheduler._queue.get_stats()
            ready_count = q_stats.get("ready", 0)
            deferred_count = q_stats.get("deferred", 0)
        except Exception:
            pass

    queue_snap = QueueSnapshot(
        ready=ready_count,
        deferred=deferred_count,
        total=ready_count + deferred_count,
    )

    # 3. DB queries (single session, own transaction)
    node_items: list = []
    recent_decisions: list = []
    sla_last_hour = 0
    hypervolume_latest: Optional[float] = None
    mode_counts: dict = {}
    emergency_active = False

    try:
        async with AsyncSessionLocal() as session:
            # Node states
            node_result = await session.execute(
                select(Node).order_by(Node.node_type, Node.id)
            )
            nodes = node_result.scalars().all()

            # Latest CI per node (in-memory from carbon_engine is more up to date)
            for node in nodes:
                marginal_ci = latest_ci.get(node.id, 0.0)
                node_items.append(
                    NodeBroadcastItem(
                        node_id=node.id,
                        display_name=node.display_name,
                        node_type=node.node_type.value if hasattr(node.node_type, "value") else str(node.node_type),
                        utilization=node.current_utilization,
                        marginal_ci=marginal_ci,
                        power_watts=node.current_power_watts,
                        power_state=node.power_state.value if hasattr(node.power_state, "value") else str(node.power_state),
                        is_available=node.is_available,
                        queue_depth=node.current_queue_depth,
                    )
                )

            # Recent scheduling decisions
            dec_result = await session.execute(
                select(SchedulingDecision)
                .order_by(SchedulingDecision.decided_at.desc())
                .limit(MAX_RECENT_DECISIONS)
            )
            decisions = dec_result.scalars().all()
            for d in decisions:
                recent_decisions.append(
                    RecentDecisionItem(
                        task_id=d.task_id,
                        node_id=d.node_id,
                        scheduler_mode=d.scheduler_mode.value if hasattr(d.scheduler_mode, "value") else str(d.scheduler_mode),
                        cost_total=d.cost_total,
                        marginal_ci_at_decision=d.marginal_ci_at_decision,
                        sim_hour_at_decision=d.sim_hour_at_decision,
                        decided_at=d.decided_at,
                    )
                )

            # Scheduler mode distribution (last 200 decisions)
            mode_result = await session.execute(
                select(SchedulingDecision.scheduler_mode, func.count(SchedulingDecision.id))
                .group_by(SchedulingDecision.scheduler_mode)
                .order_by(func.count(SchedulingDecision.id).desc())
                .limit(200)
            )
            for row in mode_result.all():
                mode_val = row[0].value if hasattr(row[0], "value") else str(row[0])
                mode_counts[mode_val] = row[1]

            # SLA violations in current simulated hour
            sla_result = await session.execute(
                select(func.count(SLAViolation.id)).where(
                    SLAViolation.sim_hour == clock.sim_hour
                )
            )
            sla_last_hour = sla_result.scalar_one() or 0

            # Latest hypervolume from optimization_outputs
            hv_result = await session.execute(
                select(OptimizationOutput.hypervolume)
                .where(OptimizationOutput.hypervolume.isnot(None))
                .order_by(OptimizationOutput.id.desc())
                .limit(1)
            )
            hv_row = hv_result.scalar_one_or_none()
            hypervolume_latest = float(hv_row) if hv_row is not None else None

            # Emergency mode: check if ≥50% nodes are unavailable
            unavailable_result = await session.execute(
                select(func.count(Node.id)).where(Node.is_available == False)  # noqa: E712
            )
            total_result_nodes = await session.execute(select(func.count(Node.id)))
            unavailable_count = unavailable_result.scalar_one() or 0
            total_count = total_result_nodes.scalar_one() or 1
            emergency_active = unavailable_count >= total_count * 0.5

    except Exception as e:
        logger.warning("ws.broadcast_db_error", error=str(e))

    msg = WebSocketMessage(
        type="state_update",
        timestamp=datetime.now(timezone.utc),
        clock=clock,
        nodes=node_items,
        queue=queue_snap,
        recent_decisions=recent_decisions,
        sla_violations_last_hour=sla_last_hour,
        hypervolume_latest=hypervolume_latest,
        emergency_active=emergency_active,
        scheduler_mode_counts=mode_counts,
    )
    return msg.model_dump_json()


async def run_broadcaster(app) -> None:
    """
    Singleton asyncio.Task: build and broadcast every BROADCAST_INTERVAL_SECONDS.
    Runs until cancelled (lifespan shutdown).
    """
    manager: ConnectionManager = app.state.ws_manager
    logger.info("ws.broadcaster_started", interval=BROADCAST_INTERVAL_SECONDS)

    while True:
        try:
            if manager.connection_count > 0:
                payload = await _build_broadcast_payload(app)
                if payload:
                    await manager.broadcast(payload)
        except Exception as e:
            logger.error("ws.broadcaster_error", error=str(e))

        await asyncio.sleep(BROADCAST_INTERVAL_SECONDS)
