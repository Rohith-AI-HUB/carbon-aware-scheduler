# Carbon-Aware Scheduler — Comprehensive Analysis

> **Scope:** This document provides a full dual analysis covering (1) the academic survey paper `Paper.docx` — *"Real-Time Carbon-Aware Workload Scheduling: A Systematic Review 2021–2026"* — and (2) the accompanying `carbon-aware-scheduler` codebase. It then cross-maps the two to assess how well the implementation aligns with the state-of-the-art as established by the survey.

---

## Part 1 — Paper Analysis: "Real-Time Carbon-Aware Workload Scheduling" (2021–2026)

### 1.1 Overview

The paper is a **systematic literature review (SLR)** following PRISMA 2020 guidelines. It synthesises **60 peer-reviewed contributions** published between January 2021 and May 2026, retrieved from IEEE Xplore, ACM Digital Library, Springer Link, ScienceDirect, arXiv, and USENIX. From an initial 1,247 candidates, 60 papers were included after de-duplication and full-text screening. Inter-rater reliability was measured at Cohen's κ = 0.84 (strong agreement).

**Core claim:** Real-time carbon-aware workload scheduling (RCAWS) is mature enough for production deployment (evidenced by Google, Meta, and Microsoft deployments), yet critical research gaps limit its full potential.

---

### 1.2 Five Thematic Pillars

The survey organises the literature into five pillars, each summarised below.

#### Pillar 1 — Carbon Intensity Signals and Forecasting

**What it covers:**
- Definition of grid carbon intensity (gCO2e/kWh) using *location-based marginal carbon intensity* (LBMCI) rather than average or market-based metrics
- Global asymmetry: European grid operators (UK ESO, REE Spain, RTE France) publish 30-minute resolution 96-hour forecasts; large parts of Asia and Africa have no machine-readable signal
- Short-term forecasting methods:
  - **Gaussian Process Regression (GPR)** — Cao et al. (2021) — MAPE 8.3% at 6-hour horizon using calendar priors
  - **Transformer-based CarbonCast** — Zhang et al. (2022) — MAPE 6.7% at 24 h, 11.2% at 48 h; uses NWP inputs + conformal prediction uncertainty bands
  - **Bayesian ensemble (Leafcloud)** — Wiesner et al. (2022) — 18% RMSE improvement via model averaging across 12 European data centres
  - **LSTM for edge microgrids** — Maji et al. (2022) — 15-minute granularity, MAPE < 12% for solar-powered edge sites
- Standardisation: Green Algorithms framework (Lannelongue et al., 2021), CarbonAware SDK (GSF 2023), codecarbon Python library
- Accuracy threshold: point forecast alone leads to sub-optimal decisions in 23% of scheduling intervals — uncertainty quantification is critical

**Key insight for the field:** Without reliable, regional, high-frequency forecasts the scheduler cannot look ahead and temporal shifting degenerates into a reactive, near-real-time-only strategy.

---

#### Pillar 2 — Temporal Workload Shifting

**What it covers:**
- Foundational insight: batch/delay-tolerant workloads (~30–40% of cloud compute) can be deferred to low-carbon windows without violating deadlines
- **Google production deployment** (Radovanović et al., 2022): 37% carbon reduction, median delay < 4 hours — established viability at scale
- **Wilson et al. (2021)**: formalised as multi-period stochastic optimisation; threshold policies within 5% of offline oracle when forecast horizon > 6 hours
- **Myth** (Hanafy et al., 2023): SLURM + WattTime, 24-hour look-ahead, 41% carbon reduction on HPC traces with hard deadline enforcement
- **GreenCloud** (Souza et al., 2023): serverless FaaS, sub-minute granularity, 29% carbon reduction, P99 latency < 200 ms overhead
- **CarbonScaler** (Li et al., 2023): ML training, dynamic GPU allocation, 43% carbon reduction with only 8% wall-clock overhead
- **Demand response integration** (Fridgen et al., 2021): temporal shifting as electricity-market demand flexibility — dual economic incentive
- **Latency-sensitive workloads**: carbon-aware quality degradation (Lechowicz et al., 2023) — 22% carbon reduction with 15% imperceptible quality reduction; MPC autoscaling (Bashir et al., 2021) — 19% reduction at 99.9% SLO

