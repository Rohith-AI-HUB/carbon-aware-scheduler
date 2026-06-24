# Carbon-Aware Scheduler — Pending Work, Gaps, and Research Roadmap

> **Scope:** This document catalogues every identified gap, pending feature, open research question, and known limitation in the `carbon-aware-scheduler` project, cross-referenced against the survey paper `Paper.docx` and internal code analysis. Items are grouped by category and prioritised.

---

## Legend

| Priority | Meaning |
|---|---|
| **P1 — Critical** | Blocks core research claims or production correctness |
| **P2 — High** | Required to match state-of-the-art (literature-aligned) |
| **P3 — Medium** | Significant improvement to research value or usability |
| **P4 — Enhancement** | Valuable but non-blocking |

---

## Section 1 — Carbon Signal Infrastructure Gaps

### 1.1 [P1] No Real-Time Grid API Integration

**Current state:** The `carbon_engine.py` uses hardcoded 24-hour CI profile curves with injected Gaussian noise. There is no connection to any live or historical grid API.

**What the paper says:** Anderson et al. (2022) [12] documented 47 regional grid operator APIs. The Green Software Foundation released the CarbonAware SDK (2023). Wiesner et al. (2022) [15] demonstrated an 18% RMSE improvement from multi-source Bayesian ensembles.

**Gap:** The system cannot produce realistic scheduling decisions based on actual electricity grid dynamics. All CI values are synthetic.

**Required work:**
- Integrate with at least one production API (e.g., UK National Grid ESO, Electricity Maps, WattTime)
- Add `CarbonAwareAPIClient` service with polling interval matching scheduler tick rate
- Wire into `CarbonUpdater` loop as a real-data source with synthetic fallback
- Handle API rate limits, network failures, and stale data gracefully

---

### 1.2 [P2] No ML-Based CI Forecasting

**Current state:** Carbon intensity "forecasting" is implemented as `confidence_weighted_forecast_ci` — a blend of current CI and a static baseline using a per-region confidence coefficient. This is not a forecast; it is a dampened current reading.

**What the paper says:**
- Cao et al. (2021) [13]: Gaussian Process Regression, MAPE 8.3% at 6-hour horizon
- Zhang et al. (2022) [14]: Transformer-based CarbonCast, MAPE 6.7% at 24 h; **conformal prediction intervals are critical** — point forecasts alone lead to sub-optimal decisions in 23% of scheduling intervals
- Maji et al. (2022) [16]: LSTM for edge microgrids, 15-minute granularity, MAPE < 12%

**Gap:** Without a real forecast, the deferred carbon queue cannot look ahead. Tasks are deferred based on current CI, not predicted future CI windows. This is the equivalent of temporal shifting without the "temporal" part.

**Required work:**
- Implement a `CarbonForecaster` module in `simulation_engine/carbon/`
- Minimum viable: ARIMA or Exponential Smoothing on synthetic CI time series (consistent baseline)
- Preferred: LSTM or GPR model trained on ENTSO-E historical data for European regions
- Add forecast horizon parameter (default: 6 hours, configurable)
- Add uncertainty bounds (confidence intervals) per forecast step
- Wire into `SchedulerQueue` deferred release logic: release when **forecast** CI falls below threshold within lookahead window, not just current CI

---

### 1.3 [P2] No Uncertainty-Aware Scheduling

**Current state:** The NSGA-II optimiser uses point CI values. There is no representation of CI forecast uncertainty in the optimisation objective.

**What the paper says:** Zhang et al. (2022) [14]: conformal prediction intervals are necessary for safe scheduling. Turowski et al. (2023) [58]: policies optimised under perfect foresight degrade sharply when MAPE exceeds 15%. Chen et al. (2024) [59]: distributionally robust optimisation (DRO) achieves within 4% of expected-value optimisation under nominal accuracy while providing significantly better worst-case guarantees.

**Gap:** The scheduler is brittle under forecast error. If CI signals are noisy (as they are in production), the deferred queue will make poor deferral decisions.

**Required work:**
- Add `forecast_uncertainty_band` field to `CarbonMetric` model
- Modify deferred queue release condition to use `lower_confidence_bound_ci < threshold` rather than point estimate
- Add a robust variant of the cost model: `C_robust(node) = forecast_ci + k × forecast_std` (conservative upper bound)
- Expose uncertainty as a configurable parameter (`CARBON_FORECAST_PESSIMISM_FACTOR`)

---

