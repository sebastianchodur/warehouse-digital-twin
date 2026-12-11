# Logistics Control Tower

**Zhrnutie po slovensky:** Simulovaná logistická sieť a sklad, ktoré bežia v reálnom čase. Optimalizačné algoritmy plánujú rozmiestnenie tovaru, trasy vychystávania, rampy a jazdy kamiónov. AI dispečer odpovedá na otázky typu „kamión zo Žiliny mešká 3 hodiny, čo s tým?“. Sám nič nepočíta: spúšťa simuláciu a optimalizáciu ako nástroje a každé číslo cituje z ich výsledku. Zmenu vykoná až po schválení človekom. Projekt je rozpracovaný, stav je nižšie.

A logistics control tower: a network of sites with a truck fleet on a map, and one hub warehouse simulated in detail. Solvers improve slotting, pick routes, dock schedules and truck tours. An AI dispatcher answers questions by running the simulation and the solvers as tools. It never computes a number itself, and it applies nothing without human approval.

The full plan is in [docs/PLAN.md](docs/PLAN.md), and decisions with their reasons are in [docs/DECISIONS.md](docs/DECISIONS.md).

## Status

| Milestone | Scope | State |
|---|---|---|
| M1 | Hub layout, data generator, hub simulation, KPIs, Postgres | done |
| M2 | Slotting and pick-route solvers, benchmark | done |
| M3 | Network, road distances, fleet, tour solver | done |
| M4 | Dock scheduling, disruptions, forkable scenarios | done |
| M5 | Dispatcher agent, approval flow, trace | planned |
| M6 | Web UI: network map, hub floor plan, chat | planned |
| M7 | Agent eval suite, CI | planned |
| M8 | README, demo, deployment notes | planned |

## What works today (M1)

- A hub of 2,016 storage bins (8 aisles, 2 sides, 42 bays, 3 levels) and 3 dock doors, defined in [config/warehouse.yaml](config/warehouse.yaml). Walking distance is the exact shortest path along aisles and cross-aisles; a test checks it against a graph search.
- A seeded data generator: 400 products with a Pareto-like demand (about 20 % of products make 80 % of order lines), product families that are ordered together, about 570 orders a day with morning and afternoon peaks, inbound and outbound truck appointments, and disruptions (late truck, forklift breakdown, rush order).
- A SimPy simulation of one day: unloading and putaway by forklifts, wave release, picking by pickers, staging, truck loading. One day takes about 40 ms, so many what-if scenarios are cheap.
- KPIs sampled every 5 simulated minutes: orders per hour, on-time order %, pick travel per line, dock waiting time, dock and forklift utilization, backlog.
- Runs, KPI series, order and truck outcomes stored in Postgres (SQLAlchemy and Alembic).
- Tests: distances, generator determinism, independent random streams, simulation invariants (no negative stock, no double-booked dock door, no line picked twice, stock conservation), same seed gives the same day, a late truck makes its orders late.

## Measured results (M2)

Three solvers, each compared with what warehouses commonly do without one:

- **Pick routes:** OR-Tools routing over exact aisle distances, against the S-shape route.
- **Order batching:** several orders per picker tour, grouped so the tour grows least, against one tour per order.
- **Slotting:** a min-cost flow assignment of pallets to storage bins by pick frequency, learned from 5 days of order history and tested on a 6th day the solver has not seen. The number of pallet moves is limited, because moves cost forklift time.

<!-- bench:start -->
Measured in simulation on a held-out day, 10 seeds, no disruptions. Travel is metres walked per picked order line; the change is against the baseline on the same seed.

| Policy | Travel per line | Change, mean | Change, worst seed | Change, best seed | Picker utilization | On-time orders |
|---|---:|---:|---:|---:|---:|---:|
| As-received slotting, S-shape route, one tour per order | 98.0 m | - | - | - | 62.5 % | 100.0 % |
| Route solver (OR-Tools) per order | 89.8 m | -8.4 % | -6.6 % | -10.9 % | 59.5 % | 100.0 % |
| Order batching, S-shape route | 54.1 m | -44.8 % | -43.5 % | -48.1 % | 46.0 % | 100.0 % |
| Order batching + route solver | 47.2 m | -51.8 % | -50.3 % | -53.6 % | 43.5 % | 100.0 % |
| Slotting, at most 300 moves | 65.5 m | -33.1 % | -29.3 % | -35.2 % | 49.7 % | 100.0 % |
| Slotting with affinity, at most 300 moves | 67.5 m | -31.1 % | -27.6 % | -32.9 % | 50.5 % | 100.0 % |
| Slotting without a move limit | 55.9 m | -43.0 % | -41.3 % | -44.8 % | 45.9 % | 100.0 % |
| Slotting (300 moves) + batching + route solver | 37.9 m | -61.3 % | -60.2 % | -62.5 % | 39.2 % | 100.0 % |
<!-- bench:end -->

