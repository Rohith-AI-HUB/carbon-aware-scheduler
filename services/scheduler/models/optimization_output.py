"""
NSGA-II optimization run audit records — Patched for Pre-Installment-3 fixes.

Changes from Installment 2:
  - Added pareto_front_coordinates: JSON field storing the full Pareto front
    as a list of objective vectors. This enables:
      (a) Pareto trade-off plots for dashboards and thesis figures
      (b) Post-hoc hypervolume recomputation with different reference points
      (c) Comparison of Pareto fronts across simulation hours

  Structure of pareto_front_coordinates:
    [
      {"carbon": 0.32, "latency": 0.71, "energy": 0.45, "congestion": 0.12},
      {"carbon": 0.58, "latency": 0.41, "energy": 0.38, "congestion": 0.09},
      ...
    ]
  Each entry is one non-dominated solution from the final Pareto front.
  Values are normalised objective scores (0.0–1.0).

  - Added optimizer_algorithm field to future-proof for non-NSGA-II runs
  - Added convergence_generation: which generation the front stabilised
"""

from __future__ import annotations
from datetime import datetime, timezone
from typing import Optional, List, Dict, Any

from sqlalchemy import Float, Integer, String, DateTime, Text, JSON, Index
from sqlalchemy.orm import Mapped, mapped_column

from services.scheduler.db.session import Base


class OptimizationOutput(Base):
    __tablename__ = "optimization_outputs"

    __table_args__ = (
        Index("ix_opt_outputs_sim_hour", "sim_hour"),
        Index("ix_opt_outputs_mode", "scheduler_mode"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # ── Run Identity ─────────────────────────────────────────────────────
    run_id: Mapped[str] = mapped_column(
        String(64), unique=True,
        comment="UUID4 for this optimization run; referenced by scheduling_decisions"
    )
    scheduler_mode: Mapped[str] = mapped_column(
        String(32),
        comment="'nsga2' | 'greedy' | 'greedy_overload'"
    )
    optimizer_algorithm: Mapped[str] = mapped_column(
        String(64), default="NSGA2",
        comment="Algorithm name; allows future MOEA/D, SPEA2 comparisons"
    )
    batch_size: Mapped[int] = mapped_column(Integer)
    sim_hour: Mapped[int] = mapped_column(Integer)

    # ── NSGA-II Run Stats ─────────────────────────────────────────────────
    n_generations_run: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True,
        comment="Actual generations completed (may be < configured if converged early)"
    )
    convergence_generation: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True,
        comment="Generation at which Pareto front stabilised (HV delta < 0.001)"
    )
    pareto_front_size: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True,
        comment="Number of non-dominated solutions in final Pareto front"
    )
    hypervolume: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True,
        comment=(
            "Hypervolume indicator (Zitzler & Thiele, 1998). "
            "Measures volume dominated by Pareto front w.r.t. reference point [1,1,1,1]. "
            "Higher = better diversity and convergence."
        )
    )

    # ── PATCH: Pareto Front Coordinates ──────────────────────────────────
    # Stores the full Pareto front as a JSON array of normalised objective vectors.
    # Format: [{"carbon": float, "latency": float, "energy": float, "congestion": float}, ...]
    # NULL for greedy runs (no Pareto front produced).
    pareto_front_coordinates: Mapped[Optional[Any]] = mapped_column(
        JSON, nullable=True,
        comment=(
            "Full Pareto front from final NSGA-II generation. "
            "List of dicts with keys: carbon, latency, energy, congestion. "
            "All values normalised to [0.0, 1.0]. "
            "Used for trade-off curve plots and post-hoc HV computation. "
            "NULL for greedy/greedy_overload runs."
        )
    )

    # ── Objective Summaries ───────────────────────────────────────────────
    total_carbon_cost: Mapped[float] = mapped_column(Float)
    total_latency_cost: Mapped[float] = mapped_column(Float)
    total_energy_cost: Mapped[float] = mapped_column(Float)
    total_congestion_cost: Mapped[float] = mapped_column(Float)
    weighted_cost_sum: Mapped[float] = mapped_column(Float)

    # ── Fallback Logging ──────────────────────────────────────────────────
    fallback_reason: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True,
        comment="Why NSGA-II was bypassed (for GREEDY_OVERLOAD records)"
    )

    # Wall-clock time for the optimizer run (milliseconds)
    # Used to assess computational overhead for benchmarking
    optimizer_wall_time_ms: Mapped[float] = mapped_column(Float, default=0.0)

    executed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc)
    )

    def pareto_front_as_list(self) -> List[Dict[str, float]]:
        """
        Type-safe accessor for pareto_front_coordinates.
        Returns empty list for greedy runs or unpopulated records.
        """
        if self.pareto_front_coordinates is None:
            return []
        return list(self.pareto_front_coordinates)

    def __repr__(self) -> str:
        hypervolume = f"{self.hypervolume:.4f}" if self.hypervolume is not None else "N/A"
        return (
            f"<OptimizationOutput "
            f"run={self.run_id[:8]}... "
            f"mode={self.scheduler_mode} "
            f"batch={self.batch_size} "
            f"pf_size={self.pareto_front_size} "
            f"hv={hypervolume}>"
        )
