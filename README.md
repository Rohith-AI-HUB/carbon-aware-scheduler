# Carbon-Aware Dynamic Task Scheduler

> **Research-grade simulation framework** for multi-objective task scheduling across heterogeneous edge and cloud infrastructure — minimising carbon emissions, energy consumption, latency violations, and congestion simultaneously using NSGA-II evolutionary optimisation.

[![Python 3.11](https://img.shields.io/badge/python-3.11-blue)](https://python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.136-green)](https://fastapi.tiangolo.com)
[![PostgreSQL 15](https://img.shields.io/badge/PostgreSQL-15-blue)](https://postgresql.org)
[![NSGA-II](https://img.shields.io/badge/Optimizer-NSGA--II-purple)](https://pymoo.org)

---

## Table of Contents

1. [Architecture](#1-architecture)
2. [Prerequisites](#2-prerequisites)
3. [Quick Start — Docker Compose](#3-quick-start--docker-compose)
4. [Manual Setup — Without Docker](#4-manual-setup--without-docker)
5. [Running the Simulation](#5-running-the-simulation)
6. [Accessing the Dashboard](#6-accessing-the-dashboard)
7. [Running Benchmarks](#7-running-benchmarks)
8. [Experiment Configuration Guide](#8-experiment-configuration-guide)
9. [Research Extensions Guide](#9-research-extensions-guide)
10. [Sample Output](#10-sample-output)

---

## 1. Architecture

### System Overview

```
  ┌───────────────────────────────────────────────────────────────────┐
  │                      Browser / Client                             │
  │   Dashboard (Chart.js)     REST Client     Prometheus Scraper     │
  └────────┬──────────────────────┬─────────────────┬────────────────┘
           │ WebSocket            │ HTTP            │ HTTP
  ┌────────▼──────────────────────▼─────────────────▼────────────────┐
  │                    Nginx  (port 8080)                             │
  │  /         → static HTML/JS      /api/v1/* → scheduler:8000      │
  │  /ws/live  → WebSocket proxy     /metrics  → scheduler:8000      │
  └──────────────────────────────────┬────────────────────────────────┘
                                     │
  ┌──────────────────────────────────▼────────────────────────────────┐
  │               FastAPI Application  (port 8000)                    │
  │  Middleware: RequestID │ Prometheus HTTP │ CORS │ RateLimit        │
  │                                                                   │
  │  ┌── REST API (versioned /api/v1/) ─────────────────────────┐    │
  │  │  tasks · nodes · metrics · schedule · simulation · health │    │
  │  └───────────────────────────────────────────────────────────┘    │
  │                                                                   │
  │  ┌── Simulation Engine (8 asyncio loops) ───────────────────┐    │
  │  │  SimulationClock      CarbonUpdater   NodeStateUpdater    │    │
  │  │  TaskGenerator        AgingUpdater    SLAChecker          │    │
  │  │  MetricsFlusher       WebSocketBroadcaster                │    │
  │  └───────────────────────────────────────────────────────────┘    │
  │                                                                   │
  │  ┌── Scheduler Core ────────────────────────────────────────┐    │
  │  │  SchedulerTickLoop                                        │    │
  │  │    ├─ NormalisationEngine  (REPEATABLE READ snapshot)     │    │
  │  │    ├─ SchedulerQueue       (EDF + deferred CI queue)      │    │
  │  │    ├─ AdaptiveBatchSizer   (3-regime: idle/normal/OL)     │    │
  │  │    ├─ NSGA2Optimizer       (ProcessPoolExecutor)          │    │
  │  │    │    ├─ SchedulingProblem  (4 objectives, vectorised)  │    │
  │  │    │    └─ ParetoSelector     (hypervolume, rank filter)  │    │
  │  │    ├─ CostModel            (weighted sum + aging bonus)   │    │
  │  │    └─ EmergencyScheduler   (EDF fallback, SYSTEM_ALERT)   │    │
  │  └───────────────────────────────────────────────────────────┘    │
  └─────────────────────────────────┬─────────────────────────────────┘
                                    │ asyncpg (async) / psycopg2 (Alembic)
  ┌─────────────────────────────────▼─────────────────────────────────┐
  │                    PostgreSQL 15                                   │
  │  nodes · tasks · carbon_metrics · energy_metrics                  │
  │  scheduling_decisions · sla_violations · optimization_outputs     │
  │  congestion_events                                                │
  └────────────────────────────────────────────────────────────────────┘
```

### Key Design Decisions

| Decision | Rationale |
|---|---|
| Single asyncio event loop | All 8 simulation loops share state safely without locks on hot paths |
| ProcessPoolExecutor for NSGA-II | Bypasses Python GIL; keeps event loop responsive during 30-generation optimization |
| REPEATABLE READ for scheduler | Consistent node snapshot per tick; prevents phantom reads during assignment |
| Optimistic Concurrency Control | `row_version` on `Node` detects concurrent writes; falls back to greedy on conflict |
| `ondelete="SET NULL"` everywhere | Audit tables (decisions, violations) survive node/task deletion intact |
| Float CPU fields | Supports Kubernetes millicores (0.25, 0.5) throughout — never cast to int |

### Infrastructure at a Glance

- **8 heterogeneous nodes** — 5 edge (3–16 cores, 5–45 W idle) + 3 cloud (16 cores, 95–110 W idle)
- **8 grid regions** — FR-RTE (85 gCO₂/kWh nuclear) to IN-GRID (720 gCO₂/kWh coal)
- **2 task classes** — Class A (hard RT, 10–50 ms deadline) and Class B (batch, carbon-deferrable)
- **4 NSGA-II objectives** — carbon emissions, latency SLA score, energy (joules), congestion
- **3 scheduler modes** — NSGA-II (batch ≥ 8), greedy (fallback), emergency (≥ 50% nodes down)

---

## 2. Prerequisites

### Docker path (recommended)
| Dependency | Minimum | Notes |
|---|---|---|
| Docker Engine | 23.0+ | Compose v2 syntax required |
| Docker Compose | 2.20+ | Ships with Docker Desktop |
| RAM | 2 GB free | PostgreSQL + Python + pymoo |
| Disk | 2 GB free | Images + DB volume |

### Manual path
| Dependency | Minimum | Notes |
|---|---|---|
| Python | 3.11 | 3.12 also supported |
| PostgreSQL | 15 | Must be running before startup |
| pip | 23+ | `pip install --upgrade pip` |

---

## 3. Quick Start — Docker Compose

```bash
# 1. Clone and configure
git clone <repo-url> carbon-aware-scheduler
cd carbon-aware-scheduler
cp .env.example .env          # edit passwords if needed

# 2. Build and start all services
docker compose up --build

# 3. Watch the simulation start (takes ~30 s for first-time DB init + seeding)
docker compose logs -f scheduler
```

Once `main.startup_complete` appears in the logs:

| Service | URL |
|---|---|
| **Dashboard** | http://localhost:8080 |
| **API docs** (Swagger) | http://localhost:8000/docs |
| **Health check** | http://localhost:8000/health |
| **Prometheus metrics** | http://localhost:8000/metrics |
| **WebSocket feed** | ws://localhost:8000/ws/live |
| **PostgreSQL** | localhost:5432 (user: scheduler_user) |

The simulation runs automatically. By default (`SIM_SECONDS_PER_HOUR=10`), a full 24-hour simulation completes in **~4 real minutes**.

### Stopping

```bash
docker compose down          # stop containers, keep DB volume
docker compose down -v       # stop + delete DB volume (full reset)
```

---

## 4. Manual Setup — Without Docker

### 4.1 Create virtual environment

```bash
cd carbon-aware-scheduler
python3.11 -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install --upgrade pip
pip install -r requirements.txt
```

### 4.2 Set up PostgreSQL

```bash
# macOS (Homebrew)
brew install postgresql@15
brew services start postgresql@15

# Ubuntu / Debian
sudo apt install postgresql-15
sudo systemctl start postgresql

# Create database and user
psql postgres << 'SQL'
  CREATE USER scheduler_user WITH PASSWORD 'scheduler_pass';
  CREATE DATABASE carbon_scheduler OWNER scheduler_user;
  GRANT ALL PRIVILEGES ON DATABASE carbon_scheduler TO scheduler_user;
SQL

# Apply init script
psql -U scheduler_user -d carbon_scheduler -f database/init.sql
```

### 4.3 Configure environment

```bash
cp .env.example .env
# Edit .env — at minimum set DB_PASSWORD
# DB_HOST=localhost is correct for manual setup (not 'postgres' which is the Docker service name)
```

### 4.4 Run database migrations

```bash
alembic upgrade head
```

### 4.5 Seed nodes

```bash
python scripts/seed_nodes.py
```

### 4.6 Start the API server

```bash
python -m uvicorn services.scheduler.main:app \
    --host 0.0.0.0 \
    --port 8000 \
    --reload              # optional: hot-reload on code changes
```

The simulation starts automatically on application startup.

---

## 5. Running the Simulation

### Simulation lifecycle

The simulation starts automatically when the application starts. It runs for `SIM_TOTAL_SIM_HOURS` (default: 24) simulated hours, then stops. The application process remains alive for continued API access.

### Controlling the simulation via API

```bash
# Check simulation status
curl http://localhost:8000/api/v1/simulation/status | jq .

# Stop the running simulation
curl -X POST http://localhost:8000/api/v1/simulation/stop

# Restart the simulation (resets clock, starts fresh)
curl -X POST http://localhost:8000/api/v1/simulation/start
```

### Manually submitting tasks

```bash
# Submit a Class A (hard real-time) task
curl -X POST http://localhost:8000/api/v1/tasks \
  -H "Content-Type: application/json" \
  -d '{
    "latency_class": "class_a",
    "cpu_requirement": 0.5,
    "memory_requirement_gb": 1.0,
    "estimated_execution_time_ms": 15.0,
    "deadline_ms": 40.0,
    "priority": 8,
    "carbon_sensitivity": 0.1,
    "simulated_hour": 10
  }'

# Submit a Class B (batch, carbon-deferrable) task
curl -X POST http://localhost:8000/api/v1/tasks \
  -H "Content-Type: application/json" \
  -d '{
    "latency_class": "class_b",
    "cpu_requirement": 4.0,
    "memory_requirement_gb": 8.0,
    "estimated_execution_time_ms": 2000.0,
    "deadline_ms": 6000.0,
    "priority": 3,
    "carbon_sensitivity": 0.9,
    "simulated_hour": 14
  }'
```

> **Rate limit:** `POST /api/v1/tasks` is limited to 30 requests/minute per IP to prevent queue flooding.

### Simulation speed presets

Set `SIM_SECONDS_PER_HOUR` in `.env`:

| Value | 24-hour sim duration | Use case |
|---|---|---|
| `0.5` | ~12 real seconds | CI smoke tests |
| `1.0` | ~24 real seconds | Benchmark runs |
| `10.0` | ~4 real minutes | Demo / dashboard viewing (default) |
| `60.0` | ~24 real minutes | Detailed metric collection |
| `3600.0` | 24 real hours | Real-time testing |

---

## 6. Accessing the Dashboard

Navigate to **http://localhost:8080** after starting the stack.

### Dashboard panels

| Panel | Data source | Update rate |
|---|---|---|
| Carbon Intensity (8 nodes) | WebSocket `nodes[].marginal_ci` | Every 2 s |
| Node Status table | WebSocket `nodes[]` | Every 2 s |
| Queue Depth (ready vs deferred) | WebSocket `queue` | Every 2 s |
| Node Power (watts/node) | WebSocket `nodes[].power_watts` | Every 2 s |
| Task Timeline | REST `/api/v1/tasks` | Every 8 s |
| Scheduler Mode pie | WebSocket `scheduler_mode_counts` | Every 2 s |
| Pareto Front scatter | REST `/api/v1/schedule/optimization` | Every 8 s |
| SLA Violation gauge | REST `/api/v1/metrics/sla` | Every 8 s |
| Hypervolume Trend | WebSocket `hypervolume_latest` | Every 2 s |

### Alert indicators

- 🔴 **Red banner** — `EmergencyScheduler` is active (≥ 50% nodes unavailable; carbon optimisation suspended)
- 🌱 **Green banner** — Carbon-deferred Class B tasks just released to the ready queue (CI window opened)

### Direct API access (no dashboard)

```bash
# All node states
curl http://localhost:8000/api/v1/nodes | jq .

# Latest carbon intensity per node
curl http://localhost:8000/api/v1/metrics/carbon | jq '[.[] | {node: .node_id, ci: .marginal_ci_gco2_kwh}]'

# Recent scheduling decisions
curl "http://localhost:8000/api/v1/schedule/decisions?limit=10" | jq .

# NSGA-II hypervolume history
curl "http://localhost:8000/api/v1/metrics/scheduler/history?limit=20" | jq .

# Component health
curl http://localhost:8000/health/simulation | jq .
```

---

## 7. Running Benchmarks

The benchmark suite compares three schedulers over a full 24-hour simulation:

| Scheduler | Algorithm | Weights |
|---|---|---|
| **Carbon-Aware** (ours) | NSGA-II + greedy fallback | C=0.35 L=0.30 E=0.20 Cong=0.15 |
| **Latency-Only** | Greedy (min latency) | C=0.00 L=1.00 E=0.00 Cong=0.00 |
| **Random** | Random feasible node | — |

### Prerequisites

The benchmark requires a running PostgreSQL instance. Inside Docker:

```bash
# Start only the database
docker compose up -d postgres

# Wait for it to be healthy
docker compose ps postgres
```

Or use your local PostgreSQL from the manual setup.

### Running all three scenarios

```bash
# Full benchmark — 24 sim-hours, speed=1.0s/hour (~90s real time)
python -m benchmarks.run_benchmarks

# Faster run for development (2 sim-hours)
python -m benchmarks.run_benchmarks --hours 2 --speed 0.5

# Single scenario
python -m benchmarks.run_benchmarks --scenarios carbon_aware

# Custom output directory
python -m benchmarks.run_benchmarks --output research/results/run_01

# Skip matplotlib figures (faster, CSV only)
python -m benchmarks.run_benchmarks --no-plots

# Full options
python -m benchmarks.run_benchmarks --help
```

### Output files

```
benchmarks/results/
├── benchmark_summary.csv        ← one row per scheduler, all metrics
├── carbon_by_hour.csv           ← gCO₂ per simulated hour per scheduler
├── latency_by_class.csv         ← mean/P95/P99 by class per scheduler
├── throughput_by_hour.csv       ← tasks completed per sim-hour
├── hypervolume_trend.csv        ← NSGA-II quality over time
└── figures/
    ├── 01_carbon_comparison.pdf
    ├── 02_sla_violation_rates.pdf
    ├── 03_latency_distribution.pdf
    ├── 04_energy_savings.pdf
    ├── 05_throughput_comparison.pdf
    ├── 06_scheduler_overhead.pdf
    ├── 07_node_utilisation.pdf
    ├── 08_hypervolume_trend.pdf
    └── 09_summary_panel.pdf     ← 4-panel composite (for paper/README)
```

---

## 8. Experiment Configuration Guide

### Objective weights

The four weights must sum to exactly 1.0. They control how the weighted-sum secondary selection works after NSGA-II produces the Pareto front.

```bash
# Carbon-first configuration (emphasise green scheduling)
W_CARBON=0.50
W_LATENCY=0.20
W_ENERGY=0.20
W_CONGESTION=0.10

# Latency-first configuration (SLA-critical workloads)
W_CARBON=0.10
W_LATENCY=0.60
W_ENERGY=0.20
W_CONGESTION=0.10

# Balanced (default)
W_CARBON=0.35
W_LATENCY=0.30
W_ENERGY=0.20
W_CONGESTION=0.15
```

### Experiment modes (SimulationMode)

Set in code via `ExperimentContext.from_settings(SimulationMode.X)`:

| Mode | Speed | Seed | NSGA-II generations | Use case |
|---|---|---|---|---|
| `FAST` | 1 s/hour | random | 5 | CI tests, quick smoke runs |
| `RESEARCH` | 10 s/hour | **fixed (42)** | 30 | Reproducible paper results |
| `STRESS` | 10 s/hour | fixed | 30 | 3× arrival rate, 300 ms budget |
| `FAILURE` | 10 s/hour | fixed | 30 | Node fault injection, 0.2% failure/tick |

To change mode, edit `services/scheduler/main.py`:
```python
experiment_ctx = ExperimentContext.from_settings(SimulationMode.RESEARCH)
#                                                              ^^^^^^^^
#                                            Change to FAST, STRESS, or FAILURE
```

### NSGA-II tuning

```bash
# More exploration (larger population, more generations)
NSGA2_POPULATION_SIZE=100
NSGA2_N_GENERATIONS=50

# Faster ticks (smaller batches, fewer generations)
NSGA2_POPULATION_SIZE=30
NSGA2_N_GENERATIONS=10
NSGA2_TASK_THRESHOLD=30   # use greedy above 30 pending tasks

# Minimum batch size to run NSGA-II (below → greedy)
NSGA2_MIN_BATCH_FOR_NSGA2=4
```

### Workload configuration

```bash
# High-throughput workload (2× default arrival rate)
SIM_TASK_ARRIVAL_RATE_PER_SIM_HOUR=240

# IoT-heavy workload (70% Class A hard-RT tasks)
SIM_CLASS_A_FRACTION=0.70

# Batch-heavy workload (20% Class A)
SIM_CLASS_A_FRACTION=0.20
```

### Carbon-deferral threshold

Class B tasks with `carbon_sensitivity ≥ 0.7` are held in a deferred queue until the `confidence_weighted_forecast_ci` for all nodes drops below this threshold:

```bash
# Default: defer when all nodes > 200 gCO₂/kWh
# (only release to low-carbon windows like FR-RTE nuclear at ~85 gCO₂/kWh)
# Set in code: ExperimentContext.deferred_ci_threshold_gco2 = 200.0

# Stricter: only release when CI < 100 gCO₂/kWh (nuclear/solar only)
# ExperimentContext.deferred_ci_threshold_gco2 = 100.0
```

---

## 9. Research Extensions Guide

### Adding a new grid region

1. Open `services/simulation_engine/carbon/carbon_engine.py`
2. Add a new entry to `_GRID_PROFILES` with 24-hour CI curve, confidence, and renewable fraction
3. Add the region code to `scripts/seed_nodes.py` for a new node
4. Re-run `python scripts/seed_nodes.py`

```python
# Example: adding Norwegian hydropower (very low CI)
"NO-STATNETT": GridProfile(
    base_ci_gco2_kwh=22.0,
    renewable_fraction=0.98,
    forecast_confidence=0.90,
    hourly_multipliers=[...],   # 24-hour pattern
),
```

### Adding a fifth NSGA-II objective

1. Open `services/scheduler/optimization/problem_definition.py`
2. Change `n_obj=4` to `n_obj=5` in `SchedulingProblem.__init__`
3. Add the new objective column to the `_evaluate()` numpy matrices
4. Update `CostModel.compute_objectives_vector()` in `core/cost_model.py`
5. Add the new weight field to `SchedulerWeights` in `config.py`
6. Update the reference point in `ParetoSelector` from `[1.5]*4` to `[1.5]*5`

```python
# New objective example: task migration penalty
F5 = migration_penalty_matrix[pop_tasks, pop_nodes]   # shape (pop,)
F = np.column_stack([F1, F2, F3, F4, F5])
```

### Implementing a custom scheduling policy

Replace NSGA-II with your own algorithm by implementing the optimizer interface:

```python
class MyCustomOptimizer:
    def __init__(self, experiment_context: ExperimentContext) -> None:
        self._ctx = experiment_context

    async def optimise(
        self,
        tasks: List[Task],
        snapshot: SchedulerSnapshot,
        sim_hour: int,
        queue_depth: int,
    ) -> Tuple[Dict[str, str], SchedulerTelemetry]:
        assignments = {}
        # ... your assignment logic ...
        telemetry = SchedulerTelemetry(
            run_id=str(uuid.uuid4()),
            mode="greedy",
            batch_size=len(tasks),
            n_nodes_evaluated=len(snapshot.nodes),
            optimizer_wall_time_ms=wall_ms,
            sim_hour=sim_hour,
        )
        return assignments, telemetry

    def record_occ_conflict(self) -> None: pass
    def reset_occ_conflicts(self) -> None: pass
```

Inject it after creating the scheduler:
```python
scheduler._optimizer = MyCustomOptimizer(experiment_ctx)
```

### Adding Prometheus alert rules

```yaml
# prometheus/alerts.yml
groups:
  - name: carbon_scheduler
    rules:
      - alert: HighSLAViolationRate
        expr: rate(cas_sla_violations_total[5m]) > 0.1
        annotations:
          summary: "SLA violation rate exceeds 10%"

      - alert: EmergencySchedulerActive
        expr: cas_node_available < 4
        annotations:
          summary: "Fewer than 4 nodes available — emergency mode likely"

      - alert: LowHypervolume
        expr: cas_nsga2_hypervolume < 0.3
        annotations:
          summary: "NSGA-II Pareto front quality degraded"
```

### TimescaleDB migration (high-volume production)

When `carbon_metrics` and `energy_metrics` exceed ~10 M rows (~35 full 24-hour runs), migrate to TimescaleDB hypertables for 10–100× query speedup. The SQL is documented and ready in `database/init.sql` under the "TimescaleDB hypertable migration path" section.

---

## 10. Sample Output

### Simulation startup logs (JSON, production mode)

```json
{"event": "logging.configured",       "mode": "production",  "level": "info"}
{"event": "main.db_initialised",                             "level": "info"}
{"event": "main.nodes_seeded",                               "level": "info"}
{"event": "main.experiment_context_created", "mode": "research", "run_id": "a1b2c3"}
{"event": "main.simulation_engine_started",                  "level": "info"}
{"event": "main.scheduler_started",                          "level": "info"}
{"event": "main.startup_complete",                           "level": "info"}
```

### Health check response

```bash
$ curl http://localhost:8000/health/simulation | jq .
{
  "status": "healthy",
  "component": "simulation",
  "details": {
    "clock_running": true,
    "sim_hour": 14,
    "db_reachable": true,
    "loops": {
      "carbon_updater": true,
      "node_state_updater": true,
      "task_generator": true,
      "metrics_flusher": true,
      "scheduler_tick": true,
      "ws_broadcaster": true
    },
    "dead_loops": [],
    "queue_size": 7,
    "carbon_nodes_covered": 8,
    "is_running": true
  },
  "timestamp": "2025-01-15T14:32:01.842Z"
}
```

### Benchmark CLI output

```
════════════════════════════════════════════════════════════════════════
  BENCHMARK RESULTS — Carbon-Aware Dynamic Task Scheduler
════════════════════════════════════════════════════════════════════════
  Metric                                Carbon-Aware (NSGA-II)   Latency-Only (Greedy)   Random Assignment
────────────────────────────────────────────────────────────────────────
  Total carbon emitted (gCO₂)                         4821.34               7243.18            8901.52
  Total energy consumed (Wh)                            284.71                341.22             358.94
  Tasks completed                                         2847                  2891               2601
  Throughput (tasks/sim-hour)                           118.63                120.46             108.38
────────────────────────────────────────────────────────────────────────
  SLA violation rate — overall %                          1.40                  3.20               8.70
    Class A (hard RT) %                                   0.60                  0.80               6.20
    Class B (batch) %                                     1.90                  4.80              10.40
────────────────────────────────────────────────────────────────────────
  Latency Class A mean (ms)                               5.80                  4.10              18.40
  Latency Class A P95  (ms)                              11.20                  6.80              38.90
  Latency Class B mean (ms)                             142.30                 98.20             412.80
────────────────────────────────────────────────────────────────────────
  Scheduler overhead mean (ms)                           124.30                 12.40               0.80
  NSGA-II timeout count                                       2                     0                  0
  NSGA-II hypervolume (mean)                             0.7812                    —                  —
════════════════════════════════════════════════════════════════════════
  CARBON REDUCTION vs Carbon-Aware baseline
────────────────────────────────────────────────────────────────────────
  vs Latency-Only (Greedy)              −2421.84 gCO₂  (33.4% reduction)
  vs Random Assignment                  −4080.18 gCO₂  (45.8% reduction)
════════════════════════════════════════════════════════════════════════
```

### Prometheus metrics sample

```
# HELP cas_tasks_total Total tasks processed
# TYPE cas_tasks_total counter
cas_tasks_total{latency_class="class_a",status="completed"} 1842.0
cas_tasks_total{latency_class="class_b",status="completed"} 1005.0
cas_tasks_total{latency_class="class_a",status="sla_violated"} 11.0

# HELP cas_nsga2_hypervolume Latest NSGA-II hypervolume indicator
# TYPE cas_nsga2_hypervolume gauge
cas_nsga2_hypervolume 0.7812

# HELP cas_optimizer_wall_seconds Optimizer wall-clock time per scheduling run
# TYPE cas_optimizer_wall_seconds histogram
cas_optimizer_wall_seconds_bucket{mode="nsga2",le="0.1"}  42.0
cas_optimizer_wall_seconds_bucket{mode="nsga2",le="0.25"} 138.0
cas_optimizer_wall_seconds_bucket{mode="nsga2",le="0.5"}  281.0
cas_optimizer_wall_seconds_sum{mode="nsga2"} 31.24
cas_optimizer_wall_seconds_count{mode="nsga2"} 282.0

# HELP cas_queue_depth Current scheduler queue depth
# TYPE cas_queue_depth gauge
cas_queue_depth{queue_type="ready"}    12.0
cas_queue_depth{queue_type="deferred"}  3.0
```

---

## Project Structure

```
carbon-aware-scheduler/
├── alembic.ini                          Alembic migration config
├── docker-compose.yml                   Three-service stack
├── requirements.txt                     Pinned Python dependencies
├── .env.example                         All configuration variables
├── .dockerignore
│
├── database/
│   └── init.sql                         PostgreSQL extensions + views
│
├── migrations/
│   ├── env.py                           Alembic async-compatible env
│   ├── script.py.mako                   Migration template
│   └── versions/
│       └── 0001_initial_schema.py       Full schema migration
│
├── scripts/
│   └── seed_nodes.py                    8-node seed (merge-safe)
│
├── services/
│   ├── dashboard/
│   │   ├── Dockerfile                   Nginx image
│   │   ├── nginx.conf                   Reverse proxy + WS config
│   │   └── html/index.html              Single-file Chart.js dashboard
│   │
│   └── scheduler/
│       ├── Dockerfile                   Multi-stage Python image
│       ├── config.py                    Pydantic settings (all env vars)
│       ├── logging_config.py            Structlog JSON / dev-pretty
│       ├── metrics.py                   Prometheus registry (16 metrics)
│       ├── middleware.py                RequestID + HTTP metrics + errors
│       ├── main.py                      FastAPI app + lifespan
│       │
│       ├── api/                         FastAPI routers (versioned /api/v1/)
│       │   ├── schemas.py               18 Pydantic schemas + OAS examples
│       │   ├── routes_tasks.py          POST+GET /tasks
│       │   ├── routes_nodes.py          GET /nodes
│       │   ├── routes_metrics.py        GET /metrics/carbon|energy|sla
│       │   ├── routes_scheduler_metrics.py  GET /metrics/scheduler/*
│       │   ├── routes_simulation.py     GET|POST /simulation/*
│       │   ├── routes_schedule.py       GET /schedule/*
│       │   ├── health.py                GET /health/*
│       │   ├── rate_limit.py            Sliding-window limiter
│       │   └── websocket.py             WS /ws/live broadcaster
│       │
│       ├── core/                        Scheduler internals
│       │   ├── cost_model.py            4-objective weighted cost
│       │   ├── scheduler_engine.py      6-phase tick loop
│       │   ├── scheduler_queue.py       EDF + deferred CI queue
│       │   ├── adaptive_batch_sizer.py  3-regime batch sizing
│       │   ├── emergency_scheduler.py   EDF fallback (SYSTEM_ALERT)
│       │   ├── normalisation.py         Min-max snapshot builder
│       │   ├── node_snapshot.py         Frozen immutable node view
│       │   ├── experiment_context.py    Frozen run config (4 modes)
│       │   └── sla_checker.py           Deadline + starvation checker
│       │
│       ├── optimization/
│       │   ├── problem_definition.py    pymoo vectorised NSGA-II problem
│       │   ├── pareto_selector.py       Feasibility + hypervolume filter
│       │   └── nsga2_optimizer.py       ProcessPool + snapshot revalidation
│       │
│       ├── models/                      SQLAlchemy 2.0 ORM (8 models)
│       └── db/session.py                Async engine, OCC helpers
│
├── services/simulation_engine/          8-loop async simulation
│   ├── engine.py                        Master coordinator
│   ├── clock/simulation_clock.py        Authoritative time source
│   ├── carbon/carbon_engine.py          8 grid profiles + CI forecast
│   ├── nodes/power_model.py             Cubic non-linear power model
│   ├── workload/task_factory.py         Class A/B task generation
│   └── metrics/metrics_flusher.py       Batched time-series writes
│
├── benchmarks/                          3-scheduler comparison suite
│   ├── run_benchmarks.py                CLI entry point
│   ├── config.py                        Scenario definitions
│   ├── runner.py                        Per-scenario simulation runner
│   ├── collector.py                     DB metrics collection
│   ├── reporter.py                      CSV + 9 matplotlib figures
│   └── random_optimizer.py              Random baseline optimizer
│
└── tests/
    ├── test_installment3_smoke.py       23 smoke tests
    └── test_installment4_smoke.py       30 smoke tests
```

---

## Citation

If you use this framework in research, please cite:

```bibtex
@software{carbon_aware_scheduler_2025,
  title   = {Carbon-Aware Dynamic Task Scheduler for Hierarchical Cloud--Edge Infrastructure},
  year    = {2025},
  note    = {Multi-objective NSGA-II simulation framework for carbon-aware task scheduling},
  url     = {https://github.com/your-org/carbon-aware-scheduler}
}
```

---

## Licence

MIT — see `LICENSE` for details.
