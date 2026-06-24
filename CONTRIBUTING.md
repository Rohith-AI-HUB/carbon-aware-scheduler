# Contributing to Carbon-Aware Dynamic Task Scheduler

This document covers code conventions, the module contract system, and how to
safely extend the framework for research purposes.

---

## Development Setup

```bash
git clone <repo-url> && cd carbon-aware-scheduler
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # set DB_PASSWORD at minimum
docker compose up -d postgres   # start only the DB
alembic upgrade head            # apply schema
python scripts/seed_nodes.py    # seed 8 nodes
uvicorn services.scheduler.main:app --reload
```

## Non-Negotiable Rules

These rules exist to prevent data corruption and subtle race conditions.
Violating them may cause silent bugs that only surface under load.

| Rule | Why |
|---|---|
| `SchedulerTickLoop` is the **only** writer to `tasks.status` and `scheduling_decisions` | A second writer breaks the OCC guarantee |
| Always call `check_node_row_version()` before any node write | Prevents assigning to a node whose state changed since the snapshot |
| Always use `repeatable_read_session()` for scheduler snapshot reads | Prevents phantom reads of nodes added mid-tick |
| `ProcessPoolExecutor` for NSGA-II, never `ThreadPoolExecutor` | GIL blocks the event loop under CPU load |
| `aging_bonus` is **subtracted** from cost, not added | Increasing cost for old tasks breaks starvation prevention |
| Greedy fallback must use `CostModel.compute()` — the same formula as NSGA-II | Different cost functions in the two paths create inconsistent audit logs |
| Deferred queue uses `confidence_weighted_forecast_ci`, not raw `forecast_ci_1h` | Raw forecast on low-confidence wind grids causes false early releases |
| All audit FK columns use `ondelete="SET NULL"` | Cascading deletes would destroy research data when nodes are removed |
| `cpu_capacity` and `cpu_requirement` are always `Float` | Millicores (0.25, 0.5) are valid Kubernetes values — never cast to int |
| `ExperimentContext` is frozen after creation | Mutable experiment state makes results non-reproducible |

## Module Contracts

Each module has an implicit contract. Before modifying a module, read its
contract to understand what other modules depend on.

### `simulation_engine/clock/simulation_clock.py`
**Contract:** Single source of truth for simulation time. All loops read
`clock.sim_hour`, `clock.sim_minute`, and `clock.is_running`. The
`on_sim_complete` asyncio.Event fires exactly once.
**Do not:** add writes to DB from the clock; it must stay pure in-memory.

### `core/scheduler_queue.py`
**Contract:** `drain_batch()` guarantees all Class A tasks are returned before
any Class B. `get_stats()` returns keys `"ready"`, `"deferred"`,
`"total_enqueued"`, etc. — do not add `"_count"` suffix variants.
**Do not:** call `drain_batch()` from anywhere except `SchedulerTickLoop`.

### `optimization/nsga2_optimizer.py`
**Contract:** `optimise()` is the only public method. It returns
`(Dict[str, str], SchedulerTelemetry)` — task_id → node_id mapping plus
telemetry. It may delegate to greedy or emergency internally.
**Do not:** call `_run_greedy()` or `_run_nsga2()` directly.

### `db/session.py`
**Contract:** `async_engine` is used by all application code.
`sync_engine` is used only by Alembic migrations — never import it in
application code.
**Do not:** create additional engine instances; pool exhaustion is silent.

---

## Adding a New API Route

1. Create or update the appropriate router file in `services/scheduler/api/`
2. Add Pydantic schemas to `api/schemas.py` with `json_schema_extra` examples
3. Include the router in `api_v1` in `main.py`
4. Routes must be **read-only** for simulation state — the scheduler tick loop
   is the only writer

```python
# services/scheduler/api/routes_example.py
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from services.scheduler.db.session import get_db

router = APIRouter(prefix="/example", tags=["Example"])

@router.get("")
async def list_example(session: AsyncSession = Depends(get_db)):
    ...

# services/scheduler/main.py — add to api_v1:
from services.scheduler.api.routes_example import router as example_router
api_v1.include_router(example_router)
```

---

## Running Tests

```bash
pytest tests/ -v                          # all tests
pytest tests/test_installment3_smoke.py  # DB + model layer (23 tests)
pytest tests/test_installment4_smoke.py  # scheduler core  (30 tests)
```

Tests require a running PostgreSQL instance.
Set `TEST_DATABASE_URL` in your environment or `.env` to point at a
dedicated test database (separate from the development DB).

---

## Code Style

- **Formatter:** `ruff format` (line length 100)
- **Linter:** `ruff check` — E, F, I, UP rule sets
- **Type hints:** required on all public functions
- **Docstrings:** module + public class/function level, Google style
- **No bare `except:`** — always catch specific exceptions

```bash
ruff check services/ benchmarks/ --fix
ruff format services/ benchmarks/
```