## Section 2 — Spatial Scheduling Gaps

### 2.1 [P2] No Cross-Datacenter Migration

**Current state:** The 8 nodes are modelled as co-resident — a single scheduler assigns tasks to any of the 8 nodes freely. There is no concept of inter-datacenter network routing, data gravity, or geographic distance constraints.

**What the paper says:**
- Zheng et al. (2022) [27]: multi-DC carbon-aware scheduling as network flow optimisation — 52% carbon reduction
- Acun et al. (2023) [28] (Meta): two-tier hierarchy (global allocator + local queue managers), 28% annual carbon reduction
- Wiesner et al. (2023) [29]: **carbon break-even distance ~2,000 km** — data transfer carbon can offset migration benefits beyond this threshold

**Gap:** The project cannot model the fundamental trade-off between spatial carbon arbitrage and data transfer cost. This removes a major RCAWS dimension entirely.

**Required work:**
- Add `datacenter_id` and `region_cluster` fields to Node model
- Define inter-DC network topology (bandwidth, latency, transfer energy coefficient)
- Implement `DataGravityModel`: compute carbon cost of data transfer as function of data size × distance
- Extend `SchedulingProblem` with a fifth objective: `MigrationCarbon`
- Add global allocator tier that routes job classes across DC clusters based on 6-hour CI forecasts before local NSGA-II runs

---

### 2.2 [P3] No Edge-Cloud Carbon-Aware Offloading Policy

**Current state:** Edge and cloud nodes are treated uniformly by the NSGA-II cost function. The only differentiation is latency class (Class A prefers low-latency edge nodes due to the latency objective weight).

**What the paper says:** Islam et al. (2022) [30]: three-tier edge-cloud offloading, 34% carbon reduction vs latency-greedy. Barr et al. (2023) [32]: Kubernetes zone-aware carbon placement.

**Gap:** The scheduler does not have explicit "offload to cloud only when edge CI is unfavourable" logic. This is implicit in the cost model but not enforced as a policy.

**Required work:**
- Add `preferred_tier` field to Task (edge-first, cloud-only, any)
- Add tier-preference penalty to cost model for Class B tasks that tolerate cloud latency
- Implement explicit edge-cloud offloading heuristic as an alternative optimiser mode

---

## Section 3 — Fairness and Multi-Stakeholder Gaps

### 3.1 [P2] No Fairness Constraints

**Current state:** The optimiser minimises total carbon + SLA violations + energy + congestion. There are no fairness constraints on how delay is distributed across users or workload classes.

**What the paper says:** Bashir et al. (2023) [50] — CAFE: naive carbon minimisation creates "carbon inequality" by disproportionately delaying jobs with less flexible deadlines. Their max-min fairness constraints achieve comparable carbon reduction with equitable delay distribution.

**Gap:** The current deferred carbon queue can indefinitely delay Class B tasks from users with tighter deadline constraints relative to users with looser ones, creating unequal treatment.

**Required work:**
- Add per-user or per-tenant `max_carbon_deferral_ms` parameter to Task
- Implement CAFE-style max-min fairness: track per-user average delay and penalise decisions that increase the maximum relative delay
- Add `fairness_violation` record type to `sla_violations` table
- Add fairness metric to Prometheus: `carbon_scheduler_fairness_gini_coefficient`

---

### 3.2 [P3] No Multi-Tenant Carbon Attribution

**Current state:** Carbon attribution is per-task (carbon_cost in `scheduling_decisions`). There is no per-tenant or per-user carbon accounting.

**What the paper says:** Souza et al. (2022) [48] — Ecovisor: per-container carbon attribution with < 3% overhead. Fridgen et al. (2023) [49]: Shapley value-based carbon benefit allocation without cross-organisational data sharing.

**Required work:**
- Add `tenant_id` field to Task
- Aggregate `scheduling_decisions.carbon_cost` by tenant per simulated hour
- Add `/api/v1/metrics/carbon/tenant/{tenant_id}` endpoint
- Implement Shapley value attribution for batch runs shared across tenants

---

### 3.3 [P4] No Geographic Equity Monitoring

**What the paper says:** Lannelongue et al. (2023) [51]: spatial migration can concentrate compute in renewable-rich but economically disadvantaged regions, raising environmental justice concerns.

**Required work:**
- Tag each node with an `economic_development_index` field
- Add a compute concentration metric to benchmarking output
- Log warnings when > X% of workload is concentrated on nodes in a single economic tier

---

