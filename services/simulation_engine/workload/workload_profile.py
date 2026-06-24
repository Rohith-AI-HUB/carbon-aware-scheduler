"""
services/simulation_engine/workload/workload_profile.py

24-hour workload profile model.

Defines how task arrival rates and class distributions vary across
the simulated day. Based on patterns from:
  - Google cluster trace (Reiss et al., 2012): datacenter workload patterns
  - Alibaba cluster trace (Guo et al., 2019): mixed latency/batch workloads
  - IoT literature: sensor processing follows diurnal + activity patterns

Profile segments (sim_hour → behaviour):
  00–05: Overnight batch window (Class B dominant, low arrival rate)
  06–08: Morning ramp-up (increasing Class A IoT, rising arrivals)
  09–17: Business day peak (high Class A, max arrival rate)
  18–21: Evening sustained load (mixed, declining)
  22–23: Late batch processing (Class B, moderate rate)

Each hour is characterised by:
  - arrival_rate_multiplier: scales the base arrival rate
  - class_a_fraction: fraction of tasks that are Class A (rest Class B)
  - workload_profile_tag: human-readable label for the period
"""

from __future__ import annotations
from dataclasses import dataclass
from typing import Dict, Tuple


@dataclass(frozen=True)
class HourProfile:
    """
    Task generation parameters for one simulated hour.
    """
    arrival_rate_multiplier: float   # Multiplied by base rate (tasks/hour)
    class_a_fraction: float          # [0.0, 1.0] — rest are Class B
    workload_profile_tag: str
    # CPU and memory range multipliers for tasks in this period
    # Allows daytime tasks to be larger (analyst jobs) vs overnight mini-batches
    cpu_scale_min: float = 0.5
    cpu_scale_max: float = 1.5
    exec_time_scale: float = 1.0     # Multiplier on base execution time ranges


# ---------------------------------------------------------------------------
# 24-hour workload profile (hour 0–23)
# ---------------------------------------------------------------------------

HOURLY_PROFILES: Dict[int, HourProfile] = {
    # ── Overnight batch window (00:00–05:59) ────────────────────────────
    0: HourProfile(0.20, 0.05, "overnight_batch",
                   cpu_scale_min=1.0, cpu_scale_max=4.0, exec_time_scale=2.0),
    1: HourProfile(0.18, 0.05, "overnight_batch",
                   cpu_scale_min=1.0, cpu_scale_max=4.0, exec_time_scale=2.5),
    2: HourProfile(0.15, 0.03, "overnight_deep_batch",
                   cpu_scale_min=2.0, cpu_scale_max=6.0, exec_time_scale=3.0),
    3: HourProfile(0.15, 0.03, "overnight_deep_batch",
                   cpu_scale_min=2.0, cpu_scale_max=6.0, exec_time_scale=3.0),
    4: HourProfile(0.18, 0.05, "overnight_batch",
                   cpu_scale_min=1.0, cpu_scale_max=4.0, exec_time_scale=2.0),
    5: HourProfile(0.25, 0.10, "pre_dawn_ramp",
                   cpu_scale_min=0.5, cpu_scale_max=2.0, exec_time_scale=1.5),

    # ── Morning ramp-up (06:00–08:59) ────────────────────────────────────
    6: HourProfile(0.45, 0.30, "morning_ramp",
                   cpu_scale_min=0.5, cpu_scale_max=2.0),
    7: HourProfile(0.65, 0.45, "morning_ramp",
                   cpu_scale_min=0.5, cpu_scale_max=1.5),
    8: HourProfile(0.85, 0.55, "morning_peak_start"),

    # ── Business day peak (09:00–17:59) ──────────────────────────────────
    9:  HourProfile(1.00, 0.60, "daytime_peak"),
    10: HourProfile(1.10, 0.62, "daytime_peak"),
    11: HourProfile(1.15, 0.65, "daytime_peak"),
    12: HourProfile(1.05, 0.60, "daytime_peak_noon"),
    13: HourProfile(1.10, 0.63, "daytime_peak"),
    14: HourProfile(1.20, 0.68, "daytime_peak"),     # Highest load of day
    15: HourProfile(1.15, 0.65, "daytime_peak"),
    16: HourProfile(1.05, 0.60, "daytime_peak"),
    17: HourProfile(0.90, 0.55, "evening_ramp_down"),

    # ── Evening sustained (18:00–21:59) ──────────────────────────────────
    18: HourProfile(0.80, 0.45, "evening_sustained"),
    19: HourProfile(0.70, 0.40, "evening_sustained"),
    20: HourProfile(0.60, 0.35, "evening_declining"),
    21: HourProfile(0.50, 0.25, "evening_declining"),

    # ── Late batch (22:00–23:59) ──────────────────────────────────────────
    22: HourProfile(0.35, 0.10, "late_batch",
                    cpu_scale_min=1.5, cpu_scale_max=5.0, exec_time_scale=2.0),
    23: HourProfile(0.25, 0.05, "late_batch",
                    cpu_scale_min=2.0, cpu_scale_max=6.0, exec_time_scale=2.5),
}


def get_hour_profile(sim_hour: int) -> HourProfile:
    """
    Return the workload profile for a given simulated hour.
    Handles out-of-range hours via modulo (robustness).
    """
    return HOURLY_PROFILES[sim_hour % 24]


def get_arrival_rate(sim_hour: int, base_rate_per_hour: int) -> float:
    """
    Returns expected task arrival rate (tasks/hour) for a given simulated hour.
    Applies the hour's multiplier to the configured base rate.
    """
    profile = get_hour_profile(sim_hour)
    return base_rate_per_hour * profile.arrival_rate_multiplier


def get_iot_burst_periods() -> list[Tuple[int, int, float]]:
    """
    Returns a list of (start_hour, end_hour, burst_multiplier) for
    IoT burst events.

    These are super-imposed on the base arrival rate to simulate
    sudden sensor data floods (e.g. factory shift change, traffic spike).

    Used by TaskGeneratorLoop to add stochastic burst events.
    """
    return [
        (8, 9, 2.5),    # Morning shift start: factory/office IoT burst
        (13, 14, 1.8),  # Post-lunch activity spike
        (17, 18, 2.2),  # Evening shift change burst
        (22, 23, 1.5),  # Scheduled batch job submission window
    ]