**Key quantitative finding:** Temporal shifting achieves the **highest median carbon reduction at 41%** but requires the greatest workload flexibility.

---

#### Pillar 3 — Spatial Workload Migration

**What it covers:**
- **Network flow optimisation** (Zheng et al., 2022): 52% carbon reduction across 20 global DCs
- **Meta production deployment** (Acun et al., 2023): two-tier system (global NSGA-style allocator + local queue managers), 7 continental regions, 28% annual carbon reduction, 3% extra network egress cost
- **Data gravity** (Wiesner et al., 2023): carbon break-even distance ~2,000 km for data-intensive workloads — spatial shifting can be counterproductive beyond this threshold
- **Three-tier edge-cloud offloading** (Islam et al., 2022): IoT applications, 34% carbon reduction vs latency-greedy
- **Federated learning** (Patel et al., 2022): privacy-preserving cohort selection by local CI, 31% carbon reduction without accuracy loss
- **Kubernetes Kepler plugin** (Barr et al., 2023): open-source, multi-zone pod placement
- **24/7 CFE matching** (Söder et al., 2023): requires 40% more scheduling flexibility than annual REC matching but enables 3.2× higher renewable utilisation

**Key quantitative finding:** Spatial migration achieves **median 33% carbon reduction**, applicable to broader workload classes but incurs data gravity and latency costs.

---

#### Pillar 4 — Machine Learning and Optimization Frameworks

**What it covers:**

*Deep Reinforcement Learning:*
- **CarbonRL / DQN** (Mao et al., 2022): 38% reduction, 12 pp over rule-based; requires regime-stratified experience replay due to non-stationarity
- **MARL / CTDE** (Thangaraj et al., 2022): federated DCs, avoids carbon-arbitrage congestion, 45% reduction with 15% better load balancing
- **Sim-to-real transfer** (Yang et al., 2023): domain randomisation, retains 85% of simulated savings in production
- **Decision Transformer** (Gao et al., 2023): offline RL from 18 months of production logs, 36% reduction, 99.7% SLO compliance

*Online Algorithms:*
- **Online primal-dual** (Lechowicz et al., 2023): provable competitive ratios under worst-case carbon sequences
- **Waiter** (Sukprasert et al., 2023): ski-rental paradigm with forecast accuracy guarantees — interpolates between competitive-ratio optimal and oracle performance
- **Lyapunov optimisation** (Lin et al., 2022): O(N log N) per epoch, long-run average optimality with queue stability, validated on 50,000-server traces

*Bayesian Optimisation:*
- **Multi-objective BO** (Kannan et al., 2022): 27% carbon reduction at equal or lower TCO in multi-cloud
- **Factored GP surrogate** (Hu et al., 2023): 10,000 scheduling variables within 90-second windows

**Key finding from benchmarking** (Reinhardt et al., 2023, 12 algorithms on identical traces): DRL outperforms heuristics by 8–15% on *volatile* grids but underperforms by 5–8% on *stable* grids — algorithm selection should be grid-volatility-dependent.

**Key finding from meta-analysis** (Wiesner et al., 2024): 67% of published evaluations use a single geographic region; 45% do not control for workload composition; only 12% report confidence intervals — significant reproducibility concerns.

---

#### Pillar 5 — System Co-Design and Holistic Approaches

**What it covers:**

*Infrastructure Co-Design:*
- **Embodied carbon** (Gupta et al., 2022): manufacturing carbon = 40–60% of total 5-year footprint; carbon-optimal strategy → higher utilisation and longer refresh cycles
- **Hardware selection** (Dodge et al., 2022): 30–50% ML training carbon reduction from carbon-aware procurement alone
- **Carbon-aware power capping** (Li et al., 2022): dynamic server power limits, 58% carbon reduction combined with temporal shifting (37% + 29% individually — **super-additive effect**)

*Middleware:*
- **Clover / Kubernetes operator** (Liao et al., 2022): 26% cluster carbon reduction over 6 months, no application-code changes
- **CarbonHPC** (Chien et al., 2023): SLURM/PBS Pro middleware, 35% HPC reduction, < 5% job wait time increase
- **Ecovisor** (Souza et al., 2022): per-container carbon attribution, < 3% overhead, enables tenant-specific accounting

