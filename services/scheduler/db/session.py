"""
Database session management — Updated for Pre-Installment-3 concurrency rules.

New additions vs Installment 2:
  - repeatable_read_session(): async context manager for scheduler tick reads
  - optimistic_lock_update(): helper that checks row_version before committing
  - bulk_insert_helper(): for metric write-batching
  - All isolation level management is centralised HERE, not scattered in loop code
"""

from __future__ import annotations
from contextlib import asynccontextmanager
from typing import AsyncGenerator, TypeVar, Type, Optional, Any
import structlog

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    AsyncEngine,
    create_async_engine,
    async_sessionmaker,
)
from sqlalchemy import create_engine, Engine, text
from sqlalchemy.orm import DeclarativeBase

from services.scheduler.config import settings

logger = structlog.get_logger(__name__)

T = TypeVar("T")


class Base(DeclarativeBase):
    """
    SQLAlchemy declarative base.
    All ORM models inherit from this.
    Alembic env.py imports this to access metadata.
    """
    pass


# ---------------------------------------------------------------------------
# Async engine (application code)
# ---------------------------------------------------------------------------
async_engine: AsyncEngine = create_async_engine(
    settings.db.async_url,
    pool_size=5,
    max_overflow=10,
    pool_pre_ping=True,
    pool_recycle=3600,
    echo=settings.debug,
)

AsyncSessionLocal = async_sessionmaker(
    bind=async_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
    autocommit=False,
)

# ---------------------------------------------------------------------------
# Sync engine (Alembic migrations only — never used in application code)
# ---------------------------------------------------------------------------
sync_engine: Engine = create_engine(
    settings.db.sync_url,
    pool_pre_ping=True,
    echo=settings.debug,
)


# ---------------------------------------------------------------------------
# Standard session dependency (FastAPI routes)
# ---------------------------------------------------------------------------
async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    FastAPI dependency: yields one session per HTTP request.
    Commits on clean exit, rolls back on exception.
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


# ---------------------------------------------------------------------------
# REPEATABLE READ session (SchedulerTickLoop reads)
# ---------------------------------------------------------------------------
@asynccontextmanager
async def repeatable_read_session() -> AsyncGenerator[AsyncSession, None]:
    """
    Context manager providing a session with REPEATABLE READ isolation.

    Used exclusively by SchedulerTickLoop during the cost evaluation phase.
    Prevents the scheduler from reading node utilization values that change
    mid-batch due to concurrent NodeStateUpdaterLoop writes.

    Usage:
        async with repeatable_read_session() as session:
            nodes = await session.execute(select(Node).where(...))

    IMPORTANT: This session is READ-ONLY by convention.
    Do NOT issue INSERT/UPDATE inside this context — use a standard
    session for writes (and verify row_version first).
    """
    async with AsyncSessionLocal() as session:
        try:
            async with session.begin():
                await session.execute(
                    text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                )
                yield session
                # Read-only: explicit rollback to release any locks immediately
                await session.rollback()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


# ---------------------------------------------------------------------------
# Optimistic lock write helper
# ---------------------------------------------------------------------------
class OptimisticLockConflict(Exception):
    """
    Raised when a node's row_version has changed between the scheduler's
    read phase and write phase, indicating concurrent modification.
    """
    def __init__(self, node_id: str, expected_version: int, actual_version: int):
        self.node_id = node_id
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"Optimistic lock conflict on node {node_id}: "
            f"expected version {expected_version}, got {actual_version}"
        )


async def check_node_row_version(
    session: AsyncSession,
    node_id: str,
    expected_version: int,
) -> bool:
    """
    Verifies that node.row_version still matches expected_version.

    Called by SchedulerTickLoop immediately before writing a scheduling_decision.
    If the version has changed, the assignment must be retried or skipped.

    Returns True if version matches (safe to proceed).
    Returns False if version has changed (retry/skip required).

    Uses SELECT ... FOR UPDATE to lock the row for the subsequent write.
    """
    from sqlalchemy import select
    # Import here to avoid circular import (models import Base from this module)
    from services.scheduler.models.node import Node

    result = await session.execute(
        select(Node.row_version)
        .where(Node.id == node_id)
        .with_for_update()   # Lock row until transaction commits
    )
    actual_version = result.scalar_one_or_none()

    if actual_version is None:
        logger.warning("optimistic_lock.node_not_found", node_id=node_id)
        return False

    if actual_version != expected_version:
        logger.warning(
            "optimistic_lock.conflict",
            node_id=node_id,
            expected=expected_version,
            actual=actual_version,
        )
        return False

    return True


# ---------------------------------------------------------------------------
# Bulk insert helper (metric write-batching)
# ---------------------------------------------------------------------------
async def bulk_insert_metrics(
    session: AsyncSession,
    records: list,
) -> int:
    """
    Inserts a batch of ORM model instances using bulk INSERT.
    Returns the number of rows inserted.

    Uses session.add_all() + flush() rather than bulk_insert_mappings()
    to preserve ORM event hooks and type validation.

    Called exclusively by MetricsFlusherLoop.
    """
    if not records:
        return 0

    session.add_all(records)
    await session.flush()
    count = len(records)
    logger.debug("bulk_insert_metrics.flushed", count=count, model=type(records[0]).__name__)
    return count


# ---------------------------------------------------------------------------
# Startup / shutdown
# ---------------------------------------------------------------------------
async def init_db() -> None:
    """
    Creates all tables from ORM metadata.
    Used in integration tests and first-run startup.
    In production: Alembic handles this.
    """
    async with async_engine.begin() as conn:
        # Must import models package to populate Base.metadata
        import services.scheduler.models  # noqa: F401
        await conn.run_sync(Base.metadata.create_all)

        # ── Schema migrations for iterative dev ──────────────────────
        # Add source column to carbon_metrics (P1.1 API integration)
        try:
            await conn.execute(
                text(
                    "ALTER TABLE carbon_metrics "
                    "ADD COLUMN IF NOT EXISTS source VARCHAR(16) NOT NULL DEFAULT 'synthetic'"
                )
            )
        except Exception:
            logger.warning("database.migrate_source_column_skipped")

        logger.info(
            "database.tables_created",
            tables=list(Base.metadata.tables.keys())
        )


async def close_db() -> None:
    """Dispose connection pool on application shutdown."""
    await async_engine.dispose()
    logger.info("database.connection_pool_closed")
