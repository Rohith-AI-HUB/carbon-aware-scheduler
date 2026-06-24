"""
benchmarks/runner.py

run_scenario() — fully self-contained async function that:

  1. Resets the database (drop all → create all → seed nodes)
  2. Creates SimulationEngine + SchedulerTickLoop with scenario config
  3. For the "random" scenario, monkey-patches the optimizer
  4. Waits for clock.on_sim_complete event
  5. Allows MetricsFlusher to drain
  6. Stops everything in CONCURRENCY_SPEC §9 order
  7. Collects BenchmarkMetrics from the now-final DB state
  8. Returns BenchmarkMetrics

All isolation between scenarios is achieved via a full DB reset —
no state leaks between runs.
"""

from __future__ import annotations

import asyncio
import time

import structlog

from benchmarks.collector import BenchmarkMetrics, collect
from benchmarks.config import BenchmarkScenario, make_experiment_context
from benchmarks.random_optimizer import RandomAssignmentOptimizer
from scripts.seed_nodes import seed_nodes  # type: ignore[import]
from services.scheduler.core.scheduler_engine import SchedulerTickLoop
from services.scheduler.db.session import AsyncSessionLocal, async_engine
from services.scheduler.db.session import Base
from services.simulation_engine.engine import SimulationEngine

logger = structlog.get_logger(__name__)

NODE_CONFIGS = [
    {"node_id": "edge-node-01",        "grid_region_code": "EDGE-LOCAL-SOLAR"},
    {"node_id": "edge-node-02",        "grid_region_code": "GB-NATIONAL"},
    {"node_id": "edge-node-03",        "grid_region_code": "DE-TENNET"},
    {"node_id": "edge-node-04",        "grid_region_code": "FR-RTE"},
    {"node_id": "edge-node-05",        "grid_region_code": "NL-TENNET"},
    {"node_id": "cloud-node-us-east",  "grid_region_code": "US-PJM"},
    {"node_id": "cloud-node-eu-west",  "grid_region_code": "IE-EIRGRID"},
    {"node_id": "cloud-node-ap-south", "grid_region_code": "IN-GRID"},
]


async def reset_database() -> None:
    """Drop all tables and recreate them (empty). Seeds nodes after."""
    import services.scheduler.models  # noqa: F401 — populate metadata
    async with async_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    await seed_nodes()
    logger.info("benchmark.db_reset_complete")


async def run_scenario(
    scenario: BenchmarkScenario,
    sim_hours: int = 24,
    sim_seconds_per_hour: float = 1.0,
    nsga2_generations: int = 10,
    seed: int = 42,
    completion_timeout: float = 300.0,
) -> BenchmarkMetrics:
    """
    Run one complete simulation scenario and return its metrics.

    Args:
        scenario:             Which scheduler config to use.
        sim_hours:            Total simulated hours (default 24).
        sim_seconds_per_hour: Real seconds per simulated hour (1.0 = fast).
        nsga2_generations:    NSGA-II generations per tick.
        seed:                 Random seed (fixed across all 3 runs for fairness).
        completion_timeout:   Hard timeout in real seconds (safety net).

    Returns:
        BenchmarkMetrics populated from the DB after the simulation ends.
    """
    wall_start = time.monotonic()
    logger.info(
        "benchmark.run_start",
        scenario=scenario.name,
        sim_hours=sim_hours,
        sim_seconds_per_hour=sim_seconds_per_hour,
    )

    # ── 1. Reset DB ────────────────────────────────────────────────
    await reset_database()

    # ── 2. Build experiment context ────────────────────────────────
    ctx = make_experiment_context(
        scenario             = scenario,
        sim_hours            = sim_hours,
        sim_seconds_per_hour = sim_seconds_per_hour,
        nsga2_generations    = nsga2_generations,
        seed                 = seed,
    )

    # ── 3. Simulation engine ────────────────────────────────────────
    engine = SimulationEngine()
    engine.register_nodes(NODE_CONFIGS)
    await engine.start()

    # ── 4. Scheduler tick loop ──────────────────────────────────────
    scheduler = SchedulerTickLoop(
        clock                = engine.clock,
        carbon_engine        = engine.carbon_engine,
        experiment_context   = ctx,
        task_arrival_queue   = engine.task_arrival_queue,
        scheduler_tick_lock  = engine.scheduler_tick_lock,
        node_state_write_lock= engine.node_state_write_lock,
        simulation_engine    = engine,
    )

    # ── 5. Monkey-patch optimizer for random scenario ───────────────
    if scenario.scheduler_type == "random":
        scheduler._optimizer = RandomAssignmentOptimizer(ctx)
        logger.info("benchmark.random_optimizer_injected")

    # ── 6. Start scheduler ──────────────────────────────────────────
    await scheduler.start()

    # ── 7. Wait for simulation to complete ─────────────────────────
    try:
        await asyncio.wait_for(
            engine.clock.on_sim_complete.wait(),
            timeout=completion_timeout,
        )
        logger.info("benchmark.sim_complete_event_received", scenario=scenario.name)
    except asyncio.TimeoutError:
        logger.warning(
            "benchmark.sim_timed_out",
            scenario=scenario.name,
            timeout_s=completion_timeout,
        )

    # ── 8. Allow final flush (MetricsFlusher interval is 5s real) ──
    flush_grace = max(sim_seconds_per_hour * 2, 3.0)
    logger.info("benchmark.waiting_for_flush", grace_s=flush_grace)
    await asyncio.sleep(flush_grace)

    # ── 9. Ordered shutdown (CONCURRENCY_SPEC §9) ───────────────────
    await scheduler.stop()
    await engine.stop()

    wall_elapsed = round(time.monotonic() - wall_start, 1)
    logger.info(
        "benchmark.run_complete",
        scenario=scenario.name,
        wall_elapsed_s=wall_elapsed,
    )

    # ── 10. Collect metrics from DB ─────────────────────────────────
    async with AsyncSessionLocal() as session:
        metrics = await collect(
            session        = session,
            scenario_name  = scenario.name,
            scenario_label = scenario.label,
            sim_hours      = sim_hours,
        )

    logger.info(
        "benchmark.metrics_collected",
        scenario         = scenario.name,
        carbon_gco2      = metrics.total_carbon_gco2,
        energy_kwh       = metrics.total_energy_kwh,
        tasks_completed  = metrics.total_tasks_completed,
        sla_rate_pct     = metrics.sla.total_violation_rate_pct,
    )
    return metrics
