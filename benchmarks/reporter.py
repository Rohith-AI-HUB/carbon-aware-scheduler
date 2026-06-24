"""
benchmarks/reporter.py

Generates all benchmark outputs from a list of BenchmarkMetrics:

CSV files (results/):
  benchmark_summary.csv       — one row per scheduler, all key metrics
  carbon_by_hour.csv          — carbon emitted per sim hour per scheduler
  latency_by_class.csv        — mean/p95/p99 latency by class per scheduler
  throughput_by_hour.csv      — tasks/hour per scheduler
  hypervolume_trend.csv       — NSGA-II hypervolume over time (carbon_aware only)

Figures (results/figures/):
  01_carbon_comparison.png/.pdf
  02_sla_violation_rates.png/.pdf
  03_latency_distribution.png/.pdf
  04_energy_savings.png/.pdf
  05_throughput_comparison.png/.pdf
  06_scheduler_overhead.png/.pdf
  07_node_utilisation.png/.pdf
  08_hypervolume_trend.png/.pdf
  09_summary_panel.png/.pdf   — 4-panel composite for paper/README
"""

from __future__ import annotations

import csv
import os
from pathlib import Path
from typing import List

import matplotlib
matplotlib.use("Agg")   # non-interactive backend — no display needed
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import numpy as np

from benchmarks.collector import BenchmarkMetrics

# ---------------------------------------------------------------------------
# Style
# ---------------------------------------------------------------------------

STYLE = {
    "figure.facecolor":    "#0b1628",
    "axes.facecolor":      "#0b1628",
    "axes.edgecolor":      "#1a3356",
    "axes.labelcolor":     "#7a9cbd",
    "axes.titlecolor":     "#c9daf0",
    "axes.titlesize":      11,
    "axes.labelsize":      9,
    "xtick.color":         "#7a9cbd",
    "ytick.color":         "#7a9cbd",
    "xtick.labelsize":     8,
    "ytick.labelsize":     8,
    "grid.color":          "#0d2040",
    "grid.linewidth":      0.6,
    "legend.facecolor":    "#0b1628",
    "legend.edgecolor":    "#1a3356",
    "legend.labelcolor":   "#7a9cbd",
    "legend.fontsize":     8,
    "text.color":          "#c9daf0",
    "font.family":         "monospace",
    "figure.dpi":          150,
    "savefig.dpi":         150,
    "savefig.facecolor":   "#0b1628",
    "savefig.bbox":        "tight",
    "savefig.pad_inches":  0.2,
}

def _apply_style() -> None:
    for k, v in STYLE.items():
        plt.rcParams[k] = v


def _save(fig: plt.Figure, stem: str, figures_dir: Path) -> None:
    for ext in ("png", "pdf"):
        fig.savefig(figures_dir / f"{stem}.{ext}")
    plt.close(fig)


