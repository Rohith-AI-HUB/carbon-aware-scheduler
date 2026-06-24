"""
services/scheduler/api/schemas.py

All Pydantic v2 request/response schemas for the Carbon-Aware Scheduler API.

Design notes:
  - All ORM fields are mirrored here with Optional for nullable DB columns.
  - `model_config = ConfigDict(from_attributes=True)` on each schema enables
    direct construction from SQLAlchemy ORM objects via `.model_validate(orm_obj)`.
  - Enums are re-exported as strings so OpenAPI docs render correctly.
  - Float CPU fields preserved (no int cast) per project rules.
  - OpenAPI examples are embedded via `json_schema_extra` and `Field(examples=[...])`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Task schemas
# ---------------------------------------------------------------------------

class TaskCreateRequest(BaseModel):
    """Manually submit a task via POST /tasks."""
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "summary": "Class A — IoT real-time sensor task",
                    "description": "Hard deadline, low CPU, latency-critical.",
                    "value": {
                        "latency_class": "class_a",
                        "cpu_requirement": 0.25,
                        "memory_requirement_gb": 0.5,
                        "estimated_execution_time_ms": 12.0,
                        "deadline_ms": 30.0,
                        "priority": 9,
                        "carbon_sensitivity": 0.1,
                        "simulated_hour": 10,
                        "workload_profile_tag": "iot_sensor",
                    },
                },
                {
                    "summary": "Class B — batch analytics job",
                    "description": "Soft deadline, carbon-aware, deferrable to green window.",
                    "value": {
                        "latency_class": "class_b",
                        "cpu_requirement": 4.0,
                        "memory_requirement_gb": 8.0,
                        "estimated_execution_time_ms": 2000.0,
                        "deadline_ms": 6000.0,
                        "priority": 3,
                        "carbon_sensitivity": 0.85,
                        "simulated_hour": 14,
                        "workload_profile_tag": "analytics",
                    },
                },
            ]
        }
    )

    latency_class: str = Field(
        description="'class_a' (hard real-time) or 'class_b' (batch/delay-tolerant)",
        examples=["class_a", "class_b"],
    )
    cpu_requirement: float = Field(
        gt=0.0,
        description="CPU cores required. Float — supports millicores (e.g. 0.25).",
        examples=[0.25, 4.0],
    )
    memory_requirement_gb: float = Field(gt=0.0, examples=[0.5, 8.0])
    estimated_execution_time_ms: float = Field(gt=0.0, examples=[12.0, 2000.0])
    deadline_ms: float = Field(
        gt=0.0,
        description=(
            "Class A: hard deadline 10–50 ms. "
            "Class B: typically 3× estimated_execution_time_ms."
        ),
        examples=[30.0, 6000.0],
    )
    priority: int = Field(default=5, ge=1, le=10, examples=[9, 3])
    carbon_sensitivity: float = Field(
        default=0.5, ge=0.0, le=1.0,
        description="0.0 = latency-critical; 1.0 = batch/carbon-maximising.",
        examples=[0.1, 0.85],
    )
    simulated_hour: int = Field(default=0, ge=0, le=23, examples=[10, 14])
    workload_profile_tag: Optional[str] = Field(
        default=None, examples=["iot_sensor", "analytics"]
    )


class TaskResponse(BaseModel):
    """Full task representation returned from GET /tasks/{task_id}."""
    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "examples": [
                {
                    "summary": "Completed Class A task",
                    "value": {
                        "id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
                        "latency_class": "class_a",
                        "status": "completed",
                        "cpu_requirement": 0.25,
                        "memory_requirement_gb": 0.5,
                        "estimated_execution_time_ms": 12.0,
                        "deadline_ms": 30.0,
                        "priority": 9,
                        "carbon_sensitivity": 0.1,
                        "aging_factor": 0.0,
                        "scheduler_ticks_waiting": 1,
                        "simulated_hour": 10,
                        "workload_profile_tag": "iot_sensor",
                        "assigned_node_id": "edge-node-01",
                        "actual_latency_ms": 4.2,
                        "actual_execution_time_ms": 11.8,
                        "actual_energy_consumed_joules": 0.18,
                        "actual_carbon_emitted_gco2": 0.032,
                    },
                }
            ]
        }
    )

    id: str
    latency_class: str
    status: str
    cpu_requirement: float
    memory_requirement_gb: float
    estimated_execution_time_ms: float
    deadline_ms: float
    priority: int
    carbon_sensitivity: float
    aging_factor: float
    scheduler_ticks_waiting: int
    simulated_hour: int
    workload_profile_tag: Optional[str]
    assigned_node_id: Optional[str]
    actual_latency_ms: Optional[float]
    actual_execution_time_ms: Optional[float]
    actual_energy_consumed_joules: Optional[float]
    actual_carbon_emitted_gco2: Optional[float]
    queue_arrival_time: datetime
    created_at: datetime
    scheduled_at: Optional[datetime]
    started_at: Optional[datetime]
    completed_at: Optional[datetime]


class TaskListResponse(BaseModel):
    """Paginated task list from GET /tasks."""
    total: int
    tasks: List[TaskResponse]


# ---------------------------------------------------------------------------
# Node schemas
# ---------------------------------------------------------------------------

class NodeResponse(BaseModel):
    """Full node representation including static hardware profile."""
    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "examples": [
                {
                    "summary": "Low-carbon edge node (France nuclear grid)",
                    "value": {
                        "id": "edge-node-04",
                        "display_name": "Edge Node 04 — FR-RTE",
                        "node_type": "edge",
                        "region": "eu-west",
                        "cpu_capacity": 12.0,
                        "memory_capacity_gb": 32.0,
                        "max_queue_depth": 50,
                        "p_idle_watts": 45.0,
                        "p_max_watts": 150.0,
                        "wake_up_energy_joules": 300.0,
                        "base_latency_ms": 15.0,
                        "latency_jitter_ms": 1.5,
                        "bandwidth_gbps": 1.0,
                        "renewable_fraction_baseline": 0.75,
                        "grid_region_code": "FR-RTE",
                        "current_utilization": 0.42,
                        "current_queue_depth": 5,
                        "current_power_watts": 83.4,
                        "power_state": "active",
                        "is_available": True,
                        "row_version": 143,
                        "total_tasks_completed": 312,
                        "total_energy_consumed_kwh": 0.041,
                        "total_carbon_emitted_gco2": 3.5,
                    },
                }
            ]
        }
    )

    id: str
    display_name: str
    node_type: str
    region: str
    cpu_capacity: float
    memory_capacity_gb: float
    max_queue_depth: int
    p_idle_watts: float
    p_max_watts: float
    wake_up_energy_joules: float
    base_latency_ms: float
    latency_jitter_ms: float
    bandwidth_gbps: float
    renewable_fraction_baseline: float
    grid_region_code: str
    current_utilization: float
    current_queue_depth: int
    current_power_watts: float
    power_state: str
    is_available: bool
    row_version: int
    total_tasks_completed: int
    total_energy_consumed_kwh: float
    total_carbon_emitted_gco2: float
    last_updated_at: datetime
    created_at: datetime


class NodeStateResponse(BaseModel):
    """Lightweight node state for high-frequency polling and WebSocket broadcasts."""
    model_config = ConfigDict(from_attributes=True)

    id: str
    display_name: str
    node_type: str
    grid_region_code: str
    current_utilization: float
    current_queue_depth: int
    current_power_watts: float
    power_state: str
    is_available: bool
    row_version: int
    total_tasks_completed: int
    base_latency_ms: float
    renewable_fraction_baseline: float


# ---------------------------------------------------------------------------
# Metric schemas
# ---------------------------------------------------------------------------

class CarbonMetricResponse(BaseModel):
    """Carbon intensity time-series entry for a single node."""
    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "examples": [
                {
                    "summary": "FR-RTE (nuclear) low-CI reading",
                    "value": {
                        "id": 1042,
                        "node_id": "edge-node-04",
                        "marginal_ci_gco2_kwh": 85.3,
                        "average_ci_gco2_kwh": 88.1,
                        "renewable_fraction": 0.78,
                        "forecast_ci_1h": 82.0,
                        "sim_hour": 14,
                    },
                },
                {
                    "summary": "IN-GRID (coal) high-CI reading",
                    "value": {
                        "id": 1043,
                        "node_id": "cloud-node-ap-south",
                        "marginal_ci_gco2_kwh": 718.9,
                        "average_ci_gco2_kwh": 720.0,
                        "renewable_fraction": 0.12,
                        "forecast_ci_1h": 722.0,
                        "sim_hour": 14,
                    },
                },
            ]
        }
    )

    id: int
    node_id: str
    marginal_ci_gco2_kwh: float
    average_ci_gco2_kwh: float
    renewable_fraction: float
    forecast_ci_1h: float
    sim_hour: int
    sim_timestamp: datetime
    recorded_at: datetime


class EnergyMetricResponse(BaseModel):
    """Energy consumption time-series entry for a single node."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    node_id: str
    current_power_watts: float
    utilization_at_reading: float
    energy_delta_joules: float
    cumulative_energy_kwh: float
    is_wake_up_spike: bool
    sim_hour: int
    sim_timestamp: datetime
    recorded_at: datetime


