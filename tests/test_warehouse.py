"""Packing lists must hold the whole plan, load last stop first, and never overfill a trailer."""
import io

import openpyxl
import pandas as pd
import pytest

from optiengine.config import RunInputs, Settings
from optiengine.data import read_orders
from optiengine.engine import run_plan
from optiengine.report import result_from_dict, result_to_dict
from optiengine.roads import RoadBook
from optiengine.warehouse import (STRICT_NOTE, ltl_pickups, packing_lists, pool_handoffs, trailer_html,
                                  truck_loads)
from conftest import ROOT

STRICT = [{"scope": "account", "scope_value": "Customer ABQ", "rule": "strict"}]


@pytest.fixture(scope="module", params=["Zone 1", "Zone 4", "Zone 5"])
def plan(request, data):
    raw = read_orders(ROOT / "sample_orders" / "orders_mixed_1_2027-02-08.csv")
    return run_plan(raw, data, RunInputs(request.param, 0.5, 25), Settings(), delivery_rules=STRICT,
                    roads=RoadBook(data.zips))


def test_every_order_is_loaded_exactly_once(plan):
    loaded = [o for x in truck_loads(plan) for o in x.lines["order_id"]] + list(ltl_pickups(plan)["order_id"])
    assert sorted(loaded) == sorted(plan.assignments["order_id"])
    pooled = plan.assignments[plan.assignments["service"] == "POOL"]
    assert sorted(pool_handoffs(plan)["order_id"]) == sorted(pooled["order_id"])


def test_multistop_loads_last_stop_first(plan):
    multi = [x for x in truck_loads(plan) if x.type == "Multistop FTL"]
    assert multi
    for x in multi:
        stops = list(x.lines["stop"])
        assert stops == sorted(stops, reverse=True) and stops[0] == x.stops and stops[-1] == 1
        assert "LAST IN, FIRST OUT" in x.instruction
        # unloading from the doors never has to move freight for a later stop
        assert list(x.floor) == sorted(x.floor, reverse=True)
        route = plan.stops[plan.stops["shipment_id"] == x.shipment_id].set_index("stop")["orders"]
        for line in x.lines.itertuples():
            assert line.order_id in route[line.stop].split(", ")


def test_floor_positions_cover_the_load_without_gaps(plan):
    for x in truck_loads(plan):
        assert x.lines["pallets"].sum() == x.pallets and x.lines["weight"].sum() == pytest.approx(x.weight, abs=0.2)
        if not x.floor:
            assert "PTL" in x.type
            continue
        used = []
        for p in x.lines["positions"]:
            a, _, b = p.partition("-")
            used += range(int(a), int(b or a) + 1)
        assert used == list(range(1, x.pallets + 1)) and x.pallets <= x.capacity == 30


def test_strict_orders_are_marked(plan):
    lines = pd.concat([x.lines for x in truck_loads(plan)] + [ltl_pickups(plan)])
    marked = set(lines.loc[lines["note"].str.contains(STRICT_NOTE), "order_id"])
    a = plan.assignments
    assert marked == set(a.loc[a["account"] == "Customer ABQ", "order_id"])


def test_workbook_has_a_sheet_per_truck(plan):
    wb = openpyxl.load_workbook(io.BytesIO(packing_lists(plan)))
    loads = truck_loads(plan)
    assert wb.sheetnames[0] == "Schedule" and {x.shipment_id for x in loads} <= set(wb.sheetnames)
    x = next(x for x in loads if x.type == "Multistop FTL")
    ws = wb[x.shipment_id]
    assert [ws.cell(11 + i, 3).value for i in range(len(x.lines))] == list(x.lines["order_id"])
    text = [c.value for row in ws.iter_rows() for c in row if c.value]
    assert "NOSE (load first)" in text and f"1: stop {x.stops}" in text
    assert "Stop 1" in trailer_html(x)


def test_saved_plans_give_the_same_lists(plan):
    again = result_from_dict(result_to_dict(plan))
    for a, b in zip(truck_loads(plan), truck_loads(again), strict=True):
        assert a.floor == b.floor and a.lines.astype(str).equals(b.lines.astype(str))