*Multi-Stakeholder Dimensions:*
- **Cooperative game theory** (Fridgen et al., 2023): Shapley value carbon benefit allocation without cross-org data sharing
- **Fairness — CAFE** (Bashir et al., 2023): naive carbon minimisation creates "carbon inequality"; max-min fairness constraints achieve comparable carbon savings with equitable delay distribution
- **Geographic equity** (Lannelongue et al., 2023): concentrating workloads in renewable-rich regions raises environmental justice concerns

*Integrated Systems:*
- **Solar MPC** (Wescott et al., 2022): joint optimisation of scheduling + battery dispatch + solar curtailment, 73% operational carbon reduction
- **Parasol revisited** (Goiri et al., 2021): solar-battery-compute co-optimisation at commercial scale for batch workloads
- **Microsoft integrated system** (Narayanan et al., 2023): temporal + spatial + renewable procurement combined: 65% total reduction vs 37% temporal alone + 28% spatial alone — **super-additive, 65% > 65% theoretical maximum of independent contributions**

---

### 1.3 Cross-Cutting Discussion

#### Meta-Analysis of Carbon Reduction Claims

| Strategy | Median Reduction | Best Reported | Limitation |
|---|---|---|---|
| Temporal shifting only | 41% | 73% (solar MPC) | Batch/delay-tolerant workloads only |
| Spatial migration only | 33% | 52% (network flow) | Data gravity, latency SLO |
| Combined spatio-temporal | 55–65% | 65% (Microsoft) | Infrastructure complexity |
| DRL-based | 38–45% | 45% (MARL) | Non-stationarity, sim-to-real gap |
| Embodied carbon integrated | 30–50% (hardware alone) | — | LCA data unavailability |

#### Five Critical Gaps Identified

1. **Embodied carbon integration** — only 3/60 papers include it; will represent > 75% of DC lifecycle carbon by 2030 (Shehabi et al., 2024)
2. **Multi-stakeholder fairness** — naive optimisation creates distributional inequity in job delay and geographic compute concentration
3. **Forecast robustness** — policies optimised under perfect foresight degrade sharply beyond MAPE 15%; distributionally robust optimisation (DRO) needed (Chen et al., 2024)
4. **Standardisation** — no agreed carbon signal APIs, attribution methodologies, or evaluation benchmarks; ISO/IEC/IEEE coordination needed
5. **Latency-sensitive workloads** — the majority of approaches target batch only; interactive workload mechanisms are understudied

#### Three Future Research Directions

1. RCAWS integration with **grid flexibility markets** — cloud workloads as verifiable demand response earning carbon credits
2. **Federated carbon signal infrastructure** — privacy-preserving CI data sharing to cover regions lacking grid APIs
3. **AI-native scheduling** — LLMs/foundation models as scheduling agents with natural-language policy specification, trained on global energy system dynamics

---

### 1.4 Paper Quality Assessment

| Dimension | Assessment |
|---|---|
| **Methodological rigour** | High — PRISMA 2020, κ = 0.84, 6-dimension taxonomy, member-checking |
| **Breadth** | Excellent — 60 papers, 6 databases, 5 years |
| **Quantitative depth** | Moderate — descriptive meta-analysis only (heterogeneity precluded statistical meta-analysis) |
| **Reproducibility critique** | Strong and self-aware — Wiesner et al. audit is directly cited and acknowledged |
| **Industry grounding** | Strong — Google [19], Meta [28], Microsoft [54] production deployments all analysed |
| **Recency** | Current to May 2026 |
| **Identified weaknesses** | Embodied carbon and fairness are honestly flagged as under-covered even within the survey itself |

---

## Part 2 — Project Codebase Analysis

### 2.1 Overview

The `carbon-aware-scheduler` is a **simulation-first research framework** implemented in Python 3.11. It demonstrates multi-objective task scheduling across heterogeneous edge-cloud infrastructure using the **NSGA-II evolutionary algorithm** to minimise four competing objectives: carbon emissions, SLA violations, energy consumption, and network congestion.

**Design philosophy:** Production-grade software architecture (async, Docker, ORM, Prometheus) wrapped around a research-grade simulation — bridging the gap between academic algorithms and real deployments.

