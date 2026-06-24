"""
services/scheduler/core/cost_model.py

CostModel — computes the weighted multi-objective cost for a single
task-node assignment.

Primary cost function:
  Cost(t, n) = w1 × C_norm(n)
             + w2 × L_norm(t, n)
             + w3 × E_norm(t, n)
             + w4 × Cong_norm(n)
             - aging_bonus(t)        ← starvation prevention

Where:
  C_norm  = normalised marginal carbon intensity of node n
  L_norm  = normalised effective latency to serve task t from node n
  E_norm  = normalised marginal energy consumed by task t on node n
  Cong    = normalised congestion penalty of node n
  aging   = aging_factor (reduces cost for long-waiting tasks)

The aging_bonus REDUCES cost (makes old tasks more attractive to schedule)
rather than adding a penalty to nodes. This is the correct formulation:
  - cost decreases as aging_factor increases
  - prevents aging from artificially inflating cost for ALL node comparisons

Task carbon sensitivity scaling:
  For Class B tasks with high carbon_sensitivity,
  the carbon weight component is amplified:
    effective_w_carbon = w_carbon × (1 + carbon_sensitivity)
  For Class A (low carbon_sensitivity ≈ 0.1):
    effective_w_carbon = w_carbon × 1.1  (minimal amplification)

  To maintain weights summing to ~1.0, the latency weight is
  scaled DOWN proportionally when carbon weight is amplified.
  This reflects: "a batch job that cares deeply about carbon
  is willing to accept slightly higher latency for green scheduling."

Infeasibility penalty:
  If a node cannot fit the task (CPU/memory/queue), cost = INF
  This is used by both the greedy selector and NSGA-II problem definition.
"""

from __future__ import annotations
from dataclasses import dataclass
from typing import Optional
import math

from services.scheduler.core.node_snapshot import NodeSnapshot, SchedulerSnapshot
from services.scheduler.core.normalisation import NormalisationEngine
from services.simulation_engine.nodes.power_model import PowerModel
from services.scheduler.config import settings

INF_COST = 1e9   # Infeasible assignment sentinel


@dataclass(frozen=True)
class CostBreakdown:
    """
    Full cost decomposition for one task-node assignment.
    Stored in SchedulingDecision for audit and research analysis.
    """
    total: float
    carbon_component: float
    latency_component: float
    energy_component: float
    congestion_component: float
    aging_bonus: float           # Amount subtracted due to aging (positive = helped)
    is_feasible: bool
    infeasibility_reason: Optional[str] = None

    # Raw (pre-normalised) values for debugging
    raw_latency_ms: float = 0.0
    raw_energy_joules: float = 0.0
    raw_ci_gco2_kwh: float = 0.0
    raw_congestion: float = 0.0


