"""Sensitivity results must match a separately built plan with the same change."""
import dataclasses

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from optiengine.config import RunInputs, Settings
from optiengine.data import read_orders
from optiengine.engine import run_plan
from optiengine.report import sensitivity_report
from optiengine.roads import RoadBook
from optiengine.sensitivity import (Case, combine, compare_zones, fuel_curve, rank_changes, standard_changes)
from conftest import ROOT

INPUTS = RunInputs("Zone 1", 0.5, 25)
STRICT = {"scope": "account", "scope_value": "Customer ABQ", "rule": "strict"}
DENY = {"scope": "account", "scope_value": "Customer LQ", "effect": "deny", "carrier_id": "*",
        "service": "MULTISTOP"}


@pytest.fixture(scope="module")
def case(data):
    raw = read_orders(ROOT / "sample_orders" / "orders_mixed_1_2027-02-08.csv")
    return Case(raw, data, INPUTS, Settings(), (DENY,), (STRICT,), {}, RoadBook(data.zips))


@pytest.fixture(scope="module")
def base(case):
    return case.solve()


def by_name(case, *starts):
    return [next(c for c in standard_changes(case) if c.name.startswith(s)) for s in starts]


def test_quick_run_gives_the_same_plan_as_a_full_run(case, base):
    full = run_plan(case.raw, case.data, INPUTS, Settings(), [DENY], [STRICT], None, case.roads)
    pd.testing.assert_frame_equal(base.shipments, full.shipments)


def test_ranked_savings_match_separate_plans(case, base):
    ranked = rank_changes(case, base, by_name(case, "Allow one more", "Drop the strict", "Drop the block"))
    saved = ranked.set_index("change")["savings"]
    total = base.summary["total_cost"]
    want = {"Allow one more": dict(settings=Settings(max_stops=4)), "Drop the strict": dict(delivery=[]),
            "Drop the block": dict(deny=[])}
    for start, kw in want.items():
        other = run_plan(case.raw, case.data, INPUTS, kw.get("settings", Settings()), kw.get("deny", [DENY]),
                         kw.get("delivery", [STRICT]), None, case.roads, details=False)
        name = next(n for n in saved.index if n.startswith(start))
        assert saved[name] == pytest.approx(total - other.summary["total_cost"], abs=0.01) and saved[name] > 0
    assert list(ranked["savings"]) == sorted(ranked["savings"], reverse=True)


def test_loosening_a_limit_or_price_never_costs_more(case, base):
    changes = [c for c in standard_changes(case) if "serve all of" not in c.name]
    assert (rank_changes(case, base, changes)["savings"] >= 0).all()


def test_freight_class_is_never_suggested(case):
    assert not any("class" in (c.name + c.how).lower() for c in standard_changes(case))


def test_changes_leave_the_original_untouched(case, base):
    before = case.data.tl_lane_rates.copy(), case.data.carrier_contracts.copy(), case.settings
    for c in standard_changes(case):
        c.apply(case)
    pd.testing.assert_frame_equal(case.data.tl_lane_rates, before[0])
    pd.testing.assert_frame_equal(case.data.carrier_contracts, before[1])
    assert case.settings == before[2]


def test_carrier_cut_lowers_the_net_price_by_exactly_that_share(case):
    new = by_name(case, "5% off CARR_C")[0].apply(case).data.carrier_contracts.set_index(
        ["carrier_id", "dest_zip3"])
    old = case.data.carrier_contracts.set_index(["carrier_id", "dest_zip3"])
    net = (1 - new["discount_pct"]) / (1 - old["discount_pct"])
    assert net["CARR_C"].round(6).eq(0.95).all() and net["CARR_A"].round(6).eq(1).all()
    assert (new["min_charge"] / old["min_charge"])["CARR_C"].round(6).eq(0.95).all()


def test_combined_changes_are_solved_together(case, base):
    picked = by_name(case, "Allow one more", "Drop the block")
    both = combine(case, base, picked)
    alone = rank_changes(case, base, picked)["savings"]
    assert both["savings"] >= alone.max() - 0.01
    assert both["new_cost"] == pytest.approx(base.summary["total_cost"] - both["savings"], abs=0.01)


def test_plans_with_different_orders_are_not_compared(case, base):
    customer = base.assignments["customer"].iloc[0]
    block = {"scope": "location", "scope_value": customer, "effect": "deny", "carrier_id": "*", "service": "*"}
    blocked = dataclasses.replace(case, restrictions=(block,))
    start = blocked.solve()
    assert len(start.unassigned) >= 1
    row = rank_changes(blocked, start, by_name(blocked, "Drop the block")).iloc[0]
    assert pd.isna(row["savings"]) and "not comparable" in row["note"] and "could not ship before" in row["note"]


def test_joint_plan_ships_the_same_orders_and_never_costs_more(case):
    z = compare_zones(case)
    assert z.comparable and z.gap >= 0 and len(z.zones) == 5
    assert z.zones["orders"].sum() == len(case.raw) and z.zones["pallets"].sum() == z.joint_pallets
    assert z.zones.set_index("zone").loc["Zone 1", "cost"] == case.solve().summary["total_cost"]
    assert (z.shared["zones"].str.count(",") >= 1).all()
    assert (z.shared["pallets"] <= 30).all()


def test_fuel_curve(case, base):
    curve = fuel_curve(case, steps=(-0.5, 0, 0.5))
    for _, part in curve.groupby("fuel"):
        assert part["total_cost"].is_monotonic_increasing
        assert part.loc[part["change"] == 0, "total_cost"].iloc[0] == base.summary["total_cost"]
    assert (curve[["LTL", "PTL", "FTL", "MULTISTOP", "POOL"]].sum(axis=1) == len(base.assignments)).all()
    assert len(sensitivity_report(None, curve)) > 1000


def test_page_finds_savings_for_the_latest_plan():
    at = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=60)
    at.secrets["openrouteservice"] = {}
    at.run()
    at.switch_page("ui/sensitivity.py").run()
    assert "Optimize a load plan first" in at.info[0].value
    at.switch_page("ui/load_plan.py").run()
    at.radio(key="source").set_value("Sample orders").run()
    at.selectbox(key="zone").set_value("Zone 3").run()
    at.number_input(key="tl_fuel").set_value(0.5)
    at.number_input(key="ltl_fuel").set_value(25.0).run()
    next(b for b in at.button if b.label == "Optimize").click().run()
    cost = {m.label: m.value for m in at.metric}["Total cost"]
    at.switch_page("ui/sensitivity.py").run()
    assert not at.exception and cost in at.caption[0].value
    next(b for b in at.button if b.label.startswith("Test ")).click().run()
    assert not at.exception and any("Biggest saving" in m.value for m in at.markdown)
    next(b for b in at.button if b.label == "Test together").click().run()
    assert not at.exception and "Saved together" in {m.label for m in at.metric}
    at.switch_page("ui/about.py").run()
    assert not at.exception
