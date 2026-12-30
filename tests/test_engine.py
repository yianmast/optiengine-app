"""Optimizer checked against brute force, plus rule checks on complete real plans."""
import dataclasses
import random
from datetime import date
from itertools import product

import pandas as pd
import pytest

from optiengine.candidates import CandidateBuilder, Override, PoolOption, Shipment, Stop
from optiengine.config import RunInputs, Settings
from optiengine.data import Order, validate_orders
from optiengine.dates import business_days_between
from optiengine.engine import run_plan
from optiengine.model import optimize
from optiengine.pricing import Price, Pricer
from optiengine.restrictions import Rules

MON = date(2027, 1, 18)
S = Settings()


def order(i, zip_="90001", state="CA", pallets=2, weight=None, pref=date(2027, 1, 22), cust=None):
    return Order(str(i), "A", cust or f"C{i}", zip_, state, pallets, weight or pallets * 600.0,
                 MON, pref)


def raw_orders(rows):
    base = dict(ship_date="1/18/2027", preferred_delivery="1/22/2027", account="A")
    return pd.DataFrame([base | dict(order_id=str(i), customer=f"C{i}") | r
                         for i, r in enumerate(rows, 1)]).astype(str)


def plan(raw, data, zone="Zone 1", settings=S, tl=0.5, ltl=25, **kw):
    return run_plan(raw, data, RunInputs(zone, tl, ltl), settings, **kw)


# ---------- optimizer ----------

def min_trucks(orders):
    """Exhaustive bin packing."""
    best = len(orders)
    for bins in product(range(len(orders)), repeat=len(orders)):
        loads = {}
        for o, b in zip(orders, bins):
            p, w = loads.get(b, (0, 0))
            loads[b] = (p + o.pallets, w + o.weight)
        if all(p <= 30 and w <= 45000 for p, w in loads.values()):
            best = min(best, len(loads))
    return best


@pytest.mark.parametrize("seed", range(12))
def test_optimizer_matches_brute_force(seed):
    rng = random.Random(seed)
    orders = [order(i, pallets=rng.choice([4, 11, 12, 16, 17])) for i in range(5)]

    def ship(group, cost):
        stops = tuple(Stop(o.customer, o.zip, (o,), MON) for o in group)
        return Shipment("X", "T", MON, stops, Price(cost, 0))

    singles = [ship([o], rng.randint(300, 900)) for o in orders]
    pairs = [ship(rng.sample(orders, 2), rng.randint(500, 1500)) for _ in range(4)]
    lanes = {("P", MON, "T1"): Price(rng.randint(400, 900), 0),
             ("P", MON, "T2"): Price(rng.randint(400, 900), 0)}
    options = [PoolOption(o, *lane, "L", MON, MON, MON, Price(rng.randint(50, 200), 0))
               for o in orders for lane in lanes if rng.random() < 0.8]
    solved = optimize(orders, singles + pairs, options, lanes, S)

    best = float("inf")
    for used in product([0, 1], repeat=len(pairs)):
        picked = [p for p, u in zip(pairs, used) if u]
        covered = [o.order_id for p in picked for o in p.orders]
        if len(set(covered)) != len(covered):
            continue
        rest = [o for o in orders if o.order_id not in covered]
        choices = [[singles[orders.index(o)]] + [p for p in options if p.order is o] for o in rest]
        for combo in product(*choices):
            cost = sum(p.cost for p in picked)
            cost += sum(c.cost if isinstance(c, Shipment) else c.outbound.total for c in combo)
            for lane, truck in lanes.items():
                load = [c.order for c in combo if isinstance(c, PoolOption) and c.lane == lane]
                cost += truck.total * min_trucks(load) if load else 0
            best = min(best, cost)
    assert solved.objective == pytest.approx(best, abs=0.01)
    assert not solved.unassigned


def test_whole_orders_are_not_split_across_pool_trucks():
    # 3 x 16 pallets = 48, which looks like 2 trucks, but no two orders fit together.
    orders = [order(i, pallets=16) for i in range(3)]
    lane = ("P", MON, "T")
    options = [PoolOption(o, *lane, "L", MON, MON, MON, Price(10, 0)) for o in orders]
    solved = optimize(orders, [], options, {lane: Price(100, 0)}, S)
    assert len(solved.pool_trucks) == 3 and solved.objective == 330


def test_cost_pruning_never_changes_the_best_plan(data, week1, monkeypatch):
    raw = pd.concat([week1[week1["dest_zip"].str[:2].isin(["91", "92"])]])
    kept = plan(raw, data)
    monkeypatch.setattr(CandidateBuilder, "_worth_it", lambda self, orders, cost: True)
    full = plan(raw, data)
    assert full.summary["options_considered"] > kept.summary["options_considered"]
    assert full.summary["total_cost"] == pytest.approx(kept.summary["total_cost"], abs=0.01)


# ---------- routing ----------

