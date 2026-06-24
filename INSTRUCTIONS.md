# Publication Instructions — Carbon-Aware Scheduler Research Paper

> **What this document is:** A step-by-step guide to turning this project into a publishable research paper. Follow each section in order.

---

## The Core Idea (Read This First)

Every gap you identified has already been fixed by someone else. So do not try to fix a gap.

**The real contribution is this:**

> The RCAWS field has a reproducibility crisis. 60 papers exist but their results cannot be compared because no common evaluation platform exists. This project is that platform — open-source, reproducible, production-grade — and the paper is the first controlled study it enables.

This framing is novel. That paper has never been written.

---

## Step 1 — Name the Platform

The project needs a name before anything else. The name appears on every figure, in the abstract, and in citations.

**Requirements for the name:**
- Short (1–2 words)
- Relates to carbon + scheduling
- Has no existing paper with the same name (search Google Scholar)

**Suggestions to choose from:**
- `VERDE` — Versatile Emissions-Reduction Dispatch Engine
- `CarbonBench` — Carbon-Aware Scheduler Benchmark Platform
- `Nexus` — Multi-Objective Carbon-Aware Scheduling Nexus
- `Prism` — Platform for Reproducible Infrastructure Scheduling Measurement

Pick one and use it consistently everywhere.

---

## Step 2 — Add Real Carbon Intensity Traces

This is the single most important technical task. Without real data, the paper cannot be compared to any published baseline.

**What to do:**

1. Download historical CI data from the ENTSO-E Transparency Platform (free, public):
   - URL: `https://transparency.entsoe.eu`
   - Download generation mix data for: GB, FR, DE, NL, IE (match your 5 existing European regions)
   - Format: CSV with timestamp + generation per fuel type

2. Compute CI from generation mix:
   ```
   CI (gCO2/kWh) = sum(generation_MW[fuel] × emission_factor[fuel]) / total_generation_MW
   ```
   Emission factors (gCO2/kWh): coal=820, gas=490, nuclear=12, wind=11, solar=41, hydro=24

3. Create `data/traces/` directory and store one CSV per region:
   ```
   data/traces/GB_2024.csv
   data/traces/FR_2024.csv
   data/traces/DE_2024.csv
   data/traces/NL_2024.csv
   data/traces/IE_2024.csv
   ```

4. Add `--trace-file` argument to `benchmarks/run_benchmarks.py` that loads a CSV instead of using the synthetic carbon engine

5. Run all benchmarks once with synthetic data and once with each real trace. Report both.

**Why this matters:** Your own survey found that 67% of papers use synthetic or single-region data. Using 5 real regional traces immediately puts this paper in the top 33% for evaluation rigour.

---

## Step 3 — Add Two More Algorithm Comparators

The current benchmark has 3 comparators: carbon-aware NSGA-II, latency-only greedy, and random.

Add these two:

### Comparator 4 — Threshold Policy (Wilson et al. 2021)
**What it does:** Schedule a task only when current CI drops below a dynamic percentile threshold. This is the theoretically near-optimal heuristic from the survey.

**How to implement:**
- Create `benchmarks/threshold_optimizer.py`
- Compute 30th percentile of CI across all nodes at each tick
- If min node CI < threshold: schedule greedily. Otherwise: defer.
- Use the same CostModel as greedy for node selection

**Why add it:** This is the policy that is within 5% of offline-optimal. If your NSGA-II beats it, that is a strong result. If it doesn't, that is also an interesting finding.

### Comparator 5 — EDF Only (No Carbon)
**What it does:** Pure Earliest Deadline First — schedule tasks in deadline order, assign to lowest-latency available node, ignore carbon entirely.

**How to implement:**
- Create `benchmarks/edf_optimizer.py`
- Sort pending tasks by deadline ascending
- Assign each to the node with minimum current latency
- No carbon weight

**Why add it:** Shows how much carbon penalty comes purely from ignoring deadlines vs ignoring carbon. Separates the two effects.

---

## Step 4 — Add Grid Volatility Index and Auto-Selection

This is the novel algorithmic contribution. Reinhardt et al. (2023) showed that DRL beats heuristics on volatile grids but loses on stable ones — but no system acts on this finding.