What the table shows, and what it does not:

- Batching gives the largest single gain. All three together cut walking by about 62 %, from 181 to 69 km a day for the same orders.
- Slotting with 300 moves saves about 61 km of walking a day. The move list itself costs about 34 km of forklift driving once.
- Grouping products that are often ordered together (affinity) did **not** help in this model. It was 2.5 points worse than plain frequency-based slotting, so it is off by default.
- The cost model used inside the slotting solver predicted a 40 % reduction; the simulation measured 34 %. The README reports the simulated number.
- The baseline slotting is random placement after weeks of operation. A warehouse that already keeps fast movers near the front would gain less from slotting.
- All orders were on time in every policy, because the hub has spare picker capacity on a normal day. The gains show up as lower picker utilization, which is capacity for peaks and disruptions.

Reproduce: `cd backend && uv run python ../benchmarks/run_all.py` (about 80 s on 4 cores). Raw numbers per seed are in [benchmarks/results.json](benchmarks/results.json).

## The network (M3)

- Hub in Zilina, depots in Bratislava, Kosice, Banska Bystrica, Brno and Ostrava, five supplier towns and 60 customers in real towns around the depots. The companies are fictional.
- Road times, distances and route shapes are real: computed once from OpenStreetMap with OSRM ([scripts/fetch_roads.py](scripts/fetch_roads.py)) and stored in [data/road_matrix.json](data/road_matrix.json). The app needs no map service at run time. OSRM times are for cars, so truck times are 1.25 times longer.
- Linehaul trucks leave the hub when the hub has loaded them, drive to their depot and back. Where one truck can do two runs a day, its return trip is the arrival for the second run. A delay on the road therefore reaches the hub's dock schedule and outbound orders; a test checks this with a slow motorway corridor.
- Depot trucks deliver yesterday's orders to customers within their time windows. The OR-Tools solver plans the tours with truck capacities and soft time windows.

<!-- tours:start -->
Delivery tours of all five depots for one day, driven in the simulation with random travel variation, 10 seeds. About 60 customer stops and 258 pallets a day; 4 trucks of 18 pallets per depot.

| Method | Kilometres a day | Change vs booking order (range) | Trucks used | On-time stops | Late minutes |
|---|---:|---:|---:|---:|---:|
| Booking order, trucks filled one after another | 4,228 | - | 17.8 | 81.1 % | 1132 |
| Nearest neighbour | 3,027 | -28.3 % (-33.9 to -22.5) | 17.3 | 89.3 % | 430 |
| OR-Tools routing with time windows | 2,681 | -36.5 % (-42.9 to -32.8) | 17.2 | 98.8 % | 7 |

Stops that did not fit on any truck over all 10 days (Booking order: 1). Those stops are not driven, so their kilometres and lateness are missing from that row.
<!-- tours:end -->

`uv run twin tower --seed 4` simulates one day of hub and network together (about 100 ms).

## Scenarios and disruptions (M4)

- A scenario is the day's seed plus a list of changes with the time they take effect. Disruptions: a late truck, a slower road, a forklift breakdown. Dispatcher actions: book a spare truck for a late run, assign dock doors with CP-SAT, change the picking policy, add a forklift, re-plan delivery tours.
- A fork at time t is the day replayed to t with one more change. A day takes about 0.1 s, so replay is cheaper and safer than copying the state of running SimPy processes. A test checks that stopping at t and continuing gives exactly the same day as running straight, and that a change at t leaves everything before t untouched.
- Scenarios run in a process pool and `compare` returns differences already computed, so the agent later only reads them.
- Example, seed 15: the 11:00 truck to Banska Bystrica will be 2.8 hours late. Doing nothing makes its 42 orders late. A spare truck booked at 11:30 that arrives an hour later gets all 42 out on time; dock re-sequencing and a different picking policy do not help this problem. A test checks this.

<!-- docks:start -->
<!-- docks:end -->

## Running it

Requires Docker and [uv](https://docs.astral.sh/uv/).

```bash
docker compose up -d db
cd backend
uv sync
uv run alembic upgrade head
uv run twin load-master
uv run twin simulate --seed 4 --save
uv run pytest
```

## Stack

Python 3.12, SimPy, OR-Tools (routing, vehicle routing with time windows, min-cost flow), OpenStreetMap road data via OSRM, NumPy, Pydantic v2, SQLAlchemy 2, Alembic, Postgres 17, pytest, ruff, mypy. Planned: FastAPI, Anthropic API, React, TypeScript, PixiJS.