---

### 2.2 Technology Stack

| Layer | Technologies |
|---|---|
| API framework | FastAPI 0.136 + Uvicorn 0.34 + Starlette 0.46 |
| Database | PostgreSQL 15 + SQLAlchemy 2.0 + asyncpg 0.31 |
| Optimisation | pymoo 0.6 (NSGA-II) + numpy 2.4 |
| Validation | Pydantic v2 + pydantic-settings |
| Observability | structlog (JSON) + prometheus-client |
| UI | Nginx + Chart.js + WebSockets |
| Migrations | Alembic 1.16 |
| Testing | pytest 8.4 + pytest-asyncio |
| Benchmarking | matplotlib 3.10 + pandas (indirect) |

---

### 2.3 System Architecture

The system is a **3-service Docker Compose stack**:

```
Nginx :8080  ──────►  FastAPI Scheduler :8000  ──────►  PostgreSQL :5432
 (Dashboard)             (8 asyncio loops)               (8 tables)
```

**8 Concurrent Simulation Loops:**

| Loop | Responsibility |
|---|---|
| SimulationClock | Authoritative discrete time source (sim-hour tracking) |
| CarbonUpdater | Periodic CI reads from 8 regional grid profiles |
| TaskGenerator | Poisson arrival + scheduled burst injection |
| NodeStateUpdater | CPU utilisation + power state simulation |
| AgingUpdater | Aging factor increments for pending tasks |
| SLAChecker | Deadline breach + starvation detection |
| MetricsFlusher | Batched time-series writes to PostgreSQL |
| WebSocketBroadcaster | Real-time dashboard updates (2s interval) |

**Scheduler Tick Cycle — 6 Phases:**

1. **Snapshot** — REPEATABLE READ isolation; build NormalisationEngine snapshot with CI forecast error noise injection
2. **Queue Drain** — EDF + aging priority into SchedulerQueue; adaptive batch sizing (3 regimes)
3. **Optimisation** — NSGA-II (batch ≥ 8, not overloaded) or Greedy fallback; 500ms budget enforced via `asyncio.wait_for`
4. **OCC Commit** — Optimistic Concurrency Control via `row_version` on nodes; retry once on conflict
5. **Aging Update** — Increment `aging_factor` for remaining PENDING tasks
6. **SLA Check** — Record violations with severity (high/medium/low) and type (deadline_miss/starvation)

---

### 2.4 Infrastructure Model

**8 Heterogeneous Compute Nodes:**

| Node | Type | Cores | Power (Idle–Max) | Latency | Grid Region | Notes |
|---|---|---|---|---|---|---|
| edge-node-01 | Edge | 4.0 | 5–15 W | 3 ms | EDGE-LOCAL-SOLAR | Solar-assisted RPi4-class |
| edge-node-02 | Edge | 8.0 | 20–65 W | 8 ms | GB-NATIONAL | Intel NUC-class |
| edge-node-03 | Edge | 16.0 | 35–120 W | 12 ms | DE-TENNET | ARM server, wind grid |
| edge-node-04 | Edge | 12.0 | 45–150 W | 15 ms | FR-RTE | Nuclear grid (lowest CI) |
| edge-node-05 | Edge | 8.0 | 30–90 W | 10 ms | NL-TENNET | Wind grid |
| cloud-node-us-east | Cloud | 16.0 | 100–350 W | 45 ms | US-PJM | AWS c5.4xlarge-equivalent |
| cloud-node-eu-west | Cloud | 16.0 | 95–320 W | 35 ms | IE-EIRGRID | GCP n2-standard-16-equivalent |
| cloud-node-ap-south | Cloud | 16.0 | 110–380 W | 78 ms | IN-GRID | Coal-heavy (highest CI) |

**8 Grid Regions — Carbon Intensity Profiles:**

| Region | Baseline CI | Renewable % | Character |
|---|---|---|---|
| FR-RTE | 85 gCO2/kWh | 72% | Nuclear-dominant — lowest CI |
| EDGE-LOCAL-SOLAR | 180 gCO2/kWh | 60% | Solar peak noon |
| IE-EIRGRID | 220 gCO2/kWh | 55% | High wind variability, 0.60 forecast confidence |
| GB-NATIONAL | 280 gCO2/kWh | 35% | Mixed, moderate wind |
| NL-TENNET | 320 gCO2/kWh | 45% | Wind-heavy |
| DE-TENNET | 420 gCO2/kWh | 40% | Volatile renewables + coal |
| US-PJM | 450 gCO2/kWh | 20% | US East — gas/nuclear mix |
| IN-GRID | 720 gCO2/kWh | 10% | Coal-heavy — highest CI |

