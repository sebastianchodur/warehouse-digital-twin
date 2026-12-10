# Warehouse Digital Twin + AI Dispatcher: plan

Status: draft for review, 2026-12-10. Nothing is built yet.

## 1. Goal

A simulated warehouse that runs in real time in the browser. Optimization solvers improve slotting, pick routes and dock schedules. A dispatcher agent answers questions in Slovak or English by calling the simulation and the solvers as tools.

The core rule: **the language model never computes a number.** The simulation and the solvers compute; the agent picks tools, reads their results and explains them. Every number in an answer must appear in a tool result from the same conversation and cite a scenario id. A deterministic checker enforces this after every answer.

Done means: `docker compose up` opens the UI with a running warehouse. I ask "Truck from Žilina is 3 hours late. What happens to today's outbound orders and what do you recommend?" The agent forks the current state and runs three scenarios: do nothing, re-sequence docks, re-slot fast movers. It compares their KPIs and recommends one with numbers. After I approve it in the UI, the KPIs change. The README shows measured numbers that one script reproduces.

## 2. Architecture

```mermaid
flowchart LR
    subgraph Browser
        UI[React + PixiJS<br>floor plan, KPIs,<br>chat, scenarios]
    end
    subgraph API[FastAPI process]
        WS[WebSocket<br>live state]
        REST[REST<br>scenarios, actions]
        AG[Dispatcher agent<br>tool loop]
        LIVE[Live simulation<br>SimPy, wall-clock paced]
    end
    POOL[Scenario workers<br>process pool]
    OPT[Solvers<br>slotting, routing, docks<br>OR-Tools]
    DB[(Postgres<br>master data, orders,<br>runs, KPIs, traces)]
    CL[Anthropic API]

    UI <--> WS
    UI <--> REST
    REST --> AG
    AG <--> CL
    AG --> POOL
    AG --> OPT
    LIVE --> WS
    LIVE -- snapshot --> POOL
    POOL --> OPT
    LIVE --> DB
    POOL --> DB
    AG --> DB
```

| Package | Responsibility |
|---|---|
| `twin.domain` | Pydantic models with SAP EWM vocabulary. No I/O. |
| `twin.layout` | YAML layout to bins with coordinates and an aisle graph for distances. |
| `twin.datagen` | Seeded synthetic products, orders, inbound deliveries, truck appointments and disruptions. |
| `twin.sim` | SimPy engine, resources, KPI emitter, snapshot and fork. |
| `twin.opt` | `slotting`, `routing`, `docks`. Each module has a pure function interface, a baseline and its own tests. |
| `twin.scenarios` | Fork, run, compare and store scenarios. |
| `twin.agent` | Tool schemas, tool loop, number checker, trace logging. |
| `twin.api` | FastAPI routes, WebSocket, approval endpoints. |
| `twin.db` | SQLAlchemy models, Alembic migrations, repositories. |
| `frontend/` | React, TypeScript, Vite, Tailwind, PixiJS. |
| `benchmarks/` | Scripts that produce every number in the README. |
| `evals/` | Agent eval suite: scenarios, expected outcomes, scorer. |

## 3. Key design decisions

### 3.1 Forkable simulation

SimPy processes are Python generators and cannot be copied safely. Two options:

1. **Snapshot and rebuild.** Serialize domain state (stock per bin, open orders and tasks, resource positions, remaining time of in-flight tasks, dock occupancy, truck appointments, RNG states) into a Pydantic `Snapshot`. Rebuild a fresh SimPy environment from it.
2. **Deterministic replay.** Rebuild by replaying from the start of the day with the same seed and the same list of injected events.

I will implement **snapshot and rebuild** because it is fast from any time of day. Replay stays as a test oracle: a property test checks that "snapshot at t, rebuild, run to T" gives the same KPIs as "run straight to T".

Fair comparison between scenarios uses **common random numbers**. All exogenous input (orders, truck ETAs, disruptions) is generated up front from the seed. Each resource has its own RNG stream for stochastic durations. A scenario change therefore does not shift the random draws of unrelated processes, and the KPI difference comes from the decision, not from noise.

### 3.2 Simulation model

- Clock in seconds from 06:00, two shifts to 22:00. The live simulation is paced against wall clock at x1, x10 or x100. Scenario runs are not paced.
- Default layout from YAML: 8 aisles, 2 sides, 42 bays, 3 levels, about 2,000 bins, 6 dock doors, one cross-aisle at each end.
- Travel distance is the shortest path on the aisle graph, not a straight line. Solvers and simulation use the same distance function.
- Processes: inbound unloading, putaway, replenishment (simplified), wave release, picking, packing as a fixed time, staging, truck loading.
- Resources: forklifts (putaway, loading) and pickers, each with speed, shift and optional battery. Aisle congestion uses a simple blocking model: limited capacity per aisle segment.
- Disruptions: late truck, forklift breakdown, rush order. Each can be injected at any time from the UI or by the agent.
- Invariants checked in tests and asserted at run time in debug mode: no negative stock, no bin above capacity, no dock door with two trucks at once, every order line picked at most once.