class EnergyNodeSummary(BaseModel):
    """Per-node energy summary aggregated over all readings."""
    node_id: str
    display_name: str
    grid_region_code: str
    total_energy_kwh: float
    avg_power_watts: float
    wake_up_spikes: int
    reading_count: int


class EnergyMetricSummaryResponse(BaseModel):
    """Response from GET /metrics/energy."""
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "summary": "Mid-simulation energy summary",
                    "value": {
                        "total_energy_kwh": 0.284,
                        "sim_hour": 12,
                        "nodes": [
                            {
                                "node_id": "edge-node-01",
                                "display_name": "Edge Node 01 — Solar",
                                "grid_region_code": "EDGE-LOCAL-SOLAR",
                                "total_energy_kwh": 0.008,
                                "avg_power_watts": 6.2,
                                "wake_up_spikes": 0,
                                "reading_count": 360,
                            }
                        ],
                    },
                }
            ]
        }
    )

    nodes: List[EnergyNodeSummary]
    total_energy_kwh: float
    sim_hour: int


class SLASummaryResponse(BaseModel):
    """Aggregated SLA violation counts."""
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "summary": "Healthy simulation — low violation rate",
                    "value": {
                        "total_violations": 3,
                        "deadline_misses": 2,
                        "starvation_events": 1,
                        "node_overloads": 0,
                        "low_severity": 2,
                        "medium_severity": 1,
                        "high_severity": 0,
                        "violation_rate_pct": 0.8,
                        "sim_hour": 10,
                    },
                }
            ]
        }
    )

    total_violations: int
    deadline_misses: int
    starvation_events: int
    node_overloads: int
    low_severity: int
    medium_severity: int
    high_severity: int
    violation_rate_pct: float
    sim_hour: int