## Section 4 — Embodied Carbon Gap (Critical Research Gap)

### 4.1 [P2] No Embodied Carbon Accounting

**Current state:** The system only tracks and optimises **operational carbon** (energy × grid CI). Manufacturing, transport, and end-of-life carbon of compute hardware are not modelled.

**What the paper says:**
- Gupta et al. (2022) [43]: embodied carbon = 40–60% of total 5-year footprint; carbon-optimal strategy requires higher utilisation and longer hardware refresh cycles
- Dodge et al. (2022) [44]: 30–50% ML training carbon reduction from carbon-aware hardware procurement alone
- Shehabi et al. (2024) [57]: **embodied carbon will represent > 75% of DC lifecycle carbon by 2030** under aggressive grid decarbonisation

**Gap:** As grids decarbonise, the scheduler's carbon model will become increasingly wrong. Optimising for operational carbon while ignoring embodied carbon can lead to counter-productive decisions (e.g., preferring a newer, high-embodied-carbon cloud node over an older but locally solar-powered edge node).

**Required work:**
- Add `embodied_carbon_gco2` field to Node model (manufacturing + transport carbon amortised over expected lifetime)
- Add `amortised_embodied_carbon_per_hour` = `embodied_carbon_gco2 / (lifetime_hours)` to Node
- Add a fifth objective to NSGA-II: `EmbodiedCarbon = amortised_embodied_carbon_per_hour × task_duration`
- Add `embodied_carbon_contribution` column to `scheduling_decisions`
- Update benchmarking reporter to show operational vs embodied carbon breakdown

---

## Section 5 — Optimisation Algorithm Gaps

### 5.1 [P3] No DRL-Based Adaptive Scheduler

**Current state:** The optimiser is purely evolutionary (NSGA-II). There is no learned policy component.

**What the paper says:**
- Mao et al. (2022) [34] — CarbonRL: DQN, 38% carbon reduction, 12 pp over rule-based; requires regime-stratified experience replay
- Thangaraj et al. (2022) [35] — MARL/CTDE: 45% carbon reduction, avoids carbon-arbitrage congestion
- Yang et al. (2023) [36]: sim-to-real domain randomisation — 85% of simulated savings retained in production
- Reinhardt et al. (2023) [55] benchmarking: **DRL outperforms heuristics by 8–15% on volatile grids** but underperforms on stable grids

**Gap:** For high-volatility grids (IN-GRID, DE-TENNET, IE-EIRGRID), a DRL policy could outperform NSGA-II. The current architecture provides the ideal simulation environment to train such a policy.

**Required work:**
- Implement `DRLOptimizer` as an alternative to `NSGA2Optimizer` (same interface)
- Use the existing simulation engine as a training environment (Gym-compatible wrapper)
- State space: current CI per node, queue depth, node utilisation, simulated hour, aging factors
- Action space: task-to-node assignment
- Reward: −(carbon_cost + SLA_penalty × w_sla)
- Implement regime-stratified experience replay buffer (low/medium/high CI regimes)
- Add `OPTIMIZER_TYPE=nsga2|greedy|drl` environment variable

---

### 5.2 [P3] Greedy Fallback Is Not Competitive on Stable Grids

**Current state:** The greedy fallback uses the same cost model as NSGA-II but scans assignments sequentially rather than jointly optimising them.

**What the paper says:** Reinhardt et al. (2023) [55]: on stable, predictable grid conditions, simpler heuristics outperform DRL by 5–8%. This implies that the greedy fallback — when invoked on stable grids — may actually be near-optimal.

**Gap:** The system has no mechanism to select the greedy policy over NSGA-II when grid conditions are stable. It always prefers NSGA-II (for batch ≥ 8), paying the compute cost without necessarily gaining quality.

**Required work:**
- Add `grid_volatility_index` computation in `CarbonUpdater`: rolling std of CI over last N readings
- Pass to `SchedulerTickLoop` as context
- Add `NSGA2_MIN_GRID_VOLATILITY` threshold: use greedy on stable grids, NSGA-II on volatile grids
- Log volatility regime in `optimization_outputs`

---

### 5.3 [P3] No Theoretical Performance Guarantees

**Current state:** The scheduler's carbon reduction is measured empirically against random and latency-only baselines. There is no competitive ratio analysis.

**What the paper says:**
- Lechowicz et al. (2023) [38]: online primal-dual algorithms with provable competitive ratios under worst-case CI sequences
- Sukprasert et al. (2023) [39] — Waiter: ski-rental paradigm with forecast accuracy guarantees; interpolates between competitive ratio and oracle performance

