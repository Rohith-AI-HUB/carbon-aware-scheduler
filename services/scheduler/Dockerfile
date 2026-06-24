# =============================================================================
# services/scheduler/Dockerfile
# Carbon-Aware Dynamic Task Scheduler — FastAPI service
#
# Multi-stage build:
#   Stage 1 (builder)  — compile Python wheels + system build deps
#   Stage 2 (runtime)  — lean runtime image, no build tools
#
# Final image size: ~280 MB (python:3.11-slim + compiled deps)
# Run: docker build -f services/scheduler/Dockerfile -t carbon-scheduler .
# =============================================================================

# =============================================================================
# Stage 1 — builder
# =============================================================================
FROM python:3.11-slim AS builder

WORKDIR /build

# Build-time system deps:
#   build-essential — gcc/g++ for pymoo C extensions, numpy, asyncpg
#   libpq-dev       — PostgreSQL client headers (psycopg2-binary compile)
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        libpq-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .

# Install into an isolated prefix so Stage 2 can copy cleanly
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt


# =============================================================================
# Stage 2 — runtime
# =============================================================================
FROM python:3.11-slim AS runtime

LABEL maintainer="research-team"
LABEL description="Carbon-Aware Dynamic Task Scheduler — FastAPI + NSGA-II"
LABEL version="0.1.0-mvp"

# Runtime system deps:
#   libpq5   — PostgreSQL shared library (asyncpg/psycopg2 at runtime)
#   curl     — HEALTHCHECK probe
RUN apt-get update && apt-get install -y --no-install-recommends \
        libpq5 \
        curl \
    && rm -rf /var/lib/apt/lists/*

# Copy compiled packages from builder stage
COPY --from=builder /install /usr/local

# ── Non-root user ──────────────────────────────────────────────────────────
# UID 1001 avoids collision with common host UIDs
RUN useradd --system --shell /bin/false --uid 1001 --create-home scheduler

WORKDIR /app

# ── Application code ───────────────────────────────────────────────────────
# Copy only what is needed at runtime.
# .dockerignore excludes: __pycache__, .git, benchmarks, tests, *.md, *.env
COPY services/   ./services/
COPY scripts/    ./scripts/
COPY database/   ./database/
COPY migrations/ ./migrations/
COPY alembic.ini ./alembic.ini

# Make scripts importable as a Python namespace package.
# main.py does: from scripts.seed_nodes import seed_nodes
RUN touch /app/scripts/__init__.py

# ── Environment ────────────────────────────────────────────────────────────
ENV PYTHONPATH=/app
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
# Default values — all overridable via docker-compose environment section or .env
ENV DB_HOST=postgres
ENV DB_PORT=5432
ENV DB_NAME=carbon_scheduler
ENV DB_USER=scheduler_user
ENV DB_PASSWORD=scheduler_pass
ENV LOG_LEVEL=INFO
ENV DEBUG=false

# ── Ownership ─────────────────────────────────────────────────────────────
RUN chown -R scheduler:scheduler /app

USER scheduler

EXPOSE 8000

# ── Health check ───────────────────────────────────────────────────────────
# Probes /health endpoint. 30s start-period gives init_db() + seed_nodes()
# time to complete before the container is considered unhealthy.
HEALTHCHECK \
    --interval=10s \
    --timeout=5s \
    --start-period=40s \
    --retries=5 \
    CMD curl -sf http://localhost:8000/health || exit 1

# ── Entrypoint ─────────────────────────────────────────────────────────────
# --workers 1          : single worker — the app is entirely async, extra
#                        workers would spin up separate SimulationEngine
#                        instances which would fight over the DB.
# --loop uvloop        : faster than asyncio default event loop
# --http httptools     : faster HTTP parser (included in uvicorn[standard])
# --log-level          : mapped from LOG_LEVEL env var at runtime
CMD ["sh", "-c", "LL=$(echo ${LOG_LEVEL:-INFO} | tr '[:upper:]' '[:lower:]'); uvicorn services.scheduler.main:app --host 0.0.0.0 --port 8000 --workers 1 --loop uvloop --http httptools --log-level \"$LL\""]
