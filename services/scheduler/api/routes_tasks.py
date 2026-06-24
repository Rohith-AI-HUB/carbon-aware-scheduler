"""
services/scheduler/api/routes_tasks.py

Task CRUD routes.

POST   /tasks                — manually submit a task
GET    /tasks/{task_id}      — fetch one task by ID
GET    /tasks                — list tasks with status/class filters

Design:
  - Routes are READ-ONLY for simulation state. The scheduler tick loop is the
    only writer to task.status. POST /tasks inserts PENDING tasks — it does
    NOT directly invoke the scheduler.
  - All DB access uses get_db() FastAPI dependency (AsyncSession).
  - Pagination via `limit` and `offset` query params (default 50/0).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import List, Optional

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from services.scheduler.api.rate_limit import task_submit_limiter
from services.scheduler.api.schemas import TaskCreateRequest, TaskListResponse, TaskResponse
from services.scheduler.db.session import get_db
from services.scheduler.models.task import LatencyClass, Task, TaskStatus

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/tasks", tags=["Tasks"])


# ---------------------------------------------------------------------------
# POST /tasks
# ---------------------------------------------------------------------------

@router.post(
    "",
    response_model=TaskResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit a task manually",
    description=(
        "Inserts a new PENDING task directly into the database. "
        "The scheduler tick loop will pick it up within the next tick interval (≤2 s)."
    ),
)
async def create_task(
    body: TaskCreateRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db),
) -> TaskResponse:
    # Validate latency_class
    try:
        lc = LatencyClass(body.latency_class)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid latency_class '{body.latency_class}'. Must be 'class_a' or 'class_b'.",
        )

    now = datetime.now(timezone.utc)
    task = Task(
        id=str(uuid.uuid4()),
        latency_class=lc,
        status=TaskStatus.PENDING,
        cpu_requirement=body.cpu_requirement,
        memory_requirement_gb=body.memory_requirement_gb,
        estimated_execution_time_ms=body.estimated_execution_time_ms,
        deadline_ms=body.deadline_ms,
        priority=body.priority,
        carbon_sensitivity=body.carbon_sensitivity,
        aging_factor=0.0,
        scheduler_ticks_waiting=0,
        queue_arrival_time=now,
        simulated_hour=body.simulated_hour,
        workload_profile_tag=body.workload_profile_tag,
        created_at=now,
    )
    session.add(task)
    await session.commit()
    await session.refresh(task)

    # Push task ID into the arrival queue so the scheduler picks it up fast
    engine = getattr(request.app.state, "simulation_engine", None)
    if engine is not None:
        try:
            engine.task_arrival_queue.put_nowait(task.id)
        except Exception:
            # Queue full — scheduler will still pick it up on next DB scan
            logger.warning("routes_tasks.arrival_queue_full", task_id=task.id)

    logger.info("routes_tasks.task_created", task_id=task.id, latency_class=lc.value)

    # Inform client how many submissions remain in this 60-second window
    remaining = task_submit_limiter.remaining(request)
    response.headers["X-RateLimit-Limit"] = "30"
    response.headers["X-RateLimit-Remaining"] = str(remaining)
    response.headers["X-RateLimit-Window"] = "60s"

    return TaskResponse.model_validate(task)


# ---------------------------------------------------------------------------
# GET /tasks/{task_id}
# ---------------------------------------------------------------------------

@router.get(
    "/{task_id}",
    response_model=TaskResponse,
    summary="Get a single task",
)
async def get_task(
    task_id: str,
    session: AsyncSession = Depends(get_db),
) -> TaskResponse:
    result = await session.execute(select(Task).where(Task.id == task_id))
    task = result.scalar_one_or_none()
    if task is None:
        raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found.")
    return TaskResponse.model_validate(task)


# ---------------------------------------------------------------------------
# GET /tasks
# ---------------------------------------------------------------------------

@router.get(
    "",
    response_model=TaskListResponse,
    summary="List tasks",
    description="Filter by status and/or latency class. Results ordered by created_at DESC.",
)
async def list_tasks(
    status_filter: Optional[str] = Query(None, alias="status", description="pending|scheduled|running|completed|failed|sla_violated"),
    latency_class: Optional[str] = Query(None, alias="class", description="class_a or class_b"),
    simulated_hour: Optional[int] = Query(None, ge=0, le=23),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_db),
) -> TaskListResponse:
    # Build filter list
    filters = []
    if status_filter:
        try:
            filters.append(Task.status == TaskStatus(status_filter))
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid status '{status_filter}'.",
            )
    if latency_class:
        try:
            filters.append(Task.latency_class == LatencyClass(latency_class))
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid latency_class '{latency_class}'.",
            )
    if simulated_hour is not None:
        filters.append(Task.simulated_hour == simulated_hour)

    # Count total matching rows
    count_stmt = select(func.count()).select_from(Task)
    if filters:
        count_stmt = count_stmt.where(*filters)
    total_result = await session.execute(count_stmt)
    total = total_result.scalar_one()

    # Fetch page
    stmt = select(Task).order_by(Task.created_at.desc()).offset(offset).limit(limit)
    if filters:
        stmt = stmt.where(*filters)
    result = await session.execute(stmt)
    tasks = result.scalars().all()

    return TaskListResponse(
        total=total,
        tasks=[TaskResponse.model_validate(t) for t in tasks],
    )