def test_detour_limit_is_per_added_stop(data):
    b = CandidateBuilder(data, None, Rules(), S)
    line = {"60126": 0, "a": 100, "b": 200, "c": 300, "d": 340}
    b.distance = lambda x, y: abs(line[x] - line[y])
    assert b.route(["c", "a", "b"]) == ([1, 2, 0], 0)     # on the way: no detour, farthest last
    side = {("60126", "c"): 300, ("60126", "a"): 200, ("a", "c"): 129}
    b.distance = lambda x, y: side.get((x, y), side.get((y, x), 0))
    assert b.route(["a", "c"]) == ([0, 1], 29)
    side[("a", "c")] = 131
    assert b.route(["a", "c"]) is None


# ---------- service bands ----------

@pytest.mark.parametrize("pallets,service", [(6, "LTL"), (7, "PTL"), (18, "PTL"), (19, "FTL"),
                                             (30, "FTL")])
def test_direct_service_bands(data, pallets, service):
    r = plan(raw_orders([dict(dest_zip="90001", pallets=pallets, weight=pallets * 600)]), data)
    assert r.assignments.loc[0, "service"] == service


def test_too_big_for_a_truck_is_reported(data):
    r = plan(raw_orders([dict(dest_zip="90001", pallets=31, weight=9000),
                         dict(dest_zip="90001", pallets=20, weight=45001)]), data)
    assert len(r.unassigned) == 2 and r.unassigned["reason"].str.contains("exceeds one truck").all()


# ---------- restrictions and overrides ----------

def test_blocked_carrier_is_never_used_and_can_make_an_order_infeasible(data):
    raw = raw_orders([dict(dest_zip="83716", pallets=2, weight=1200)])
    first = plan(raw, data).assignments.loc[0, "carrier"]
    deny = [dict(scope="account", scope_value="A", effect="deny", carrier_id=first, service="*")]
    assert plan(raw, data, restrictions=deny).assignments.loc[0, "carrier"] != first
    everything = [deny[0] | dict(carrier_id="*")]
    r = plan(raw, data, restrictions=everything)
    assert r.assignments.empty and "blocked by account A" in r.unassigned.loc[0, "reason"]


def test_order_can_be_forced_to_ftl_but_not_to_ptl_pricing(data):
    raw = raw_orders([dict(dest_zip="90001", pallets=3, weight=1800)])
    r = plan(raw, data, overrides={"1": Override("FTL")})
    assert r.assignments.loc[0, "service"] == "FTL"
    r = plan(raw, data, overrides={"1": Override("PTL")})
    assert "3 pallets is priced as LTL" in r.unassigned.loc[0, "reason"]


def test_strict_order_arrives_exactly_on_its_date(data):
    raw = raw_orders([dict(dest_zip="90001", pallets=8, weight=4800,
                           preferred_delivery="1/25/2027")])
    r = plan(raw, data, overrides={"1": Override(strict=True)})
    # CA TL is 4 days: Mon arrives Fri; Tue arrives Sat -> held to Mon 25th
    assert str(r.assignments.loc[0, "planned_delivery"]) == "2027-01-25"
    raw["preferred_delivery"] = "1/21/2027"
    r = plan(raw, data, overrides={"1": Override(strict=True)})
    assert "delivery window" in r.unassigned.loc[0, "reason"]


def test_multistop_needs_every_customer_to_allow_it(data):
    rows = [dict(dest_zip="90001", pallets=6, weight=5400), dict(dest_zip="90002", pallets=6, weight=5400),
            dict(dest_zip="90003", pallets=6, weight=5400)]
    raw = raw_orders(rows)
    cheap = dict(tl=0, ltl=200)
    assert set(plan(raw, data, **cheap).assignments["service"]) == {"MULTISTOP"}
    deny = [dict(scope="location", scope_value="C2", effect="deny", carrier_id="*",
                 service="MULTISTOP")]
    r = plan(raw, data, restrictions=deny, **cheap).assignments.set_index("order_id")
    assert r.loc["2", "service"] != "MULTISTOP"


def test_multistop_is_only_possible_for_order_with_no_option_of_its_own(data):
    raw = raw_orders([dict(dest_zip="90001"), dict(dest_zip="90002")]).assign(pallets="2", weight="1200")
    r = plan(raw, data, overrides={"1": Override("MULTISTOP")})
    assert set(r.assignments["service"]) == {"MULTISTOP"}
    assert r.summary["orders_without_baseline"] == 1
    alone = plan(raw.head(1), data, overrides={"1": Override("MULTISTOP")})
    assert "no feasible shared truck" in alone.unassigned.loc[0, "reason"]


# ---------- pool ----------

def test_pool_dates_and_cost(data):
    raw = raw_orders([dict(dest_zip="75201", pallets=3, weight=1800, preferred_delivery="1/25/2027")])
    r = plan(raw, data, "Zone 2", overrides={"1": Override("POOL")})
    a = r.assignments.loc[0]
    # TX TL 3 days: Mon -> Thu 21, handling -> Fri 22, 1 day -> Sat -> Mon 25
    assert (str(a["planned_ship"]), str(a["planned_delivery"])) == ("2027-01-18", "2027-01-25")
    assert list(r.shipments["type"]) == ["Pool inbound", "Pool outbound"]
    assert a["allocated_cost"] == pytest.approx(r.shipments["total_cost"].sum())
    pricer = Pricer(data, RunInputs("Zone 2", 0.5, 25), S)
    want = (min(pricer.ftl(c, "750").total for c in data.tl_carriers)
            + min(pricer.ltl(c, "75050", "752", 1800).total for c in data.ltl_carriers))
    assert a["allocated_cost"] == pytest.approx(want, abs=0.01)


def test_pool_territory(data):
    raw = raw_orders([dict(dest_zip="80019", pallets=3, weight=1800)])  # CO: no pool
    r = plan(raw, data, "Zone 2", overrides={"1": Override("POOL")})
    assert "no pool point serves CO" in r.unassigned.loc[0, "reason"]


def test_pool_is_chosen_when_it_is_cheaper(data):
    zips = ["75201", "75202", "76103", "77032", "78218", "79401", "73013", "70123", "72209", "74701"]
    raw = raw_orders([dict(dest_zip=z, pallets=3, weight=2700, preferred_delivery="1/25/2027")
                      for z in zips])
    lanes = data.tl_lane_rates.assign(ftl_rate_per_mile=0.2, ftl_min_charge=50.0)
    base = data.ltl_base_rates.copy()
    outbound = base["origin_zip"] == "75050"
    base.loc[outbound, [c for c in base if c.startswith("rate_")]] *= 0.1
    contracts = data.carrier_contracts.assign(min_charge=10.0)
    cheap = dataclasses.replace(data, tl_lane_rates=lanes, ltl_base_rates=base,
                                carrier_contracts=contracts)
    deny = [dict(scope="all", scope_value="", effect="deny", carrier_id="*", service="MULTISTOP")]
    r = plan(raw, cheap, "Zone 2", tl=0, restrictions=deny)
    assert (r.assignments["service"] == "POOL").all()
    assert (r.shipments["type"] == "Pool inbound").sum() == 1
    assert r.summary["savings"] > 0


# ---------- complete plans on the real week ----------

@pytest.mark.parametrize("zone", [f"Zone {i}" for i in range(1, 6)])
def test_real_week_obeys_every_rule(data, week1, zone):
    strict = [dict(scope="account", scope_value="Customer ABQ", rule="strict")]
    deny = [dict(scope="account", scope_value="Customer LQ", effect="deny", carrier_id="CARR_C",
                 service="*")]
    r = plan(week1, data, zone, delivery_rules=strict, restrictions=deny)
    a, ship = r.assignments, r.shipments.set_index("shipment_id")

    expected = {o.order_id for o in validate_orders(week1, data, zone).orders}
    placed = list(a["order_id"]) + list(r.unassigned["order_id"])
    assert sorted(placed) == sorted(expected)                       # nobody lost or duplicated
    assert len(placed) + len(r.other_zones) == len(week1)

    for row in a.itertuples():
        gap = business_days_between(row.preferred_delivery, row.planned_delivery)
        assert gap == 0 if row.account == "Customer ABQ" else abs(gap) <= 2
        assert 0 <= business_days_between(row.requested_ship, row.planned_ship) <= 2
        assert row.planned_ship.weekday() < 5 and row.planned_delivery.weekday() < 5
        if row.account == "Customer LQ":
            assert "CARR_C" not in row.carrier

    full = ship[ship["pallet_utilization"].notna()]
    assert (full["pallets"] <= 30).all() and (full["weight"] <= 45000).all()
    assert (ship["stops"] <= 3).all()
    assert ship[ship["type"] == "Direct LTL"]["pallets"].max() <= 6
    ptl = ship[ship["type"] == "Direct PTL"]["pallets"]
    assert ptl.empty or ptl.between(7, 18).all()

    assert a["allocated_cost"].sum() == pytest.approx(ship["total_cost"].sum(), abs=0.01)
    assert r.summary["total_cost"] == pytest.approx(ship["total_cost"].sum(), abs=0.01)
    assert r.summary["savings"] >= -0.01


def test_combining_same_location_is_optional_and_never_costs_more(data, week1):
    off = plan(week1, data).summary["total_cost"]
    on = plan(week1, data, settings=Settings(combine_same_location=True)).summary["total_cost"]
    assert on <= off + 0.01


def test_empty_zone_does_not_crash(data, week1):
    r = plan(week1.head(1), data, "Zone 1")  # a Texas order only
    assert r.summary["orders_in_zone"] == 0 and len(r.other_zones) == 1
