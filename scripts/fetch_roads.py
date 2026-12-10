"""Fetches road travel times, distances and route shapes from OpenStreetMap routing.

Run once; the result is committed as data/road_matrix.json so the app needs no
external service. Uses the public OSRM demo server, one request per second,
within its usage policy. Only town coordinates from config/network.yaml are sent.

  cd backend && uv run python ../scripts/fetch_roads.py
"""

import json
import time
import urllib.request
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
OSRM = "https://router.project-osrm.org"
HEADERS = {"User-Agent": "warehouse-digital-twin-demo/0.1 (portfolio project)"}


def get(url: str) -> dict:  # type: ignore[type-arg]
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.load(r)
    time.sleep(1.1)
    if data.get("code") != "Ok":
        raise RuntimeError(f"OSRM error: {data.get('code')} {data.get('message')}")
    return data  # type: ignore[no-any-return]


def points() -> list[tuple[str, float, float]]:
    cfg = yaml.safe_load((ROOT / "config" / "network.yaml").read_text())
    pts = [(cfg["hub"]["id"], cfg["hub"]["lat"], cfg["hub"]["lon"])]
    pts += [(d["id"], d["lat"], d["lon"]) for d in cfg["depots"] + cfg["suppliers"]]
    for depot, towns in cfg["towns"].items():
        pts += [(f"{depot}:{name}", lat, lon) for name, lat, lon in towns]
    return pts


def main() -> None:
    pts = points()
    coords = ";".join(f"{lon},{lat}" for _, lat, lon in pts)
    table = get(f"{OSRM}/table/v1/driving/{coords}?annotations=duration,distance")
    ids = [p[0] for p in pts]
    snapped = {i: wp["location"] for i, wp in zip(ids, table["sources"], strict=True)}

    cfg = yaml.safe_load((ROOT / "config" / "network.yaml").read_text())
    pairs = [(cfg["hub"]["id"], d["id"]) for d in cfg["depots"]]
    pairs += [(s["id"], cfg["hub"]["id"]) for s in cfg["suppliers"]]
    pairs += [
        (depot, f"{depot}:{name}") for depot, towns in cfg["towns"].items() for name, *_ in towns
    ]
    where = {p[0]: (p[1], p[2]) for p in pts}
    shapes = {}
    for n, (a, b) in enumerate(pairs, 1):
        (la, oa), (lb, ob) = where[a], where[b]
        r = get(
            f"{OSRM}/route/v1/driving/{oa},{la};{ob},{lb}?overview=simplified&geometries=geojson"
        )
        coords_ab = [
            [round(lat, 5), round(lon, 5)] for lon, lat in r["routes"][0]["geometry"]["coordinates"]
        ]
        shapes[f"{a}>{b}"] = coords_ab
        print(f"{n}/{len(pairs)} {a} > {b}: {len(coords_ab)} points")

    out = {
        "source": "OpenStreetMap contributors, routed with OSRM (router.project-osrm.org)",
        "fetched": date.today().isoformat(),
        "ids": ids,
        "snapped_lon_lat": snapped,
        "duration_s": table["durations"],
        "distance_m": table["distances"],
        "shapes": shapes,
    }
    (ROOT / "data" / "road_matrix.json").write_text(json.dumps(out, separators=(",", ":")))
    print("written data/road_matrix.json")


if __name__ == "__main__":
    main()
