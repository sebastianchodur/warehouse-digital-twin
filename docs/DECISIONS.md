# Decisions

Defaults chosen without asking, with the reason. Newest at the bottom.

| Date | Decision | Why |
|---|---|---|
| 2026-12-10 | Python 3.12 managed by uv, backend in `backend/` with a `src/twin` package | Requested stack. A src layout keeps imports honest in tests. |
| 2026-12-10 | Forking uses snapshot and rebuild. Deterministic replay is used only as a test oracle. | Generators cannot be copied. Rebuilding from a snapshot is fast at any time of day, and replay checks that it is correct. |
| 2026-12-10 | Common random numbers: exogenous input generated up front, one RNG stream per resource | Scenario differences then come from the decision, not from random noise. |
| 2026-12-10 | Distances on an aisle graph, shared by the simulation and all solvers | Straight-line distance through racks would make every travel number wrong. |
| 2026-12-10 | Slotting is a heuristic (clustering plus min-cost assignment with a move limit), not an exact optimum | The exact problem is a quadratic assignment, too slow for 2,000 bins. Saying so is more honest than calling it optimal. |
| 2026-12-10 | Slotting is evaluated on a held-out day | Evaluating on the same orders it was fitted to would overstate the gain. |
| 2026-12-10 | Pick-route baseline is the S-shape heuristic per order, and dock baseline is FIFO | These are what warehouses commonly do without a solver, so the comparison means something. |
| 2026-12-10 | The live simulation state is in memory. Postgres stores master data, KPI samples, runs, actions and traces. | A database write per event would slow the simulation with no benefit to the product. |
| 2026-12-10 | `compare_scenarios` returns precomputed deltas and percentages | The agent then only cites numbers, it never does arithmetic. |
| 2026-12-10 | A deterministic number checker runs after each agent answer, with one repair round | "No invented numbers" is enforced in code, not only in the prompt. |
| 2026-12-10 | Approval exists only as a UI endpoint. The agent has no tool that approves. | The agent cannot approve its own action, even by mistake. |
| 2026-12-10 | The agent eval calls the paid API, so in CI it runs on manual trigger and weekly when the secret exists. Pushes run the scorer on recorded transcripts. | Keeps CI free and fast while the real eval stays reproducible. |
| 2026-12-10 | UI follows the project design rules: plain tiles, sparklines only from real samples, no badges, glow, gradients or emoji icons, one typeface in two weights | Same quality bar as the other portfolio projects. |
| 2026-12-10 | Default agent model is not fixed yet. It will be picked in M5 from eval results and configured via `DISPATCHER_MODEL`. | The choice should rest on measured accuracy, latency and cost. |
| 2026-12-10 | Scope is option C: a network of sites on a map plus one hub simulated in detail. Approved by Sebastián. | A late truck starts on the road, not in the warehouse. Both levels together tell the whole story. |
| 2026-12-10 | Hub walking distance uses a closed-form shortest path (same aisle, or via the front or back cross-aisle) instead of a general graph search | For a layout with parallel aisles and two cross-aisles this is the exact shortest path and much faster. A test compares it with a graph search. |
| 2026-12-10 | One handling unit per storage bin, picking directly from storage, no separate pick face or replenishment | Keeps the model small and still realistic for pallet and case picking. Replenishment can be added later. |
| 2026-12-10 | An outbound truck waits until all its orders are loaded. Orders are on time if it leaves at most 15 minutes after the planned departure. | Simple, common practice, and it makes lateness visible in one number. |
| 2026-12-10 | Hub Postgres runs on host port 5434 | Ports 5432 and 5433 are used by earlier projects that keep running. |
| 2026-12-10 | Route solver uses greedy descent, not guided local search with a time limit, and returns the S-shape tour when that is shorter | Time-limited search is not reproducible. Greedy descent is deterministic, and the fallback guarantees the solver is never worse than the baseline. |
| 2026-12-10 | Batching groups orders released in the same wave, seed-and-grow, oldest order first, cart limit 4 orders or 24 lines | Mixing waves would delay orders with an earlier truck. Oldest-first keeps the due order. |
| 2026-12-10 | Slotting moves are limited by a move penalty found with a binary search, default 300 moves | A plan that moves every pallet is not realistic for one night shift. The penalty keeps the assignment exact for the limited problem. |
| 2026-12-10 | Affinity in slotting is off by default | Measured on 10 seeds it was 2.5 points worse than frequency-only slotting. It stays in the code and in the benchmark as an ablation. |
| 2026-12-10 | Benchmarks run without disruptions | Differences then come from the policies only. Disruptions are compared in scenario runs (M4). |
| 2026-12-10 | Road data from the public OSRM server, fetched once (one request per second) and committed | Real distances without a paid service or a 500 MB routing container on an 8 GB laptop. The app works offline. |
| 2026-12-10 | Truck time = OSRM car time x 1.25 | OSRM's public profile is for cars. A fixed factor is simple and stated openly. |
| 2026-12-10 | Route shapes are stored for hub-depot, supplier-hub and depot-customer legs; customer-to-customer legs are drawn straight on the map, with real road distance and time | Shapes for every pair would need hundreds of extra requests. Numbers stay real; only the drawing is simplified. |
| 2026-12-10 | Linehaul schedule is planned with normal driving times; corridor delays affect only the actual drive | A delay must not silently change the plan it is supposed to disrupt. A test failed until this was separated. |
| 2026-12-10 | Depot deliveries of day d are the hub orders of day d-1, grouped per customer | Goods shipped to a depot in the evening are delivered next morning, which is how parcel and pallet networks run. |
| 2026-12-10 | Tour solver: soft time windows (2 km of driving per minute late) and a fixed cost per truck (30 km) | Hard windows make a plan infeasible when one stop cannot be reached; a soft penalty keeps the plan and shows the lateness. |
| 2026-12-11 | Fork by deterministic replay instead of snapshot and rebuild (changes PLAN 3.1) | A whole day simulates in about 0.1 s. Replaying to t with the same seed and changes is exact by construction, while copying SimPy generators is not possible and a hand-written snapshot would have to cover every in-flight process. The fork-equals-continue test still guards it. |
| 2026-12-11 | Live state = seed + list of changes; approving an action rebuilds the live day by replay | One code path for live, fork and approval, so what the agent compared is exactly what gets applied. |
| 2026-12-11 | Dock solver runs rolling: CP-SAT is called only when more trucks wait than doors are free, and only its first decision is used | Estimates change during the day; a rolling first decision is the standard way to use a scheduler online. |
| 2026-12-11 | Dock solver in 10-second units with the FIFO schedule as a hint | Minute rounding made the solver slightly worse than FIFO on some instances; finer units plus the hint fixed it. |
| 2026-12-11 | Report that docks are not a bottleneck at the default volume | Measured: 0 min waiting with both policies on 10 days. The benchmark shows the solver on the same trucks with fewer doors instead of inflating the hub to make the solver look useful. |
| 2026-12-11 | Spare truck: the late truck still reaches the hub and takes its next run | That is what a dispatcher does with a late own truck; the spare costs one extra booking, counted as a KPI. |
| 2026-12-11 | One `run_scenarios` tool forks, runs and compares in a single call (instead of separate fork, run and compare tools); `compare_scenarios` stays for follow-ups | Fewer tool round trips and no way for the model to compare scenarios forked at different times. Dock re-sequencing, pick routing and tour re-planning are change kinds inside it, not separate tools. |
| 2026-12-11 | Manual tool loop over the Messages API, not the SDK tool runner | Every model and tool call is traced with tokens, latency and cost, and the answer has to pass the number checker before it counts. |
| 2026-12-11 | Number checker accepts numbers from tool results of the whole conversation and from the user's question; ids such as OUT-1-BB-1 and list markers are not numbers; coarser rounding (41.7 to 42) is allowed | Follow-up questions refer to earlier results; "3 hours" in the question is the user's fact, not an invented figure. |
| 2026-12-11 | The live clock pauses while the dispatcher answers | The scenarios it compares are forked at one moment; if the day ran on, an approved action would be applied to a different state than the one compared. |
| 2026-12-11 | Approving an action in the UI applies it immediately; the agent's `apply_action` tool refuses anything not approved | Matches the done criterion (approve, then KPIs change) and keeps the rule that the model can never approve. Tested in the agent and API tests. |
| 2026-12-11 | Model calls use adaptive thinking and `output_config.effort` from `.env`; no temperature | Current API for Claude 5.5 models. Default model `claude-opus-5-5` until the eval compares models (needs the API key in this project's `.env`). |
| 2026-12-11 | Postgres writes (traces, actions, scenarios) are best effort | The demo must keep running if the database is down; the API health endpoint reports it. |
| 2026-12-11 | Hub floor plan on a plain 2D canvas, not PixiJS | 2,016 bins and 11 movers draw well within a frame on Canvas 2D; one dependency less. The hub is drawn lying down when the panel is wider than tall. |
| 2026-12-11 | Map as SVG with d3-geo and the world-atlas country borders bundled; no tile server | Works offline and in Docker without API keys; roads are the OSRM shapes already in `data/road_matrix.json`. |
| 2026-12-11 | Clock speeds x10, x60 and x300 instead of x1, x10 and x100 | At x1 nothing visibly happens; at x300 the whole day plays in about 3 minutes, which suits a demo. |
| 2026-12-11 | The WebSocket sends the full live state every 200 ms instead of diffs | The state is small (tens of vehicles and trucks); full frames make reconnects and replays trivial. |
| 2026-12-11 | A truck's delay shows only once it is announced (`known_since`) | The live view must not know the future; the day's data already contains when the delay becomes known. |
