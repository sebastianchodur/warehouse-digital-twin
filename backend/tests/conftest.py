from pathlib import Path

import pytest

from twin.layout import Layout, load_layout

CONFIG = Path(__file__).resolve().parents[2] / "config" / "warehouse.yaml"


@pytest.fixture(scope="session")
def layout() -> Layout:
    return load_layout(CONFIG)
