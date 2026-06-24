"""
benchmarks/run_benchmarks.py

Entry point for the Carbon-Aware Scheduler benchmarking suite.

Usage (inside Docker or with a running PostgreSQL):
    python -m benchmarks.run_benchmarks

    python -m benchmarks.run_benchmarks \\
        --hours 24 \\
        --speed 1.0 \\
        --seed 42 \\
        --output results/ \\
        --scenarios carbon_aware latency_only random

Options:
    --hours    N     Simulated hours per run (default: 24)
    --speed    F     Real seconds per simulated hour (default: 1.0)
                     Use 0.5 for faster smoke runs; 10.0 for more data points
    --seed     N     Random seed for reproducibility (default: 42)
    --output   DIR   Output directory for CSVs and figures (default: benchmarks/results)
    --scenarios S…   Which scenarios to run (default: all three)
    --no-plots       Skip matplotlib figure generation (faster)

Typical runtimes (24 sim-hours, default settings):
    speed=1.0  →  ~90 real seconds total (3 runs × ~30s each)
    speed=0.5  →  ~50 real seconds total
    speed=5.0  →  ~4  minutes total (more tasks generated, richer metrics)
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

import structlog

# Make sure project root is in sys.path when run directly
import os
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from benchmarks.config import SCENARIO_BY_NAME, SCENARIOS
from benchmarks.collector import BenchmarkMetrics
from benchmarks.reporter import generate_all
from benchmarks.runner import run_scenario

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Text summary helpers
# ---------------------------------------------------------------------------

def _divider(char: str = "─", width: int = 72) -> str:
    return char * width


def print_summary(results: list[BenchmarkMetrics]) -> None:
    """Print a human-readable comparison table to stdout."""
    print()
    print(_divider("═"))
    print("  BENCHMARK RESULTS — Carbon-Aware Dynamic Task Scheduler")
    print(_divider("═"))

    # Carbon reduction vs baselines
    ca = next((r for r in results if r.scenario_name == "carbon_aware"), None)

    header = f"  {'Metric':<38} " + "  ".join(f"{r.scenario_label.replace(chr(10),' '):>18}" for r in results)
    print(header)
    print(_divider())

    def row(label: str, values: list) -> str:
        return f"  {label:<38} " + "  ".join(f"{str(v):>18}" for v in values)

    def fmt(v, fmt_str=".2f"):
        return format(v, fmt_str) if isinstance(v, float) else str(v)

    print(row("Total carbon emitted (gCO₂)",    [fmt(r.total_carbon_gco2) for r in results]))
    print(row("Total energy consumed (Wh)",      [fmt(r.total_energy_kwh * 1000) for r in results]))
    print(row("Tasks completed",                  [r.total_tasks_completed for r in results]))
    print(row("Throughput (tasks/sim-hour)",      [fmt(r.throughput_per_hour) for r in results]))
    print(_divider())
    print(row("SLA violation rate — overall %",  [fmt(r.sla.total_violation_rate_pct) for r in results]))
    print(row("  Class A (hard RT) %",           [fmt(r.sla.class_a_violation_rate_pct) for r in results]))
    print(row("  Class B (batch) %",             [fmt(r.sla.class_b_violation_rate_pct) for r in results]))
    print(_divider())
    print(row("Latency Class A mean (ms)",        [fmt(r.latency.class_a_mean_ms) for r in results]))
    print(row("Latency Class A P95  (ms)",        [fmt(r.latency.class_a_p95_ms)  for r in results]))
    print(row("Latency Class B mean (ms)",        [fmt(r.latency.class_b_mean_ms) for r in results]))
    print(row("Latency Class B P95  (ms)",        [fmt(r.latency.class_b_p95_ms)  for r in results]))
    print(_divider())
    print(row("Scheduler overhead mean (ms)",     [fmt(r.overhead.nsga2_mean_ms or r.overhead.greedy_mean_ms) for r in results]))
    print(row("Scheduler overhead P95  (ms)",     [fmt(r.overhead.nsga2_p95_ms)  for r in results]))
    print(row("NSGA-II timeout count",            [r.overhead.timeout_count for r in results]))
    print(row("Fallback count",                   [r.overhead.fallback_count for r in results]))
    print(_divider())
    print(row("Node utilisation mean",            [fmt(r.utilisation.mean) for r in results]))
    print(row("Node utilisation std",             [fmt(r.utilisation.std)  for r in results]))
    print(_divider())
    print(row("NSGA-II hypervolume (mean)",       [fmt(r.hypervolume_mean) if r.hypervolume_mean else "—" for r in results]))
    print(row("NSGA-II hypervolume (final)",      [fmt(r.hypervolume_final) if r.hypervolume_final else "—" for r in results]))

    # Carbon reduction section
    if ca:
        print()
        print(_divider())
        print("  CARBON REDUCTION vs Carbon-Aware baseline")
        print(_divider())
        for r in results:
            if r.scenario_name == "carbon_aware":
                continue
            if r.total_carbon_gco2 > 0:
                saved = r.total_carbon_gco2 - ca.total_carbon_gco2
                pct   = saved / r.total_carbon_gco2 * 100
                energy_saved = r.total_energy_kwh - ca.total_energy_kwh
                print(f"  vs {r.scenario_label.replace(chr(10),' '):30}  "
                      f"−{saved:.1f} gCO₂  ({pct:.1f}% reduction)  "
                      f"  Δ energy: {energy_saved*1000:.2f} Wh")

    print(_divider("═"))
    print()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

async def main(args: argparse.Namespace) -> int:
    wall_start = time.monotonic()

    # Which scenarios to run
    scenario_names = args.scenarios or [s.name for s in SCENARIOS]
    scenarios = [SCENARIO_BY_NAME[n] for n in scenario_names if n in SCENARIO_BY_NAME]
    if not scenarios:
        print("ERROR: No valid scenarios specified.", file=sys.stderr)
        return 1

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    print()
    print(_divider("═"))
    print("  Carbon-Aware Scheduler — Benchmark Suite")
    print(f"  Scenarios : {', '.join(s.name for s in scenarios)}")
    print(f"  Sim hours : {args.hours}")
    print(f"  Speed     : {args.speed}s real / sim-hour")
    print(f"  Seed      : {args.seed}")
    print(f"  Output    : {output_dir.resolve()}")
    print(_divider("═"))

    results: list[BenchmarkMetrics] = []

    for i, scenario in enumerate(scenarios, 1):
        print(f"\n[{i}/{len(scenarios)}] Running scenario: {scenario.name}")
        print(f"  {scenario.description}")
        run_start = time.monotonic()

        try:
            metrics = await run_scenario(
                scenario             = scenario,
                sim_hours            = args.hours,
                sim_seconds_per_hour = args.speed,
                nsga2_generations    = args.generations,
                seed                 = args.seed,
                completion_timeout   = args.hours * args.speed * 2 + 60,
            )
            results.append(metrics)
            run_wall = time.monotonic() - run_start
            print(f"  ✓ Done in {run_wall:.1f}s  |  "
                  f"carbon={metrics.total_carbon_gco2:.1f} gCO₂  |  "
                  f"tasks={metrics.total_tasks_completed}  |  "
                  f"SLA={metrics.sla.total_violation_rate_pct:.1f}%")
        except Exception as e:
            logger.error("benchmark.scenario_failed", scenario=scenario.name, error=str(e))
            print(f"  ✗ FAILED: {e}", file=sys.stderr)
            import traceback; traceback.print_exc()

    if not results:
        print("ERROR: All scenarios failed.", file=sys.stderr)
        return 2

    # Print human-readable summary
    print_summary(results)

    # Write CSVs
    print("Writing CSVs … ", end="", flush=True)
    from benchmarks.reporter import (
        _write_summary_csv, _write_carbon_by_hour_csv,
        _write_latency_csv, _write_throughput_csv, _write_hypervolume_csv,
    )
    _write_summary_csv(results, output_dir)
    _write_carbon_by_hour_csv(results, output_dir)
    _write_latency_csv(results, output_dir)
    _write_throughput_csv(results, output_dir)
    _write_hypervolume_csv(results, output_dir)
    print("done")

    # Write figures
    if not args.no_plots:
        print("Generating figures … ", end="", flush=True)
        generate_all(results, output_dir)
        print("done")
    else:
        print("Skipping figure generation (--no-plots)")

    total_wall = time.monotonic() - wall_start
    print(f"\n✓ Benchmark complete in {total_wall:.1f}s")
    print(f"  Results in: {output_dir.resolve()}")
    print(f"  Figures in: {(output_dir / 'figures').resolve()}")
    print()

    return 0


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Carbon-Aware Scheduler Benchmark Suite",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("--hours",       type=int,   default=24,      help="Simulated hours per run (default: 24)")
    p.add_argument("--speed",       type=float, default=1.0,     help="Real seconds per sim-hour (default: 1.0)")
    p.add_argument("--generations", type=int,   default=10,      help="NSGA-II generations per tick (default: 10)")
    p.add_argument("--seed",        type=int,   default=42,      help="Random seed (default: 42)")
    p.add_argument("--output",      type=str,   default="benchmarks/results", help="Output directory")
    p.add_argument("--scenarios",   nargs="*",  default=None,    choices=list(SCENARIO_BY_NAME.keys()),
                   help="Scenarios to run (default: all three)")
    p.add_argument("--no-plots",    action="store_true",          help="Skip matplotlib figures")
    return p.parse_args()


if __name__ == "__main__":
    args = parse_args()
    sys.exit(asyncio.run(main(args)))
