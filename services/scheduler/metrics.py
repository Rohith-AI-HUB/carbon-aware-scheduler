"""
services/scheduler/metrics.py

Prometheus metrics for the Carbon-Aware Scheduler.

Exposed at GET /metrics in Prometheus text format.
All metrics use the prefix `cas_` (Carbon-Aware Scheduler).

Metric catalogue:
  cas_tasks_total{status, latency_class}   — Counter
  cas_carbon_gco2_total                    — Counter
  cas_energy_kwh_total                     — Counter
  cas_sla_violations_total{type, severity} — Counter
  cas_occ_conflicts_total                  — Counter
  cas_scheduler_ticks_total                — Counter
  cas_scheduler_ticks_skipped_total        — Counter
  cas_queue_depth{queue_type}              — Gauge (ready / deferred)
  cas_node_utilization{node_id}            — Gauge
  cas_node_available{node_id}              — Gauge (1 = available, 0 = not)
  cas_nsga2_hypervolume                    — Gauge
  cas_optimizer_wall_seconds{mode}         — Histogram
  cas_tick_wall_seconds                    — Histogram
  cas_sim_hour                             — Gauge
  cas_http_requests_total{method,path,code}— Counter (request counting)
  cas_http_request_duration_seconds{…}     — Histogram (latency)

Usage:
    from services.scheduler.metrics import (
        REGISTRY, record_task_completed, record_scheduling_decision, ...
    )
    # Expose at /metrics:
    from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
"""

from __future__ import annotations

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
    CONTENT_TYPE_LATEST,
)

# ---------------------------------------------------------------------------
# Registry — isolated from default so we don't expose process metrics
# unless explicitly added.  Use `REGISTRY` everywhere.
# ---------------------------------------------------------------------------
REGISTRY = CollectorRegistry(auto_describe=True)

# ---------------------------------------------------------------------------
# Task lifecycle
# ---------------------------------------------------------------------------
tasks_total = Counter(
    "cas_tasks_total",
    "Total tasks processed, labelled by terminal status and latency class.",
    ["status", "latency_class"],
    registry=REGISTRY,
)

carbon_total = Counter(
    "cas_carbon_gco2_total",
    "Cumulative carbon emissions from all completed tasks (gCO₂).",
    registry=REGISTRY,
)

energy_total = Counter(
    "cas_energy_kwh_total",
    "Cumulative energy consumed by all nodes (kWh).",
    registry=REGISTRY,
)

# ---------------------------------------------------------------------------
# SLA
# ---------------------------------------------------------------------------
sla_violations_total = Counter(
    "cas_sla_violations_total",
    "SLA violations recorded by type and severity.",
    ["violation_type", "severity"],
    registry=REGISTRY,
)

# ---------------------------------------------------------------------------
# Scheduler internals
# ---------------------------------------------------------------------------
occ_conflicts_total = Counter(
    "cas_occ_conflicts_total",
    "Optimistic concurrency control conflicts (node row_version mismatch).",
    registry=REGISTRY,
)

scheduler_ticks_total = Counter(
    "cas_scheduler_ticks_total",
    "Total scheduler tick cycles completed.",
    registry=REGISTRY,
)

scheduler_ticks_skipped_total = Counter(
    "cas_scheduler_ticks_skipped_total",
    "Scheduler tick cycles skipped due to lock contention or empty queue.",
    registry=REGISTRY,
)

optimizer_wall_seconds = Histogram(
    "cas_optimizer_wall_seconds",
    "Optimizer wall-clock time per scheduling run (seconds).",
    ["mode"],                        # nsga2 | greedy | greedy_overload | emergency
    buckets=[0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0],
    registry=REGISTRY,
)

tick_wall_seconds = Histogram(
    "cas_tick_wall_seconds",
    "End-to-end scheduler tick duration (seconds), including DB writes.",
    buckets=[0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0],
    registry=REGISTRY,
)

# ---------------------------------------------------------------------------
# Queue
# ---------------------------------------------------------------------------
queue_depth = Gauge(
    "cas_queue_depth",
    "Current scheduler queue depth.",
    ["queue_type"],                  # ready | deferred
    registry=REGISTRY,
)

# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------
node_utilization = Gauge(
    "cas_node_utilization",
    "Current CPU utilisation fraction (0–1) for each node.",
    ["node_id", "node_type"],
    registry=REGISTRY,
)

node_available = Gauge(
    "cas_node_available",
    "1 if the node is available and schedulable; 0 otherwise.",
    ["node_id"],
    registry=REGISTRY,
)

# ---------------------------------------------------------------------------
# NSGA-II quality
# ---------------------------------------------------------------------------
nsga2_hypervolume = Gauge(
    "cas_nsga2_hypervolume",
    "Latest NSGA-II hypervolume indicator (higher = richer Pareto front).",
    registry=REGISTRY,
)

# ---------------------------------------------------------------------------
# Simulation clock
# ---------------------------------------------------------------------------
sim_hour = Gauge(
    "cas_sim_hour",
    "Current simulated hour (0–23).",
    registry=REGISTRY,
)

# ---------------------------------------------------------------------------
# HTTP layer
# ---------------------------------------------------------------------------
http_requests_total = Counter(
    "cas_http_requests_total",
    "Total HTTP requests handled.",
    ["method", "path", "status_code"],
    registry=REGISTRY,
)

http_request_duration_seconds = Histogram(
    "cas_http_request_duration_seconds",
    "HTTP request latency (seconds).",
    ["method", "path"],
    buckets=[0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5],
    registry=REGISTRY,
)

# ---------------------------------------------------------------------------
# Convenience updaters
# (called from SchedulerTickLoop hooks via app.state in WebSocket broadcaster)
# ---------------------------------------------------------------------------

def update_node_gauges(nodes: list) -> None:
    """
    Refresh node_utilization and node_available from a list of NodeBroadcastItem
    or similar objects with .node_id, .node_type, .utilization, .is_available attrs.
    """
    for n in nodes:
        node_utilization.labels(
            node_id=n.node_id,
            node_type=getattr(n, "node_type", "unknown"),
        ).set(n.utilization)
        node_available.labels(node_id=n.node_id).set(1 if n.is_available else 0)


def update_queue_gauges(ready: int, deferred: int) -> None:
    queue_depth.labels(queue_type="ready").set(ready)
    queue_depth.labels(queue_type="deferred").set(deferred)


def record_tick(wall_s: float, skipped: bool = False) -> None:
    scheduler_ticks_total.inc()
    if skipped:
        scheduler_ticks_skipped_total.inc()
    else:
        tick_wall_seconds.observe(wall_s)


def record_optimizer_run(mode: str, wall_s: float) -> None:
    optimizer_wall_seconds.labels(mode=mode).observe(wall_s)


def record_task_done(status: str, latency_class: str,
                     carbon_gco2: float = 0.0) -> None:
    tasks_total.labels(status=status, latency_class=latency_class).inc()
    if carbon_gco2 > 0:
        carbon_total.inc(carbon_gco2)


def get_metrics_output() -> tuple[bytes, str]:
    """Return (body_bytes, content_type) for the /metrics endpoint."""
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST
