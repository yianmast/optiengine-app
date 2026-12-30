"""The explanations must agree with the plan, and the pool sample must really use pools."""
import io

import pandas as pd
import pytest

from optiengine.config import RunInputs, Settings
from optiengine.data import read_orders
from optiengine.engine import run_plan
from optiengine.report import price_comparison
from conftest import ROOT


@pytest.fixture(scope="module")
def pool_week():
    return read_orders(ROOT / "sample_orders" / "orders_pool_demo_2027-01-25.csv")


def plan(raw, data, zone, tl=0.5, ltl=25, **kw):
    return run_plan(raw, data, RunInputs(zone, tl, ltl), Settings(), **kw)


@pytest.mark.parametrize("zone,pool", [("Zone 1", "Cali PP"), ("Zone 2", "Texas PP"),
                                       ("Zone 3", "NJ PP"), ("Zone 4", "Florida PP"),
                                       ("Zone 5", "NJ PP")])
@pytest.mark.parametrize("tl,ltl", [(0.4, 20), (0.7, 30)])
def test_pool_sample_uses_pools(data, pool_week, zone, pool, tl, ltl):
    r = plan(pool_week, data, zone, tl, ltl)
    pooled = r.assignments[r.assignments["service"] == "POOL"]
    assert len(pooled) >= 10 and set(pooled["pool_point"]) == {pool}
    assert r.unassigned.empty and not r.warnings and r.new_customers.empty
    inbound = r.shipments[r.shipments["type"] == "Pool inbound"]
    assert (inbound["pallets"] <= 30).all() and (inbound["weight"] <= 45000).all()


@pytest.mark.parametrize("week", ["week1", "pool_week"])
@pytest.mark.parametrize("zone", ["Zone 1", "Zone 3"])
def test_explanations_agree_with_the_plan(request, data, week, zone):
    r = plan(request.getfixturevalue(week), data, zone)
    d = r.decisions.set_index("order_id")
    a = r.assignments.set_index("order_id")
    assert set(d.index) == set(a.index)
    assert (d["cost_in_plan"] - a.loc[d.index, "allocated_cost"]).abs().max() < 0.01
    assert (d["cheapest_alone_cost"] - a.loc[d.index, "baseline_cost"]).abs().max() < 0.01

    # the groups add up to the plan, and their savings add up to the plan's savings
    groups = d.drop_duplicates("shipment_id")
    assert groups["group_cost"].sum() == pytest.approx(r.summary["total_cost"], abs=0.05)
    assert groups["group_savings"].sum() == pytest.approx(r.summary["savings"], abs=0.05)
    assert (groups["group_savings"] >= -0.01).all()

    # the cheapest price listed as available is the one the engine calls cheapest alone
    p = r.prices
    alone = p[p["status"].isin(["Chosen", "Available"]) & ~p["option"].str.startswith("POOL")]
    lowest = alone.groupby("order_id")["price"].min()
    assert (lowest - d["cheapest_alone_cost"]).abs().max() < 0.01

    direct = d[d["chosen"].str.startswith("Direct")]
    pooled = d[d["chosen"].str.startswith("Pool")]
    inbound = p["option"].str.startswith("POOL inbound")
    chosen = p[(p["status"] == "Chosen") & ~inbound]
    assert sorted(p[(p["status"] == "Chosen") & inbound]["order_id"]) == sorted(pooled.index)
    assert sorted(chosen["order_id"]) == sorted([*direct.index, *pooled.index])


def test_pool_tl_cost_is_shown_and_adds_up(data, pool_week):
    r = plan(pool_week, data, "Zone 1")
    trucks, ship = r.pool_trucks, r.shipments.set_index("shipment_id")
    assert len(trucks) == (r.shipments["type"] == "Pool inbound").sum() > 0
    for t in trucks.itertuples():
        assert t.tl_cost == ship.loc[t.inbound_shipment_id, "total_cost"]
        assert t.tl_cost == pytest.approx(t.tl_linehaul + t.tl_fuel, abs=0.01)
        assert t.total_cost == pytest.approx(t.tl_cost + t.ltl_delivery_cost, abs=0.01)
        assert t.savings == pytest.approx(t.cost_if_separate - t.total_cost, abs=0.01)
    pooled = r.decisions[r.decisions["chosen"].str.startswith("Pool")]
    assert pooled["pool_tl_share"].sum() == pytest.approx(trucks["tl_cost"].sum(), abs=0.05)
    assert pooled["pool_ltl_cost"].sum() == pytest.approx(trucks["ltl_delivery_cost"].sum(), abs=0.05)
    assert (pooled["pool_total_cost"] - pooled["cost_in_plan"]).abs().max() < 0.01
    assert pooled["why"].str.contains("TL share").all()


@pytest.mark.parametrize("name", ["mixed_1_2027-02-08", "mixed_2_2027-02-15", "mixed_3_2027-02-22"])
def test_mixed_samples_use_every_method(data, name):
    raw = read_orders(ROOT / "sample_orders" / f"orders_{name}.csv")
    types = set()
    for zone in range(1, 6):
        r = plan(raw, data, f"Zone {zone}")
        assert r.unassigned.empty and not r.warnings and r.new_customers.empty
        types |= set(r.shipments["type"])
    assert {"Direct LTL", "Direct PTL", "Direct FTL", "Multistop FTL", "Consolidated LTL",
            "Pool inbound", "Pool outbound"} <= types


def test_no_alternative_is_cheaper_than_the_chosen_plan(data, week1, pool_week):
    for raw, zone in ((week1, "Zone 1"), (pool_week, "Zone 5"), (pool_week, "Zone 4")):
        s = plan(raw, data, zone).strategies
        assert (s["difference_from_chosen"].dropna() >= -0.01).all()
        assert s.iloc[-1]["difference_from_chosen"] == 0


def test_blocked_prices_show_the_reason(data, week1):
    deny = [dict(scope="account", scope_value="Customer LQ", effect="deny", carrier_id="CARR_C",
                 service="*")]
    p = plan(week1, data, "Zone 1", restrictions=deny).prices
    lq = p[p["customer"].str.startswith("Customer LQ") & (p["carrier"] == "CARR_C")]
    assert len(lq) and (lq["status"] == "Not allowed").all()
    assert lq["note"].str.contains("blocked by account Customer LQ").all()


def test_price_comparison_file(data, week1):
    results = [plan(week1, data, z) for z in ("Zone 1", "Zone 2")]
    book = pd.read_excel(io.BytesIO(price_comparison(results)), sheet_name=None)
    assert list(book) == ["Plan alternatives", "Pool trucks", "Why chosen", "All prices"]
    assert len(book["Why chosen"]) == sum(r.summary["orders_assigned"] for r in results)