### 3.3 KPI definitions

These are fixed before any code, so later results cannot drift into convenient definitions.

| KPI | Definition |
|---|---|
| Orders per hour | Orders fully loaded in the last 60 simulated minutes |
| On-time order % | Orders loaded before their truck's departure cutoff, over orders due so far |
| Avg pick travel | Metres walked or driven per picked order line |
| Dock waiting time | Truck arrival to dock assignment, average in minutes |
| Dock utilization | Occupied door time over available door time |
| Forklift utilization | Busy time over shift time |
| Backlog | Order lines released but not yet loaded |

### 3.4 Solvers and baselines

| Solver | Method | Baseline | Measured on |
|---|---|---|---|
| Slotting | Velocity and affinity score. Co-ordered products are clustered, then a min-cost assignment places clusters near the dock, with weight, level and capacity constraints. `max_moves` limits the move list, because moves cost labour. | Current slotting from data generation (products placed in arrival order) | Travel per order line on a **held-out day**. Slotting is learned from days 1 to N and evaluated on day N+1. |
| Pick routing | Orders batched by cart capacity, then OR-Tools routing (TSP per batch) over the aisle-graph distance matrix | S-shape route per single order, the usual warehouse rule of thumb | Total travel distance and time for the same orders |
| Dock scheduling | CP-SAT: interval variables per truck, NoOverlap per door, release at ETA, objective = weighted waiting + lateness against departure cutoff | FIFO by arrival | Total waiting and late minutes, including after ETA changes |

Benchmarks run over 10 fixed seeds and report mean, minimum and maximum. If a solver does not beat its baseline on some seed, the README says so. One command, `uv run python benchmarks/run_all.py`, writes `benchmarks/results.json` and the README table.

### 3.5 Agent

- Anthropic Messages API with tool use, streaming. Model and effort come from `.env` (`DISPATCHER_MODEL`, `DISPATCHER_EFFORT`). The default model is chosen in M4 based on the eval suite, and the comparison goes in `DECISIONS.md`.
- Tools: `get_kpis`, `get_state_summary`, `list_disruptions`, `fork_scenario`, `run_scenario`, `compare_scenarios`, `optimize_slotting`, `optimize_pick_routes`, `reschedule_docks`, `propose_action`, `apply_action`. Each tool has a Pydantic input model and a JSON schema generated from it.
- `compare_scenarios` returns differences and percentages already computed, so the agent never needs arithmetic.
- **Number checker.** After each answer, code extracts every number and checks that it appears in a tool result of the same turn, allowing for rounding and unit formatting. It also checks that each scenario mentioned exists. On failure the agent gets one repair round. If the repair also fails, the UI marks the answer as unverified.
- **Approval.** `propose_action` stores a pending action with before and after KPIs from a scenario run. Only the UI endpoint `POST /actions/{id}/approve` can mark it approved, and the agent has no tool for that. `apply_action` refuses anything that is not approved. Applying an action changes the live simulation and is logged.
- **Missing data.** If a question needs data the tools cannot give, the agent says what is missing and does not estimate.
- **Trace.** Every model call and tool call goes to `agent_trace` with input, output, latency, tokens and cost. The UI has a debug panel for it.
- **Language.** The agent answers in the language of the question, Slovak or English.

### 3.6 Data model (Postgres)

Master data: `warehouse`, `storage_type`, `aisle`, `storage_bin`, `product`, `resource`, `dock_door`.
Transactions: `inbound_delivery`, `outbound_order`, `outbound_order_line`, `wave`, `picking_task`, `handling_unit`, `truck_appointment`.
Runs: `sim_run`, `scenario` (parent, fork time, changes, seed), `kpi_sample` (run, time, KPI values), `action` (status: proposed, approved, applied, rejected), `agent_trace`.

The live simulation keeps its state in memory and writes KPI samples and finished runs to Postgres. It does not do a database round trip per simulation event, because that would cost speed without any benefit to the demo.

### 3.7 Frontend

- Floor plan in PixiJS: bins colored by ABC class or fill level, forklifts and pickers moving along their routes, docks with truck status, travel heatmap.
- The server sends a full state on connect, then diffs about 10 times per second. Movement between updates is interpolated in the browser.
- Right panel: KPI values with sparklines from real samples.
- Chat: streamed answers, tool calls as small expandable rows showing input and output, scenario ids as links to the comparison view.
- Scenario comparison: KPI table and chart, with the recommended scenario marked.
- Approval dialog with before and after KPIs. Nothing is applied without it.
- Time controls: play, pause, x1, x10, x100, jump to the next disruption.
- Dark and light theme. It follows our design rules: no glow, no gradients, no badges, no emoji icons, one typeface in two weights, white or plain tiles with color only on a number that needs action.

