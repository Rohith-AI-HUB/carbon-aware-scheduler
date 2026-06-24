"""
benchmarks/config.py

Benchmark scenario definitions for the three schedulers under comparison.

Each BenchmarkScenario is a pure dataclass — no async, no DB.
The runner uses these to construct the appropriate ExperimentContext
and (for random) to monkey-patch the optimizer.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Literal

from services.scheduler.core.experiment_context import ExperimentContext, SimulationMode


@dataclass(frozen=True)
class BenchmarkScenario:
    """
    Immutable description of one scheduler variant for benchmarking.

    Attributes:
        name           — filesystem-safe identifier ("carbon_aware")
        label          — multi-line label for matplotlib axes
        scheduler_type — which optimizer to use
        w_*            — objective weights (must sum to 1.0 for carbon/latency runs;
                         ignored for random)
        color          — hex color for matplotlib
        description    — one-sentence description for CSV/report header
    """
    name:           str
    label:          str
    scheduler_type: Literal["nsga2", "greedy_latency", "random"]
    w_carbon:       float
    w_latency:      float
    w_energy:       float
    w_congestion:   float
    color:          str
    description:    str


# ---------------------------------------------------------------------------
# The three scenarios
# ---------------------------------------------------------------------------

SCENARIOS: list[BenchmarkScenario] = [

    BenchmarkScenario(
        name           = "carbon_aware",
        label          = "Carbon-Aware\n(NSGA-II)",
        scheduler_type = "nsga2",
        w_carbon       = 0.35,
        w_latency      = 0.30,
        w_energy       = 0.20,
        w_congestion   = 0.15,
        color          = "#00d4ff",
        description    = (
            "Multi-objective NSGA-II with balanced carbon/latency/energy/congestion "
            "weights. Falls back to greedy on overload or timeout."
        ),
    ),

    BenchmarkScenario(
        name           = "latency_only",
        label          = "Latency-Only\n(Greedy)",
        scheduler_type = "greedy_latency",
        w_carbon       = 0.00,
        w_latency      = 1.00,
        w_energy       = 0.00,
        w_congestion   = 0.00,
        color          = "#f5c842",
        description    = (
            "Greedy scheduler that minimises task latency exclusively. "
            "Carbon emissions and energy are disregarded entirely."
        ),
    ),

    BenchmarkScenario(
        name           = "random",
        label          = "Random\nAssignment",
        scheduler_type = "random",
        w_carbon       = 0.0,
        w_latency      = 0.0,
        w_energy       = 0.0,
        w_congestion   = 0.0,
        color          = "#ff7c2a",
        description    = (
            "Baseline: assigns each task to a uniformly random feasible node "
            "with no cost consideration whatsoever."
        ),
    ),
]

SCENARIO_BY_NAME: dict[str, BenchmarkScenario] = {s.name: s for s in SCENARIOS}


# ---------------------------------------------------------------------------
# ExperimentContext factory for benchmark runs
# ---------------------------------------------------------------------------

def make_experiment_context(
    scenario: BenchmarkScenario,
    sim_hours: int = 24,
    sim_seconds_per_hour: float = 1.0,
    nsga2_generations: int = 10,
    seed: int = 42,
) -> ExperimentContext:
    """
    Build an ExperimentContext with the scenario's weights.

    Benchmark defaults vs RESEARCH defaults:
      - sim_seconds_per_hour=1.0  (1 real-sec per sim-hour → 24h in ~24s)
      - nsga2_generations=10      (faster but still meaningful Pareto fronts)
      - fixed seed=42             (reproducible across all 3 runs)
      - forecast_error_sigma=25.0 (realistic imperfect CI forecast)
    """
    return ExperimentContext(
        run_id                  = str(uuid.uuid4()),
        mode                    = SimulationMode.RESEARCH,
        random_seed             = seed,
        w_carbon                = scenario.w_carbon,
        w_latency               = scenario.w_latency,
        w_energy                = scenario.w_energy,
        w_congestion            = scenario.w_congestion,
        nsga2_population        = 50,
        nsga2_generations       = nsga2_generations,
        nsga2_min_batch         = 8,
        nsga2_task_threshold    = 50,
        sim_seconds_per_hour    = sim_seconds_per_hour,
        total_sim_hours         = sim_hours,
        task_arrival_rate       = 120,
        class_a_fraction        = 0.35,
        max_scheduler_runtime_ms= 500.0,
        fault_injection_enabled = False,
        node_failure_probability= 0.0,
        node_recovery_time_ticks= 20,
        forecast_error_sigma    = 25.0,
        deferred_queue_enabled  = True,
        deferred_ci_threshold_gco2 = 200.0,
        created_at              = time.time(),
    )