class CostModel:
    """
    Stateless cost function.
    All methods are pure computations given inputs.
    """

    def __init__(self, experiment_context) -> None:
        self._ctx = experiment_context

    def compute(
        self,
        task_cpu: float,
        task_memory_gb: float,
        task_deadline_ms: float,
        task_exec_time_ms: float,
        task_carbon_sensitivity: float,
        task_aging_factor: float,
        task_latency_class: str,
        node: NodeSnapshot,
        snapshot: SchedulerSnapshot,
    ) -> CostBreakdown:
        """
        Compute the full cost breakdown for assigning a task to a node.

        Parameters:
          task_*:  Task properties (passed as primitives, not ORM objects,
                   for pymoo numpy compatibility)
          node:    NodeSnapshot for the candidate node
          snapshot: SchedulerSnapshot for normalisation bounds

        Returns:
          CostBreakdown with total cost and component breakdown.
          If infeasible, total = INF_COST and is_feasible = False.
        """
        # ── Feasibility check ────────────────────────────────────────────
        if not node.is_schedulable:
            return CostBreakdown(
                total=INF_COST, carbon_component=0.0, latency_component=0.0,
                energy_component=0.0, congestion_component=0.0, aging_bonus=0.0,
                is_feasible=False,
                infeasibility_reason=f"Node not schedulable (state={node.power_state})",
            )

        if not node.can_fit_task(task_cpu, task_memory_gb):
            return CostBreakdown(
                total=INF_COST, carbon_component=0.0, latency_component=0.0,
                energy_component=0.0, congestion_component=0.0, aging_bonus=0.0,
                is_feasible=False,
                infeasibility_reason=(
                    f"Insufficient resources: "
                    f"avail_cpu={node.available_cpu():.2f} req={task_cpu:.2f}"
                ),
            )

        # ── Raw metric computation ────────────────────────────────────────

        # Latency: effective node latency (base + migration penalty)
        raw_latency_ms = node.effective_latency_ms

        # For Class A: if latency already exceeds deadline, infeasible
        if task_latency_class == "class_a" and raw_latency_ms >= task_deadline_ms:
            return CostBreakdown(
                total=INF_COST, carbon_component=0.0, latency_component=0.0,
                energy_component=0.0, congestion_component=0.0, aging_bonus=0.0,
                is_feasible=False,
                infeasibility_reason=(
                    f"Class A deadline breach: "
                    f"latency={raw_latency_ms:.1f}ms >= deadline={task_deadline_ms:.1f}ms"
                ),
            )

        # Energy: marginal energy consumed by this task on this node
        exec_time_seconds = task_exec_time_ms / 1000.0
        raw_energy_joules = PowerModel.compute_task_energy(
            cpu_requirement=task_cpu,
            cpu_capacity=node.cpu_capacity,
            execution_time_seconds=exec_time_seconds,
            p_idle_watts=node.p_idle_watts,
            p_max_watts=node.p_max_watts,
        )

        raw_ci = node.marginal_ci_gco2_kwh
        raw_congestion = node.congestion_penalty

        # ── Normalised components ────────────────────────────────────────
        c_norm = NormalisationEngine.normalise_carbon(raw_ci, snapshot)
        l_norm = NormalisationEngine.normalise_latency(raw_latency_ms, snapshot)
        e_norm = NormalisationEngine.normalise_energy(raw_energy_joules, snapshot)
        cong_norm = NormalisationEngine.normalise_congestion(raw_congestion, snapshot)

        # Clamp all normalised values to [0, 1]
        c_norm = max(0.0, min(1.0, c_norm))
        l_norm = max(0.0, min(1.0, l_norm))
        e_norm = max(0.0, min(1.0, e_norm))
        cong_norm = max(0.0, min(1.0, cong_norm))

        # ── Carbon sensitivity scaling (Tier 2) ──────────────────────────
        # Amplify carbon weight for high-sensitivity (Class B) tasks
        # Reduce latency weight proportionally to maintain balance
        base_w_carbon = self._ctx.w_carbon
        base_w_latency = self._ctx.w_latency

        carbon_amplification = 1.0 + task_carbon_sensitivity
        effective_w_carbon = base_w_carbon * carbon_amplification
        # Reduce latency weight to compensate
        latency_reduction = base_w_carbon * task_carbon_sensitivity
        effective_w_latency = max(0.05, base_w_latency - latency_reduction)

        # Renormalise the four weights to sum to 1.0
        w_sum = (
            effective_w_carbon
            + effective_w_latency
            + self._ctx.w_energy
            + self._ctx.w_congestion
        )
        w_c = effective_w_carbon / w_sum
        w_l = effective_w_latency / w_sum
        w_e = self._ctx.w_energy / w_sum
        w_cong = self._ctx.w_congestion / w_sum

        # ── Component costs ──────────────────────────────────────────────
        carbon_cost = w_c * c_norm
        latency_cost = w_l * l_norm
        energy_cost = w_e * e_norm
        congestion_cost = w_cong * cong_norm

        # ── Aging bonus (starvation prevention) ─────────────────────────
        # Aging REDUCES cost for tasks that have waited long.
        # Max aging_factor = 0.5, so max bonus = 0.5 × 0.3 = 0.15
        # This is bounded to never push total cost below 0.0.
        aging_bonus = task_aging_factor * 0.30

        # ── Total cost ───────────────────────────────────────────────────
        total = max(
            -0.30,
            carbon_cost + latency_cost + energy_cost + congestion_cost - aging_bonus
        )

        return CostBreakdown(
            total=total,
            carbon_component=carbon_cost,
            latency_component=latency_cost,
            energy_component=energy_cost,
            congestion_component=congestion_cost,
            aging_bonus=aging_bonus,
            is_feasible=True,
            raw_latency_ms=raw_latency_ms,
            raw_energy_joules=raw_energy_joules,
            raw_ci_gco2_kwh=raw_ci,
            raw_congestion=raw_congestion,
        )

    def compute_objectives_vector(
        self,
        task_cpu: float,
        task_memory_gb: float,
        task_deadline_ms: float,
        task_exec_time_ms: float,
        task_carbon_sensitivity: float,
        task_latency_class: str,
        node: NodeSnapshot,
        snapshot: SchedulerSnapshot,
    ) -> tuple[float, float, float, float]:
        """
        Returns the four UNNORMALISED objective values for NSGA-II.
        NSGA-II minimises each objective independently — it does NOT
        use the weighted sum. Weights are only used for Pareto selection.

        Returns: (marginal_ci, latency_ms, energy_joules, congestion)
        All infeasible assignments return (INF, INF, INF, INF).
        """
        if not node.is_schedulable or not node.can_fit_task(task_cpu, task_memory_gb):
            return (INF_COST, INF_COST, INF_COST, INF_COST)

        latency_ms = node.effective_latency_ms
        if task_latency_class == "class_a" and latency_ms >= task_deadline_ms:
            return (INF_COST, INF_COST, INF_COST, INF_COST)

        exec_time_seconds = task_exec_time_ms / 1000.0
        energy_joules = PowerModel.compute_task_energy(
            cpu_requirement=task_cpu,
            cpu_capacity=node.cpu_capacity,
            execution_time_seconds=exec_time_seconds,
            p_idle_watts=node.p_idle_watts,
            p_max_watts=node.p_max_watts,
        )

        return (
            node.marginal_ci_gco2_kwh,
            latency_ms,
            energy_joules,
            node.congestion_penalty,
        )
