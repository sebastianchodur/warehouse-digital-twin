# Logistics Control Tower: plan

Working name in the repository: Warehouse Digital Twin + AI Dispatcher.
Status: approved 2026-12-10 (option C: a network of sites on a map, with one hub warehouse simulated in detail).

## 1. Goal

A logistics control tower that runs in real time in the browser. It has two levels:

1. **Network.** A map of Slovakia and Czechia with several warehouses, customers and a truck fleet. Trucks drive real road distances. A routing solver plans the tours.
2. **Hub.** One warehouse, the hub in Žilina, is simulated in detail: inbound, putaway, picking, docks and outbound. Clicking it on the map opens an animated floor plan.

Optimization solvers improve slotting, pick routes, dock schedules and truck tours. A dispatcher agent answers questions in Slovak or English by calling the simulation and the solvers as tools.

The core rule: **the language model never computes a number.** The simulation and the solvers compute; the agent picks tools, reads their results and explains them. Every number in an answer must appear in a tool result from the same conversation and cite a scenario id. A deterministic checker enforces this after every answer.

Done means: `docker compose up` opens the UI with the network running. I ask "Truck from Žilina is 3 hours late. What happens to today's outbound orders and what do you recommend?" The agent forks the current state and runs scenarios such as do nothing, re-sequence docks, re-plan tours, and re-slot fast movers. It compares their KPIs and recommends one with numbers. After I approve it in the UI, the KPIs change on the map and in the hub. The README shows measured numbers that one script reproduces.

## 2. Architecture

