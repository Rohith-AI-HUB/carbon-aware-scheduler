"""
migrations/env.py

Alembic migration environment.

Key design decisions:

1. Uses the SYNC engine from services/scheduler/db/session.py — Alembic does
   not support asyncpg natively; the sync engine uses psycopg2 instead.

2. Database URL is pulled from environment variables (same as the app),
   so migrations always target the same database the app uses.

3. `target_metadata` points to the SQLAlchemy Base metadata — this enables
   `alembic revision --autogenerate` to detect schema drift.

4. `compare_type=True` — detects column type changes (e.g. VARCHAR → TEXT).

5. `include_schemas=False` — all tables are in the public schema.

Running migrations:
    # From project root
    alembic upgrade head        # apply all pending migrations
    alembic downgrade base      # roll back everything (dev only)

    # Inside Docker
    docker compose exec scheduler alembic upgrade head
"""

from __future__ import annotations

import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

# ---------------------------------------------------------------------------
# Ensure the project root is on sys.path so we can import services.*
# ---------------------------------------------------------------------------
_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

# ---------------------------------------------------------------------------
# Import ORM models so their metadata is registered on Base.metadata
# ---------------------------------------------------------------------------
import services.scheduler.models  # noqa: F401 — populates Base.metadata
from services.scheduler.db.session import Base

# ---------------------------------------------------------------------------
# Alembic Config object (from alembic.ini)
# ---------------------------------------------------------------------------
config = context.config

# Interpret the config file's logging section
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# ---------------------------------------------------------------------------
# Dynamic database URL — pulled from environment, not from alembic.ini
# ---------------------------------------------------------------------------

def _build_sync_url() -> str:
    """
    Build a psycopg2 (sync) DSN from the same environment variables
    the application uses (DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD).
    Falls back to the alembic.ini sqlalchemy.url if env vars are absent.
    """
    host     = os.getenv("DB_HOST",     "localhost")
    port     = os.getenv("DB_PORT",     "5432")
    name     = os.getenv("DB_NAME",     "carbon_scheduler")
    user     = os.getenv("DB_USER",     "scheduler_user")
    password = os.getenv("DB_PASSWORD", "scheduler_pass")
    return f"postgresql+psycopg2://{user}:{password}@{host}:{port}/{name}"


config.set_main_option("sqlalchemy.url", _build_sync_url())

# ---------------------------------------------------------------------------
# Metadata target — enables autogenerate
# ---------------------------------------------------------------------------
target_metadata = Base.metadata


# ---------------------------------------------------------------------------
# Offline mode (generate SQL without a live DB connection)
# ---------------------------------------------------------------------------

def run_migrations_offline() -> None:
    """
    Emit SQL to stdout rather than executing against a DB.
    Useful for reviewing what a migration will do, or for DBAs
    who apply migrations manually.

    Usage:
        alembic upgrade head --sql > migration.sql
    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url                  = url,
        target_metadata      = target_metadata,
        literal_binds        = True,
        dialect_opts         = {"paramstyle": "named"},
        compare_type         = True,
        compare_server_default = True,
    )
    with context.begin_transaction():
        context.run_migrations()


# ---------------------------------------------------------------------------
# Online mode (connect and migrate)
# ---------------------------------------------------------------------------

def run_migrations_online() -> None:
    """
    Connect to the database and run pending migrations.
    Uses the sync (psycopg2) engine — asyncpg is not supported by Alembic.
    """
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix          = "sqlalchemy.",
        poolclass       = pool.NullPool,   # no pool for migration runs
    )

    with connectable.connect() as connection:
        context.configure(
            connection         = connection,
            target_metadata    = target_metadata,
            compare_type       = True,
            compare_server_default = True,
            # Render enum types as VARCHAR for simpler migrations
            # (our enums are SQLAlchemy Enum backed by Python Enum)
            render_as_batch    = False,
        )
        with context.begin_transaction():
            context.run_migrations()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
