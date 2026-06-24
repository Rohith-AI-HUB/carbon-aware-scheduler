"""
services/scheduler/core/normalisation.py

NormalisationEngine — builds SchedulerSnapshot from live DB state.

Responsibilities:
  1. Read all node rows under REPEATABLE READ isolation (single consistent view)
  2. Inject forecast_error_sigma noise into carbon readings
  3. Compute Min-Max normalisation bounds across the current node set
  4. Produce NodeSnapshot objects for every node
  5. Return a fully populated SchedulerSnapshot

Forecast uncertainty modelling (Tier 2):
  The carbon engine produces a point estimate of marginal CI.
  Real grid forecasts have uncertainty. We model this as:
    observed_CI = forecast_CI + N(0, forecast_error_sigma²)
  where forecast_error_sigma is set per SimulationMode:
    FAST:     0.0  (perfect forecast — baseline comparison)
    RESEARCH: 30.0 gCO2/kWh  (realistic ~10-15% error at 200 gCO2/kWh)
    STRESS:   30.0
    FAILURE:  30.0

  This enables a directly publishable experiment:
    "How much does forecast accuracy affect carbon savings?"

Min-Max normalisation:
  For each objective o across all schedulable nodes:
    o_norm(n) = (o(n) - o_min) / (o_max - o_min + ε)
  ε = 1e-8 prevents division by zero when all nodes have identical values.
  Bounds are recomputed every tick (rolling window, not historical).
"""

from __future__ import annotations
import random
import uuid
from typing import List, Dict, Optional, Tuple
import structlog

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from services.scheduler.core.node_snapshot import NodeSnapshot, SchedulerSnapshot
from services.scheduler.core.experiment_context import ExperimentContext
from services.simulation_engine.carbon.carbon_engine import CarbonEngine
from services.simulation_engine.nodes.power_model import PowerModel
from services.scheduler.models.node import Node, PowerState
from services.scheduler.config import settings

logger = structlog.get_logger(__name__)

_EPSILON = 1e-8   # Division-by-zero guard in normalisation