## 4. Repository layout

```
warehouse-digital-twin/
  backend/
    src/twin/{domain,layout,datagen,sim,opt,scenarios,agent,api,db}/
    tests/
    alembic/
    pyproject.toml
  frontend/
  config/warehouse.yaml
  benchmarks/
  evals/
  docs/{PLAN.md,DECISIONS.md,architecture.md}
  docker-compose.yml
  .github/workflows/ci.yml
  .env.example
  README.md
```

## 5. Milestones

Each milestone ends with tests passing, a commit on `main`, and a short note of what works.

| # | Scope | Done when |
|---|---|---|
| M1 | Repository, uv, Postgres in Compose, Alembic, domain models, YAML layout, aisle-graph distances, data generator, SimPy engine with inbound, putaway, picking and loading, KPI emitter | A simulated day runs headless with a fixed seed, KPIs are written to Postgres, invariant tests pass, and two runs with the same seed are identical |
| M2 | Slotting and pick-route solvers with baselines, benchmark script | `benchmarks/run_all.py` prints measured improvements over 10 seeds |
| M3 | Dock scheduling, disruption injection, snapshot and fork, scenario runner in a process pool | Fork-equals-continue property test passes, and the late-truck scenario runs as three forks with a comparison |
| M4 | Agent tools, tool loop, number checker, approval flow, trace table, FastAPI endpoints | The late-truck question works through the API, and an unapproved action cannot be applied (tested) |
| M5 | Frontend: floor plan, KPIs, chat, comparison, approval, time controls, themes | Full flow works in the browser, checked by screenshots on a laptop-sized and a narrow window |
| M6 | Eval suite (20+ cases), GitHub Actions, Compose polish | CI is green and the eval score is printed |
| M7 | README with diagram, GIF, measured results, deployment section (SAP EWM integration points, security, GDPR) | A clean clone plus `docker compose up` gives the demo |

Cut order if time runs out: RAG over SOPs, heatmap, battery model, multilingual. Never cut: measured benchmark, approval flow, eval suite, animated floor plan.

## 6. Testing and CI

- Unit tests: layout and distances, data generator determinism, each solver (feasibility, constraints respected, determinism with seed, not worse than baseline on fixed instances).
- Simulation tests: invariants, same seed gives the same result, fork equals continue.
- API tests with a test database.
- Agent tests without the API: tool schemas, the number checker on prepared answers, and the approval rule.
- Agent eval suite against the real model: 20+ cases scoring correct tool choice, numbers matching tool output, no invented figures, refusal when data is missing, and the answer language.
- CI: ruff, mypy, pytest, frontend type-check and build on every push. The agent eval calls the paid API, so it runs on manual trigger and on a weekly schedule, and only when the `ANTHROPIC_API_KEY` secret is set in the repository. Pushes also run the eval scorer on recorded transcripts, which costs nothing.

## 7. Risks

| Risk | Mitigation |
|---|---|
| **Schedule.** This is the largest project so far. The calendar had one day for P6 (13 Dec), then the portfolio website (14 to 16 Dec), Seviti website (17 Dec), CV (21 Dec) and LinkedIn (22 Dec). | M1 to M4 give a working backend that can be shown. The portfolio website can launch with P1 to P5 and add P6 when it is done. Sebastián decides the dates. |
| Fork correctness, especially in-flight tasks and RNG state | Snapshot only at event boundaries, plus the fork-equals-continue property test from M3 on |
| Solver run time blocks the live simulation | Solvers and scenarios run in a process pool, with time limits on CP-SAT and routing |
| Slotting is a quadratic assignment problem and too slow to solve exactly | Clustering plus linear assignment plus `max_moves`. The method is described as a heuristic, not as optimal. |
| Benchmark gains that come from the generator, not the solver | Held-out day for slotting, 10 seeds, minimum and maximum reported, baselines that the industry actually uses |
| The agent invents or recalculates numbers | Precomputed deltas in tools, the deterministic number checker, and eval cases that target exactly this |
| Browser performance with 2,000 bins and moving resources | Static bin layer drawn once, only moving sprites update, diffs instead of full state |
| 8 GB RAM on the development Mac with Docker, Node and the simulation | Small Postgres settings, a fixed-size process pool (2 workers by default) |
| API cost of eval runs | Eval on demand, token and cost logged per case |

## 8. Open points for Sebastián

1. **Dates.** Should P6 move the portfolio website and later steps, or should the website launch with P1 to P5 first?
2. **Repository name.** Proposed: `warehouse-digital-twin`, public on GitHub like P1 to P5. I create it after the plan is approved.
3. **CI eval secret.** For the eval to run in GitHub Actions, you add `ANTHROPIC_API_KEY` as a repository secret yourself. I never handle the key.
