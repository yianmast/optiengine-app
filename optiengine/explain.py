"""Shows why the plan looks the way it does.

price_table     every price looked at for every order, and why some were not allowed
decision_table  one row per order: what was chosen, against what, and the reason
pool_table      one row per inbound pool truck: its TL cost, the LTL deliveries and the savings
strategy_table  what the whole plan would cost with other combinations of methods
"""
from __future__ import annotations

from collections import defaultdict

import pandas as pd

from .candidates import CandidateBuilder, Shipment
from .config import FTL, LTL, MULTISTOP, POOL, PTL, Settings
from .data import Order
from .dates import add_business_days, arrival
from .model import Solution, optimize

PRICE_COLS = ["order_id", "customer", "destination", "pallets", "weight", "option", "carrier",
              "linehaul", "fuel", "price", "tl_share", "price_with_tl", "status", "note"]
DECISION_COLS = ["order_id", "customer", "destination", "pallets", "weight", "chosen", "carrier",
                 "shipment_id", "cost_in_plan", "cheapest_alone", "cheapest_alone_carrier",
                 "cheapest_alone_cost", "next_best_carrier", "next_best_cost", "pool_tl_share",
                 "pool_ltl_cost", "pool_total_cost",
                 "orders_in_group", "group_cost", "group_cost_if_separate", "group_savings", "why"]
POOL_COLS = ["pool_point", "inbound_shipment_id", "ship_date", "tl_carrier", "orders", "pallets",
             "weight", "truck_fill", "tl_linehaul", "tl_fuel", "tl_cost", "ltl_delivery_cost",
             "total_cost", "cost_if_separate", "savings"]
INBOUND, OUTBOUND = "POOL inbound TL", "POOL outbound LTL"
STRATEGY_COLS = ["strategy", "total_cost", "difference_from_chosen", "orders_not_assigned", "note"]


def _usd(x: float) -> str:
    return f"${x:,.2f}"


def _place(b: CandidateBuilder, z: str) -> str:
    row = b.data.zips.loc[z]
    return f"{row['city']}, {row['state']} {z}"


def quotes(b: CandidateBuilder, o: Order) -> list[dict]:
    """Every stand-alone price for one order, plus both legs of every pool it could use."""
    s, rows = b.s, []
    forced = b._service_ok(o, FTL) and not b._service_ok(o, LTL)
    natural = (FTL if forced or o.pallets > s.ptl_max_pallets
               else LTL if o.pallets <= s.ltl_max_pallets else PTL)
    fits = o.pallets <= s.truck_max_pallets and o.weight <= s.truck_max_weight

    def add(option, carrier, price, blocks, note="", share=None):
        rows.append({"option": option, "carrier": carrier,
                     "linehaul": price and price.linehaul, "fuel": price and price.fuel,
                     "price": price and price.total, "tl_share": share,
                     "price_with_tl": (round(price.total + share, 2)
                                       if price and share is not None else None),
                     "status": "Not allowed" if blocks else "Available",
                     "note": "; ".join(blocks) or note})

    for service in (LTL, PTL, FTL):
        if service != natural and service != FTL:
            add(service, "", None, [f"{o.pallets} pallets ships {natural} by the pallet bands"])
            continue
        mode = "LTL" if service == LTL else "TL"
        carriers = b.data.ltl_carriers if service == LTL else b.data.tl_carriers
        on_time = b._schedule([(o,)], mode) is not None
        for c in carriers:
            price = (b.pricer.ltl(c, s.origin_zip, o.zip3, o.weight) if service == LTL
                     else b.pricer.ptl(c, o.zip3, o.pallets, o.weight) if service == PTL
                     else b.pricer.ftl(c, o.zip3))
            blocks = []
            if not fits:
                blocks.append("exceeds one truck")
            if service != natural:
                blocks.append(f"for reference: {o.pallets} pallets ships {natural} on its own")
            if not b._service_ok(o, service):
                blocks.append(f"order must ship {b.overrides[o.order_id].service} this run")
            if why := b.rules.denied(o.account, o.customer, c, service):
                blocks.append(why)
            if price is None:
                blocks.append(f"no rate to {o.zip3}")
            if not on_time:
                blocks.append("cannot meet the delivery window")
            add(service, c, price, blocks)

    served = [p for p in b.data.pool_points.itertuples()
              if o.state in {x.strip().upper() for x in p.states_served.split(",")}]
    if not served:
        add(POOL, "", None, [f"no pool point serves {o.state}"])
    for p in served:
        days = b.transit.get((b.data.zips["state"].get(p.zip), "TL"))
        on_time = days is not None and any(
            b._delivery_ok(o, arrival(add_business_days(arrival(d, days),
                                                        s.pool_handling_business_days),
                                      s.pool_outbound_transit_days))
            for d in b._ship_dates(o))
        trucks = []
        for c in b.data.tl_carriers:
            truck = b.pricer.ftl(c, p.zip[:3])
            blocks = []
            if not fits:
                blocks.append("exceeds one truck")
            if not b._service_ok(o, POOL):
                blocks.append(f"order must ship {b.overrides[o.order_id].service} this run")
            if why := b.rules.denied(o.account, o.customer, c, POOL):
                blocks.append(why)
            if truck is None:
                blocks.append(f"no TL rate to {p.pool_point}")
            if not on_time:
                blocks.append("cannot meet the delivery window")
            add(f"{INBOUND} ({p.pool_point})", c, truck, blocks,
                "whole truck, shared by every order on it")
            if truck and not blocks:
                trucks.append(truck.total)
        full = max(o.pallets / s.truck_max_pallets, o.weight / s.truck_max_weight)
        share = round(min(trucks) * full, 2) if trucks else None
        for c in b.data.ltl_carriers:
            price = b.pricer.ltl(c, p.zip, o.zip3, o.weight)
            blocks = []
            if not fits:
                blocks.append("exceeds one truck")
            if not b._service_ok(o, POOL):
                blocks.append(f"order must ship {b.overrides[o.order_id].service} this run")
            if why := b.rules.denied(o.account, o.customer, c, POOL):
                blocks.append(why)
            if price is None:
                blocks.append(f"no rate from {p.pool_point} to {o.zip3}")
            if not trucks and not blocks and on_time:
                blocks.append(f"no allowed inbound truck to {p.pool_point}")
            if not on_time:
                blocks.append("cannot meet the delivery window")
            add(f"{OUTBOUND} ({p.pool_point})", c, price, blocks,
                "TL share assumes a full truck", share)
    return rows