class NormalisationEngine:
    """
    Builds a SchedulerSnapshot from the live database state.

    Stateless: no instance variables persist between calls.
    All state lives in the returned SchedulerSnapshot.
    """

    def __init__(
        self,
        carbon_engine: CarbonEngine,
        experiment_context: ExperimentContext,
    ) -> None:
        self._carbon_engine = carbon_engine
        self._ctx = experiment_context

    # ------------------------------------------------------------------
    # Primary entry point
    # ------------------------------------------------------------------

    async def build_snapshot(
        self,
        session: AsyncSession,
        sim_hour: int,
    ) -> SchedulerSnapshot:
        """
        Build a complete SchedulerSnapshot for the current tick.

        Called by SchedulerTickLoop at the start of every batch.
        The session MUST be operating under REPEATABLE READ isolation
        (ensured by the caller via repeatable_read_session()).

        Steps:
          1. Load all nodes from DB
          2. Get carbon readings from engine cache (latest computed values)
          3. Inject forecast noise
          4. Compute per-node derived metrics
          5. Compute normalisation bounds
          6. Build NodeSnapshot list
          7. Return SchedulerSnapshot
        """
        snapshot_version_id = str(uuid.uuid4())

        # Step 1: Load all nodes
        result = await session.execute(select(Node))
        nodes: List[Node] = list(result.scalars().all())

        if not nodes:
            logger.warning("normalisation.no_nodes_in_db")
            return SchedulerSnapshot(
                snapshot_version_id=snapshot_version_id,
                sim_hour=sim_hour,
                nodes=[],
            )

        # Step 2 & 3: Get carbon readings with optional noise injection
        carbon_data = self._get_carbon_with_noise(nodes)

        # Step 4: Compute derived metrics per node
        node_snapshots = self._build_node_snapshots(
            nodes=nodes,
            carbon_data=carbon_data,
            snapshot_version_id=snapshot_version_id,
            sim_hour=sim_hour,
        )

        # Step 5: Compute normalisation bounds from schedulable nodes only
        bounds = self._compute_bounds(node_snapshots)

        # Step 6 & 7: Assemble SchedulerSnapshot
        snapshot = SchedulerSnapshot(
            snapshot_version_id=snapshot_version_id,
            sim_hour=sim_hour,
            nodes=node_snapshots,
            ci_min=bounds["ci_min"],
            ci_max=bounds["ci_max"],
            latency_min=bounds["latency_min"],
            latency_max=bounds["latency_max"],
            energy_min=bounds["energy_min"],
            energy_max=bounds["energy_max"],
            congestion_min=bounds["congestion_min"],
            congestion_max=bounds["congestion_max"],
        )

        logger.debug(
            "normalisation.snapshot_built",
            snapshot_id=snapshot_version_id[:8],
            total_nodes=len(nodes),
            schedulable_nodes=len(snapshot.schedulable_nodes),
            bounds={k: round(v, 2) for k, v in bounds.items()},
        )

        return snapshot

    # ------------------------------------------------------------------
    # Normalisation methods (called by cost model)
    # ------------------------------------------------------------------

    @staticmethod
    def normalise_carbon(
        marginal_ci: float,
        snapshot: SchedulerSnapshot,
    ) -> float:
        """Min-Max normalise a carbon intensity value against snapshot bounds."""
        return (marginal_ci - snapshot.ci_min) / (
            snapshot.ci_max - snapshot.ci_min + _EPSILON
        )

    @staticmethod
    def normalise_latency(
        latency_ms: float,
        snapshot: SchedulerSnapshot,
    ) -> float:
        return (latency_ms - snapshot.latency_min) / (
            snapshot.latency_max - snapshot.latency_min + _EPSILON
        )

    @staticmethod
    def normalise_energy(
        energy_joules: float,
        snapshot: SchedulerSnapshot,
    ) -> float:
        return (energy_joules - snapshot.energy_min) / (
            snapshot.energy_max - snapshot.energy_min + _EPSILON
        )

    @staticmethod
    def normalise_congestion(
        congestion_penalty: float,
        snapshot: SchedulerSnapshot,
    ) -> float:
        return (congestion_penalty - snapshot.congestion_min) / (
            snapshot.congestion_max - snapshot.congestion_min + _EPSILON
        )

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _get_carbon_with_noise(
        self, nodes: List[Node]
    ) -> Dict[str, Tuple[float, float, float, float]]:
        """
        Returns {node_id: (marginal_ci, renewable_fraction, forecast_ci_1h, forecast_confidence)}
        with optional Gaussian noise applied to marginal_ci only.
        Confidence is never noised — it represents epistemic uncertainty, not measurement noise.
        """
        sigma = self._ctx.forecast_error_sigma
        result = {}

        for node in nodes:
            reading = self._carbon_engine.get_latest_reading(node.id)

            if reading is None:
                result[node.id] = (300.0, 0.2, 300.0, 0.70)
                continue

            marginal_ci = reading.marginal_ci_gco2_kwh
            if sigma > 0.0:
                noise = random.gauss(0.0, sigma)
                marginal_ci = max(10.0, min(900.0, marginal_ci + noise))

            result[node.id] = (
                marginal_ci,
                reading.renewable_fraction,
                reading.forecast_ci_1h,
                reading.forecast_confidence,
            )

        return result

    def _build_node_snapshots(
        self,
        nodes: List[Node],
        carbon_data: Dict[str, Tuple[float, float, float]],
        snapshot_version_id: str,
        sim_hour: int,
    ) -> List[NodeSnapshot]:
        """Build one NodeSnapshot per Node ORM object."""
        snapshots = []

        for node in nodes:
            marginal_ci, renewable_fraction, forecast_ci, forecast_confidence = carbon_data.get(
                node.id, (300.0, 0.2, 300.0, 0.70)
            )

            # Congestion penalty: normalised [0,1]
            congestion = node.congestion_penalty(
                settings.congestion_threshold_fraction
            )

            # Migration penalty: applies when node is in WAKING state
            # (tasks assigned here incur extra startup latency)
            migration_penalty_ms = (
                node.wake_up_energy_joules / 1000.0  # Rough proxy: 1J → 1ms delay
                if node.power_state == PowerState.WAKING
                else 0.0
            )

            # Fault injection (FAILURE mode): mark unhealthy stochastically
            is_healthy = True
            if self._ctx.fault_injection_enabled:
                if random.random() < self._ctx.node_failure_probability:
                    is_healthy = False
                    logger.warning(
                        "normalisation.fault_injected",
                        node_id=node.id,
                        sim_hour=sim_hour,
                    )

            snap = NodeSnapshot(
                node_id=node.id,
                node_type=node.node_type.value,
                region=node.region,
                display_name=node.display_name,
                cpu_capacity=node.cpu_capacity,
                memory_capacity_gb=node.memory_capacity_gb,
                max_queue_depth=node.max_queue_depth,
                p_idle_watts=node.p_idle_watts,
                p_max_watts=node.p_max_watts,
                base_latency_ms=node.base_latency_ms,
                latency_jitter_ms=node.latency_jitter_ms,
                current_utilization=node.current_utilization,
                current_queue_depth=node.current_queue_depth,
                current_power_watts=node.current_power_watts,
                power_state=node.power_state.value,
                is_available=node.is_available,
                row_version=node.row_version,
                marginal_ci_gco2_kwh=marginal_ci,
                renewable_fraction=renewable_fraction,
                forecast_ci_1h=forecast_ci,
                forecast_confidence=forecast_confidence,
                congestion_penalty=congestion,
                is_healthy=is_healthy,
                migration_penalty_ms=migration_penalty_ms,
                snapshot_version_id=snapshot_version_id,
                snapshot_sim_hour=sim_hour,
            )
            snapshots.append(snap)

        return snapshots

    def _compute_bounds(
        self, snapshots: List[NodeSnapshot]
    ) -> Dict[str, float]:
        """
        Compute Min-Max bounds across schedulable nodes only.

        Using only schedulable nodes prevents a failed/sleeping node's
        extreme values from compressing the normalisation range for
        healthy nodes, which would distort cost comparisons.

        If fewer than 2 schedulable nodes, fall back to all nodes
        (prevents degenerate single-node normalisation).
        """
        active = [s for s in snapshots if s.is_schedulable]
        if len(active) < 2:
            active = snapshots if snapshots else []

        if not active:
            return {
                "ci_min": 0.0, "ci_max": 1.0,
                "latency_min": 0.0, "latency_max": 1.0,
                "energy_min": 0.0, "energy_max": 1.0,
                "congestion_min": 0.0, "congestion_max": 1.0,
            }

        ci_values = [s.marginal_ci_gco2_kwh for s in active]
        latency_values = [s.effective_latency_ms for s in active]

        # Energy proxy: idle power × utilisation factor (no task-specific data yet)
        # Full per-task energy is computed in CostModel; bounds use node idle power
        energy_values = [s.p_idle_watts + (s.p_max_watts - s.p_idle_watts) * (
            s.current_utilization ** 3
        ) for s in active]

        congestion_values = [s.congestion_penalty for s in active]

        return {
            "ci_min": min(ci_values),
            "ci_max": max(ci_values),
            "latency_min": min(latency_values),
            "latency_max": max(latency_values),
            "energy_min": min(energy_values),
            "energy_max": max(energy_values),
            "congestion_min": min(congestion_values),
            "congestion_max": max(congestion_values),
        }