def _bar_kwargs(color: str) -> dict:
    return {"color": color, "edgecolor": "#0b1628", "linewidth": 0.5}


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def generate_all(results: List[BenchmarkMetrics], output_dir: Path) -> None:
    """Write every CSV and figure to output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    figures_dir = output_dir / "figures"
    figures_dir.mkdir(exist_ok=True)

    _apply_style()

    _write_summary_csv(results, output_dir)
    _write_carbon_by_hour_csv(results, output_dir)
    _write_latency_csv(results, output_dir)
    _write_throughput_csv(results, output_dir)
    _write_hypervolume_csv(results, output_dir)

    _fig_carbon_comparison(results, figures_dir)
    _fig_sla_violation_rates(results, figures_dir)
    _fig_latency_distribution(results, figures_dir)
    _fig_energy_savings(results, figures_dir)
    _fig_throughput_comparison(results, figures_dir)
    _fig_scheduler_overhead(results, figures_dir)
    _fig_node_utilisation(results, figures_dir)
    _fig_hypervolume_trend(results, figures_dir)
    _fig_summary_panel(results, figures_dir)


# ---------------------------------------------------------------------------
# CSV writers
# ---------------------------------------------------------------------------

def _write_summary_csv(results: List[BenchmarkMetrics], out: Path) -> None:
    path = out / "benchmark_summary.csv"
    fieldnames = [
        "scenario", "total_carbon_gco2", "total_energy_kwh",
        "tasks_completed", "throughput_per_hour",
        "sla_overall_pct", "sla_class_a_pct", "sla_class_b_pct",
        "latency_class_a_mean_ms", "latency_class_b_mean_ms",
        "latency_class_a_p95_ms", "latency_class_b_p95_ms",
        "nsga2_mean_wall_ms", "nsga2_p95_wall_ms",
        "greedy_mean_wall_ms", "timeout_count", "fallback_count",
        "util_mean", "util_std", "util_min", "util_max",
        "hypervolume_mean", "hypervolume_final",
    ]
    # Compute carbon reduction vs carbon_aware baseline
    ca = next((r for r in results if r.scenario_name == "carbon_aware"), None)

    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames + ["carbon_reduction_vs_latency_only_pct", "carbon_reduction_vs_random_pct"])
        w.writeheader()
        for m in results:
            row = {
                "scenario":              m.scenario_name,
                "total_carbon_gco2":     round(m.total_carbon_gco2, 2),
                "total_energy_kwh":      round(m.total_energy_kwh, 6),
                "tasks_completed":       m.total_tasks_completed,
                "throughput_per_hour":   m.throughput_per_hour,
                "sla_overall_pct":       m.sla.total_violation_rate_pct,
                "sla_class_a_pct":       m.sla.class_a_violation_rate_pct,
                "sla_class_b_pct":       m.sla.class_b_violation_rate_pct,
                "latency_class_a_mean_ms": m.latency.class_a_mean_ms,
                "latency_class_b_mean_ms": m.latency.class_b_mean_ms,
                "latency_class_a_p95_ms":  m.latency.class_a_p95_ms,
                "latency_class_b_p95_ms":  m.latency.class_b_p95_ms,
                "nsga2_mean_wall_ms":    m.overhead.nsga2_mean_ms,
                "nsga2_p95_wall_ms":     m.overhead.nsga2_p95_ms,
                "greedy_mean_wall_ms":   m.overhead.greedy_mean_ms,
                "timeout_count":         m.overhead.timeout_count,
                "fallback_count":        m.overhead.fallback_count,
                "util_mean":             m.utilisation.mean,
                "util_std":              m.utilisation.std,
                "util_min":              m.utilisation.min,
                "util_max":              m.utilisation.max,
                "hypervolume_mean":      m.hypervolume_mean or "",
                "hypervolume_final":     m.hypervolume_final or "",
                "carbon_reduction_vs_latency_only_pct": "",
                "carbon_reduction_vs_random_pct":        "",
            }
            if ca and ca.scenario_name != m.scenario_name and m.total_carbon_gco2 > 0:
                lat_r = next((r for r in results if r.scenario_name == "latency_only"), None)
                rnd_r = next((r for r in results if r.scenario_name == "random"), None)
                if lat_r and lat_r.total_carbon_gco2 > 0 and m.scenario_name == "carbon_aware":
                    row["carbon_reduction_vs_latency_only_pct"] = round(
                        (lat_r.total_carbon_gco2 - ca.total_carbon_gco2) / lat_r.total_carbon_gco2 * 100, 1)
                if rnd_r and rnd_r.total_carbon_gco2 > 0 and m.scenario_name == "carbon_aware":
                    row["carbon_reduction_vs_random_pct"] = round(
                        (rnd_r.total_carbon_gco2 - ca.total_carbon_gco2) / rnd_r.total_carbon_gco2 * 100, 1)
            w.writerow(row)


def _write_carbon_by_hour_csv(results: List[BenchmarkMetrics], out: Path) -> None:
    all_hours = sorted({h for m in results for h in m.carbon_by_hour})
    path = out / "carbon_by_hour.csv"
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["sim_hour"] + [m.scenario_name for m in results])
        for h in all_hours:
            w.writerow([h] + [m.carbon_by_hour.get(h, 0.0) for m in results])


def _write_latency_csv(results: List[BenchmarkMetrics], out: Path) -> None:
    path = out / "latency_by_class.csv"
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["scenario", "class", "mean_ms", "p95_ms", "p99_ms"])
        for m in results:
            w.writerow([m.scenario_name, "class_a", m.latency.class_a_mean_ms, m.latency.class_a_p95_ms, m.latency.class_a_p99_ms])
            w.writerow([m.scenario_name, "class_b", m.latency.class_b_mean_ms, m.latency.class_b_p95_ms, m.latency.class_b_p99_ms])


def _write_throughput_csv(results: List[BenchmarkMetrics], out: Path) -> None:
    all_hours = sorted({h for m in results for h in m.throughput_by_hour})
    path = out / "throughput_by_hour.csv"
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["sim_hour"] + [m.scenario_name for m in results])
        for h in all_hours:
            w.writerow([h] + [m.throughput_by_hour.get(h, 0) for m in results])


def _write_hypervolume_csv(results: List[BenchmarkMetrics], out: Path) -> None:
    path = out / "hypervolume_trend.csv"
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["sim_hour", "hypervolume"])
        for m in results:
            if m.hypervolume_series:
                for h, hv in m.hypervolume_series:
                    w.writerow([h, hv])


# ---------------------------------------------------------------------------
# Matplotlib figures
# ---------------------------------------------------------------------------

def _scenario_labels(results): return [m.scenario_label for m in results]
def _scenario_colors(results, cfg): return [cfg[m.scenario_name]["color"] for m in results]

def _colors(results): return ["#00d4ff", "#f5c842", "#ff7c2a"][:len(results)]


def _fig_carbon_comparison(results: List[BenchmarkMetrics], out: Path) -> None:
    fig, ax = plt.subplots(figsize=(7, 4))
    vals   = [m.total_carbon_gco2 for m in results]
    labels = _scenario_labels(results)
    cols   = _colors(results)
    bars   = ax.bar(labels, vals, **_bar_kwargs("#00d4ff"))
    for bar, col in zip(bars, cols):
        bar.set_color(col)
    ax.set_title("Total Carbon Emissions per Scheduler")
    ax.set_ylabel("gCO₂ emitted (all tasks)")
    ax.yaxis.grid(True); ax.set_axisbelow(True)
    # Annotate carbon reduction %
    if len(results) >= 2:
        ca_val = vals[0]
        for i, (v, lbl) in enumerate(zip(vals[1:], labels[1:]), 1):
            if v > 0:
                pct = (v - ca_val) / v * 100
                ax.annotate(f"−{pct:.1f}%", xy=(0, ca_val), xytext=(i, v * 1.02),
                    ha="center", va="bottom", color="#4ade80", fontsize=8, fontweight="bold")
    _save(fig, "01_carbon_comparison", out)


def _fig_sla_violation_rates(results: List[BenchmarkMetrics], out: Path) -> None:
    fig, ax = plt.subplots(figsize=(7, 4))
    x     = np.arange(len(results))
    width = 0.28
    a_vals = [m.sla.class_a_violation_rate_pct for m in results]
    b_vals = [m.sla.class_b_violation_rate_pct for m in results]
    tot    = [m.sla.total_violation_rate_pct   for m in results]
    ax.bar(x - width, a_vals, width, label="Class A (hard RT)",  **_bar_kwargs("#00d4ff"))
    ax.bar(x,         b_vals, width, label="Class B (batch)",    **_bar_kwargs("#c084fc"))
    ax.bar(x + width, tot,    width, label="Overall",            **_bar_kwargs("#ff7c2a"))
    ax.set_xticks(x); ax.set_xticklabels(_scenario_labels(results))
    ax.set_title("SLA Violation Rate by Latency Class")
    ax.set_ylabel("Violation rate (%)")
    ax.yaxis.grid(True); ax.set_axisbelow(True)
    ax.legend()
    _save(fig, "02_sla_violation_rates", out)


def _fig_latency_distribution(results: List[BenchmarkMetrics], out: Path) -> None:
    fig, axes = plt.subplots(1, 2, figsize=(9, 4))
    for ax, cls, mean_attr, p95_attr in [
        (axes[0], "Class A", "class_a_mean_ms", "class_a_p95_ms"),
        (axes[1], "Class B", "class_b_mean_ms", "class_b_p95_ms"),
    ]:
        means = [getattr(m.latency, mean_attr) for m in results]
        p95s  = [getattr(m.latency, p95_attr)  for m in results]
        x = np.arange(len(results))
        ax.bar(x - 0.2, means, 0.38, label="Mean", **_bar_kwargs("#00d4ff"))
        ax.bar(x + 0.2, p95s,  0.38, label="P95",  **_bar_kwargs("#f5c842"))
        ax.set_xticks(x); ax.set_xticklabels(_scenario_labels(results))
        ax.set_title(f"{cls} Task Latency")
        ax.set_ylabel("Latency (ms)")
        ax.yaxis.grid(True); ax.set_axisbelow(True)
        ax.legend()
    fig.suptitle("Task Latency Distribution by Scheduler", y=1.01)
    _save(fig, "03_latency_distribution", out)


def _fig_energy_savings(results: List[BenchmarkMetrics], out: Path) -> None:
    fig, ax = plt.subplots(figsize=(7, 4))
    vals = [m.total_energy_kwh * 1000 for m in results]  # → Wh for readability
    bars = ax.bar(_scenario_labels(results), vals, **_bar_kwargs("#4ade80"))
    for bar, col in zip(bars, _colors(results)):
        bar.set_color(col)
    ax.set_title("Total Energy Consumption per Scheduler")
    ax.set_ylabel("Energy (Wh)")
    ax.yaxis.grid(True); ax.set_axisbelow(True)
    _save(fig, "04_energy_savings", out)


def _fig_throughput_comparison(results: List[BenchmarkMetrics], out: Path) -> None:
    fig, ax = plt.subplots(figsize=(9, 4))
    all_hours = sorted({h for m in results for h in m.throughput_by_hour})
    for m, col in zip(results, _colors(results)):
        ys = [m.throughput_by_hour.get(h, 0) for h in all_hours]
        ax.plot(all_hours, ys, label=m.scenario_label.replace("\n", " "), color=col, linewidth=1.5)
    ax.set_title("Task Throughput per Simulated Hour")
    ax.set_xlabel("Simulated hour")
    ax.set_ylabel("Tasks completed")
    ax.yaxis.grid(True); ax.set_axisbelow(True)
    ax.legend()
    _save(fig, "05_throughput_comparison", out)


def _fig_scheduler_overhead(results: List[BenchmarkMetrics], out: Path) -> None:
    fig, ax = plt.subplots(figsize=(7, 4))
    x     = np.arange(len(results))
    width = 0.35
    means = [m.overhead.nsga2_mean_ms or m.overhead.greedy_mean_ms for m in results]
    p95s  = [m.overhead.nsga2_p95_ms  or 0                         for m in results]
    ax.bar(x - width/2, means, width, label="Mean wall time (ms)", **_bar_kwargs("#00d4ff"))
    ax.bar(x + width/2, p95s,  width, label="P95  wall time (ms)", **_bar_kwargs("#ff3b5c"))
    ax.set_xticks(x); ax.set_xticklabels(_scenario_labels(results))
    ax.set_title("Scheduler Tick Overhead (Optimizer Wall Time)")
    ax.set_ylabel("Wall time (ms per tick)")
    ax.yaxis.grid(True); ax.set_axisbelow(True)
    ax.legend()
    _save(fig, "06_scheduler_overhead", out)


def _fig_node_utilisation(results: List[BenchmarkMetrics], out: Path) -> None:
    fig, ax = plt.subplots(figsize=(7, 4))
    positions = np.arange(len(results))
    for i, (m, col) in enumerate(zip(results, _colors(results))):
        vals = list(m.utilisation.per_node.values())
        if not vals:
            continue
        bp = ax.boxplot(vals, positions=[i], widths=0.5, patch_artist=True,
            boxprops=dict(facecolor=col + "55", edgecolor=col),
            whiskerprops=dict(color=col), capprops=dict(color=col),
            medianprops=dict(color="#ffffff", linewidth=1.5),
            flierprops=dict(marker="o", color=col, markersize=3, alpha=0.6))
    ax.set_xticks(positions)
    ax.set_xticklabels(_scenario_labels(results))
    ax.set_title("Node Utilisation Distribution at End of Run")
    ax.set_ylabel("Utilisation (0–1)")
    ax.yaxis.grid(True); ax.set_axisbelow(True)
    _save(fig, "07_node_utilisation", out)


def _fig_hypervolume_trend(results: List[BenchmarkMetrics], out: Path) -> None:
    fig, ax = plt.subplots(figsize=(9, 4))
    plotted = False
    for m, col in zip(results, _colors(results)):
        if not m.hypervolume_series:
            continue
        hours = [h for h, _ in m.hypervolume_series]
        hvs   = [hv for _, hv in m.hypervolume_series]
        ax.plot(hours, hvs, label=m.scenario_label.replace("\n", " "), color=col, linewidth=1.5, alpha=0.85)
        plotted = True
    if not plotted:
        ax.text(0.5, 0.5, "No NSGA-II runs recorded", transform=ax.transAxes,
                ha="center", va="center", color="#7a9cbd")
    ax.set_title("NSGA-II Hypervolume Indicator over Simulation Time")
    ax.set_xlabel("Simulated hour")
    ax.set_ylabel("Hypervolume (higher = better Pareto front)")
    ax.set_ylim(bottom=0)
    ax.yaxis.grid(True); ax.set_axisbelow(True)
    ax.legend()
    _save(fig, "08_hypervolume_trend", out)


def _fig_summary_panel(results: List[BenchmarkMetrics], out: Path) -> None:
    """4-panel composite figure — suitable for a paper or README screenshot."""
    fig, axes = plt.subplots(2, 2, figsize=(11, 7))
    fig.suptitle("Carbon-Aware Scheduler — Benchmark Summary", fontsize=12, fontweight="bold")

    cols  = _colors(results)
    lbls  = _scenario_labels(results)
    x     = np.arange(len(results))

    # Panel 1 — Carbon
    ax = axes[0, 0]
    bars = ax.bar(lbls, [m.total_carbon_gco2 for m in results], color=cols, edgecolor="#0b1628", linewidth=0.5)
    ax.set_title("Total Carbon Emissions (gCO₂)")
    ax.yaxis.grid(True); ax.set_axisbelow(True)

    # Panel 2 — SLA
    ax = axes[0, 1]
    ax.bar(x - 0.2, [m.sla.class_a_violation_rate_pct for m in results], 0.38, color="#00d4ff", edgecolor="#0b1628", linewidth=0.5, label="Class A")
    ax.bar(x + 0.2, [m.sla.class_b_violation_rate_pct for m in results], 0.38, color="#c084fc", edgecolor="#0b1628", linewidth=0.5, label="Class B")
    ax.set_xticks(x); ax.set_xticklabels(lbls)
    ax.set_title("SLA Violation Rate (%)")
    ax.yaxis.grid(True); ax.set_axisbelow(True); ax.legend()

    # Panel 3 — Latency mean
    ax = axes[1, 0]
    ax.bar(x - 0.2, [m.latency.class_a_mean_ms for m in results], 0.38, color="#00d4ff", edgecolor="#0b1628", linewidth=0.5, label="Class A mean")
    ax.bar(x + 0.2, [m.latency.class_b_mean_ms for m in results], 0.38, color="#c084fc", edgecolor="#0b1628", linewidth=0.5, label="Class B mean")
    ax.set_xticks(x); ax.set_xticklabels(lbls)
    ax.set_title("Average Task Latency (ms)")
    ax.yaxis.grid(True); ax.set_axisbelow(True); ax.legend()

    # Panel 4 — Throughput over time (carbon_aware vs best baseline)
    ax = axes[1, 1]
    all_hours = sorted({h for m in results for h in m.throughput_by_hour})
    for m, col in zip(results, cols):
        ys = [m.throughput_by_hour.get(h, 0) for h in all_hours]
        ax.plot(all_hours, ys, color=col, linewidth=1.5, label=m.scenario_label.replace("\n", " "))
    ax.set_title("Throughput (tasks/sim-hour)")
    ax.set_xlabel("Simulated hour"); ax.yaxis.grid(True); ax.set_axisbelow(True); ax.legend()

    plt.tight_layout()
    _save(fig, "09_summary_panel", out)