# ---------------------------------------------------------------------------
# Scheduling decision schemas
# ---------------------------------------------------------------------------

class SchedulingDecisionResponse(BaseModel):
    """One audit record from the scheduling_decisions table."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    task_id: Optional[str]
    node_id: Optional[str]
    scheduler_mode: str
    batch_size: int
    cost_total: float
    cost_carbon_component: float
    cost_latency_component: float
    cost_energy_component: float
    cost_congestion_component: float
    aging_factor_applied: float
    marginal_ci_at_decision: float
    node_utilization_at_decision: float
    node_queue_depth_at_decision: int
    node_row_version_at_decision: int
    sim_hour_at_decision: int
    pareto_rank: Optional[int]
    pareto_crowding_distance: Optional[float]
    decided_at: datetime


# ---------------------------------------------------------------------------
# Optimisation output schemas
# ---------------------------------------------------------------------------

class OptimizationOutputResponse(BaseModel):
    """One NSGA-II / greedy run record from optimization_outputs."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    run_id: str
    scheduler_mode: str
    optimizer_algorithm: str
    batch_size: int
    sim_hour: int
    n_generations_run: Optional[int]
    pareto_front_size: Optional[int]
    hypervolume: Optional[float]
    pareto_front_coordinates: Optional[Any]
    total_carbon_cost: float
    total_latency_cost: float
    total_energy_cost: float
    total_congestion_cost: float
    weighted_cost_sum: float
    fallback_reason: Optional[str]
    optimizer_wall_time_ms: float
    executed_at: datetime


