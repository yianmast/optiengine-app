"""Runs the whole plan: validate -> build options -> optimize -> report tables."""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from .candidates import CandidateBuilder, Override
from .config import FTL, MULTISTOP, POOL, RunInputs, Settings
from .data import Dataset, validate_orders
from .explain import explain, strategy_table
from .model import optimize
from .pricing import Pricer
from .restrictions import Rules

SHIPMENT_COLS = ["shipment_id", "service", "type", "carrier", "ship_date", "origin", "destination",
                 "stops", "orders", "pallets", "weight", "miles", "linehaul", "fuel", "stop_fees",
                 "total_cost", "pallet_utilization", "weight_utilization"]
STOP_COLS = ["shipment_id", "stop", "location", "zip", "city", "state", "orders", "pallets",
             "weight", "arrival"]
ASSIGN_COLS = ["order_id", "account", "customer", "zip", "state", "pallets", "weight",
               "requested_ship", "planned_ship", "preferred_delivery", "planned_delivery",
               "service", "carrier", "shipment_id", "inbound_shipment_id", "pool_point",
               "allocated_cost", "baseline_service", "baseline_carrier", "baseline_cost", "strict_date"]


@dataclass
class PlanResult:
    summary: dict
    shipments: pd.DataFrame
    stops: pd.DataFrame
    assignments: pd.DataFrame
    unassigned: pd.DataFrame
    comparison: pd.DataFrame
    other_zones: pd.DataFrame
    new_customers: pd.DataFrame
    decisions: pd.DataFrame   # why each order ships the way it does
    prices: pd.DataFrame      # every price that was compared
    pool_trucks: pd.DataFrame  # TL and LTL cost of every inbound pool truck
    strategies: pd.DataFrame  # plan cost with other combinations of methods
    warnings: list[str] = field(default_factory=list)


def _reason_text(builder: CandidateBuilder, order_id: str) -> str:
    parts = [f"{service}: {', '.join(sorted(why))}"
             for service, why in sorted(builder.reasons.get(order_id, {}).items())]
    return "; ".join(parts + ["no feasible shared truck"])


