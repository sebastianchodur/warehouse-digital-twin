"""How many pallets a set of order lines fills.

Orders of small parts share mixed pallets, so a truck's load is counted from
the goods' volume and weight, not as one pallet per order. A EUR pallet is
1.2 x 0.8 m, loaded up to 1.5 m high; mixed cartons fill about 80 % of that
space. A pallet carries at most 1,000 kg. Whichever limit is reached first
decides.

The hub's handling time is modelled separately (one forklift move per started
`lines_per_pallet` lines of an order), because that is about trips, not space.
"""

from collections.abc import Iterable, Mapping

from twin.domain import OutboundOrderLine, Product

PALLET_M3 = 1.2 * 0.8 * 1.5
FILL = 0.8
PALLET_MAX_KG = 1000.0


def pallets(lines: Iterable[OutboundOrderLine], products: Mapping[str, Product]) -> float:
    """Pallet places the lines take on a truck (fractional: lines share pallets)."""
    m3 = kg = 0.0
    for line in lines:
        p = products[line.product_id]
        m3 += line.qty * p.length_m * p.width_m * p.height_m
        kg += line.qty * p.unit_weight_kg
    return max(m3 / (PALLET_M3 * FILL), kg / PALLET_MAX_KG)