**What to build:**

### 4a — Grid Volatility Index
Add to `simulation_engine/carbon/carbon_updater.py`:

```python
# Rolling standard deviation of CI across last N readings per region
# volatility_index = mean(std(CI_last_N) for each region) / mean(CI_last_N)
# Result: 0.0 = perfectly stable, 1.0 = highly volatile
```

Store as `grid_volatility_index` in `optimization_outputs` table (column already exists as telemetry).

### 4b — Automatic Algorithm Selection
Add to `core/scheduler_engine.py`:

```
if grid_volatility_index > HIGH_VOLATILITY_THRESHOLD:
    use NSGA-II  (handles complex trade-offs on volatile grids)
elif queue_size < NSGA2_MIN_BATCH_FOR_NSGA2:
    use Greedy   (fast, sufficient for small batches)
elif node_failure_rate >= 0.5:
    use Emergency EDF
else:
    use Greedy   (stable grid = simpler policy is near-optimal)
```

Add `VOLATILITY_HIGH_THRESHOLD=0.3` to `config.py` as a configurable parameter.

### 4c — Log the Selection
Record which algorithm was selected and why in `optimization_outputs.optimizer_mode`. This becomes Figure 3 in the paper: algorithm selection frequency across grid regimes.

**Why this matters:** This is genuinely novel. You are not just implementing an algorithm — you are empirically validating when each algorithm should be used. No paper has done this in a single unified system.

---

## Step 5 — Add Confidence Intervals to All Benchmark Output

The survey found only 12% of papers report confidence intervals. This is a differentiator.

**What to do:**

In `benchmarks/runner.py`:
- Run each scenario with 5 different random seeds (seeds 42, 43, 44, 45, 46)
- Store all 5 results per metric

In `benchmarks/reporter.py`:
- Compute mean and 95% confidence interval via bootstrap resampling for each metric
- All figures must show error bars
- All CSV outputs must include `_mean`, `_ci_lower`, `_ci_upper` columns

**One line justification for the paper:** *"All results are reported as mean ± 95% CI over 5 independent runs with different random seeds."*

---

## Step 6 — Run the Full Experiment

After Steps 2–5 are complete, run this experiment matrix:

| Scenario | CI Source | Algorithm Mode | Seeds |
|---|---|---|---|
| Carbon-Aware (proposed) | Synthetic | Auto-select | 5 |
| Carbon-Aware (proposed) | GB real trace | Auto-select | 5 |
| Carbon-Aware (proposed) | FR real trace | Auto-select | 5 |
| Carbon-Aware (proposed) | DE real trace | Auto-select | 5 |
| Latency-Only | Synthetic | Greedy | 5 |
| Random | Synthetic | Random | 5 |
| Threshold Policy | Synthetic | Threshold | 5 |
| EDF Only | Synthetic | EDF | 5 |

Total: 8 scenarios × 5 seeds = 40 runs.

Record for each run:
- Total carbon emitted (gCO2)
- SLA violation rate (%)
- Mean task latency (ms)
- P99 task latency (ms)
- Scheduler throughput (tasks/tick)
- NSGA-II vs greedy selection ratio
- Grid volatility index (mean over run)

---

## Step 7 — Write the Paper

Use this exact structure. Do not deviate from it.

---

### Title
`[Platform Name]: An Open-Source Platform for Reproducible Carbon-Aware Workload Scheduling Research`

or

`Adaptive Multi-Objective Carbon-Aware Scheduling: A Reproducible Evaluation Platform and Empirical Study`

---

### Abstract (200 words)
Write last. Must contain:
- The reproducibility problem (cite Wiesner et al. 2024)
- What the platform is (one sentence)
- Three headline results (carbon reduction %, algorithm selection finding, super-additivity if observed)
- Open-source availability statement

---

### 1. Introduction (1.5 pages)
Paragraph 1: Data centres, carbon, the problem (cite [1] from your survey — Masanet et al.)
Paragraph 2: RCAWS as a solution — cite the three production deployments (Google [19], Meta [28], Microsoft [54])
Paragraph 3: The reproducibility problem — cite Wiesner et al. [56] directly
Paragraph 4: What this paper does — platform + empirical study
Paragraph 5: Contributions bullet list (see below)
Paragraph 6: Paper organisation

