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
| 2026-12-10 | Default agent model is not fixed yet. It will be picked in M4 from eval results and configured via `DISPATCHER_MODEL`. | The choice should rest on measured accuracy, latency and cost. |