---

### 2.5 Core Algorithms

#### NSGA-II Multi-Objective Optimisation

**Problem formulation:**
- Decision variables: N tasks × M nodes assignment vector (integers ∈ [0, M−1])
- Population: 50 individuals, 30 generations per tick
- Vectorised numpy evaluation (~50–200× faster than Python loops)

**Four Objectives (all minimised):**

| Objective | Formula | Notes |
|---|---|---|
| Carbon | Σ marginal_CI × energy_per_task | gCO2 |
| SLA violation | Σ latency_overshoot for Class A | Penalty score |
| Energy | Σ marginal energy consumed | Joules |
| Congestion | max(node_queue_fill_fraction) | 0–1 |

**Normalisation:** Min-Max to [0,1] within `_evaluate()` — critical: prevents carbon (10⁻³ scale) from being dominated by energy (10² scale).

**Genetic Operators:**
- Sampling: Integer random
- Crossover: Simulated Binary (SBX), p=0.9, η=15
- Mutation: Polynomial, η=20

#### Cost Model (Weighted Sum)

```
Cost(task, node) = w_carbon × C_norm(node)
                + w_latency × L_norm(task, node)
                + w_energy × E_norm(task, node)
                + w_congestion × Cong_norm(node)
                - aging_bonus(task)
```

Default weights: C=0.35, L=0.30, E=0.20, Cong=0.15 (sum=1.0, Pydantic-validated)

Aging bonus: `(ticks_waiting / max_runtime_ms) × 0.5`, capped at 0.5 — prevents starvation

#### Deferred Carbon Queue

Class B tasks with `carbon_sensitivity ≥ 0.7` are held until any schedulable node reaches `confidence_weighted_forecast_ci < 200 gCO2/kWh`. Force-released when `aging_factor ≥ 0.3` to prevent indefinite starvation.

#### Power Model (Non-linear Cubic)

```
P(u) = P_idle + (P_max − P_idle) × u³
```

Reflects superlinear power increase at high utilisation — empirically validated for server hardware.

#### Adaptive Batch Sizing (3 Regimes)

| Regime | Queue Depth | Behaviour |
|---|---|---|
| IDLE | < 15 tasks | Large batch, relaxed NSGA-II |
| NORMAL | 15–50 tasks | Standard batch, NSGA-II enabled |
| OVERLOAD | > 50 tasks | Minimal batch, Class A only, greedy |

#### Fallback Hierarchy

1. **NSGA-II** — batch ≥ 8 and not overloaded and within 500ms budget
2. **Greedy** — same CostModel formula, O(N×M), 10–50ms
3. **Emergency EDF** — ≥50% nodes down, pure deadline order

---

### 2.6 Database Schema

**8 Tables + 3 Materialised Views (PostgreSQL 15):**

| Table | Purpose |
|---|---|
| nodes | Static hardware + volatile runtime state (30 cols) |
| tasks | Task definitions, SLA metadata, execution results (25 cols) |
| carbon_metrics | Time-series CI readings (node × sim_timestamp) |
| energy_metrics | Time-series power & energy delta |
| scheduling_decisions | Audit trail: full cost breakdown per assignment (17 cols) |
| sla_violations | SLA breach records with severity + type |
| optimization_outputs | NSGA-II telemetry: Pareto front, hypervolume, wall time (18 cols) |
| congestion_events | Node queue saturation records |

**Critical hot-path index:** `(status, latency_class, priority)` on tasks — scheduler's main queue query.

**Concurrency safety:**
- REPEATABLE READ isolation for scheduler snapshot reads
- Optimistic Concurrency Control (OCC) via `row_version` on Node
- Single event loop for all 8 asyncio loops (no locks on hot paths)
- ProcessPoolExecutor for NSGA-II (bypasses GIL)
- Tick non-reentrancy: skip tick if previous is still running

