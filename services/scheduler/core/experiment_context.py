"""
services/scheduler/core/experiment_context.py

ExperimentContext — immutable run configuration for reproducibility.

Every simulation run is fully described by this object. It is created
once at startup and passed to every component that needs it.

Research requirement addressed:
  - Deterministic seeds: random_seed seeds both Python random AND numpy
    before every NSGA-II run and every task generation call
  - Simulation modes: FAST / RESEARCH / STRESS / FAILURE
  - Experiment metadata: full config snapshot written to OptimizationOutput

Simulation modes:
  FAST:     sim_seconds_per_hour=1.0, nsga2_generations=5
            For rapid development iteration and debugging.

  RESEARCH: Fixed seeds, full NSGA-II generations, standard arrival rate.
            For benchmark runs that must be reproducible.
            sim_seconds_per_hour from config (default 10.0).

  STRESS:   3× arrival rate, all nodes start at 50% utilisation.
            For testing queue saturation and fallback behaviour.

  FAILURE:  Random node failure injection enabled.
            For testing migration penalty and SLA under fault conditions.
"""

from __future__ import annotations
import random
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Dict, Any
import numpy as np
import structlog

logger = structlog.get_logger(__name__)


class SimulationMode(str, Enum):
    FAST = "fast"
    RESEARCH = "research"
    STRESS = "stress"
    FAILURE = "failure"


@dataclass(frozen=True)
class ExperimentContext:
    """
    Immutable experiment descriptor.
    Created once at simulation startup; never modified.

    All components receive a reference to this object.
    Its to_dict() output is embedded in every OptimizationOutput record,
    making every database row self-describing for post-hoc analysis.
    """
    run_id: str
    mode: SimulationMode
    random_seed: int

    # Scheduler weights snapshot (from config at startup time)
    w_carbon: float
    w_latency: float
    w_energy: float
    w_congestion: float

    # NSGA-II config snapshot
    nsga2_population: int
    nsga2_generations: int
    nsga2_min_batch: int
    nsga2_task_threshold: int

    # Simulation config snapshot
    sim_seconds_per_hour: float
    total_sim_hours: int
    task_arrival_rate: int
    class_a_fraction: float

    # Latency budget for scheduler tick (ms)
    max_scheduler_runtime_ms: float

    # Fault injection (FAILURE mode only)
    fault_injection_enabled: bool
    node_failure_probability: float   # Per-tick probability per node
    node_recovery_time_ticks: int

    # Forecast uncertainty
    forecast_error_sigma: float       # gCO2/kWh; 0.0 = perfect forecast

    # Deferred queue config
    deferred_queue_enabled: bool
    deferred_ci_threshold_gco2: float  # CI must be below this to release deferred tasks

    # Timestamps
    created_at: float = field(default_factory=time.monotonic)

    @classmethod
    def from_settings(
        cls,
        mode: SimulationMode,
        random_seed: Optional[int] = None,
    ) -> "ExperimentContext":
        """
        Factory method that reads from the global settings object.
        Applies mode-specific overrides to base config.
        """
        from services.scheduler.config import settings

        seed = random_seed if random_seed is not None else random.randint(0, 2**31 - 1)

        # Mode-specific overrides
        sim_hours_override = settings.simulation.sim_seconds_per_hour
        arrival_rate_override = settings.simulation.task_arrival_rate_per_sim_hour
        nsga2_gen_override = settings.nsga2.n_generations
        fault_enabled = False
        fault_prob = 0.0
        max_runtime_ms = 500.0
        forecast_sigma = 25.0  # Default: realistic forecast error

        if mode == SimulationMode.FAST:
            sim_hours_override = 1.0     # 1 real second per sim hour
            nsga2_gen_override = 5       # Minimal generations for speed
            forecast_sigma = 0.0         # Perfect forecast in fast mode
            max_runtime_ms = 200.0

        elif mode == SimulationMode.RESEARCH:
            # Use config values exactly; fixed seed enforced
            forecast_sigma = 30.0        # Realistic imperfect forecast
            max_runtime_ms = 500.0

        elif mode == SimulationMode.STRESS:
            arrival_rate_override = int(
                settings.simulation.task_arrival_rate_per_sim_hour * 3
            )
            max_runtime_ms = 300.0       # Tighter budget under stress

        elif mode == SimulationMode.FAILURE:
            fault_enabled = True
            fault_prob = 0.002           # 0.2% chance per node per tick
            max_runtime_ms = 500.0

        ctx = cls(
            run_id=str(uuid.uuid4()),
            mode=mode,
            random_seed=seed,
            w_carbon=settings.weights.w_carbon,
            w_latency=settings.weights.w_latency,
            w_energy=settings.weights.w_energy,
            w_congestion=settings.weights.w_congestion,
            nsga2_population=settings.nsga2.population_size,
            nsga2_generations=nsga2_gen_override,
            nsga2_min_batch=settings.nsga2.min_batch_for_nsga2,
            nsga2_task_threshold=settings.nsga2.nsga2_task_threshold,
            sim_seconds_per_hour=sim_hours_override,
            total_sim_hours=settings.simulation.total_sim_hours,
            task_arrival_rate=arrival_rate_override,
            class_a_fraction=settings.simulation.class_a_fraction,
            max_scheduler_runtime_ms=max_runtime_ms,
            fault_injection_enabled=fault_enabled,
            node_failure_probability=fault_prob,
            node_recovery_time_ticks=20,
            forecast_error_sigma=forecast_sigma,
            deferred_queue_enabled=True,
            deferred_ci_threshold_gco2=200.0,  # Release when CI < 200 gCO2/kWh
        )

        logger.info(
            "experiment_context.created",
            run_id=ctx.run_id,
            mode=mode.value,
            seed=seed,
            max_runtime_ms=max_runtime_ms,
        )
        return ctx

    def seed_rng(self) -> None:
        """
        Seed Python random and numpy RNG.
        Called before every NSGA-II run for determinism.
        """
        random.seed(self.random_seed)
        np.random.seed(self.random_seed)

    def to_dict(self) -> Dict[str, Any]:
        """Serialisable snapshot — embedded in OptimizationOutput records."""
        return {
            "run_id": self.run_id,
            "mode": self.mode.value,
            "random_seed": self.random_seed,
            "weights": {
                "carbon": self.w_carbon,
                "latency": self.w_latency,
                "energy": self.w_energy,
                "congestion": self.w_congestion,
            },
            "nsga2": {
                "population": self.nsga2_population,
                "generations": self.nsga2_generations,
                "min_batch": self.nsga2_min_batch,
                "task_threshold": self.nsga2_task_threshold,
            },
            "simulation": {
                "seconds_per_hour": self.sim_seconds_per_hour,
                "total_hours": self.total_sim_hours,
                "arrival_rate": self.task_arrival_rate,
                "class_a_fraction": self.class_a_fraction,
            },
            "fault_injection": {
                "enabled": self.fault_injection_enabled,
                "failure_probability": self.node_failure_probability,
                "recovery_ticks": self.node_recovery_time_ticks,
            },
            "forecast_error_sigma": self.forecast_error_sigma,
            "max_scheduler_runtime_ms": self.max_scheduler_runtime_ms,
        }
