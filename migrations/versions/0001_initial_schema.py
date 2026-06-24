"""Initial schema — all 8 tables

Revision ID: 0001
Revises:
Create Date: 2025-01-01 00:00:00.000000 UTC

Creates the complete Carbon-Aware Scheduler schema:
  - nodes
  - tasks
  - carbon_metrics
  - energy_metrics
  - scheduling_decisions
  - sla_violations
  - congestion_events
  - optimization_outputs

All enum columns use VARCHAR — SQLAlchemy handles the Python↔DB
conversion transparently without requiring PostgreSQL CREATE TYPE.
This matches how the ORM models are defined (str-backed Python Enum).

Downgrade: drops all tables in dependency order.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision:      str             = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on:    Union[str, Sequence[str], None]  = None


def upgrade() -> None:

    # ── nodes ──────────────────────────────────────────────────────────────
    op.create_table(
        "nodes",
        sa.Column("id",                          sa.String(64),  primary_key=True),
        sa.Column("display_name",                sa.String(128), nullable=False),
        sa.Column("node_type",                   sa.String(5),   nullable=False),
        sa.Column("region",                      sa.String(64),  nullable=False),
        sa.Column("cpu_capacity",                sa.Float(),     nullable=False),
        sa.Column("memory_capacity_gb",          sa.Float(),     nullable=False),
        sa.Column("max_queue_depth",             sa.Integer(),   nullable=False),
        sa.Column("p_idle_watts",                sa.Float(),     nullable=False),
        sa.Column("p_max_watts",                 sa.Float(),     nullable=False),
        sa.Column("wake_up_energy_joules",       sa.Float(),     nullable=False),
        sa.Column("base_latency_ms",             sa.Float(),     nullable=False),
        sa.Column("latency_jitter_ms",           sa.Float(),     nullable=False),
        sa.Column("bandwidth_gbps",              sa.Float(),     nullable=False),
        sa.Column("renewable_fraction_baseline", sa.Float(),     nullable=False),
        sa.Column("grid_region_code",            sa.String(32),  nullable=False),
        sa.Column("current_utilization",         sa.Float(),     nullable=False, server_default="0"),
        sa.Column("current_queue_depth",         sa.Integer(),   nullable=False, server_default="0"),
        sa.Column("current_power_watts",         sa.Float(),     nullable=False, server_default="0"),
        sa.Column("power_state",                 sa.String(8),   nullable=False, server_default="active"),
        sa.Column("is_available",                sa.Boolean(),   nullable=False, server_default="true"),
        sa.Column("idle_ticks_count",            sa.Integer(),   nullable=False, server_default="0"),
        sa.Column("idle_sleep_threshold_ticks",  sa.Integer(),   nullable=False, server_default="20"),
        sa.Column("row_version",                 sa.Integer(),   nullable=False, server_default="0"),
        sa.Column("total_tasks_completed",       sa.Integer(),   nullable=False, server_default="0"),
        sa.Column("total_energy_consumed_kwh",   sa.Float(),     nullable=False, server_default="0"),
        sa.Column("total_carbon_emitted_gco2",   sa.Float(),     nullable=False, server_default="0"),
        sa.Column("created_at",                  sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_updated_at",             sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_nodes_type_available", "nodes", ["node_type", "is_available"])
    op.create_index("ix_nodes_power_state_type", "nodes", ["power_state", "node_type"])
    op.create_index("ix_nodes_grid_region_code", "nodes", ["grid_region_code"])

    # ── tasks ──────────────────────────────────────────────────────────────
    op.create_table(
        "tasks",
        sa.Column("id",                          sa.String(64),  primary_key=True),
        sa.Column("latency_class",               sa.String(8),   nullable=False),
        sa.Column("status",                      sa.String(16),  nullable=False),
        sa.Column("cpu_requirement",             sa.Float(),     nullable=False),
        sa.Column("memory_requirement_gb",       sa.Float(),     nullable=False),
        sa.Column("estimated_execution_time_ms", sa.Float(),     nullable=False),
        sa.Column("deadline_ms",                 sa.Float(),     nullable=False),
        sa.Column("priority",                    sa.Integer(),   nullable=False),
        sa.Column("carbon_sensitivity",          sa.Float(),     nullable=False),
        sa.Column("aging_factor",                sa.Float(),     nullable=False, server_default="0"),
        sa.Column("scheduler_ticks_waiting",     sa.Integer(),   nullable=False, server_default="0"),
        sa.Column("simulated_hour",              sa.Integer(),   nullable=False),
        sa.Column("workload_profile_tag",        sa.String(64),  nullable=True),
        sa.Column("assigned_node_id",            sa.String(64),  sa.ForeignKey("nodes.id", ondelete="SET NULL"), nullable=True),
        sa.Column("actual_latency_ms",           sa.Float(),     nullable=True),
        sa.Column("actual_execution_time_ms",    sa.Float(),     nullable=True),
        sa.Column("actual_energy_consumed_joules", sa.Float(),   nullable=True),
        sa.Column("actual_carbon_emitted_gco2",  sa.Float(),     nullable=True),
        sa.Column("queue_arrival_time",          sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at",                  sa.DateTime(timezone=True), nullable=False),
        sa.Column("scheduled_at",                sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at",                  sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at",                sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_tasks_status_class_priority", "tasks",
                    ["status", "latency_class", "priority"])
    op.create_index("ix_tasks_status_sim_hour", "tasks", ["status", "simulated_hour"])
    op.create_index("ix_tasks_latency_class", "tasks", ["latency_class"])
    op.create_index("ix_tasks_status", "tasks", ["status"])
    op.create_index("ix_tasks_assigned_node_id", "tasks", ["assigned_node_id"])

    # ── optimization_outputs ───────────────────────────────────────────────
    op.create_table(
        "optimization_outputs",
        sa.Column("id",                    sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("run_id",                sa.String(64),  nullable=False),
        sa.Column("scheduler_mode",        sa.String(32),  nullable=False),
        sa.Column("optimizer_algorithm",   sa.String(64),  nullable=False),
        sa.Column("batch_size",            sa.Integer(),   nullable=False),
        sa.Column("sim_hour",              sa.Integer(),   nullable=False),
        sa.Column("n_generations_run",     sa.Integer(),   nullable=True),
        sa.Column("convergence_generation",sa.Integer(),   nullable=True),
        sa.Column("pareto_front_size",     sa.Integer(),   nullable=True),
        sa.Column("hypervolume",           sa.Float(),     nullable=True),
        sa.Column("pareto_front_coordinates", sa.JSON(),   nullable=True),
        sa.Column("total_carbon_cost",     sa.Float(),     nullable=False),
        sa.Column("total_latency_cost",    sa.Float(),     nullable=False),
        sa.Column("total_energy_cost",     sa.Float(),     nullable=False),
        sa.Column("total_congestion_cost", sa.Float(),     nullable=False),
        sa.Column("weighted_cost_sum",     sa.Float(),     nullable=False),
        sa.Column("fallback_reason",       sa.Text(),      nullable=True),
        sa.Column("optimizer_wall_time_ms",sa.Float(),     nullable=False),
        sa.Column("executed_at",           sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_opt_outputs_sim_hour", "optimization_outputs", ["sim_hour"])
    op.create_index("ix_opt_outputs_mode",     "optimization_outputs", ["scheduler_mode"])
    op.create_index("uq_optimization_outputs_run_id", "optimization_outputs", ["run_id"], unique=True)

    # ── carbon_metrics ─────────────────────────────────────────────────────
    op.create_table(
        "carbon_metrics",
        sa.Column("id",                    sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("node_id",               sa.String(64), sa.ForeignKey("nodes.id", ondelete="SET NULL"), nullable=True),
        sa.Column("marginal_ci_gco2_kwh",  sa.Float(),   nullable=False),
        sa.Column("average_ci_gco2_kwh",   sa.Float(),   nullable=False),
        sa.Column("renewable_fraction",    sa.Float(),   nullable=False),
        sa.Column("forecast_ci_1h",        sa.Float(),   nullable=False),
        sa.Column("sim_timestamp",         sa.DateTime(timezone=True), nullable=False),
        sa.Column("sim_hour",              sa.Integer(), nullable=False),
        sa.Column("recorded_at",           sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_carbon_metrics_node_simts", "carbon_metrics", ["node_id", "sim_timestamp"])
    op.create_index("ix_carbon_metrics_hour", "carbon_metrics", ["sim_hour"])

    # ── energy_metrics ─────────────────────────────────────────────────────
    op.create_table(
        "energy_metrics",
        sa.Column("id",                     sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("node_id",                sa.String(64), sa.ForeignKey("nodes.id", ondelete="SET NULL"), nullable=True),
        sa.Column("current_power_watts",    sa.Float(),   nullable=False),
        sa.Column("utilization_at_reading", sa.Float(),   nullable=False),
        sa.Column("energy_delta_joules",    sa.Float(),   nullable=False),
        sa.Column("cumulative_energy_kwh",  sa.Float(),   nullable=False),
        sa.Column("is_wake_up_spike",       sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("sim_timestamp",          sa.DateTime(timezone=True), nullable=False),
        sa.Column("sim_hour",               sa.Integer(), nullable=False),
        sa.Column("recorded_at",            sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_energy_metrics_node_simts", "energy_metrics", ["node_id", "sim_timestamp"])
    op.create_index("ix_energy_metrics_hour", "energy_metrics", ["sim_hour"])

    # ── scheduling_decisions ───────────────────────────────────────────────
    op.create_table(
        "scheduling_decisions",
        sa.Column("id",                          sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("task_id",                     sa.String(64), sa.ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True),
        sa.Column("node_id",                     sa.String(64), sa.ForeignKey("nodes.id", ondelete="SET NULL"), nullable=True),
        sa.Column("scheduler_mode",              sa.String(32), nullable=False),
        sa.Column("batch_size",                  sa.Integer(),  nullable=False),
        sa.Column("cost_total",                  sa.Float(),    nullable=False),
        sa.Column("cost_carbon_component",       sa.Float(),    nullable=False),
        sa.Column("cost_latency_component",      sa.Float(),    nullable=False),
        sa.Column("cost_energy_component",       sa.Float(),    nullable=False),
        sa.Column("cost_congestion_component",   sa.Float(),    nullable=False),
        sa.Column("aging_factor_applied",        sa.Float(),    nullable=False),
        sa.Column("marginal_ci_at_decision",     sa.Float(),    nullable=False),
        sa.Column("node_utilization_at_decision",sa.Float(),    nullable=False),
        sa.Column("node_queue_depth_at_decision",sa.Integer(),  nullable=False),
        sa.Column("node_row_version_at_decision",sa.Integer(),  nullable=False),
        sa.Column("sim_hour_at_decision",        sa.Integer(),  nullable=False),
        sa.Column("pareto_rank",                 sa.Integer(),  nullable=True),
        sa.Column("pareto_crowding_distance",    sa.Float(),    nullable=True),
        sa.Column("decided_at",                  sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "uix_scheduling_decisions_task_id_nonnull",
        "scheduling_decisions",
        ["task_id"],
        unique=True,
        postgresql_where=sa.text("task_id IS NOT NULL"),
    )
    op.create_index("ix_scheduling_decisions_task_id", "scheduling_decisions", ["task_id"])
    op.create_index("ix_scheduling_decisions_node_id", "scheduling_decisions", ["node_id"])
    op.create_index("ix_sched_decisions_node_hour", "scheduling_decisions",
                    ["node_id", "sim_hour_at_decision"])

    # ── sla_violations ─────────────────────────────────────────────────────
    op.create_table(
        "sla_violations",
        sa.Column("id",             sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("task_id",        sa.String(64), sa.ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True),
        sa.Column("node_id",        sa.String(64), sa.ForeignKey("nodes.id", ondelete="SET NULL"), nullable=True),
        sa.Column("latency_class",  sa.String(8),  nullable=True),
        sa.Column("violation_type", sa.String(32), nullable=False),
        sa.Column("severity",       sa.String(8),  nullable=False),
        sa.Column("deadline_ms",    sa.Float(),    nullable=False),
        sa.Column("actual_latency_ms", sa.Float(), nullable=True),
        sa.Column("overshoot_ms",   sa.Float(),    nullable=True),
        sa.Column("overshoot_pct",  sa.Float(),    nullable=True),
        sa.Column("sim_hour",       sa.Integer(),  nullable=False),
        sa.Column("detected_at",    sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_sla_violations_sim_hour", "sla_violations", ["sim_hour"])
    op.create_index("ix_sla_violations_type_hour", "sla_violations", ["violation_type", "sim_hour"])
    op.create_index("ix_sla_violations_severity", "sla_violations", ["severity"])
    op.create_index("ix_sla_violations_task_id", "sla_violations", ["task_id"])

    # ── congestion_events ──────────────────────────────────────────────────
    op.create_table(
        "congestion_events",
        sa.Column("id",                       sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("node_id",                  sa.String(64), sa.ForeignKey("nodes.id", ondelete="SET NULL"), nullable=True),
        sa.Column("event_type",               sa.String(32), nullable=False),
        sa.Column("queue_depth_at_event",     sa.Integer(),  nullable=False),
        sa.Column("utilization_at_event",     sa.Float(),    nullable=False),
        sa.Column("tasks_rerouted",           sa.Integer(),  nullable=False, server_default="0"),
        sa.Column("congestion_penalty_applied", sa.Float(),  nullable=False, server_default="0"),
        sa.Column("sim_hour",                 sa.Integer(),  nullable=False),
        sa.Column("detected_at",              sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_congestion_events_node_id", "congestion_events", ["node_id"])
    op.create_index("ix_congestion_events_node_hour", "congestion_events", ["node_id", "sim_hour"])


def downgrade() -> None:
    # Drop in reverse FK-dependency order
    op.drop_table("congestion_events")
    op.drop_table("sla_violations")
    op.drop_table("scheduling_decisions")
    op.drop_table("energy_metrics")
    op.drop_table("carbon_metrics")
    op.drop_table("optimization_outputs")
    op.drop_table("tasks")
    op.drop_table("nodes")