# ---------------------------------------------------------------------------
# SLA Violation schemas
# ---------------------------------------------------------------------------

class SLAViolationResponse(BaseModel):
    """One SLA violation record."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    task_id: Optional[str]
    node_id: Optional[str]
    latency_class: Optional[str]
    violation_type: str
    severity: str
    deadline_ms: float
    overshoot_ms: Optional[float]
    overshoot_pct: Optional[float]
    sim_hour: int
    detected_at: datetime


# ---------------------------------------------------------------------------
# Simulation status schemas
# ---------------------------------------------------------------------------

class ClockSnapshot(BaseModel):
    """Current simulation clock state."""
    sim_hour: int
    sim_minute: int
    sim_elapsed_minutes: float
    is_daytime: bool
    is_renewable_peak: bool
    is_running: bool


class QueueSnapshot(BaseModel):
    """In-memory scheduler queue depth at last tick."""
    ready: int
    deferred: int
    total: int


class SimulationStatusResponse(BaseModel):
    """Response from GET /simulation/status."""
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "summary": "Running simulation at hour 10",
                    "value": {
                        "is_running": True,
                        "tick_count": 300,
                        "skipped_ticks": 2,
                        "total_assigned": 842,
                        "total_occ_conflicts": 7,
                        "carbon_buffer_size": 8,
                        "energy_buffer_size": 8,
                        "real_elapsed_seconds": 100.4,
                        "clock": {
                            "sim_hour": 10,
                            "sim_minute": 30,
                            "sim_elapsed_minutes": 630.0,
                            "is_daytime": True,
                            "is_renewable_peak": True,
                            "is_running": True,
                        },
                        "queue": {"ready": 12, "deferred": 3, "total": 15},
                    },
                }
            ]
        }
    )

    is_running: bool
    clock: ClockSnapshot
    queue: QueueSnapshot
    latest_carbon_intensity: Dict[str, float]
    real_elapsed_seconds: float
    tick_count: int
    skipped_ticks: int
    total_assigned: int
    total_occ_conflicts: int
    carbon_buffer_size: int
    energy_buffer_size: int


# ---------------------------------------------------------------------------
# Scheduler runtime metrics schemas  (new in Installment 5 improvements)
# ---------------------------------------------------------------------------

class SchedulerRuntimeMetricsResponse(BaseModel):
    """
    Aggregate scheduler runtime performance metrics.
    Sourced from optimization_outputs table + in-memory tick counters.
    """
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "summary": "Healthy NSGA-II dominated run",
                    "value": {
                        "total_optimizer_runs": 450,
                        "nsga2_runs": 380,
                        "greedy_runs": 45,
                        "greedy_overload_runs": 20,
                        "emergency_runs": 5,
                        "timeout_count": 3,
                        "fallback_count": 70,
                        "snapshot_revalidation_failures": 8,
                        "avg_wall_time_ms": 124.3,
                        "max_wall_time_ms": 498.1,
                        "min_wall_time_ms": 11.2,
                        "p95_wall_time_ms": 380.5,
                        "avg_hypervolume": 0.7812,
                        "latest_hypervolume": 0.8031,
                        "avg_pareto_front_size": 12.4,
                        "tick_count": 450,
                        "skipped_ticks": 5,
                        "total_assigned": 3200,
                        "total_occ_conflicts": 31,
                        "sim_hour": 14,
                    },
                }
            ]
        }
    )

    # Run counts by mode
    total_optimizer_runs: int
    nsga2_runs: int
    greedy_runs: int
    greedy_overload_runs: int
    emergency_runs: int

    # Failure/degradation counts
    timeout_count: int = Field(
        description="NSGA-II runs that exceeded max_scheduler_runtime_ms and fell back to emergency"
    )
    fallback_count: int = Field(
        description="Total runs where NSGA-II was bypassed for any reason (fallback_reason IS NOT NULL)"
    )
    snapshot_revalidation_failures: int = Field(
        description="Runs where the node snapshot was stale after NSGA-II and greedy was used"
    )

    # Wall time percentiles (milliseconds)
    avg_wall_time_ms: float
    max_wall_time_ms: float
    min_wall_time_ms: float
    p95_wall_time_ms: float

    # Hypervolume (NSGA-II runs only — None if no NSGA-II runs yet)
    avg_hypervolume: Optional[float]
    latest_hypervolume: Optional[float]
    latest_hypervolume_at: Optional[datetime]
    avg_pareto_front_size: Optional[float]

    # In-memory tick counters (reset on restart)
    tick_count: int
    skipped_ticks: int
    total_assigned: int
    total_occ_conflicts: int
    sim_hour: int


class HypervolumePoint(BaseModel):
    """Single NSGA-II run data point for trend charts."""
    run_id: str
    sim_hour: int
    hypervolume: float
    pareto_front_size: int
    wall_time_ms: float
    executed_at: datetime


class HypervolumeTrendResponse(BaseModel):
    """Hypervolume trend over the last N NSGA-II runs."""
    points: List[HypervolumePoint]
    count: int
    avg_hypervolume: float
    trend: str = Field(
        description="'improving' | 'stable' | 'degrading' — based on first-10 vs last-10 average"
    )


class SchedulerTickStatsResponse(BaseModel):
    """Live in-memory tick counters from SchedulerTickLoop (reset on restart)."""
    tick_count: int
    skipped_ticks: int
    total_assigned: int
    total_occ_conflicts: int
    queue_ready: int
    queue_deferred: int
    queue_total_enqueued: int
    queue_total_deferred: int
    queue_total_released: int
    queue_total_force_released: int
    sim_hour: int
    is_running: bool


# ---------------------------------------------------------------------------
# WebSocket broadcast schema
# ---------------------------------------------------------------------------

class NodeBroadcastItem(BaseModel):
    """Minimal node state included in every WebSocket broadcast."""
    node_id: str
    display_name: str
    node_type: str
    utilization: float
    marginal_ci: float
    power_watts: float
    power_state: str
    is_available: bool
    queue_depth: int


class RecentDecisionItem(BaseModel):
    """Trimmed decision record for real-time WebSocket feed."""
    task_id: Optional[str]
    node_id: Optional[str]
    scheduler_mode: str
    cost_total: float
    marginal_ci_at_decision: float
    sim_hour_at_decision: int
    decided_at: datetime


class WebSocketMessage(BaseModel):
    """Payload broadcast over /ws/live every 2 real seconds."""
    type: str = "state_update"
    timestamp: datetime
    clock: ClockSnapshot
    nodes: List[NodeBroadcastItem]
    queue: QueueSnapshot
    recent_decisions: List[RecentDecisionItem]
    sla_violations_last_hour: int
    hypervolume_latest: Optional[float]
    emergency_active: bool
    scheduler_mode_counts: Dict[str, int]
