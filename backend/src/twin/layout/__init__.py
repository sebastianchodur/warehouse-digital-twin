"""Hub layout: storage bins, dock doors and exact walking distances.

Geometry: aisles run along the y axis. The front cross-aisle is at y = 0 and the
back cross-aisle at y = length. The dock doors and the pack station are in the
open front area (y < 0). A storage bin is reached from the centre line of its
aisle at the y of its bay; higher levels add lift time, not distance.

For parallel aisles connected only by a front and a back cross-aisle, the
shortest path between two points has a closed form, implemented in `travel`.
A test checks it against a graph search.
"""

import itertools
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from twin.domain import DockDoor, StorageBin


@dataclass(frozen=True, slots=True)
class Loc:
    """A point on the floor. `aisle` is set for points inside an aisle, None for the front area."""

    x: float
    y: float
    aisle: int | None = None


@dataclass(frozen=True)
class Timing:
    unload_s_per_hu: float
    load_s_per_pallet: float
    lines_per_pallet: int
    pick_s_per_line: float
    pick_s_per_unit: float
    pack_s_per_order: float
    wave_interval_s: float
    kpi_interval_s: float
    on_time_tolerance_s: float
    outbound_arrival_before_departure_s: float
    outbound_leave_early_s: float


@dataclass(frozen=True)
class Layout:
    warehouse_id: str
    name: str
    shift_seconds: float
    aisle_x: tuple[float, ...]
    length: float
    width: float
    bay_width: float
    levels: int
    lift_s_per_level: float
    bins: tuple[StorageBin, ...]
    doors: tuple[DockDoor, ...]
    pack_station: Loc
    forklifts: int
    forklift_speed: float
    pickers: int
    picker_speed: float
    timing: Timing

    def bin_loc(self, b: StorageBin) -> Loc:
        return Loc(b.x, b.y, b.aisle)

    def door_loc(self, d: DockDoor) -> Loc:
        return Loc(d.x, d.y)

    def travel(self, a: Loc, b: Loc) -> float:
        """Shortest walking or driving distance between two floor points, in metres."""
        if a.aisle is not None and b.aisle is not None:
            if a.aisle == b.aisle:
                return abs(a.y - b.y)
            dx = abs(a.x - b.x)
            via_front = a.y + dx + b.y
            via_back = (self.length - a.y) + dx + (self.length - b.y)
            return min(via_front, via_back)
        if a.aisle is None and b.aisle is None:
            return abs(a.x - b.x) + abs(a.y - b.y)
        inside, outside = (a, b) if a.aisle is not None else (b, a)
        # Leave the aisle at the front cross-aisle, then move across the open front area.
        return inside.y + abs(inside.x - outside.x) + abs(outside.y)

    def path(self, a: Loc, b: Loc) -> list[tuple[float, float]]:
        """Corner points of the route that `travel` measures, for drawing movement."""
        if a.aisle is not None and b.aisle is not None:
            if a.aisle == b.aisle:
                return [(a.x, a.y), (b.x, b.y)]
            dx = abs(a.x - b.x)
            front = a.y + dx + b.y
            back = (self.length - a.y) + dx + (self.length - b.y)
            y = 0.0 if front <= back else self.length
            return [(a.x, a.y), (a.x, y), (b.x, y), (b.x, b.y)]
        if a.aisle is None and b.aisle is None:
            return [(a.x, a.y), (b.x, a.y), (b.x, b.y)]
        if a.aisle is not None:
            return [(a.x, a.y), (a.x, 0.0), (b.x, 0.0), (b.x, b.y)]
        return [(a.x, a.y), (a.x, 0.0), (b.x, 0.0), (b.x, b.y)]

    def point_on_path(self, a: Loc, b: Loc, fraction: float) -> tuple[float, float]:
        pts = self.path(a, b)
        seg = [abs(p[0] - q[0]) + abs(p[1] - q[1]) for p, q in itertools.pairwise(pts)]
        target = sum(seg) * min(1.0, max(0.0, fraction))
        for (p, q), s in zip(itertools.pairwise(pts), seg, strict=True):
            if target <= s and s > 0:
                k = target / s
                return p[0] + (q[0] - p[0]) * k, p[1] + (q[1] - p[1]) * k
            target -= s
        return pts[-1]


def _clock_to_seconds(text: str) -> int:
    h, m = text.split(":")
    return int(h) * 3600 + int(m) * 60


def _timing(raw: dict[str, Any]) -> Timing:
    values: dict[str, Any] = {k: float(v) for k, v in raw.items()}
    values["lines_per_pallet"] = int(raw["lines_per_pallet"])
    return Timing(**values)


def load_layout(path: Path | str) -> Layout:
    cfg: dict[str, Any] = yaml.safe_load(Path(path).read_text())
    lay = cfg["layout"]
    aisles, bays, levels = int(lay["aisles"]), int(lay["bays_per_side"]), int(lay["levels"])
    bw, aw, rd = float(lay["bay_width_m"]), float(lay["aisle_width_m"]), float(lay["rack_depth_m"])
    cw, margin = float(lay["cross_aisle_width_m"]), float(lay["wall_margin_m"])
    weights = [float(w) for w in lay["level_max_weight_kg"]]
    if len(weights) != levels:
        raise ValueError("level_max_weight_kg needs one value per level")

    module = aw + 2 * rd
    aisle_x = tuple(round(margin + rd + aw / 2 + i * module, 3) for i in range(aisles))
    width = 2 * margin + aisles * module
    length = cw + bays * bw

    bins: list[StorageBin] = []
    for a, x in enumerate(aisle_x):
        for side in ("L", "R"):
            for bay in range(bays):
                y = cw / 2 + (bay + 0.5) * bw
                for level in range(levels):
                    bins.append(
                        StorageBin(
                            id=f"{a + 1:02d}-{side}-{bay + 1:03d}-{level}",
                            storage_type="RACK",
                            aisle=a,
                            side=side,
                            bay=bay,
                            level=level,
                            x=round(x, 3),
                            y=round(y, 3),
                            max_weight_kg=weights[level],
                        )
                    )

    n_doors = int(cfg["docks"]["count"])
    dock_y = -float(cfg["docks"]["front_offset_m"])
    doors = tuple(
        DockDoor(id=f"D{i + 1}", x=round(width * (i + 1) / (n_doors + 1), 3), y=dock_y)
        for i in range(n_doors)
    )
    pack = Loc(width / 2, -float(cfg["pack_station"]["front_offset_m"]))
    wh, res = cfg["warehouse"], cfg["resources"]
    shift = _clock_to_seconds(wh["shift_end"]) - _clock_to_seconds(wh["shift_start"])
    return Layout(
        warehouse_id=wh["id"],
        name=wh["name"],
        shift_seconds=float(shift),
        aisle_x=aisle_x,
        length=length,
        width=width,
        bay_width=bw,
        levels=levels,
        lift_s_per_level=float(lay["lift_s_per_level"]),
        bins=tuple(bins),
        doors=doors,
        pack_station=pack,
        forklifts=int(res["forklifts"]["count"]),
        forklift_speed=float(res["forklifts"]["speed_mps"]),
        pickers=int(res["pickers"]["count"]),
        picker_speed=float(res["pickers"]["speed_mps"]),
        timing=_timing(cfg["timing"]),
    )
