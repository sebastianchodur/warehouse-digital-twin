import os
from pathlib import Path

import pytest

os.environ.setdefault("TWIN_DB", "off")  # API tests keep traces in memory

from twin.layout import Layout, load_layout

CONFIG = Path(__file__).resolve().parents[2] / "config" / "warehouse.yaml"


@pytest.fixture(scope="session")
def layout() -> Layout:
    return load_layout(CONFIG)


from twin.network import Network, load_network  # noqa: E402

NETWORK = Path(__file__).resolve().parents[2] / "config" / "network.yaml"
MATRIX = Path(__file__).resolve().parents[2] / "data" / "road_matrix.json"


@pytest.fixture(scope="session")
def network() -> Network:
    return load_network(NETWORK, MATRIX)
