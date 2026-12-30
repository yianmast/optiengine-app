import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from optiengine.data import load_dataset, read_orders  # noqa: E402


@pytest.fixture(scope="session")
def data():
    return load_dataset()


@pytest.fixture(scope="session")
def week1():
    return read_orders(ROOT / "sample_orders" / "orders_week_1_2027-01-18.csv")
