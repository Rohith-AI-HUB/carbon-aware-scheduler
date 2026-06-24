"""
services/scheduler/optimization/pareto_selector.py

ParetoSelector — post-processes NSGA-II results to pick one
assignment vector from the Pareto front.

NSGA-II produces a population of non-dominated solutions.
We must select ONE to execute. Strategy:

  1. Filter to rank-1 (non-dominated) solutions only
  2. Among rank-1, apply weighted sum using experiment_context weights
     to identify the solution that best matches the researcher's preferences
  3. Use crowding distance as a tiebreaker (prefer diverse solutions)

This two-stage approach is the correct methodology because:
  - NSGA-II's job: explore the trade-off space without bias
  - Weighted sum's job: apply research preferences AFTER exploration
  Applying weights during NSGA-II (scalarisation) would collapse the
  Pareto front back to a single point, defeating the purpose.

Additionally produces:
  - pareto_front_coordinates: list of {carbon, latency, energy, congestion}
    dicts for storage in OptimizationOutput
  - hypervolume: scalar quality indicator of the Pareto front
"""

from __future__ import annotations
import numpy as np
from typing import List, Dict, Optional, Tuple, Any

from pymoo.indicators.hv import HV

import structlog

logger = structlog.get_logger(__name__)

# Reference point for hypervolume calculation
# Must dominate all solutions; set to 2× the worst possible objective values
HV_REFERENCE_POINT = np.array([2.0, 10.0, 2.0, 2.0])


class ParetoSelector:
    """
    Selects one solution from NSGA-II results using researcher-defined weights.
    Also computes research metrics: hypervolume and Pareto front coordinates.
    """

    def __init__(self, experiment_context) -> None:
        self._ctx = experiment_context

    def select(
        self,
        F: np.ndarray,         # Objective matrix: shape (pop_size, 4)
        X: np.ndarray,         # Decision variable matrix: shape (pop_size, n_tasks)
        rank: np.ndarray,      # Rank per individual
        crowding: np.ndarray,  # Crowding distance per individual
        G: np.ndarray = None,  # Constraint violations: shape (pop_size, n_tasks)
    ) -> Tuple[np.ndarray, Dict[str, Any]]:
        """
        Select the best assignment vector from the Pareto front.

        Fix #9: Feasibility filtering applied BEFORE Pareto selection.
        An individual is feasible only if ALL constraint violations G[p] <= 0.
        Infeasible individuals are excluded from selection entirely.
        If no feasible individuals exist (pathological case), fall back
        to least-infeasible individual.

        Returns:
          (best_X, metadata)
        """
        # ── Fix #9: Filter to feasible individuals first ─────────────
        if G is not None and len(G) > 0:
            # Feasible: max constraint violation per individual <= 0
            max_violation_per_ind = G.max(axis=1)    # (pop_size,)
            feasible_mask = max_violation_per_ind <= 0.0

            if feasible_mask.any():
                F_work = F[feasible_mask]
                X_work = X[feasible_mask]
                rank_work = rank[feasible_mask]
                crowding_work = crowding[feasible_mask] if crowding is not None else np.ones(feasible_mask.sum())
            else:
                # No feasible solutions: pick least infeasible
                logger.warning("pareto_selector.no_feasible_solutions_using_least_infeasible")
                least_inf_idx = int(np.argmin(max_violation_per_ind))
                return X[least_inf_idx], {
                    "pareto_front_size": 0,
                    "hypervolume": 0.0,
                    "pareto_front_coordinates": [],
                    "selected_rank": int(rank[least_inf_idx]),
                    "selected_crowding_distance": 0.0,
                    "selected_score": float(max_violation_per_ind[least_inf_idx]),
                    "feasibility_note": "least_infeasible_fallback",
                }
        else:
            F_work = F
            X_work = X
            rank_work = rank
            crowding_work = crowding if crowding is not None else np.ones(len(F))
        # ── Step 1: Identify rank-1 from feasible population ─────────
        rank_1_mask = rank_work == 0

        if not np.any(rank_1_mask):
            logger.warning("pareto_selector.no_rank1_solutions")
            rank_1_mask = np.ones(len(F_work), dtype=bool)

        F_rank1    = F_work[rank_1_mask]
        X_rank1    = X_work[rank_1_mask]
        crowding_r1 = crowding_work[rank_1_mask]

        # ── Step 2: Normalised weighted sum over Pareto front ────────
        F_norm = self._normalise_objectives(F_rank1)
        weights = np.array([
            self._ctx.w_carbon, self._ctx.w_latency,
            self._ctx.w_energy, self._ctx.w_congestion,
        ])
        scores = F_norm @ weights

        # ── Step 3: Tiebreak by crowding distance ────────────────────
        max_crowd = np.max(crowding_r1) + 1e-8
        crowd_bonus = (crowding_r1 / max_crowd) * 0.01
        final_scores = scores - crowd_bonus

        best_idx = int(np.argmin(final_scores))
        best_X = X_rank1[best_idx]

        hypervolume = self._compute_hypervolume(F_rank1)
        pareto_coords = self._build_pareto_coords(F_rank1)

        metadata = {
            "pareto_front_size": int(np.sum(rank_1_mask)),
            "hypervolume": round(hypervolume, 6),
            "pareto_front_coordinates": pareto_coords,
            "selected_rank": int(rank_work[rank_1_mask][best_idx]),
            "selected_crowding_distance": float(crowding_r1[best_idx]),
            "selected_score": float(final_scores[best_idx]),
        }

        logger.debug(
            "pareto_selector.solution_selected",
            pareto_size=metadata["pareto_front_size"],
            hypervolume=round(hypervolume, 4),
            selected_score=round(float(final_scores[best_idx]), 4),
        )

        return best_X, metadata

    def _normalise_objectives(self, F: np.ndarray) -> np.ndarray:
        """
        Min-Max normalise objective matrix column-wise.
        Handles degenerate case where all values in a column are equal.
        """
        F_min = F.min(axis=0)
        F_max = F.max(axis=0)
        denominator = F_max - F_min
        denominator = np.where(denominator < 1e-8, 1.0, denominator)
        return (F - F_min) / denominator

    def _compute_hypervolume(self, F: np.ndarray) -> float:
        """
        Compute hypervolume indicator for the Pareto front.

        HV measures the volume of objective space dominated by the
        Pareto front relative to a reference point. Higher = better.

        We normalise F before computing HV to make the metric
        comparable across simulation hours with different absolute values.
        """
        try:
            F_norm = self._normalise_objectives(F)
            # Clamp to [0, 1.5] to prevent reference point violations
            F_norm = np.clip(F_norm, 0.0, 1.5)

            # Reference point for normalised space
            ref_point = np.array([1.5, 1.5, 1.5, 1.5])
            ind = HV(ref_point=ref_point)
            return float(ind(F_norm))
        except Exception as e:
            logger.warning("pareto_selector.hv_computation_failed", error=str(e))
            return 0.0

    def _build_pareto_coords(
        self, F_rank1: np.ndarray
    ) -> List[Dict[str, float]]:
        """
        Convert Pareto front matrix to list of labelled dicts.
        Each entry is one non-dominated solution.

        Note: values are normalised within the current Pareto front.
        This makes the coordinates comparable across runs regardless
        of absolute objective magnitudes.
        """
        F_norm = self._normalise_objectives(F_rank1)
        coords = []
        for row in F_norm:
            coords.append({
                "carbon": round(float(row[0]), 4),
                "latency": round(float(row[1]), 4),
                "energy": round(float(row[2]), 4),
                "congestion": round(float(row[3]), 4),
            })
        return coords