def explain(b: CandidateBuilder, orders: list[Order], shared: list[Shipment], solution: Solution,
            assignments: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Return (decision table, price table, pool truck table)."""
    placed = assignments.set_index("order_id")
    group_of, group_cost, members = {}, {}, defaultdict(list)
    for x in solution.shipments:
        gid = placed.loc[x.orders[0].order_id, "shipment_id"]
        group_cost[gid] = x.cost
        for o in x.orders:
            group_of[o.order_id] = gid
            members[gid].append(o.order_id)
    pool_rows, legs = [], {}
    for (pool_name, ship, tl_carrier), truck, load in solution.pool_trucks:
        gid = placed.loc[load[0].order.order_id, "inbound_shipment_id"]
        group_cost[gid] = truck.total + sum(p.outbound.total for p in load)
        for p in load:
            oid = p.order.order_id
            group_of[oid] = gid
            members[gid].append(oid)
            total = placed.loc[oid, "allocated_cost"]
            legs[oid] = (round(total - p.outbound.total, 2), p.outbound.total, total, tl_carrier)
        alone = [b.best_single.get(p.order.order_id) for p in load]
        separate = None if None in alone else round(sum(alone), 2)
        pallets, weight = (sum(getattr(p.order, k) for p in load) for k in ("pallets", "weight"))
        pool_rows.append([
            pool_name, gid, ship, tl_carrier, len(load), pallets, round(weight, 1),
            max(pallets / b.s.truck_max_pallets, weight / b.s.truck_max_weight),
            truck.linehaul, truck.fuel, truck.total,
            round(sum(p.outbound.total for p in load), 2), round(group_cost[gid], 2), separate,
            None if separate is None else round(separate - group_cost[gid], 2)])

    best_shared: dict[str, float] = {}
    for x in shared:
        gain = sum(b.best_single.get(o.order_id, float("inf")) for o in x.orders) - x.cost
        for o in x.orders:
            best_shared[o.order_id] = max(best_shared.get(o.order_id, 0), gain)

    decisions, prices = [], []
    for o in orders:
        head = [o.order_id, o.customer, _place(b, o.zip), o.pallets, o.weight]
        rows = quotes(b, o)
        usable = [r for r in rows if r["status"] == "Available"]
        alone = sorted((r for r in usable if not r["option"].startswith(POOL)),
                       key=lambda r: (r["price"], r["carrier"]))
        pool = sorted((r for r in usable if r["option"].startswith(OUTBOUND)),
                      key=lambda r: r["price_with_tl"])
        best = alone[0] if alone else None
        second = alone[1] if len(alone) > 1 else None
        chosen = placed.loc[o.order_id] if o.order_id in placed.index else None

        for r in rows:
            if chosen is not None and r["status"] == "Available":
                direct = (r["option"] == chosen["service"] and r["carrier"] == chosen["carrier"]
                          and len(members[group_of[o.order_id]]) == 1)
                if direct:
                    r["status"] = "Chosen"
                elif chosen["service"] == POOL:
                    tl_share, _, total, tl_carrier = legs[o.order_id]
                    if (r["option"] == f"{INBOUND} ({chosen['pool_point']})"
                            and r["carrier"] == tl_carrier):
                        r["status"] = "Chosen"
                    elif (r["option"] == f"{OUTBOUND} ({chosen['pool_point']})"
                          and chosen["carrier"].endswith(f"+ {r['carrier']}")):
                        r.update(status="Chosen", tl_share=tl_share, price_with_tl=total,
                                 note="TL share of the truck this order is on")
            prices.append([*head, *(r[c] for c in PRICE_COLS[5:])])

        if chosen is None:
            decisions.append([*head, "Not assigned"] + [None] * (len(DECISION_COLS) - 7)
                             + ["See the Unassigned list."])
            continue

        gid = group_of[o.order_id]
        group, cost = members[gid], group_cost[gid]
        singles = [b.best_single.get(i) for i in group]
        separate = None if None in singles else round(sum(singles), 2)
        n = len(group)
        if chosen["service"] == POOL:
            label = f"Pool ({chosen['pool_point']})"
            tl_share, ltl, _, _ = legs[o.order_id]
            truck_cost = next(row[10] for row in pool_rows if row[1] == gid)
            method = (f"{n} orders share one TL truck to {chosen['pool_point']} "
                      f"({_usd(truck_cost)}), then ship LTL ({_usd(cost - truck_cost)}). "
                      f"This order: {_usd(tl_share)} TL share + {_usd(ltl)} LTL. Whole group")
        elif chosen["service"] == MULTISTOP:
            label, method = "Multistop FTL", f"{n} orders share one multistop truck"
        elif n > 1:
            label = f"Consolidated {chosen['service']}"
            method = f"{n} orders for this location ship together"
        else:
            label = f"Direct {chosen['service']}"

        if n > 1 or chosen["service"] in (POOL, MULTISTOP):
            why = f"{method}: {_usd(cost)} in total"
            why += (f", against {_usd(separate)} shipped separately. Saves {_usd(separate - cost)}."
                    if separate is not None else
                    ". At least one of them has no allowed option on its own.")
        else:
            why = f"Cheapest option on its own: {chosen['carrier']} at {_usd(best['price'])}"
            why += f"; next was {second['carrier']} at {_usd(second['price'])}." if second else "."
            if o.order_id in best_shared:
                why += " It could join a shared shipment, but the full plan is not cheaper with it."
            else:
                why += " No shared shipment beats shipping separately."
            if pool:
                out = pool[0]
                if out["price"] >= best["price"]:
                    why += (f" Pool: the outbound leg alone is {_usd(out['price'])}, "
                            "no better than direct.")
                else:
                    why += (f" Pool: {_usd(out['tl_share'])} TL share of a full truck + "
                            f"{_usd(out['price'])} LTL = {_usd(out['price_with_tl'])}. "
                            "The full plan is not cheaper with it.")
            else:
                note = next(r["note"] for r in rows if r["option"].startswith(POOL))
                why += f" Pool: {note}."
        decisions.append([
            *head, label, chosen["carrier"], gid, chosen["allocated_cost"],
            best and best["option"], best and best["carrier"], best and best["price"],
            second and second["carrier"], second and second["price"],
            *(legs[o.order_id][:3] if o.order_id in legs
              else (pool[0]["tl_share"], pool[0]["price"], pool[0]["price_with_tl"]) if pool
              else (None, None, None)), n, round(cost, 2), separate,
            None if separate is None else round(separate - cost, 2), why])
    return (pd.DataFrame(decisions, columns=DECISION_COLS), pd.DataFrame(prices, columns=PRICE_COLS),
            pd.DataFrame(pool_rows, columns=POOL_COLS))


def strategy_table(orders, singles, same, multi, options, trucks, chosen: Solution,
                   s: Settings) -> pd.DataFrame:
    if not orders:
        return pd.DataFrame(columns=STRATEGY_COLS)

    def solve(shipments, use_pool=False, **kw):
        x = optimize(orders, shipments, options if use_pool else [], trucks if use_pool else {}, s, **kw)
        return x.objective, len(x.unassigned)

    base = singles + same
    rows = [
        ("Every order on its own", *solve(singles), "This is the baseline."),
        ("Combine same-location orders", *solve(base), ""),
        ("Same-location and multistop, no pools", *solve(base + multi), ""),
        ("Same-location and pools, no multistop", *solve(base, True), ""),
    ]
    if options:
        rows.append(("Cheapest plan that uses at least one pool truck",
                     *solve(base + multi, True, require_pool=True), ""))
    else:
        rows.append(("Cheapest plan that uses at least one pool truck", None, None,
                     "No order can gain from a pool: none is eligible, or the outbound leg "
                     "alone costs at least as much as shipping direct."))
    rows.append(("Chosen plan: all methods available", chosen.objective, len(chosen.unassigned), ""))
    out = []
    for name, cost, missing, note in rows:
        if missing and missing > len(chosen.unassigned):
            note = (note + " Not comparable: it leaves more orders unassigned.").strip()
        out.append([name, cost, None if cost is None else round(cost - chosen.objective, 2),
                    missing, note])
    return pd.DataFrame(out, columns=STRATEGY_COLS)