**Contributions bullet list:**
- We present [Platform Name], the first open-source, Docker-deployable RCAWS evaluation platform with full audit trail, pluggable optimisers, and reproducible experiment contexts
- We conduct the first controlled multi-algorithm empirical study across 5 real regional CI traces and 5 algorithm variants
- We show empirically that algorithm selection should be conditioned on grid volatility, validating and extending Reinhardt et al. [55]
- We release all code, traces, and results publicly at [GitHub URL]

---

### 2. Background (1 page)
2.1 Grid Carbon Intensity — define LBMCI, explain spatio-temporal variability (cite [11] Lindberg et al.)
2.2 RCAWS Problem Formulation — formalise as multi-objective optimisation problem
2.3 NSGA-II — brief explanation of evolutionary multi-objective optimisation

Keep this section short. Reviewers know the background. Its purpose is to define notation used later.

---

### 3. Related Work (2 pages)
Organise into five paragraphs matching the survey pillars:
- Carbon signal infrastructure (cite [13][14][15][16])
- Temporal shifting (cite [19][20][21][22][23])
- Spatial migration (cite [27][28][29][30])
- ML and optimisation frameworks (cite [34][35][38][39][40])
- System co-design (cite [43][46][47][48][50])

End with a paragraph on reproducibility (cite [55][56]) that directly motivates this paper.

Do not summarise every paper. One sentence each, grouped by theme.

---

### 4. Platform Design (2.5 pages)
4.1 Design Goals
- Reproducibility (fixed seeds, frozen ExperimentContext, full audit trail)
- Pluggability (optimiser interface, CI source interface)
- Realism (heterogeneous nodes, non-linear power model, OCC concurrency)
- Observability (Prometheus, structlog, WebSocket dashboard)

4.2 System Architecture
- Include the architecture diagram (Nginx → FastAPI → PostgreSQL)
- Describe the 8 asyncio simulation loops
- Describe the 6-phase scheduler tick cycle

4.3 Infrastructure Model
- Table of 8 nodes (type, cores, power range, latency, grid region)
- Table of 8 grid regions (baseline CI, renewable %, characteristics)

4.4 Multi-Objective Scheduler
- NSGA-II problem formulation: 4 objectives, decision variables, operators
- Cost model equation
- Deferred carbon queue logic
- Fallback hierarchy (NSGA-II → greedy → emergency EDF)

4.5 Adaptive Algorithm Selection
- Grid volatility index definition and computation
- Selection policy (the table from Step 4b above)
- Justification from Reinhardt et al. [55]

---

### 5. Evaluation (3 pages)
5.1 Experimental Setup
- Hardware (your machine specs)
- Simulation parameters (table: tick rate, hours, arrival rate, etc.)
- Traces used (table: region, date range, mean CI, std CI)
- Seeds and CI methodology

5.2 RQ1 — Carbon Reduction vs Baselines
- Bar chart: carbon emitted per algorithm with error bars
- Finding: proposed system reduces carbon by X% vs latency-only, Y% vs EDF, Z% vs threshold
- Table: full results across all 8 scenarios

5.3 RQ2 — SLA Compliance
- Line chart: SLA violation rate over simulated hours per algorithm
- Finding: carbon savings do not degrade SLA (or: there is a X% trade-off)

5.4 RQ3 — Algorithm Selection Validation
- Scatter plot: grid volatility index (x) vs carbon reduction of NSGA-II over greedy (y)
- Finding: NSGA-II outperforms greedy when volatility > threshold, confirming Reinhardt et al. [55]
- Bar chart: algorithm selection frequency per CI trace region

5.5 RQ4 — Impact of Real vs Synthetic CI Traces
- Grouped bar chart: carbon reduction on synthetic vs each real trace
- Finding: synthetic results are X% optimistic/pessimistic vs real traces

5.6 Overhead
- Table: scheduler tick latency (mean, P95, P99) per algorithm
- NSGA-II ProcessPoolExecutor overhead vs greedy

---