**Required work:**
- Add a formal worst-case carbon intensity sequence generator to the test suite
- Implement the Waiter algorithm as a fourth benchmark comparator
- Measure empirical competitive ratio against offline optimal (computed post-hoc)

---

## Section 6 — Evaluation Rigour Gaps

### 6.1 [P1] Evaluation Uses Only Synthetic CI Data

**Current state:** All 8 grid profiles are handcrafted 24-hour curves. The benchmarking suite runs these identical profiles every time.

**What the paper says:** Wiesner et al. (2024) [56]: **67% of published evaluations use CI traces from a single region; 45% don't control for workload composition; only 12% report confidence intervals** — a reproducibility crisis.

**Gap:** The project's benchmarking results are not reproducible against external baselines and cannot be compared to literature-reported figures. The carbon reduction numbers (33.4%, 45.8%) are relative to synthetic baselines, not real-world traces.

**Required work:**
- Add support for loading real CI trace files (CSV format compatible with Electricity Maps export)
- Bundle at least 3 real regional CI traces from public sources (e.g., ENTSO-E transparency platform)
- Add confidence intervals to all benchmark output figures (bootstrap resampling over multiple random seeds)
- Add `--trace-file` CLI argument to `run_benchmarks.py`
- Report MAPE of internal CI model vs held-out real traces

---

### 6.2 [P2] Only 3 Benchmark Comparators

**Current state:** The benchmark compares carbon-aware NSGA-II against latency-only greedy and random.

**What the paper says:** Reinhardt et al. (2023) [55] compared 12 algorithms on identical traces. A fair evaluation should include at minimum: round-robin, EDF-only, threshold-based (Wilson et al. [20]), and at least one DRL baseline.

**Required work:**
- Add `ThresholdScheduler` (Wilson et al. [20] policy): schedule when CI < dynamic percentile threshold
- Add `EDFScheduler`: pure Earliest Deadline First, ignoring carbon
- Add `RoundRobinScheduler`: uniform distribution across available nodes
- Add these to `benchmarks/config.py` as additional scenarios
- Add per-algorithm confidence interval reporting

---

### 6.3 [P2] No Workload Diversity Evaluation

**Current state:** The simulation uses a fixed 35/65 Class A/B split with a Poisson arrival process and fixed burst hours (8, 13, 17, 22).

**What the paper says:** 45% of reviewed evaluations do not control for workload composition effects (Wiesner et al., 2024 [56]).

**Required work:**
- Add workload composition sweep to benchmarks: vary Class A fraction from 10% to 90%
- Add synthetic trace types: HPC-heavy (low interactivity), web-service-heavy (high interactivity), ML-training-heavy
- Measure carbon reduction sensitivity as a function of batch fraction (expected: higher batch fraction → higher achievable carbon reduction)
- Report results stratified by workload class

---

## Section 7 — SLA and Latency-Sensitive Workload Gaps

### 7.1 [P2] No Carbon-Aware Quality Degradation for Interactive Workloads

**Current state:** Class A (latency-sensitive) tasks are treated as binary: either they meet their latency SLO or they violate it. There is no gradual quality degradation mechanism.

**What the paper says:** Lechowicz et al. (2023) [25]: carbon-aware quality degradation in video streaming — 15% imperceptible quality reduction enables 22% carbon reduction. Bashir et al. (2021) [26]: MPC autoscaling with carbon signals at 99.9% SLO compliance.

**Required work:**
- Add `quality_level` field to Task (1.0 = full quality, configurable minimum)
- Add carbon-sensitivity override for Class A tasks: when CI > threshold, execute at reduced quality tier
- Track `actual_quality_level` in `scheduling_decisions`
- Add `quality_adjusted_carbon_savings` metric to benchmarking output

---

### 7.2 [P3] SLA Violation Severity Is Coarse

**Current state:** SLA violations are classified as high/medium/low severity by deadline overshoot percentage. There is no differentiation by user impact or economic cost.

**Required work:**
- Add `economic_penalty_per_ms` to Task (operator-defined SLA pricing)
- Compute `economic_sla_cost` in `sla_violations` table
- Add economic SLA cost as a configurable fifth objective weight
- Add per-deadline-class SLA compliance chart to benchmarking output

---

## Section 8 — Infrastructure and Deployment Gaps

### 8.1 [P3] No Kubernetes Integration