---

### 2.7 REST API

| Category | Endpoints |
|---|---|
| Tasks | POST/GET `/api/v1/tasks`, GET `/api/v1/tasks/{id}` |
| Nodes | GET `/api/v1/nodes` |
| Metrics | GET `/api/v1/metrics/{carbon,energy,sla,scheduler/*}` |
| Scheduling | GET `/api/v1/schedule/{decisions,optimization}` |
| Simulation | GET/POST `/api/v1/simulation/{status,start,stop}` |
| Health | GET `/health/{database,scheduler,carbon,simulation}` |
| Observability | GET `/metrics` (Prometheus scrape) |
| Real-time | WS `/ws/live` (2s broadcast) |

Rate limiting: 30 requests/minute per IP (sliding window) on task submission endpoint.

---

### 2.8 Benchmarking Suite

Three scenarios compared over 24 simulated hours:

| Scenario | Algorithm | Carbon Weights | Relative Carbon Savings |
|---|---|---|---|
| Carbon-Aware (proposed) | NSGA-II + greedy fallback | C=0.35, L=0.30, E=0.20, Cong=0.15 | Baseline |
| Latency-Only | Greedy (min latency) | C=0.00, L=1.00, E=0.00, Cong=0.00 | −33.4% vs proposed |
| Random | Random feasible node | — | −45.8% vs proposed |

Output: 10 files (CSV + 9 matplotlib figures): carbon comparison, SLA rates, latency distribution, energy savings, throughput, overhead, node utilisation, hypervolume trend, composite summary.

---

### 2.9 Testing

| Suite | Tests | Coverage |
|---|---|---|
| `test_installment3_smoke.py` | 23 | Carbon engine CI bounds, power model, simulation clock |
| `test_installment4_smoke.py` | 30 | Scheduler core, ORM models, SLA checker, queue logic |

**Requires live PostgreSQL** — no mock substitution (per CONTRIBUTING.md non-negotiable rules).

---

## Part 3 — Paper-to-Project Cross-Mapping

### 3.1 What the Project Implements (Aligned with Literature)

| Paper Concept | Project Implementation | Implementation Quality |
|---|---|---|
| Location-based marginal CI | 8 grid profiles with per-region CI curves in `carbon_engine.py` | Strong |
| CI forecasting + uncertainty | Forecast confidence per region (`confidence_weighted_forecast_ci`); forecast error noise injection at snapshot time | Moderate — noise-based, not ML model-based |
| Temporal workload shifting | Deferred carbon queue: Class B tasks held until green CI window, force-released at aging threshold | Strong |
| Threshold-based deferral policy | `confidence_weighted_forecast_ci < 200 gCO2/kWh` release condition | Good, configurable |
| Multi-objective scheduling | 4-objective NSGA-II via pymoo — carbon, SLA, energy, congestion | Strong |
| Spatial awareness | 8 nodes across 5 edge and 3 cloud regions; spatial CI awareness baked into cost model | Moderate — no cross-DC migration, single-deployment simulation |
| EDF + starvation prevention | EDF priority queue + aging bonus in cost model; force-release at aging threshold | Strong |
| Adaptive scheduling | 3-regime adaptive batch sizer; 3-tier fallback (NSGA-II → greedy → emergency EDF) | Strong |
| Latency SLO enforcement | Class A tasks have hard latency constraints enforced in problem feasibility check; SLA violations recorded | Strong |
| Observability / audit trail | Full `scheduling_decisions` audit table; Prometheus metrics; structlog JSON logging | Strong |
| Reproducible evaluation | Fixed seeds; frozen ExperimentContext; 4 experiment modes (FAST/RESEARCH/STRESS/FAILURE) | Strong |
| Benchmarking vs baselines | 3-scheduler comparison (carbon-aware, latency-only, random) | Good — could add more baselines |
| Production deployment | Docker Compose, health checks, Alembic migrations, persistent volumes | Strong |
| Power modelling | Cubic non-linear power model — matches empirical server behaviour | Good |
| Carbon-aware task classes | Class A (latency-sensitive, carbon_sensitivity≈0.1) vs Class B (batch, carbon_sensitivity≈0.9) | Strong |

### 3.2 Where the Project Goes Beyond the Paper's Baseline

