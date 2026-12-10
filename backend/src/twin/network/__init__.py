"""The road network: hub, depots, suppliers and customer towns.

Travel times and distances are real road values from OpenStreetMap routing
(data/road_matrix.json). OSRM times are for cars on free roads, so truck times
are the car time multiplied by `TRUCK_TIME_FACTOR`. Corridor delays (for example
a closure on one motorway section) multiply the time of the legs that use it.
"""

import itertools
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

TRUCK_TIME_FACTOR = 1.25


@dataclass(frozen=True)
class Node:
    id: str
    name: str
    kind: str  # hub, depot, supplier, town
    lat: float
    lon: float
    depot: str | None = None


@dataclass(frozen=True)
class FleetConfig:
    linehaul_capacity: int
    linehaul_unload_s: float
    delivery_per_depot: int
    delivery_capacity: int
    delivery_start_s: float
    delivery_end_s: float
    service_s_per_stop: float
    service_s_per_pallet: float


@dataclass
class Network:
    hub: str
    nodes: dict[str, Node]
    depots: list[str]
    towns: dict[str, list[str]]  # depot -> town node ids, in config order
    fleet: FleetConfig
    source: str
    _ix: dict[str, int]
    _dur: list[list[float]]
    _dist: list[list[float]]
    _shapes: dict[str, list[list[float]]]
    corridor_factor: dict[frozenset[str], float] = field(default_factory=dict)

    def planned_duration(self, a: str, b: str) -> float:
        """Truck driving time in seconds on a normal day; plans and schedules use this."""
        return self._dur[self._ix[a]][self._ix[b]] * TRUCK_TIME_FACTOR

    def duration(self, a: str, b: str) -> float:
        """Truck driving time in seconds today, including corridor delays."""
        return self.planned_duration(a, b) * self.corridor_factor.get(frozenset((a, b)), 1.0)

    def distance(self, a: str, b: str) -> float:
        """Road distance in metres."""
        return self._dist[self._ix[a]][self._ix[b]]

    def shape(self, a: str, b: str) -> list[list[float]]:
        """[lat, lon] points along the road. Legs without a stored shape are drawn straight."""
        if f"{a}>{b}" in self._shapes:
            return self._shapes[f"{a}>{b}"]
        if f"{b}>{a}" in self._shapes:
            return list(reversed(self._shapes[f"{b}>{a}"]))
        na, nb = self.nodes[a], self.nodes[b]
        return [[na.lat, na.lon], [nb.lat, nb.lon]]

    def has_road_shape(self, a: str, b: str) -> bool:
        return f"{a}>{b}" in self._shapes or f"{b}>{a}" in self._shapes


def _clock(text: str) -> float:
    h, m = text.split(":")
    return (int(h) - 6) * 3600.0 + int(m) * 60.0  # seconds from 06:00


def load_network(config: Path | str, matrix: Path | str) -> Network:
    cfg: dict[str, Any] = yaml.safe_load(Path(config).read_text())
    mat: dict[str, Any] = json.loads(Path(matrix).read_text())
    nodes: dict[str, Node] = {}
    h = cfg["hub"]
    nodes[h["id"]] = Node(h["id"], h["name"], "hub", h["lat"], h["lon"])
    for d in cfg["depots"]:
        nodes[d["id"]] = Node(d["id"], d["name"], "depot", d["lat"], d["lon"])
    for s in cfg["suppliers"]:
        nodes[s["id"]] = Node(s["id"], s["name"], "supplier", s["lat"], s["lon"])
    towns: dict[str, list[str]] = {}
    for depot, items in cfg["towns"].items():
        towns[depot] = []
        for name, lat, lon in items:
            nid = f"{depot}:{name}"
            nodes[nid] = Node(nid, name, "town", lat, lon, depot)
            towns[depot].append(nid)
    missing = set(nodes) - set(mat["ids"])
    if missing:
        raise ValueError(f"road matrix lacks {sorted(missing)}; run scripts/fetch_roads.py")
    f, d = cfg["fleet"]["linehaul"], cfg["fleet"]["delivery"]
    return Network(
        hub=h["id"],
        nodes=nodes,
        depots=[x["id"] for x in cfg["depots"]],
        towns=towns,
        fleet=FleetConfig(
            linehaul_capacity=int(f["capacity_pallets"]),
            linehaul_unload_s=float(f["unload_s"]),
            delivery_per_depot=int(d["per_depot"]),
            delivery_capacity=int(d["capacity_pallets"]),
            delivery_start_s=_clock(d["start"]),
            delivery_end_s=_clock(d["end"]),
            service_s_per_stop=float(d["service_s_per_stop"]),
            service_s_per_pallet=float(d["service_s_per_pallet"]),
        ),
        source=f"{mat['source']}, fetched {mat['fetched']}",
        _ix={k: i for i, k in enumerate(mat["ids"])},
        _dur=mat["duration_s"],
        _dist=mat["distance_m"],
        _shapes=mat["shapes"],
    )


def point_along(shape: list[list[float]], fraction: float) -> tuple[float, float]:
    """Position at a fraction (0..1) of a polyline's length, for drawing trucks on the map."""
    if len(shape) == 1 or fraction <= 0:
        return shape[0][0], shape[0][1]
    if fraction >= 1:
        return shape[-1][0], shape[-1][1]
    seg = [math.dist(p, q) for p, q in itertools.pairwise(shape)]
    target = sum(seg) * fraction
    for (p, q), s in zip(itertools.pairwise(shape), seg, strict=True):
        if target <= s and s > 0:
            k = target / s
            return p[0] + (q[0] - p[0]) * k, p[1] + (q[1] - p[1]) * k
        target -= s
    return shape[-1][0], shape[-1][1]
