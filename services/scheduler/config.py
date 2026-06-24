"""
Central configuration module using Pydantic Settings.
All environment variables are typed and validated at startup.

Changelog vs Installment 2:
  - Added ConcurrencyConfig for tick ownership and isolation rules
  - Added TimeSeriesConfig for write-batching (Category C roadmap)
  - aging_increment_per_tick / max_aging_factor moved here from inline defaults
  - Scheduler weight sum validation added
"""

from __future__ import annotations
from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Literal


# ---------------------------------------------------------------------------
# Sub-configs
# ---------------------------------------------------------------------------

class SchedulerWeights(BaseSettings):
    """
    Multi-objective cost function weights.
    Validated to sum to 1.0 ± 0.001 tolerance (float precision).
    """
    w_carbon: float = Field(default=0.35, validation_alias=AliasChoices("W_CARBON", "w_carbon"))
    w_latency: float = Field(default=0.30, validation_alias=AliasChoices("W_LATENCY", "w_latency"))
    w_energy: float = Field(default=0.20, validation_alias=AliasChoices("W_ENERGY", "w_energy"))
    w_congestion: float = Field(default=0.15, validation_alias=AliasChoices("W_CONGESTION", "w_congestion"))

    @model_validator(mode="after")
    def weights_sum_to_one(self) -> "SchedulerWeights":
        total = self.w_carbon + self.w_latency + self.w_energy + self.w_congestion
        if abs(total - 1.0) > 0.001:
            raise ValueError(
                f"Scheduler weights must sum to 1.0, got {total:.4f}. "
                f"Adjust W_CARBON / W_LATENCY / W_ENERGY / W_CONGESTION in .env"
            )
        return self

    model_config = SettingsConfigDict(
        env_prefix="W_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


class NSGA2Config(BaseSettings):
    population_size: int = Field(default=50)
    n_generations: int = Field(default=30)
    crossover_prob: float = Field(default=0.9)
    crossover_eta: float = Field(default=15.0)
    mutation_eta: float = Field(default=20.0)
    # Adaptive fallback threshold (MVP Adjustment #3)
    nsga2_task_threshold: int = Field(
        default=50,
        validation_alias=AliasChoices("NSGA2_TASK_THRESHOLD", "nsga2_task_threshold"),
        description="Pending tasks above this → forced greedy_overload mode"
    )
    min_batch_for_nsga2: int = Field(
        default=8,
        description="Batch below this → greedy (NSGA-II overhead not justified)"
    )

    model_config = SettingsConfigDict(
        env_prefix="NSGA2_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


class SimulationConfig(BaseSettings):
    """
    Controls the 24-hour simulation clock.
    1 simulated hour = sim_seconds_per_hour real seconds.
    Default 10s/hour → full 24h sim runs in 240 real seconds (4 min).
    """
    sim_seconds_per_hour: float = Field(
        default=10.0,
        validation_alias=AliasChoices("SIM_SECONDS_PER_HOUR", "sim_seconds_per_hour"),
    )
    total_sim_hours: int = Field(default=24)
    # Scheduler tick: how often the batch scheduler fires (real seconds)
    scheduler_tick_seconds: float = Field(default=2.0)
    # Carbon update: every N simulated minutes
    carbon_update_interval_sim_minutes: int = Field(default=5)
    # Task arrival: Poisson process mean per simulated hour
    task_arrival_rate_per_sim_hour: int = Field(default=120)
    # Fraction of tasks that are Class A (rest are Class B)
    class_a_fraction: float = Field(default=0.35)

    @property
    def real_seconds_per_sim_minute(self) -> float:
        return self.sim_seconds_per_hour / 60.0

    @property
    def carbon_update_real_seconds(self) -> float:
        """Real seconds between carbon intensity updates."""
        return self.carbon_update_interval_sim_minutes * self.real_seconds_per_sim_minute

    model_config = SettingsConfigDict(
        env_prefix="SIM_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


class ConcurrencyConfig(BaseSettings):
    """
    Concurrency rules for the simulation engine.

    TICK OWNERSHIP MODEL (addressing Category B):
    ─────────────────────────────────────────────
    The scheduler loop is owned by a SINGLE asyncio.Task spawned
    in the FastAPI lifespan context. It is the only writer to the
    scheduling_decisions and task.status fields.

    All other coroutines (carbon updater, node state updater,
    task generator) are READERS of node state and WRITERS to
    their own non-overlapping tables (carbon_metrics, energy_metrics).

    ISOLATION STRATEGY:
    ───────────────────
    We use optimistic locking via a `row_version` integer on the
    Node model. Before the scheduler writes an assignment, it
    re-reads the node row and checks row_version matches what it
    read during cost evaluation. If mismatch → retry once, then
    log a contention event and skip that node.

    For PostgreSQL-level protection, the scheduler tick uses
    REPEATABLE READ isolation (not SERIALIZABLE, which would
    cause excessive rollbacks under simulation write load).

    asyncio-level protection:
    ─────────────────────────
    A single asyncio.Lock (scheduler_tick_lock) ensures only one
    scheduler batch runs at a time. The tick is non-reentrant.
    If a tick is still running when the next one fires, the new
    tick is skipped and logged as "tick_skipped_busy".
    """
    # Optimistic lock retry count before skipping a node
    optimistic_lock_retries: int = Field(default=1)
    # Max real-seconds a scheduler tick may run before it is
    # considered stalled and force-cancelled
    tick_timeout_seconds: float = Field(default=5.0)
    # PostgreSQL isolation level for the scheduler's read transaction
    # "REPEATABLE READ" prevents dirty reads without full serialisation cost
    db_isolation_level: str = Field(default="REPEATABLE READ")

    model_config = SettingsConfigDict(
        env_prefix="CONCURRENCY_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


class TimeSeriesConfig(BaseSettings):
    """
    Write-batching config to prevent time-series table bloat.
    (Category C roadmap — active from day 1 to avoid retrofit pain)

    Instead of writing every metric immediately, the simulation engine
    accumulates readings in memory and flushes in batches.
    This is the poor-man's TimescaleDB chunk strategy for MVP.
    """
    # Flush energy_metrics and carbon_metrics to DB every N in-memory records
    metric_flush_batch_size: int = Field(default=50)
    # Also flush if this many real seconds have passed regardless of batch size
    metric_flush_interval_seconds: float = Field(default=5.0)
    # Max in-memory records before forced flush (backpressure)
    metric_buffer_max_size: int = Field(default=500)

    model_config = SettingsConfigDict(
        env_prefix="TSERIES_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


class DatabaseConfig(BaseSettings):
    db_host: str = Field(default="localhost", validation_alias=AliasChoices("DB_HOST", "db_host"))
    db_port: int = Field(default=5432, validation_alias=AliasChoices("DB_PORT", "db_port"))
    db_name: str = Field(default="carbon_scheduler", validation_alias=AliasChoices("DB_NAME", "db_name"))
    db_user: str = Field(default="scheduler_user", validation_alias=AliasChoices("DB_USER", "db_user"))
    db_password: str = Field(default="scheduler_pass", validation_alias=AliasChoices("DB_PASSWORD", "db_password"))

    @property
    def async_url(self) -> str:
        return (
            f"postgresql+asyncpg://{self.db_user}:{self.db_password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    @property
    def sync_url(self) -> str:
        return (
            f"postgresql+psycopg2://{self.db_user}:{self.db_password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    model_config = SettingsConfigDict(
        env_prefix="DB_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


class CarbonAPIConfig(BaseSettings):
    """
    Real-time grid carbon intensity API integration.

    Supports Electricity Maps API (default) with optional WattTime.
    Zone mapping translates internal region codes (e.g. 'GB-NATIONAL')
    to API-specific zone codes (e.g. 'GB').

    Env prefix: CARBON_API_
    """
    enabled: bool = Field(
        default=False,
        description="Set to true to enable live API data; false = synthetic only"
    )
    provider: str = Field(
        default="electricitymaps",
        description="API provider: 'electricitymaps' or 'watttime'"
    )
    base_url: str = Field(
        default="https://api.electricitymap.org/v3",
        description="Base URL for the carbon intensity API"
    )
    api_key: str = Field(
        default="",
        validation_alias=AliasChoices("CARBON_API_KEY", "CARBON_API_API_KEY", "api_key"),
        description="API key/authentication token for the provider"
    )
    poll_interval_seconds: int = Field(
        default=300,
        description="Minimum real seconds between API polls"
    )
    cache_ttl_seconds: int = Field(
        default=300,
        description="How long a cached reading is considered fresh (seconds)"
    )
    request_timeout_seconds: float = Field(
        default=10.0,
        description="HTTP request timeout in seconds"
    )
    zone_mapping: str = Field(
        default="{}",
        description=(
            "JSON dict mapping internal region codes to API zone codes. "
            'Example: \'{"GB-NATIONAL":"GB","DE-TENNET":"DE"}\''
        )
    )
    rate_limit_per_second: float = Field(
        default=1.0,
        description="Maximum API requests per second"
    )

    model_config = SettingsConfigDict(
        env_prefix="CARBON_API_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


# ---------------------------------------------------------------------------
# Top-level config
# ---------------------------------------------------------------------------

class AppConfig(BaseSettings):
    app_name: str = "Carbon-Aware Dynamic Task Scheduler"
    app_version: str = "0.1.0-mvp"
    debug: bool = Field(default=False)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # Starvation prevention parameters (MVP Adjustment #2)
    aging_increment_per_tick: float = Field(
        default=0.05,
        description="Cost penalty increment per scheduler tick for waiting tasks"
    )
    max_aging_factor: float = Field(
        default=0.5,
        description="Upper cap on aging penalty; prevents runaway cost distortion"
    )

    # Congestion: fraction of max_queue_depth that triggers penalty
    congestion_threshold_fraction: float = Field(
        default=0.7,
        description="Queue fill fraction above which congestion penalty activates"
    )
    # Anti-thundering-herd: max tasks assignable to one node per tick
    max_assignments_per_node_per_tick: int = Field(
        default=10,
        description="Hard cap to prevent pile-on to low-carbon nodes"
    )

    db: DatabaseConfig = Field(default_factory=DatabaseConfig)
    nsga2: NSGA2Config = Field(default_factory=NSGA2Config)
    simulation: SimulationConfig = Field(default_factory=SimulationConfig)
    weights: SchedulerWeights = Field(default_factory=SchedulerWeights)
    concurrency: ConcurrencyConfig = Field(default_factory=ConcurrencyConfig)
    timeseries: TimeSeriesConfig = Field(default_factory=TimeSeriesConfig)
    carbon_api: CarbonAPIConfig = Field(default_factory=CarbonAPIConfig)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )


# Module-level singleton — import from everywhere
settings = AppConfig()
