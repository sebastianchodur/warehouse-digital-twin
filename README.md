# Logistics Control Tower

**Zhrnutie po slovensky:** Simulovaná logistická sieť a sklad, ktoré bežia v reálnom čase. Optimalizačné algoritmy plánujú rozmiestnenie tovaru, trasy vychystávania, rampy a jazdy kamiónov. AI dispečer odpovedá na otázky typu „kamión zo Žiliny mešká 3 hodiny, čo s tým?“. Sám nič nepočíta: spúšťa simuláciu a optimalizáciu ako nástroje a každé číslo cituje z ich výsledku. Zmenu vykoná až po schválení človekom. Projekt je rozpracovaný, stav je nižšie.

A logistics control tower: a network of sites with a truck fleet on a map, and one hub warehouse simulated in detail. Solvers improve slotting, pick routes, dock schedules and truck tours. An AI dispatcher answers questions by running the simulation and the solvers as tools. It never computes a number itself, and it applies nothing without human approval.

The full plan is in [docs/PLAN.md](docs/PLAN.md), and decisions with their reasons are in [docs/DECISIONS.md](docs/DECISIONS.md).

## Status

| Milestone | Scope | State |
|---|---|---|
| M1 | Hub layout, data generator, hub simulation, KPIs, Postgres | done |
| M2 | Slotting and pick-route solvers, benchmark | next |
| M3 | Network, road distances, fleet, tour solver | planned |
| M4 | Dock scheduling, disruptions, forkable scenarios | planned |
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
- 20 tests: distances, generator determinism, independent random streams, simulation invariants (no negative stock, no double-booked dock door, no line picked twice, stock conservation), same seed gives the same day, a late truck makes its orders late.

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

Python 3.12, SimPy, NumPy, Pydantic v2, SQLAlchemy 2, Alembic, Postgres 17, pytest, ruff, mypy. Planned: OR-Tools, FastAPI, Anthropic API, React, TypeScript, PixiJS.