**Current state:** The system runs as a Docker Compose stack. It has no integration with container orchestration platforms.

**What the paper says:** Barr et al. (2023) [32]: carbon-aware Kubernetes plugin contributed to CNCF Kepler. Liao et al. (2022) [46] — Clover: Kubernetes operator, 26% carbon reduction, no application-code changes.

**Required work:**
- Create a `kubernetes/` directory with Helm chart for the full stack
- Add `KubernetesNodeAdapter` that reads node utilisation from Kubernetes Metrics API
- Implement pod placement webhook that calls the scheduler API before pod scheduling
- Add zone-level CI mapping for Kubernetes node zones

---

### 8.2 [P4] No Grid Flexibility Market Integration

**What the paper says:** Fridgen et al. (2021) [24]: temporal shifting as electricity-market demand flexibility creates dual economic incentives. Narayanan et al. (2023) [54]: RCAWS integration with demand response achieves super-additive carbon reductions.

**Required work:**
- Add `demand_response_signal` field to simulation (binary: grid is requesting demand reduction)
- When demand_response=True: increase deferred queue threshold + reduce batch targets
- Log demand response participation events
- Add demand response signal injection to benchmark scenarios

---

### 8.3 [P4] No Carbon Credit Tracking

**Required work:**
- Add `carbon_credits_earned` field to `scheduling_decisions` (tasks deferred during high-carbon periods earn notional credits)
- Expose carbon credit balance via API
- Add to benchmarking report: total carbon credits earned vs carbon emitted

---

## Section 9 — Code Quality and Technical Debt

### 9.1 [P1] Test Coverage Is Smoke-Test Only

**Current state:** `tests/` contains two smoke test files (23 + 30 tests). There are no integration tests for the full scheduler tick cycle end-to-end, no load tests, and no chaos/failure scenario tests.

**Required work:**
- Add `tests/integration/test_scheduler_tick.py`: full tick cycle (snapshot → queue drain → optimise → OCC commit → SLA check) against a live test DB
- Add `tests/integration/test_occ_conflict.py`: concurrent node write simulation, verify row_version conflict handling
- Add `tests/load/test_scheduler_throughput.py`: measure tick throughput at 50/100/200 tasks in queue
- Add `tests/chaos/test_node_failure.py`: set ≥50% nodes unavailable, verify emergency EDF fallback activates
- Add `tests/chaos/test_optimizer_timeout.py`: mock NSGA-II to exceed 500ms, verify greedy fallback

---

### 9.2 [P2] No Seed Data for Multiple Experiment Modes

**Current state:** `scripts/seed_nodes.py` seeds 8 nodes with fixed hardware specs. There is only one node configuration.

**Required work:**
- Add `--scenario homogeneous|heterogeneous|edge-heavy|cloud-heavy` to seed script
- Add 4 node configurations to reflect different deployment topologies
- Add matching workload profiles (HPC-heavy, IoT-heavy, mixed)

---

### 9.3 [P3] Benchmarking Suite Is Not Parameterised by External CI Traces

**Current state:** `benchmarks/runner.py` always uses the internal simulation engine with synthetic CI.

**Required work:**
- Add `--real-traces` flag that loads CI data from files instead of synthetic engine
- Ensure benchmark output is deterministic given same random seed + trace file

---

### 9.4 [P3] Dashboard Has No Historical Replay

**Current state:** The `index.html` dashboard shows only live data via WebSocket. There is no ability to replay a completed simulation.

**Required work:**
- Add `GET /api/v1/simulation/replay?run_id=X` endpoint that re-broadcasts historical simulation data at configurable speed
- Add replay controls to dashboard (play/pause/speed)

---

### 9.5 [P4] No API Authentication or Multi-Tenancy

**Current state:** All API endpoints are open (rate-limited only).

**Required work:**
- Add JWT bearer token authentication to FastAPI
- Add `tenant_id` claim extraction from JWT
- Scope task submission and query endpoints to tenant
- Add admin endpoints for cross-tenant metrics (protected by role claim)

---

## Section 10 — Research Extension Roadmap

Based on the survey paper's identified priority research directions, the following extensions are ordered by expected research impact:

### Priority 1 — Forecast-Driven Deferred Queue

Implement ML CI forecasting (LSTM/GPR) + uncertainty-aware deferred release. This is the highest-leverage improvement: it directly converts the current reactive system into a proactive temporal shifter — the core RCAWS value proposition.