def run_plan(raw: pd.DataFrame, data: Dataset, inputs: RunInputs, settings: Settings,
             restrictions: list[dict] | None = None, delivery_rules: list[dict] | None = None,
             overrides: dict[str, Override] | None = None, roads=None,
             details: bool = True) -> PlanResult:
    """Plan one zone. details=False skips the price comparisons, for quick what-if runs."""
    checked = validate_orders(raw, data, inputs.zone)
    orders = checked.orders
    builder = CandidateBuilder(data, Pricer(data, inputs, settings),
                               Rules(restrictions, delivery_rules), settings, overrides, roads)
    if roads:
        zips = sorted({o.zip for o in orders})
        roads.ensure_miles([settings.origin_zip, *zips], zips)
    singles = builder.singles(orders)
    baseline = {x.orders[0].order_id: x for x in singles}
    options, trucks = builder.pool(orders)
    same, multi = builder.same_location(orders), builder.multistop(orders)
    candidates = singles + same + multi
    solution = optimize(orders, candidates, options, trucks, settings)

    ships, stops, assigned = [], [], []

    def place(z):
        row = data.zips.loc[z]
        return row["city"], row["state"]

    def label(z):
        return "{}, {} {}".format(*place(z), z)

    def add_shipment(sid, service, kind, carrier, ship, origin, dest, n_stops, group, price):
        p, w = sum(o.pallets for o in group), sum(o.weight for o in group)
        full_truck = service in (FTL, MULTISTOP) or kind == "Pool inbound"
        ships.append([sid, service, kind, carrier, ship, label(origin), label(dest), n_stops,
                      len(group), p, round(w, 1), price.miles, price.linehaul, price.fuel,
                      price.fees, price.total,
                      p / settings.truck_max_pallets if full_truck else None,
                      w / settings.truck_max_weight if full_truck else None])

    def add_stop(sid, n, location, z, group, when):
        stops.append([sid, n, location, z, *place(z), ", ".join(o.order_id for o in group),
                      sum(o.pallets for o in group), round(sum(o.weight for o in group), 1), when])

    def add_order(o, ship, delivered, service, carrier, sid, inbound, pool, cost):
        base = baseline.get(o.order_id)
        assigned.append([o.order_id, o.account, o.customer, o.zip, o.state, o.pallets, o.weight,
                         o.ship_date, ship, o.preferred, delivered, service, carrier, sid, inbound,
                         pool, round(cost, 2), base and base.service, base and base.carrier,
                         base and base.cost, builder._strict(o)])

    def shares(total, group):
        """Split a shared cost by pallets; the last order absorbs the rounding."""
        pallets = sum(o.pallets for o in group)
        parts = [round(total * o.pallets / pallets, 2) for o in group]
        parts[-1] = round(total - sum(parts[:-1]), 2)
        return parts

    number = 0
    for x in sorted(solution.shipments, key=lambda x: (x.service, x.ship_date, x.orders[0].order_id)):
        number += 1
        sid = f"S{number:03d}"
        kind = ("Multistop FTL" if x.service == MULTISTOP
                else f"Consolidated {x.service}" if len(x.orders) > 1 else f"Direct {x.service}")
        add_shipment(sid, x.service, kind, x.carrier, x.ship_date, settings.origin_zip,
                     x.stops[-1].zip, len(x.stops), x.orders, x.price)
        for n, st in enumerate(x.stops, 1):
            add_stop(sid, n, st.location, st.zip, st.orders, st.arrival)
        cost = dict(zip([o.order_id for o in x.orders], shares(x.cost, x.orders)))
        for st in x.stops:
            for o in st.orders:
                add_order(o, x.ship_date, st.arrival, x.service, x.carrier, sid, None, None,
                          cost[o.order_id])

    pool_zip = dict(zip(data.pool_points["pool_point"], data.pool_points["zip"]))
    for (pool, ship, carrier), truck, load in solution.pool_trucks:
        number += 1
        inbound = f"S{number:03d}"
        group = [p.order for p in load]
        add_shipment(inbound, POOL, "Pool inbound", carrier, ship, settings.origin_zip,
                     pool_zip[pool], 1, group, truck)
        add_stop(inbound, 1, pool, pool_zip[pool], group, load[0].pool_arrival)
        for p, share in zip(load, shares(truck.total, group)):
            number += 1
            sid = f"S{number:03d}"
            o = p.order
            add_shipment(sid, POOL, "Pool outbound", p.ltl_carrier, p.pool_departure,
                         pool_zip[pool], o.zip, 1, [o], p.outbound)
            add_stop(sid, 1, o.customer, o.zip, [o], p.delivery)
            add_order(o, ship, p.delivery, POOL, f"{carrier} + {p.ltl_carrier}", sid, inbound,
                      pool, share + p.outbound.total)

    unassigned = pd.concat([
        checked.rejected,
        pd.DataFrame([{"order_id": o.order_id, "reason": _reason_text(builder, o.order_id)}
                      for o in solution.unassigned], columns=["order_id", "reason"]),
    ], ignore_index=True)

    shipments = pd.DataFrame(ships, columns=SHIPMENT_COLS)
    assignments = pd.DataFrame(assigned, columns=ASSIGN_COLS)
    if not assignments.empty:
        assignments = assignments.sort_values("order_id", ignore_index=True)

    decisions = prices = pool_trucks = strategies = pd.DataFrame()
    if details:
        decisions, prices, pool_trucks = explain(builder, orders, same + multi, solution, assignments)
        strategies = strategy_table(orders, singles, same, multi, options, trucks, solution, settings)

    # Savings compare like with like: only orders that also have a baseline option.
    has_base = assignments["baseline_cost"].notna()
    base_cost = float(assignments.loc[has_base, "baseline_cost"].sum())
    comparable = float(assignments.loc[has_base, "allocated_cost"].sum())
    total = float(shipments["total_cost"].sum())
    full = shipments[shipments["pallet_utilization"].notna()]
    summary = {
        "zone": inputs.zone,
        "solver_status": solution.status,
        "orders_in_zone": len(orders) + len(checked.rejected),
        "orders_assigned": len(assignments),
        "orders_unassigned": len(unassigned),
        "orders_other_zones": len(checked.other_zones),
        "total_cost": round(total, 2),
        "baseline_cost": round(base_cost, 2),
        "savings": round(base_cost - comparable, 2),
        "savings_pct": round(100 * (base_cost - comparable) / base_cost, 2) if base_cost else 0.0,
        "orders_without_baseline": int((~has_base).sum()),
        "shipments": len(shipments),
        "pallets": int(assignments["pallets"].sum()),
        "weight": round(float(assignments["weight"].sum()), 1),
        "truck_pallet_utilization": float(full["pallet_utilization"].mean()) if len(full) else None,
        "truck_weight_utilization": float(full["weight_utilization"].mean()) if len(full) else None,
        "detour_miles": ("truck roads" if builder.road_groups and not builder.estimated_groups
                         else "truck roads, some estimated" if builder.road_groups else "estimated"),
        "distance_problem": roads.error if roads else None,
        "options_considered": len(candidates) + len(options),
    }
    comparison = pd.concat([
        assignments.groupby("baseline_service").agg(
            orders=("order_id", "count"), cost=("baseline_cost", "sum")).assign(plan="Baseline"),
        assignments.groupby("service").agg(
            orders=("order_id", "count"), cost=("allocated_cost", "sum")).assign(plan="Optimized"),
    ]).rename_axis("service").reset_index()[["plan", "service", "orders", "cost"]]
    return PlanResult(summary, shipments, pd.DataFrame(stops, columns=STOP_COLS), assignments,
                      unassigned, comparison, checked.other_zones, checked.new_customers,
                      decisions, prices, pool_trucks, strategies, checked.warnings)