```mermaid
flowchart LR
    subgraph Browser
        UI[React<br>network map, hub floor plan,<br>KPIs, chat, scenarios]
    end
    subgraph API[FastAPI process]
        WS[WebSocket<br>live state]
        REST[REST<br>scenarios, actions]
        AG[Dispatcher agent<br>tool loop]
        LIVE[Live simulation<br>network + hub in one SimPy clock]
    end
    POOL[Scenario workers<br>process pool]
    OPT[Solvers<br>slotting, pick routes,<br>docks, truck tours]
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
| `twin.layout` | YAML layout to storage bins with coordinates, and exact walking distances along aisles. |
| `twin.network` | Sites, customers, road travel-time matrix, fleet. |
| `twin.datagen` | Seeded synthetic products, orders, deliveries, truck appointments and disruptions. |
| `twin.sim` | SimPy engine for the hub and the network, KPI emitter, snapshot and fork. |
| `twin.opt` | `slotting`, `routing`, `docks`, `tours`. Each has a pure function interface, a baseline and its own tests. |
| `twin.scenarios` | Fork, run, compare and store scenarios. |
| `twin.agent` | Tool schemas, tool loop, number checker, trace logging. |
| `twin.api` | FastAPI routes, WebSocket, approval endpoints. |
| `twin.db` | SQLAlchemy models, Alembic migrations. |
| `frontend/` | React, TypeScript, Vite, Tailwind, PixiJS. |
| `benchmarks/` | Scripts that produce every number in the README. |
| `evals/` | Agent eval suite: cases, expected outcomes, scorer. |

## 3. Key design decisions

### 3.1 Forkable simulation

SimPy processes are Python generators and cannot be copied safely. Two options:

1. **Snapshot and rebuild.** Serialize state (stock per bin, open orders and tasks, resource positions, remaining time of in-flight tasks, dock occupancy, trucks on the road with their position on the route, RNG states) into a Pydantic `Snapshot`. Rebuild a fresh SimPy environment from it.
2. **Deterministic replay.** Rebuild by replaying from the start of the day with the same seed and the same list of injected events.

I will implement **snapshot and rebuild** because it is fast from any time of day. Replay stays as a test oracle: a property test checks that "snapshot at t, rebuild, run to T" gives the same KPIs as "run straight to T".

Fair comparison between scenarios uses **common random numbers**. All exogenous input (orders, truck ETAs, disruptions) is generated up front from the seed. Each resource and each truck has its own RNG stream. A scenario change therefore does not shift the random draws of unrelated processes, and the KPI difference comes from the decision, not from noise.

### 3.2 Hub model

- Clock in seconds from 06:00, two shifts to 22:00. The live simulation is paced against wall clock at x1, x10 or x100. Scenario runs are not paced.
- Default layout from YAML: 8 aisles, 2 sides, 42 bays, 3 levels (2,016 storage bins), 6 dock doors at the front wall, a cross-aisle at the front and at the back.
- Walking distance is the exact shortest path along aisles and cross-aisles, never a straight line through racks. Solvers and simulation share one distance function. Higher levels add lift time, not distance.
- Processes: inbound unloading, putaway, wave release, picking from storage, staging, truck loading. One handling unit per storage bin.
- Resources: forklifts (unloading, putaway, loading) and pickers, each with speed and shift. Battery and aisle congestion come later and are on the cut list.
- An outbound truck leaves when all its orders are loaded, not before its planned departure. Its orders are on time if it leaves no later than the planned departure plus 15 minutes.
- Invariants checked in tests: no negative stock, at most one handling unit per bin, no dock door with two trucks, every order line picked at most once.

### 3.3 Network model

- Sites: the Žilina hub plus 4 to 5 depots (for example Bratislava, Košice, Banská Bystrica, Brno, Ostrava) and about 60 customer locations. Coordinates are real city coordinates. Companies are fictional.
- Road travel times and distances come from OpenStreetMap routing, computed once by a script and saved in `data/road_matrix.json` together with route shapes for the map. The running app needs no external service and no API key. The source and date are recorded.
- Fleet: trucks with capacity in pallets, driver shift limits and a home depot. Trucks drive along route shapes, so the map shows their real position.
- Tour planning: OR-Tools vehicle routing with capacities and customer time windows. Baseline: fixed tours in the order customers were booked, as many small carriers plan by hand.
- Disruptions: late truck, truck breakdown, road delay on a corridor (a time penalty on all legs using that corridor), rush order, forklift breakdown in the hub.
- The link between levels: trucks arriving at the hub become truck appointments with an ETA. A late truck on the map therefore moves the dock schedule and the outbound orders in the hub.

### 3.4 KPI definitions

These are fixed before any code, so later results cannot drift into convenient definitions.

| KPI | Level | Definition |
|---|---|---|
| Orders per hour | Hub | Orders loaded in the last 60 simulated minutes |
| On-time order % | Hub | Orders on trucks that left on time (see 3.2), over orders whose truck has left |
| Avg pick travel | Hub | Metres travelled per picked order line |
| Dock waiting time | Hub | Truck arrival to dock door assignment, average minutes |
| Dock utilization | Hub | Occupied door time over available door time |
| Forklift utilization | Hub | Busy time over shift time |
| Backlog | Hub | Order lines released but not yet loaded |
| On-time delivery % | Network | Customer stops reached inside their time window |
| Fleet kilometres | Network | Kilometres driven, loaded and empty |
| Truck delay | Network | Minutes behind plan per truck on the road |

### 3.5 Solvers and baselines

| Solver | Method | Baseline | Measured on |
|---|---|---|---|
| Slotting | Velocity and affinity score. Co-ordered products are clustered, then a min-cost assignment places them near the front, with weight, level and capacity constraints. `max_moves` limits the move list, because moves cost labour. | Slotting as received (closest free bin at putaway) | Travel per order line on a **held-out day**: learned on days 1 to N, evaluated on day N+1 |
| Pick routing | Orders batched by cart capacity, then OR-Tools routing per batch over the exact aisle distances | S-shape route per single order | Travel distance and time for the same orders |
| Dock scheduling | CP-SAT: interval per truck, NoOverlap per door, release at ETA, objective = weighted waiting + lateness | FIFO by arrival | Waiting and late minutes, including after ETA changes |
| Truck tours | OR-Tools vehicle routing with capacities and time windows | Fixed tours in booking order | Kilometres, late stops, trucks used |

Benchmarks run over 10 fixed seeds and report mean, minimum and maximum. If a solver does not beat its baseline on some seed, the README says so. `uv run python benchmarks/run_all.py` writes `benchmarks/results.json` and the README table.

### 3.6 Agent

- Anthropic Messages API with tool use, streaming. Model and effort come from `.env` (`DISPATCHER_MODEL`, `DISPATCHER_EFFORT`). The default model is picked in M5 from eval results, and the comparison goes in `DECISIONS.md`.
- Tools: `get_kpis`, `get_state_summary`, `list_disruptions`, `fork_scenario`, `run_scenario`, `compare_scenarios`, `optimize_slotting`, `optimize_pick_routes`, `reschedule_docks`, `plan_tours`, `propose_action`, `apply_action`. Each tool has a Pydantic input model and a JSON schema generated from it.
- `compare_scenarios` returns differences and percentages already computed, so the agent never needs arithmetic.
- **Number checker.** After each answer, code extracts every number and checks that it appears in a tool result of the same turn, allowing for rounding and unit formatting. It also checks that every cited scenario exists. On failure the agent gets one repair round. If the repair also fails, the UI marks the answer as unverified.
- **Approval.** `propose_action` stores a pending action with before and after KPIs from a scenario run. Only the UI endpoint `POST /actions/{id}/approve` can mark it approved, and the agent has no tool for that. `apply_action` refuses anything not approved.
- **Missing data.** If a question needs data the tools cannot give, the agent says what is missing and does not estimate.
- **Trace.** Every model call and tool call goes to `agent_trace` with input, output, latency, tokens and cost, shown in a debug panel.
- **Language.** The agent answers in the language of the question, Slovak or English.

### 3.7 Data model (Postgres)

Master data: `warehouse`, `storage_type`, `aisle`, `storage_bin`, `product`, `resource`, `dock_door`, `site`, `customer`, `vehicle`.
Transactions: `inbound_delivery`, `outbound_order`, `outbound_order_line`, `wave`, `picking_task`, `handling_unit`, `truck_appointment`, `tour`, `tour_stop`.
Runs: `sim_run`, `scenario` (parent, fork time, changes, seed), `kpi_sample`, `action` (proposed, approved, applied, rejected), `agent_trace`.

The live simulation keeps its state in memory and writes KPI samples and finished runs to Postgres. A database write per simulation event would cost speed without any benefit.

### 3.8 Frontend

- **Network view** (start screen): map with sites, customers and trucks moving along real road shapes, colored by status (on time, delayed, broken down). The base map is drawn from open boundary data and the stored route shapes, so the demo works offline without a tile service.
- **Hub view**: PixiJS floor plan with storage bins colored by ABC class or fill level, forklifts and pickers moving, dock doors with truck status, travel heatmap.
- The server sends a full state on connect, then diffs about 10 times per second. Movement is interpolated in the browser.
- Right panel: KPI values with sparklines from real samples.
- Chat: streamed answers, tool calls as expandable rows with input and output, scenario ids as links to the comparison view.
- Scenario comparison: KPI table and chart, recommended scenario marked.
- Approval dialog with before and after KPIs. Nothing is applied without it.
- Time controls: play, pause, x1, x10, x100, jump to the next disruption.
- Dark and light theme, following our design rules: no glow, gradients, badges or emoji icons, one typeface in two weights, color only on numbers that need action.

## 4. Repository layout

```
warehouse-digital-twin/
  backend/
    src/twin/{domain,layout,network,datagen,sim,opt,scenarios,agent,api,db}/
    tests/
    alembic/
    pyproject.toml
  frontend/
  config/{warehouse.yaml,network.yaml}
  data/road_matrix.json
  scripts/
  benchmarks/
  evals/
  docs/{PLAN.md,DECISIONS.md}
  docker-compose.yml
  .github/workflows/ci.yml
  .env.example
  README.md
