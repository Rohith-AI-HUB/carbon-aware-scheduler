"""
services/simulation_engine/nodes/power_model.py

Non-linear power model and node utilisation calculations.

Primary model (Barroso & Hölzle, 2007 — "The Case for Energy-Proportional Computing"):
  P(u) = P_idle + (P_max - P_idle) × u³

This cubic model is the standard in cloud energy research because:
  1. Linear model underestimates power at high utilisation (>70%)
  2. Server power draw is dominated by CPU voltage-frequency scaling
     which follows a super-linear relationship with load
  3. SPECpower benchmarks for real servers fit cubic better than linear

Additional models in this module:
  - Wake-up energy spike calculation
  - Per-task energy consumption estimation
  - Utilisation update given a new task assignment
"""

from __future__ import annotations
import math
from dataclasses import dataclass


@dataclass(frozen=True)
class PowerSample:
    """
    Result of a power model calculation.
    Immutable (frozen dataclass) to prevent accidental mutation.
    """
    utilization: float          # CPU utilisation [0.0, 1.0]
    power_watts: float          # Instantaneous power draw
    energy_delta_joules: float  # Energy since last sample (power × elapsed_seconds)
    is_wake_up_spike: bool      # True if node just transitioned from sleeping


class PowerModel:
    """
    Stateless power model.
    All methods are pure functions of their inputs.
    The simulation engine stores state on Node ORM objects;
    PowerModel provides computation only.
    """

    @staticmethod
    def compute_power(
        utilization: float,
        p_idle_watts: float,
        p_max_watts: float,
    ) -> float:
        """
        Cubic power model: P(u) = P_idle + (P_max - P_idle) × u³

        Args:
            utilization: CPU utilisation, clamped to [0.0, 1.0]
            p_idle_watts: Power at 0% utilisation
            p_max_watts: Power at 100% utilisation

        Returns:
            Power in watts.

        Examples (realistic server values):
            Edge IoT (p_idle=5W, p_max=15W):
              u=0.0 → 5.0W
              u=0.5 → 5.0 + 10 × 0.125 = 6.25W
              u=1.0 → 15.0W

            Cloud server (p_idle=100W, p_max=350W):
              u=0.0 → 100W
              u=0.5 → 100 + 250 × 0.125 = 131.25W
              u=1.0 → 350W
        """
        u = max(0.0, min(1.0, utilization))
        return p_idle_watts + (p_max_watts - p_idle_watts) * (u ** 3)

    @staticmethod
    def compute_energy_delta(
        power_watts: float,
        elapsed_seconds: float,
    ) -> float:
        """
        Energy consumed over an interval.
        E = P × t  (in joules; divide by 3600000 for kWh)
        """
        return power_watts * elapsed_seconds

    @staticmethod
    def joules_to_kwh(joules: float) -> float:
        return joules / 3_600_000.0

    @staticmethod
    def kwh_to_joules(kwh: float) -> float:
        return kwh * 3_600_000.0

    @staticmethod
    def compute_task_energy(
        cpu_requirement: float,
        cpu_capacity: float,
        execution_time_seconds: float,
        p_idle_watts: float,
        p_max_watts: float,
    ) -> float:
        """
        Estimate energy consumed by executing one task on a node.

        Uses the task's fractional CPU demand to approximate its
        contribution to node utilisation, then integrates power over
        execution time.

        This is a marginal energy estimate — the energy attributable
        to THIS task, not the total node energy during execution.

        Args:
            cpu_requirement: Task CPU cores needed
            cpu_capacity: Node total CPU cores
            execution_time_seconds: Task execution duration
            p_idle_watts, p_max_watts: Node power model parameters

        Returns:
            Energy in joules.
        """
        # Fractional utilisation contribution of this task
        u_task = min(1.0, cpu_requirement / max(1.0, cpu_capacity))

        # Marginal power increase: P(u_task) - P(0)
        marginal_power = (p_max_watts - p_idle_watts) * (u_task ** 3)

        return marginal_power * execution_time_seconds

    @staticmethod
    def compute_wake_up_sample(
        wake_up_energy_joules: float,
        p_idle_watts: float,
        p_max_watts: float,
        elapsed_seconds: float,
    ) -> PowerSample:
        """
        Power sample that includes the wake-up energy spike.
        The spike energy is added on top of normal idle power.

        Wake-up duration is modelled as elapsed_seconds (one tick).
        This is conservative — real servers may take 30–120s to wake,
        but for simulation purposes we add the spike energy in one tick.
        """
        normal_power = PowerModel.compute_power(0.0, p_idle_watts, p_max_watts)
        # Total energy = normal idle energy + wake-up spike
        total_energy = normal_power * elapsed_seconds + wake_up_energy_joules
        # Effective "spike power" (for display only)
        spike_power = total_energy / max(0.001, elapsed_seconds)

        return PowerSample(
            utilization=0.0,
            power_watts=spike_power,
            energy_delta_joules=total_energy,
            is_wake_up_spike=True,
        )

    @staticmethod
    def update_utilization_on_assignment(
        current_utilization: float,
        task_cpu_requirement: float,
        node_cpu_capacity: float,
    ) -> float:
        """
        Returns new utilisation after assigning a task to a node.
        Capped at 1.0 (scheduler should prevent assignment if would exceed).
        """
        delta = task_cpu_requirement / max(1.0, node_cpu_capacity)
        return min(1.0, current_utilization + delta)

    @staticmethod
    def update_utilization_on_completion(
        current_utilization: float,
        task_cpu_requirement: float,
        node_cpu_capacity: float,
    ) -> float:
        """
        Returns new utilisation after a task completes.
        Floored at 0.0 (never negative).
        """
        delta = task_cpu_requirement / max(1.0, node_cpu_capacity)
        return max(0.0, current_utilization - delta)

    @staticmethod
    def compute_carbon_emission(
        energy_joules: float,
        marginal_ci_gco2_kwh: float,
    ) -> float:
        """
        Carbon emitted for a given energy consumption.
        emission (gCO2) = energy (kWh) × marginal CI (gCO2/kWh)
        """
        energy_kwh = PowerModel.joules_to_kwh(energy_joules)
        return energy_kwh * marginal_ci_gco2_kwh
