"""
services/simulation_engine/workload/task_factory.py

TaskFactory — generates Task ORM objects with statistically realistic
parameters for Class A and Class B workloads.

Parameter ranges derived from:
  - Class A (IoT/real-time): latency requirements from 5G URLLC specs
    (3GPP TS 22.261) and industrial automation standards (IEC 61784)
  - Class B (batch analytics): resource profiles from Google cluster
    trace and Alibaba cluster trace

All randomness uses seeded numpy/random for reproducibility in benchmarks.
The factory is stateless: each call produces an independent task.
"""

from __future__ import annotations
import random
import uuid
from datetime import datetime, timezone
from typing import Optional

from services.scheduler.models.task import Task, LatencyClass, TaskStatus
from services.simulation_engine.workload.workload_profile import (
    HourProfile, get_hour_profile
)


class TaskFactory:
    """
    Stateless task generator.

    Methods:
      generate(sim_hour): Create one task appropriate for the given hour.
      generate_class_a(sim_hour): Force Class A.
      generate_class_b(sim_hour): Force Class B.
    """

    def generate(self, sim_hour: int) -> Task:
        """
        Generate one task based on the workload profile for sim_hour.
        Class is sampled from the hour's class_a_fraction.
        """
        profile = get_hour_profile(sim_hour)
        is_class_a = random.random() < profile.class_a_fraction
        if is_class_a:
            return self.generate_class_a(sim_hour, profile)
        else:
            return self.generate_class_b(sim_hour, profile)

    def generate_class_a(
        self,
        sim_hour: int,
        profile: Optional[HourProfile] = None,
    ) -> Task:
        """
        Class A: Ultra-low latency, strict deadlines 10–50ms.
        Represents: IoT sensor processing, industrial automation,
                     real-time inference, URLLC applications.

        CPU: Small (0.25–2.0 cores) — latency-critical not compute-heavy
        Memory: 0.5–4.0 GB
        Deadline: 10–50ms (strict SLA)
        Execution time: 5–40ms (must complete within deadline)
        Priority: 6–10 (high; latency-critical)
        Carbon sensitivity: 0.0–0.3 (carbon-agnostic; latency wins)
        """
        if profile is None:
            profile = get_hour_profile(sim_hour)

        # CPU: small tasks, scaled by hour profile
        cpu = round(
            random.uniform(
                0.25 * profile.cpu_scale_min,
                2.0 * profile.cpu_scale_max * 0.5,   # Cap Class A at 2 cores max
            ),
            2
        )
        cpu = max(0.25, min(cpu, 2.0))  # Hard cap

        memory_gb = round(random.uniform(0.5, 4.0), 2)

        # Execution time must be well under deadline
        # deadline_ms ∈ [10, 50]; exec_time ∈ [5, deadline × 0.6]
        deadline_ms = round(random.uniform(10.0, 50.0), 1)
        # Execution time: 30–70% of deadline (must fit within deadline)
        exec_fraction = random.uniform(0.30, 0.70)
        estimated_execution_time_ms = round(deadline_ms * exec_fraction, 1)

        priority = random.randint(6, 10)
        carbon_sensitivity = round(random.uniform(0.0, 0.3), 2)

        return Task(
            id=str(uuid.uuid4()),
            latency_class=LatencyClass.CLASS_A,
            status=TaskStatus.PENDING,
            cpu_requirement=cpu,
            memory_requirement_gb=memory_gb,
            estimated_execution_time_ms=estimated_execution_time_ms,
            deadline_ms=deadline_ms,
            priority=priority,
            carbon_sensitivity=carbon_sensitivity,
            simulated_hour=sim_hour,
            workload_profile_tag=profile.workload_profile_tag,
            queue_arrival_time=datetime.now(timezone.utc),
            scheduler_ticks_waiting=0,
            aging_factor=0.0,
        )

    def generate_class_b(
        self,
        sim_hour: int,
        profile: Optional[HourProfile] = None,
    ) -> Task:
        """
        Class B: Delay-tolerant, batch analytics.
        Represents: ETL jobs, ML training batches, log aggregation,
                     scheduled reports, background data processing.

        CPU: Medium-large (0.5–8.0 cores) — compute-heavy
        Memory: 1.0–32.0 GB
        Deadline: Soft (3× estimated execution time) — SLA = don't starve
        Execution time: 500ms–30s (batch jobs take time)
        Priority: 1–6 (lower; deferrable)
        Carbon sensitivity: 0.5–1.0 (strongly prefers low-carbon nodes)
        """
        if profile is None:
            profile = get_hour_profile(sim_hour)

        # CPU: larger tasks, using full hour profile scaling
        cpu = round(
            random.uniform(
                0.5 * profile.cpu_scale_min,
                8.0 * min(profile.cpu_scale_max, 1.5),
            ),
            2
        )
        cpu = max(0.5, min(cpu, 8.0))  # Hard cap at 8 cores for batch

        memory_gb = round(random.uniform(1.0, 32.0), 2)

        # Execution time: 500ms–30s, scaled by hour profile
        base_exec_ms = random.uniform(500.0, 30_000.0)
        estimated_execution_time_ms = round(
            base_exec_ms * profile.exec_time_scale, 1
        )

        # Soft deadline: 3× execution time (starvation definition)
        deadline_ms = round(estimated_execution_time_ms * 3.0, 1)

        priority = random.randint(1, 6)
        carbon_sensitivity = round(random.uniform(0.5, 1.0), 2)

        return Task(
            id=str(uuid.uuid4()),
            latency_class=LatencyClass.CLASS_B,
            status=TaskStatus.PENDING,
            cpu_requirement=cpu,
            memory_requirement_gb=memory_gb,
            estimated_execution_time_ms=estimated_execution_time_ms,
            deadline_ms=deadline_ms,
            priority=priority,
            carbon_sensitivity=carbon_sensitivity,
            simulated_hour=sim_hour,
            workload_profile_tag=profile.workload_profile_tag,
            queue_arrival_time=datetime.now(timezone.utc),
            scheduler_ticks_waiting=0,
            aging_factor=0.0,
        )
