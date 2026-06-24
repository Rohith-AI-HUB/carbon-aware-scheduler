"""
services/scheduler/api/routes_nodes.py

Node state routes.

GET /nodes               — all 8 nodes (full detail)
GET /nodes/{node_id}     — single node full detail

All routes are READ-ONLY. Node state is written exclusively by
NodeStateUpdaterLoop. Routes return snapshots from the DB; they do
NOT acquire any simulation locks.
"""

from __future__ import annotations

from typing import List

import structlog
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from services.scheduler.api.schemas import NodeResponse
from services.scheduler.db.session import get_db
from services.scheduler.models.node import Node

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/nodes", tags=["Nodes"])


@router.get(
    "",
    response_model=List[NodeResponse],
    summary="List all nodes",
    description="Returns all 8 nodes ordered by node_type then id.",
)
async def list_nodes(
    session: AsyncSession = Depends(get_db),
) -> List[NodeResponse]:
    result = await session.execute(
        select(Node).order_by(Node.node_type, Node.id)
    )
    nodes = result.scalars().all()
    return [NodeResponse.model_validate(n) for n in nodes]


@router.get(
    "/{node_id}",
    response_model=NodeResponse,
    summary="Get a single node",
)
async def get_node(
    node_id: str,
    session: AsyncSession = Depends(get_db),
) -> NodeResponse:
    result = await session.execute(select(Node).where(Node.id == node_id))
    node = result.scalar_one_or_none()
    if node is None:
        raise HTTPException(status_code=404, detail=f"Node '{node_id}' not found.")
    return NodeResponse.model_validate(node)
