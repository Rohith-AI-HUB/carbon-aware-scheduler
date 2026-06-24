"""
CONCURRENCY ARCHITECTURE SPECIFICATION
Carbon-Aware Scheduler — Simulation Engine

This module is NOT executable code.
It is the authoritative specification that all Installment 3+ code must conform to.
Every async loop, lock, and DB transaction in the simulation engine is derived from
the rules defined here.

=============================================================================
1. PROCESS MODEL
=============================================================================

The entire MVP runs as a SINGLE Python process containing one FastAPI application.
The simulation engine runs as background asyncio Tasks spawned in the FastAPI
lifespan context manager (startup/shutdown hooks).

There is NO multiprocessing, NO threading (except asyncpg's internal thread pool),
and NO external message broker in the MVP.

Process layout:
  PID 1: uvicorn (event loop owner)
    ├── FastAPI ASGI app (handles HTTP requests)
    ├── asyncio.Task: SimulationClock      [SINGLETON]
    ├── asyncio.Task: TaskGeneratorLoop    [SINGLETON]
    ├── asyncio.Task: CarbonUpdaterLoop    [SINGLETON]
    ├── asyncio.Task: NodeStateUpdaterLoop [SINGLETON]
    ├── asyncio.Task: SchedulerTickLoop    [SINGLETON]
    ├── asyncio.Task: AgingUpdaterLoop     [SINGLETON]
    ├── asyncio.Task: MetricsFlusherLoop   [SINGLETON]
    └── asyncio.Task: SLACheckerLoop       [SINGLETON]

All tasks are created once in lifespan startup.
All tasks are cancelled and awaited in lifespan shutdown.

=============================================================================
2. SIMULATION CLOCK
=============================================================================

SimulationClock is the authoritative time source. It is a shared dataclass
instance (NOT stored in DB) that all loops read.

class SimulationClock:
    sim_hour: int          # 0–23
    sim_minute: int        # 0–59
    real_elapsed: float    # real seconds since simulation start
    is_running: bool

The clock advances in SimulationClock.tick() which sleeps for
real_seconds_per_sim_minute real seconds between increments.

All other loops read clock.sim_hour and clock.sim_minute.
No loop advances the clock except SimulationClock itself.

=============================================================================
3. ASYNCIO LOCK OWNERSHIP
=============================================================================

Three asyncio.Lock objects are defined at application startup and
injected into all loops that need them.

Lock A: scheduler_tick_lock
  Owner:   SchedulerTickLoop
  Purpose: Ensures only one scheduler batch runs at a time.
           If the lock is held when the next tick fires, the tick is
           SKIPPED (not queued) and a "tick_skipped_busy" event is logged.
  Held for: Duration of one scheduler batch (cost eval + DB write)
  Max hold: concurrency.tick_timeout_seconds (default 5s real)
            If exceeded, the tick coroutine is cancelled and lock released.

Lock B: node_state_write_lock
  Owner:   NodeStateUpdaterLoop (primary writer)
  Purpose: Prevents race between NodeStateUpdater writing utilization
           and SchedulerTickLoop reading utilization for cost evaluation.
  Protocol: SchedulerTickLoop acquires node_state_write_lock as a READER
            (using asyncio.Lock, not RWLock — MVP simplification).
            NodeStateUpdater acquires it as a WRITER.
            In practice, read time (~1ms) << write time (~5ms), so
            contention is negligible.

Lock C: metric_buffer_lock
  Owner:   MetricsFlusherLoop
  Purpose: Protects the in-memory metric buffers from concurrent appends
           (carbon_buffer, energy_buffer) vs. flush operations.
  Held for: Duration of list.extend() call only (microseconds).

=============================================================================
4. TABLE WRITE OWNERSHIP
=============================================================================

CRITICAL RULE: Each DB table has exactly ONE writer coroutine.
This eliminates write-write conflicts entirely.

Table                    | Writer                  | Readers
─────────────────────────┼─────────────────────────┼──────────────────────────
nodes                    | NodeStateUpdaterLoop     | SchedulerTickLoop
                         | (volatile fields)        |
tasks (status/aging)     | AgingUpdaterLoop         | SchedulerTickLoop
                         | SchedulerTickLoop        |
                         | SLACheckerLoop           |
scheduling_decisions     | SchedulerTickLoop        | Dashboard API
sla_violations           | SLACheckerLoop           | Dashboard API
carbon_metrics           | MetricsFlusherLoop       | SchedulerTickLoop
                         | (batched writes)         |
energy_metrics           | MetricsFlusherLoop       | Dashboard API
congestion_events        | SchedulerTickLoop        | Dashboard API
optimization_outputs     | SchedulerTickLoop        | Benchmark scripts

Exception: TaskGeneratorLoop writes new Task rows (PENDING status).
This is safe because it only INSERTs — no UPDATE conflicts.

=============================================================================
5. OPTIMISTIC LOCKING PROTOCOL (Node volatile state)
=============================================================================

The Node table has a row_version integer column (see models/node.py).

WRITE PROTOCOL (NodeStateUpdaterLoop):
  1. BEGIN transaction
  2. SELECT node WHERE id = ? FOR UPDATE   ← pessimistic lock for updater
  3. Compute new utilization, power, queue depth
  4. UPDATE node SET utilization=?, power=?, row_version = row_version + 1
  5. COMMIT

READ-THEN-WRITE PROTOCOL (SchedulerTickLoop):
  Phase 1 — Read (outside transaction):
    SELECT id, current_utilization, current_queue_depth,
           current_power_watts, row_version
    FROM nodes
    WHERE is_available = true

  Phase 2 — Cost evaluation (in memory, no DB):
    Compute cost for each task-node pair using read values.
    Store: node_snapshot = {node_id: (cost, row_version)}

  Phase 3 — Write assignments (one transaction per assignment):
    For each (task_id, node_id) assignment:
      BEGIN REPEATABLE READ
      SELECT row_version FROM nodes WHERE id = node_id
      IF row_version != node_snapshot[node_id].row_version:
        ROLLBACK
        IF retries_remaining > 0:
          Re-read node, recompute cost, retry
        ELSE:
          Log "optimistic_lock_conflict", skip this assignment
      ELSE:
        INSERT INTO scheduling_decisions (...)
        UPDATE tasks SET status='scheduled', ...
        COMMIT

This protocol means a scheduler decision is always based on
the node state it actually observed, or it is retried/skipped.
No dirty assignments.

=============================================================================
6. TRANSACTION ISOLATION LEVELS
=============================================================================

SchedulerTickLoop reads:    REPEATABLE READ
  Reason: Prevents reading a node utilization that changes mid-batch.
  Does NOT use SERIALIZABLE (too many serialisation failures under load).

NodeStateUpdaterLoop:       READ COMMITTED (PostgreSQL default)
  Reason: Node state updates are independent rows; no phantom read risk.

All other loops:            READ COMMITTED (default)

Setting REPEATABLE READ per-transaction (not per-session):
  async with session.begin():
      await session.execute(
          text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
      )

=============================================================================
7. ASYNCIO QUEUE — IPC BETWEEN TASK GENERATOR AND SCHEDULER
=============================================================================

TaskGeneratorLoop → SchedulerTickLoop communicate via:
  task_arrival_queue: asyncio.Queue[Task]  (maxsize=1000)

TaskGeneratorLoop:
  - Creates Task ORM object
  - Writes Task to DB (INSERT, status=PENDING)
  - Puts task.id into task_arrival_queue
  - If queue is full (backpressure): log "generator_backpressure", sleep 0.1s

SchedulerTickLoop:
  - Each tick: drain task_arrival_queue up to MAX_BATCH_SIZE items
  - Proceeds with scheduling

This queue is the ONLY cross-coroutine communication channel.
All other state is shared via the DB.

Future swap to Redis Streams:
  Replace asyncio.Queue with:
    await redis.xadd("task_arrivals", {"task_id": task.id})
  Replace drain loop with:
    await redis.xreadgroup(...)
  The SchedulerTickLoop code outside the drain call is unchanged.

=============================================================================
8. METRIC WRITE-BATCHING
=============================================================================

Carbon and energy metrics are accumulated in memory and flushed in batches.

carbon_buffer: list[CarbonMetric]  (protected by metric_buffer_lock)
energy_buffer: list[EnergyMetric]  (protected by metric_buffer_lock)

MetricsFlusherLoop triggers a flush when EITHER:
  (a) len(buffer) >= timeseries.metric_flush_batch_size  (default 50)
  (b) real_seconds_since_last_flush >= timeseries.metric_flush_interval_seconds

Flush operation:
  1. Acquire metric_buffer_lock
  2. Snapshot buffer, clear original
  3. Release lock  (other producers can append immediately)
  4. bulk_insert_mappings(snapshot) — one INSERT ... VALUES (...), (...)
  5. session.commit()

This converts N individual INSERTs per tick into 1 batched INSERT per
flush interval, reducing DB round-trips by ~50× under default settings.

=============================================================================
9. SHUTDOWN SEQUENCE
=============================================================================

FastAPI lifespan shutdown (in order):
  1. Set simulation_clock.is_running = False
  2. Cancel TaskGeneratorLoop  (stop producing new tasks)
  3. Wait for task_arrival_queue to drain (timeout: 5s)
  4. Cancel SchedulerTickLoop after current tick completes
  5. Cancel AgingUpdaterLoop
  6. Cancel NodeStateUpdaterLoop
  7. Cancel SLACheckerLoop
  8. Flush remaining metric buffers (forced flush regardless of batch size)
  9. Cancel MetricsFlusherLoop
  10. Cancel SimulationClock
  11. await async_engine.dispose()

This sequence ensures no in-flight DB transactions are abandoned and
all buffered metrics are persisted before process exit.

=============================================================================
10. LOOP TIMING SUMMARY
=============================================================================

Loop                  | Trigger                          | Typical period
──────────────────────┼──────────────────────────────────┼───────────────
SimulationClock       | asyncio.sleep(real_s/sim_minute) | ~0.17s real
TaskGeneratorLoop     | Poisson arrival sampling         | variable
CarbonUpdaterLoop     | Every N sim minutes              | ~0.83s real
NodeStateUpdaterLoop  | Every scheduler tick             | 2.0s real
SchedulerTickLoop     | asyncio.sleep(tick_seconds)      | 2.0s real
AgingUpdaterLoop      | Every scheduler tick             | 2.0s real
SLACheckerLoop        | Every scheduler tick             | 2.0s real
MetricsFlusherLoop    | Batch size OR time trigger       | ~5.0s real

All periods use real seconds. Simulation time is purely logical (SimulationClock).
"""

# This file serves as specification documentation.
# It is imported by the simulation engine's __init__.py as a reference marker.
CONCURRENCY_SPEC_VERSION = "1.0.0"
CONCURRENCY_SPEC_AUTHOR = "Pre-Installment-3 Architecture Review"