```

## 5. Milestones

Each milestone ends with tests passing, a commit on `main`, and a short note of what works.

| # | Scope | Done when |
|---|---|---|
| M1 | Repository, uv, Postgres in Compose, Alembic, domain models, hub layout and distances, data generator, hub simulation (inbound, putaway, picking, loading), KPI emitter | A simulated day runs headless with a fixed seed, KPIs are stored in Postgres, invariant tests pass, the same seed gives identical results |
| M2 | Slotting and pick-route solvers with baselines, benchmark script | `benchmarks/run_all.py` prints measured improvements over 10 seeds |
| M3 | Network: sites, road matrix from OpenStreetMap, fleet simulation, tour solver with baseline, link to hub appointments | Trucks drive the network in the same clock as the hub, tour benchmark is measured |
| M4 | Dock scheduling, disruptions, snapshot and fork across network and hub, scenario runner in a process pool | Fork-equals-continue test passes, the late-truck question runs as forks with a comparison |
| M5 | Agent tools, tool loop, number checker, approval flow, trace table, FastAPI endpoints | The late-truck question works through the API, an unapproved action cannot be applied (tested) |
| M6 | Frontend: network map, hub floor plan, KPIs, chat, comparison, approval, time controls, themes | Full flow works in the browser, checked by screenshots on a laptop and a narrow window |
| M7 | Eval suite (20+ cases), GitHub Actions, Compose polish | CI is green, the eval score is printed |
| M8 | README with diagram, GIF, measured results, deployment section (SAP EWM and TMS integration points, security, GDPR) | A clean clone plus `docker compose up` gives the demo |

Cut order if time runs out: RAG over SOPs, heatmap, battery and congestion models, multilingual. Never cut: measured benchmarks, approval flow, eval suite, the network map and the animated hub floor plan.

## 6. Testing and CI

- Unit tests: layout and distances, generator determinism, each solver (feasibility, constraints respected, determinism, not worse than baseline on fixed instances).
- Simulation tests: invariants, same seed gives the same result, fork equals continue.
- API tests with a test database.
- Agent tests without the API: tool schemas, the number checker on prepared answers, the approval rule.
- Agent eval against the real model: 20+ cases scoring tool choice, numbers matching tool output, no invented figures, refusal when data is missing, answer language.
- CI: ruff, mypy, pytest, frontend type-check and build on every push. The agent eval calls the paid API, so it runs on manual trigger and weekly, only when the `ANTHROPIC_API_KEY` secret is set. Pushes run the scorer on recorded transcripts, which costs nothing.

## 7. Risks

| Risk | Mitigation |
|---|---|
| **Schedule.** This is the largest project so far, and option C adds a milestone. The calendar had one day for P6 and the portfolio website from 14 Dec. | M1 to M5 give a working backend that can be shown. The portfolio website can launch with P1 to P5 and add P6 later. Sebastián decides the dates. |
| Fork correctness: in-flight tasks, trucks mid-route, RNG state | Snapshots only at event boundaries, fork-equals-continue property test |
| Solver run time blocks the live simulation | Solvers and scenarios in a process pool, time limits on CP-SAT and routing |
| Slotting is a quadratic assignment problem | Clustering plus linear assignment plus `max_moves`, described as a heuristic |
| Benchmark gains that come from the generator, not the solver | Held-out day, 10 seeds, minimum and maximum, baselines used in practice |
| The agent invents or recalculates numbers | Precomputed deltas, deterministic number checker, eval cases aimed at it |
| OpenStreetMap routing data | Computed once with a public routing service within its usage policy, or a local routing container, and cached in the repository with attribution |
| Browser performance | Static layers drawn once, only moving sprites update, diffs instead of full state |
| 8 GB RAM on the development Mac | Small Postgres settings, 2 scenario workers by default |
| API cost of eval runs | Eval on demand, tokens and cost logged per case |

## 8. Open points

1. **Dates** (Sebastián): move the portfolio website, or launch it with P1 to P5 first and add P6 later.
2. **CI eval secret** (Sebastián): add `ANTHROPIC_API_KEY` as a repository secret if the eval should run in GitHub Actions.