- **Concurrent simulation engine** with discrete-time clock: more realistic than most academic simulations which use trace replay
- **OCC with row versioning**: production-grade concurrency safety not common in research schedulers
- **WebSocket real-time dashboard**: operational visibility exceeds what most research papers implement
- **Hypervolume tracking** over NSGA-II runs: allows monitoring of multi-objective quality over time

### 3.3 What the Paper Covers That the Project Does Not Yet Implement

| Literature Gap | Paper Citation | Project Status |
|---|---|---|
| ML-based CI forecasting (GPR, transformer, LSTM) | Cao [13], Zhang [14], Maji [16] | Not implemented — uses profile-based noise injection only |
| Conformal prediction intervals for CI uncertainty | Zhang [14] | Not implemented — fixed confidence values per region |
| Cross-datacenter spatial migration | Zheng [27], Acun [28] | Not implemented — single-deployment, no inter-DC routing |
| Embodied carbon accounting | Gupta [43], Dodge [44] | Not implemented — operational carbon only |
| Fairness constraints (carbon equity) | Bashir [50] — CAFE | Not implemented — pure carbon + SLA optimisation |
| DRL-based adaptive scheduler | Mao [34], Thangaraj [35] | Not implemented — evolutionary algorithm only |
| Distributionally robust optimisation (DRO) | Chen [59] | Not implemented — deterministic objective |
| Grid flexibility market integration | Fridgen [24], [49] | Not implemented — no demand response signal |
| 24/7 CFE hourly matching | Söder [33] | Not implemented — uses average CI profiles |
| Kubernetes / container orchestration integration | Barr [32], Liao [46] | Not implemented — standalone simulation |
| Per-container carbon attribution | Souza [48] — Ecovisor | Not implemented — per-task attribution only |
| Multi-tenant carbon allocation (Shapley values) | Fridgen [49] | Not implemented |
| Carbon-aware power capping | Li [45] | Not implemented — power capping not modelled as a control knob |
| Real-time grid API integration | Anderson [12], GSF SDK | Not implemented — fully synthetic CI data |

---

### 3.4 Alignment Score Summary

| Dimension | Alignment with Literature |
|---|---|
| Core scheduling algorithm | **High** — NSGA-II is state-of-the-art for multi-objective |
| Carbon signal handling | **Medium** — profiles are realistic but not real-API-backed |
| Temporal shifting | **High** — deferred queue, aging, SLA enforcement all correct |
| Spatial shifting | **Low** — no cross-DC migration modelled |
| Fairness | **Low** — not addressed |
| Embodied carbon | **None** — operational only |
| Evaluation rigour | **Medium** — 3-baseline benchmark, but limited geographic + workload diversity |
| Production-readiness | **High** — Docker, ORM, async, health checks, observability |

---

## Part 4 — Architectural Strengths and Notable Design Decisions

### 4.1 Strengths

1. **Non-reentrancy of scheduler ticks** — skipping a tick rather than queuing it prevents backlog accumulation and is the correct production pattern
2. **OCC over pessimistic locking** — eliminates contention between scheduler and node state updater without requiring distributed locks
3. **ProcessPoolExecutor for NSGA-II** — correctly bypasses the GIL; using ThreadPoolExecutor would cause blocking
4. **Aging bonus subtracted from cost** — subtle but correct: it reduces the effective cost of stale tasks without overriding SLA weights
5. **Confidence-weighted CI forecast** — blends forecast and current CI based on per-region forecast confidence, avoiding over-reliance on potentially inaccurate forecasts
6. **REPEATABLE READ for scheduler snapshots** — ensures consistent node state within a single tick even if concurrent updates occur

### 4.2 Design Decisions Worth Noting

- `cpu_capacity` and `cpu_requirement` are **Float** (supporting fractional millicores like 0.25, 0.5) — important for edge node density
- `ExperimentContext` is frozen post-creation — enforces reproducibility across runs
- All audit FK columns use `ondelete="SET NULL"` — preserves audit trail integrity even when referenced records are deleted
- Weights are Pydantic-validated to sum to 1.0 — prevents silent misconfiguration

---

*End of Analysis — see `Pending.md` for outstanding gaps, issues, and research roadmap.*
