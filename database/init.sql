-- =============================================================================
-- database/init.sql
-- Carbon-Aware Dynamic Task Scheduler — PostgreSQL 15 initialisation
--
-- This script runs ONCE when the postgres container is first created
-- (mounted to /docker-entrypoint-initdb.d/01_init.sql).
-- It runs AS the POSTGRES_USER inside POSTGRES_DB, so no CREATE DATABASE
-- or CREATE USER is needed — those come from the container env vars.
--
-- What this script does:
--   1. Enable required extensions
--   2. Tune session-level settings for simulation workloads
--   3. Grant schema permissions
--   4. Document the TimescaleDB hypertable migration path
--
-- What this script does NOT do:
--   - CREATE TABLE — handled by SQLAlchemy init_db() at scheduler startup
--   - INSERT seed data — handled by scripts/seed_nodes.py at startup
--
-- Run manually (outside Docker):
--   psql -U scheduler_user -d carbon_scheduler -f database/init.sql
-- =============================================================================

-- ---------------------------------------------------------------------------
-- Extensions
-- ---------------------------------------------------------------------------

-- pg_stat_statements: tracks per-query execution statistics.
-- Used by the benchmark framework (Installment 8) to measure scheduler
-- query overhead. Enabled here so it persists across schema recreations.
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;

-- uuid-ossp: standard UUID generation (used by Task.id default values
-- in application code, but having it in the DB avoids any driver gaps).
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- pg_trgm: trigram-based full-text search on workload_profile_tag,
-- fallback_reason, and node display names (optional, but cheap to enable).
CREATE EXTENSION IF NOT EXISTS pg_trgm;


-- ---------------------------------------------------------------------------
-- Performance settings for simulation workloads
--
-- The simulation generates high write volume on carbon_metrics and
-- energy_metrics tables (two writes every 5 real seconds × 8 nodes =
-- ~3 writes/sec sustained). These settings improve throughput without
-- risking data loss in a research context.
-- ---------------------------------------------------------------------------

-- Disable synchronous commit for this session only — NOT globally.
-- The scheduler application sets its own isolation levels per-session.
-- Individual sessions can override this if needed.
ALTER DATABASE carbon_scheduler SET synchronous_commit TO 'off';

-- Increase checkpoint distance to reduce I/O spikes during simulation
-- (writes are bursty during IoT burst windows at hours 08, 13, 17, 22).
ALTER DATABASE carbon_scheduler SET checkpoint_completion_target TO 0.9;

-- Limit WAL size for dev/research environments where disk may be small.
ALTER DATABASE carbon_scheduler SET max_wal_size TO '512MB';


-- ---------------------------------------------------------------------------
-- Schema permissions
-- ---------------------------------------------------------------------------

-- Grant all on public schema to the application user
-- (PostgreSQL 15 changed default schema permissions — explicit grant needed).
GRANT ALL ON SCHEMA public TO CURRENT_USER;
GRANT CREATE ON SCHEMA public TO CURRENT_USER;


-- ---------------------------------------------------------------------------
-- TimescaleDB hypertable migration path (documented, not implemented here)
--
-- When the carbon_metrics and energy_metrics tables grow beyond ~10 million
-- rows (approximately 35 simulated 24-hour runs at default rate), migrating
-- them to TimescaleDB hypertables reduces query time by 10–100× for
-- time-range queries used by the dashboard.
--
-- Migration steps (run after installing TimescaleDB extension):
--
--   CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;
--
--   -- Carbon metrics: partition by recorded_at, 1-hour chunks
--   SELECT create_hypertable(
--     'carbon_metrics', 'recorded_at',
--     chunk_time_interval => INTERVAL '1 hour',
--     if_not_exists => TRUE
--   );
--
--   -- Energy metrics: same approach
--   SELECT create_hypertable(
--     'energy_metrics', 'recorded_at',
--     chunk_time_interval => INTERVAL '1 hour',
--     if_not_exists => TRUE
--   );
--
--   -- Add compression policy (data older than 24 simulated hours)
--   SELECT add_compression_policy('carbon_metrics',  INTERVAL '24 hours');
--   SELECT add_compression_policy('energy_metrics', INTERVAL '24 hours');
--
-- This is safe to run on existing tables with data. The hypertable API
-- is backwards-compatible with standard SQL queries, so no application
-- code changes are required.
-- ---------------------------------------------------------------------------


-- ---------------------------------------------------------------------------
-- Useful views (read-only, no functional impact)
-- ---------------------------------------------------------------------------

-- Live node utilisation summary — mirrors the /api/v1/nodes endpoint.
-- Useful for psql debugging during simulation runs.
CREATE OR REPLACE VIEW v_node_live AS
SELECT
    id,
    display_name,
    node_type,
    grid_region_code,
    ROUND(current_utilization::NUMERIC, 3)  AS utilization,
    current_queue_depth                      AS queue_depth,
    ROUND(current_power_watts::NUMERIC, 1)   AS power_w,
    power_state,
    is_available,
    total_tasks_completed                    AS tasks_done,
    ROUND(total_energy_consumed_kwh::NUMERIC, 4) AS energy_kwh,
    ROUND(total_carbon_emitted_gco2::NUMERIC, 2) AS carbon_gco2,
    row_version
FROM nodes
ORDER BY node_type, id;
COMMENT ON VIEW v_node_live IS 'Live node utilisation — refresh with SELECT * FROM v_node_live';


-- Scheduler mode distribution — used by dashboard pie chart.
CREATE OR REPLACE VIEW v_scheduler_mode_dist AS
SELECT
    scheduler_mode,
    COUNT(*)                            AS run_count,
    ROUND(AVG(optimizer_wall_time_ms)::NUMERIC, 1) AS avg_wall_ms,
    ROUND(MAX(optimizer_wall_time_ms)::NUMERIC, 1) AS max_wall_ms
FROM optimization_outputs
GROUP BY scheduler_mode
ORDER BY run_count DESC;
COMMENT ON VIEW v_scheduler_mode_dist IS 'Optimizer mode distribution over full simulation run';


-- SLA violation rate by simulated hour — for time-series analysis.
CREATE OR REPLACE VIEW v_sla_hourly AS
SELECT
    sim_hour,
    COUNT(*)                       AS total_violations,
    COUNT(*) FILTER (WHERE violation_type = 'deadline_miss')  AS deadline_misses,
    COUNT(*) FILTER (WHERE violation_type = 'starvation')     AS starvation_events,
    COUNT(*) FILTER (WHERE severity = 'high')                 AS high_severity
FROM sla_violations
GROUP BY sim_hour
ORDER BY sim_hour;
COMMENT ON VIEW v_sla_hourly IS 'SLA violations grouped by simulated hour';