### 6. Discussion (0.5 pages)
- What the results mean for practitioners (when to use which algorithm)
- Limitations: no cross-DC migration, no embodied carbon, single-deployment topology
- Threats to validity: simulation may not capture all real-world dynamics

---

### 7. Conclusion (0.25 pages)
- Restate contribution in 3 sentences
- Restate the open-source availability
- Point to one future direction (embodied carbon integration)

---

## Step 8 — Figures to Produce

You need exactly these figures. Produce them from the benchmark output.

| Figure | Type | Data Source | Shows |
|---|---|---|---|
| Fig 1 | System architecture diagram | Hand-drawn | Platform overview |
| Fig 2 | Bar chart + error bars | Benchmark CSV | Carbon emitted per algorithm |
| Fig 3 | Bar chart | Benchmark CSV | SLA violation rate per algorithm |
| Fig 4 | Scatter plot | optimization_outputs table | Volatility vs NSGA-II gain over greedy |
| Fig 5 | Grouped bar chart | Benchmark CSV | Carbon reduction: synthetic vs real traces |
| Fig 6 | Line chart | Benchmark CSV | Scheduler tick latency over time |

All figures: 300 DPI minimum, readable at 3.5 inch column width, colourblind-safe palette.

---

## Step 9 — Target Venues

Submit to one of these. Listed in order of fit:

| Venue | Type | Deadline Pattern | Notes |
|---|---|---|---|
| **ACM e-Energy** | Conference | January each year | Best fit — carbon + systems |
| **USENIX HotCarbon** | Workshop | April each year | Shorter paper (6 pages), faster feedback |
| **ACM SoCC** | Conference | May each year | Strong systems venue |
| **IEEE CLOUD** | Conference | March each year | Broad cloud systems |
| **ACM SIGMETRICS** | Conference | October each year | Strong if evaluation is rigorous |

**Recommendation:** Submit to HotCarbon first (6 pages, workshop, fast turnaround). Use reviewer feedback to strengthen the full paper for e-Energy the following January.

---

## Step 10 — Before You Submit

Run through this checklist:

### Code
- [ ] All benchmark runs complete with 5 seeds
- [ ] Real CI traces integrated and tested
- [ ] Threshold and EDF comparators implemented and working
- [ ] Grid volatility index computed and logged
- [ ] Confidence intervals on all output figures
- [ ] GitHub repository is public with clear README
- [ ] Docker Compose runs cleanly on a fresh machine (`docker compose up --build`)
- [ ] All figures are generated automatically by `run_benchmarks.py`

### Paper
- [ ] Abstract contains three concrete numbers (not "significant improvement")
- [ ] Every claim has a citation or a figure number
- [ ] Every figure is referenced in the text before it appears
- [ ] Related work cites at least 20 of the 60 surveyed papers
- [ ] Limitations section is honest (cross-DC migration, embodied carbon, simulation validity)
- [ ] GitHub URL appears in abstract and conclusion
- [ ] Page limit is respected for target venue
- [ ] Spell check + grammar check complete
- [ ] All co-authors have read and approved the final version

### Ethics and Reproducibility
- [ ] Random seeds are documented and fixed
- [ ] All datasets used are publicly available or released with the paper
- [ ] No proprietary data used
- [ ] Artifact appendix prepared (most venues now require this)

---

## Summary — What to Do and In What Order

```
Week 1:   Name the platform. Download real CI traces. Integrate trace loader.
Week 2:   Implement threshold policy and EDF comparators.
Week 3:   Implement grid volatility index and auto-selection logic.
Week 4:   Add confidence intervals. Run full experiment matrix (40 runs).
Week 5:   Produce all 6 figures. Write Sections 4 and 5 (design + evaluation).
Week 6:   Write Sections 1, 2, 3, 6, 7 (intro, background, related work, discussion, conclusion).
Week 7:   Internal review. Fix figures. Tighten writing.
Week 8:   Submit to HotCarbon or e-Energy.
```

---

## The One Sentence to Keep in Mind

> You are not publishing an algorithm. You are publishing the platform that lets the field finally compare algorithms fairly — and the first study it enables.

Everything in this document serves that sentence.