**Expected carbon reduction gain:** +8–15% over current deferred queue (Wilson et al. [20]: near-optimal within 5% of oracle with 6-hour horizon).

### Priority 2 — Embodied Carbon in NSGA-II Objective

Add embodied carbon as a fifth objective. This future-proofs the scheduler as grids decarbonise and positions the project at the frontier of RCAWS research (only 3/60 reviewed papers do this).

**Expected research impact:** High — fills the most critical gap identified by the survey.

### Priority 3 — Real CI Trace Integration + Confidence Intervals in Benchmarks

Add Electricity Maps or ENTSO-E trace support + bootstrap confidence intervals to benchmark figures. This makes reported carbon reduction numbers comparable to literature and addresses the reproducibility crisis identified by Wiesner et al. [56].

### Priority 4 — CAFE-Style Fairness Constraints

Add max-min fairness to the NSGA-II problem. Required before the system could be used in any multi-tenant context.

### Priority 5 — Cross-DC Migration Tier

Add a global allocation tier above the current per-deployment NSGA-II. Needed to claim spatial RCAWS benefits (median 33% reduction in literature).

### Priority 6 — DRL Adaptive Scheduler

Use the simulation engine as a Gym training environment. Implement DRL as a switchable optimiser mode, selected automatically based on grid volatility index.

---

## Summary Table

| # | Gap | Category | Priority | Effort |
|---|---|---|---|---|
| 1.1 | Real-time grid API integration | Carbon Signal | P1 | High |
| 1.2 | ML-based CI forecasting | Carbon Signal | P2 | High |
| 1.3 | Uncertainty-aware scheduling (DRO) | Carbon Signal | P2 | Medium |
| 2.1 | Cross-datacenter migration | Spatial | P2 | Very High |
| 2.2 | Explicit edge-cloud offloading policy | Spatial | P3 | Low |
| 3.1 | Fairness constraints (CAFE) | Fairness | P2 | Medium |
| 3.2 | Multi-tenant carbon attribution | Fairness | P3 | Low |
| 3.3 | Geographic equity monitoring | Fairness | P4 | Low |
| 4.1 | Embodied carbon accounting | Research | P2 | Medium |
| 5.1 | DRL adaptive scheduler | Algorithm | P3 | Very High |
| 5.2 | Grid-volatility-based algorithm selection | Algorithm | P3 | Low |
| 5.3 | Theoretical competitive ratio analysis | Algorithm | P3 | Medium |
| 6.1 | Real CI traces in benchmarks | Evaluation | P1 | Medium |
| 6.2 | Additional benchmark comparators | Evaluation | P2 | Low |
| 6.3 | Workload diversity evaluation | Evaluation | P2 | Low |
| 7.1 | Quality degradation for interactive workloads | SLA | P2 | Medium |
| 7.2 | Economic SLA cost model | SLA | P3 | Low |
| 8.1 | Kubernetes integration | Deployment | P3 | High |
| 8.2 | Grid flexibility market integration | Deployment | P4 | High |
| 8.3 | Carbon credit tracking | Deployment | P4 | Low |
| 9.1 | Integration + chaos + load tests | Quality | P1 | Medium |
| 9.2 | Multiple node seed scenarios | Quality | P2 | Low |
| 9.3 | External CI trace support in benchmark runner | Quality | P3 | Low |
| 9.4 | Dashboard historical replay | Quality | P3 | Medium |
| 9.5 | API authentication + multi-tenancy | Quality | P4 | Medium |

---

## Critical Path (Minimum to Publish)

To bring the project to a standard suitable for academic publication in the RCAWS domain, the following items form the critical path:

1. **[6.1] Real CI traces** — without real-world data, results cannot be compared to any published baseline
2. **[6.2] Add threshold + EDF baselines** — needed for a complete apples-to-apples comparison
3. **[9.1] Integration tests for scheduler tick** — required to claim correctness of the NSGA-II + OCC pipeline
4. **[1.2] CI forecast module** — required to demonstrate look-ahead temporal shifting (the core RCAWS claim)
5. **[4.1] Embodied carbon objective** — positions the work at the research frontier and addresses the survey's most cited gap
6. **[6.3] Workload diversity sweep** — needed to characterise conditions under which the scheduler performs well vs poorly

Completing items 1–6 would yield a full-length research paper contribution at ACM SoCC, IEEE CLOUD, or ACM e-Energy calibre venues.

---

*End of Pending Analysis — see `Analyse.md` for the full paper and codebase analysis.*
