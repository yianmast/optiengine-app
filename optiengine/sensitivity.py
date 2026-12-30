"""What would save more money?

Each change is applied to a finished run and the whole plan is optimized again, so a saving
is the difference between two optimal plans, not a rule of thumb.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd

from .candidates import Override
from .config import ALL_ZONES, RunInputs, Settings
from .data import Dataset
from .engine import PlanResult, run_plan
from .report import dataset_from_snapshot
from .roads import SavedMiles

POLICY, CUSTOMER, CARRIER, NETWORK = ("Your operations", "Customer agreement", "Carrier negotiation",
                                      "Pool network")
RANK_COLS = ["change", "who", "savings", "savings_pct", "new_cost", "note", "how"]


@dataclass(frozen=True)
class Case:
    """Everything one run needs. Changes return a modified copy."""

    raw: pd.DataFrame
    data: Dataset
    inputs: RunInputs
    settings: Settings
    restrictions: tuple = ()
    delivery_rules: tuple = ()
    overrides: dict = field(default_factory=dict)
    roads: object = None

    def solve(self) -> PlanResult:
        return run_plan(self.raw, self.data, self.inputs, self.settings, list(self.restrictions),
                        list(self.delivery_rules), self.overrides, self.roads, details=False)

    def set(self, **settings) -> "Case":
        return replace(self, settings=replace(self.settings, **settings))

    def table(self, name: str, df: pd.DataFrame) -> "Case":
        return replace(self, data=replace(self.data, **{name: df}))

    @classmethod
    def from_saved(cls, doc: dict) -> "Case":
        """Rebuild a run from its saved copy, with the rates and rules it used."""
        miles = doc.get("road_miles")
        return cls(pd.DataFrame(doc["orders"]), dataset_from_snapshot(doc["reference"]),
                   RunInputs(**doc["inputs"]), Settings.from_dict(doc["settings"]),
                   tuple(doc["rules"]["restrictions"]), tuple(doc["rules"]["delivery_rules"]),
                   {k: Override(**v) for k, v in doc["overrides"].items()},
                   SavedMiles(miles) if miles else None)


@dataclass(frozen=True)
class Change:
    name: str
    who: str   # who has to agree
    how: str   # exactly what was changed
    apply: Callable[[Case], Case]


# ---------- the changes ----------

def _cut_tl(carrier: str, cut: float) -> Callable[[Case], Case]:
    def apply(c: Case) -> Case:
        df = c.data.tl_lane_rates.copy()
        keep = np.where(df["carrier_id"] == carrier, 1 - cut, 1.0)
        for column in ("ftl_rate_per_mile", "ftl_min_charge"):
            df[column] = df[column] * keep
        return c.table("tl_lane_rates", df)
    return apply


def _cut_ltl(carrier: str, cut: float) -> Callable[[Case], Case]:
    def apply(c: Case) -> Case:
        df = c.data.carrier_contracts.copy()
        keep = np.where(df["carrier_id"] == carrier, 1 - cut, 1.0)
        df["discount_pct"] = 1 - (1 - df["discount_pct"]) * keep
        df["min_charge"] = df["min_charge"] * keep
        return c.table("carrier_contracts", df)
    return apply


def _widen_pool(pool: str, states: list[str]) -> Callable[[Case], Case]:
    def apply(c: Case) -> Case:
        df = c.data.pool_points.copy()
        df.loc[df["pool_point"] == pool, "states_served"] = ", ".join(states)
        days = c.settings.pool_outbound_transit_days + 1
        return c.table("pool_points", df).set(pool_outbound_transit_days=days)
    return apply


def _drop_rule(kind: str, rule: dict) -> Callable[[Case], Case]:
    return lambda c: replace(c, **{kind: tuple(r for r in getattr(c, kind) if r != rule)})


def _drop_override(order_id: str) -> Callable[[Case], Case]:
    return lambda c: replace(c, overrides={k: v for k, v in c.overrides.items() if k != order_id})


def rule_text(r: dict) -> str:
    who = "everyone" if r["scope"] == "all" else r["scope_value"]
    if "rule" in r:
        return f"{r['rule']} delivery date for {who}"
    carrier = "all carriers" if r["carrier_id"] == "*" else r["carrier_id"]
    service = "all services" if r["service"] == "*" else r["service"]
    return f"block on {carrier}, {service}, for {who}"


def standard_changes(case: Case, cut: float = 0.05) -> list[Change]:
    """The changes worth testing for this run. Only ones that loosen a limit or lower a price."""
    s, data = case.settings, case.data
    changes = [
        Change("Deliver up to 1 more business day early or late", CUSTOMER,
               f"Delivery flexibility from ±{s.flex_business_days} to ±{s.flex_business_days + 1} "
               "business days. Strict dates stay strict.",
               lambda c: c.set(flex_business_days=s.flex_business_days + 1)),
        Change("Hold orders 1 more business day to combine them", POLICY,
               f"Latest ship delay from {s.max_ship_delay_business_days} to "
               f"{s.max_ship_delay_business_days + 1} business days, same delivery windows.",
               lambda c: c.set(max_ship_delay_business_days=s.max_ship_delay_business_days + 1)),
        Change("Accept longer multistop detours", POLICY,
               f"Detour limit per added stop from {s.max_detour_miles:g} to "
               f"{s.max_detour_miles + 30:g} miles.",
               lambda c: c.set(max_detour_miles=s.max_detour_miles + 30)),
        Change("Negotiate a lower PTL minimum", CARRIER,
               f"PTL minimum from {s.ptl_min_pct_of_ftl:.0%} to "
               f"{max(0, s.ptl_min_pct_of_ftl - 0.1):.0%} of the FTL price.",
               lambda c: c.set(ptl_min_pct_of_ftl=max(0.0, s.ptl_min_pct_of_ftl - 0.1))),
    ]
    if s.max_stops < 4:
        changes.append(Change(
            "Allow one more stop per truck", POLICY,
            f"Locations per multistop truck from {s.max_stops} to {s.max_stops + 1}.",
            lambda c: c.set(max_stops=s.max_stops + 1)))
    if not s.combine_same_location:
        changes.append(Change("Combine orders for the same location", POLICY,
                              "One LTL or PTL shipment for all orders to a location.",
                              lambda c: c.set(combine_same_location=True)))
    zone_states = sorted(data.shipping_zones.loc[data.shipping_zones["zone"] == case.inputs.zone, "state"])
    state_of = dict(zip(data.pool_points["pool_point"], data.pool_points["states_served"]))
    if s.pool_handling_business_days > 0:
        changes.append(Change("Same-day handling at pool points", NETWORK,
                              f"Pool handling from {s.pool_handling_business_days} to 0 business days.",
                              lambda c: c.set(pool_handling_business_days=0)))
    for pool, served in state_of.items():
        now = [x.strip() for x in served.split(",")]
        if set(now) & set(zone_states) and set(zone_states) - set(now):
            wider = sorted({*now, *zone_states})
            changes.append(Change(
                f"Let {pool} serve all of {case.inputs.zone}", NETWORK,
                f"{pool} serves {', '.join(wider)} where it has rates. To be careful, every pool "
                f"delivery in this test takes {s.pool_outbound_transit_days + 1} days.",
                _widen_pool(pool, wider)))

    for carrier in data.tl_carriers:
        changes.append(Change(f"{cut:.0%} off {carrier} linehaul", CARRIER,
                              f"{carrier} rate per mile and minimum down {cut:.0%}. Fuel unchanged.",
                              _cut_tl(carrier, cut)))
    for carrier in data.ltl_carriers:
        changes.append(Change(f"{cut:.0%} off {carrier} LTL", CARRIER,
                              f"{carrier} net LTL price and minimum charge down {cut:.0%}.",
                              _cut_ltl(carrier, cut)))

    for kind in ("restrictions", "delivery_rules"):
        for r in getattr(case, kind):
            if r.get("effect") != "allow" and r.get("rule") != "flexible":
                changes.append(Change(f"Drop the {rule_text(r)}", CUSTOMER,
                                      "Removes this one rule and keeps the others.",
                                      _drop_rule(kind, r)))
    for order_id in case.overrides:
        changes.append(Change(f"Drop the special instruction for {order_id}", CUSTOMER,
                              "Lets the optimizer choose freely for this order.",
                              _drop_override(order_id)))
    return changes


# ---------- running them ----------

def _compare(base: PlanResult, new: PlanResult) -> tuple[float | None, str]:
    """Saving against the base plan, or None when the plans do not ship the same orders."""
    before, after = set(base.assignments["order_id"]), set(new.assignments["order_id"])
    if before != after:
        gained, lost = len(after - before), len(before - after)
        text = [f"ships {gained} order(s) that could not ship before"] if gained else []
        text += [f"{lost} order(s) can no longer ship"] if lost else []
        return None, "Cost not comparable: " + " and ".join(text) + "."
    saved = round(base.summary["total_cost"] - new.summary["total_cost"], 2)
    if abs(saved) < 0.5:
        return 0.0, "No effect on this plan."
    note = "" if new.summary["solver_status"] == "optimal" else "Time limit reached: may save more."
    return saved, note


def shift(base: PlanResult, new: PlanResult) -> str:
    """How orders moved between services, for example "Pool +6, LTL -6"."""
    a, b = (p.assignments["service"].value_counts() for p in (base, new))
    moved = b.sub(a, fill_value=0).astype(int)
    parts = [f"{k} {v:+d}" for k, v in moved.sort_values(ascending=False).items() if v]
    return "Orders by service: " + ", ".join(parts) + "." if parts else ""


def rank_changes(case: Case, base: PlanResult, changes: list[Change],
                 progress=lambda done, name: None) -> pd.DataFrame:
    total, rows = base.summary["total_cost"], []
    for i, change in enumerate(changes):
        progress(i / len(changes), change.name)
        new = change.apply(case).solve()
        saved, note = _compare(base, new)
        rows.append([change.name, change.who, saved,
                     None if saved is None else (saved / total if total else 0.0),
                     new.summary["total_cost"], note or shift(base, new), change.how])
    progress(1.0, "Done")
    df = pd.DataFrame(rows, columns=RANK_COLS)
    return df.sort_values("savings", ascending=False, na_position="last", ignore_index=True)


def combine(case: Case, base: PlanResult, changes: list[Change]) -> dict:
    """Apply several changes at once. Their savings usually overlap."""
    for change in changes:
        case = change.apply(case)
    new = case.solve()
    saved, note = _compare(base, new)
    return {"savings": saved, "new_cost": new.summary["total_cost"], "note": note or shift(base, new),
            "result": new}


def fuel_curve(case: Case, steps=(-0.5, -0.25, 0, 0.25, 0.5, 0.75, 1.0),
               progress=lambda done, name: None) -> pd.DataFrame:
    """Re-optimize while TL fuel, then LTL fuel, moves away from the run's value."""
    rows, n = [], 0
    for fuel, key in (("TL fuel", "tl_fuel_per_mile"), ("LTL fuel", "ltl_fuel_pct")):
        now = getattr(case.inputs, key)
        for step in steps:
            progress(n / (2 * len(steps)), f"{fuel} {step:+.0%}")
            n += 1
            value = round(now * (1 + step), 4)
            r = replace(case, inputs=replace(case.inputs, **{key: value})).solve()
            mix = r.assignments["service"].value_counts()
            rows.append({"fuel": fuel, "change": step, "value": value,
                         "total_cost": r.summary["total_cost"],
                         **{s: int(mix.get(s, 0)) for s in ("LTL", "PTL", "FTL", "MULTISTOP", "POOL")}})
    progress(1.0, "Done")
    return pd.DataFrame(rows)


# ---------- zone schedule ----------

@dataclass
class ZoneComparison:
    zones: pd.DataFrame       # zone, orders, pallets, cost
    separate_cost: float
    joint_cost: float
    joint_pallets: int
    shared: pd.DataFrame      # trucks that carry orders from more than one zone
    comparable: bool          # both ways ship exactly the same orders

    @property
    def gap(self) -> float:
        return round(self.separate_cost - self.joint_cost, 2)


def compare_zones(case: Case, progress=lambda done, name: None) -> ZoneComparison:
    """Plan each zone on its own, then every zone at once with the same rules and rates.

    The warehouse ships one zone a day because of production and picking capacity. The gap is what
    that schedule costs in transportation; it does not price the capacity a joint plan would need."""
    zone_of = dict(zip(case.data.shipping_zones["state"], case.data.shipping_zones["zone"]))
    names = sorted(set(zone_of.values()))
    rows, shipped = [], set()
    for i, zone in enumerate(names):
        progress(i / (len(names) + 1), zone)
        r = replace(case, inputs=replace(case.inputs, zone=zone)).solve()
        shipped |= set(r.assignments["order_id"])
        rows.append([zone, len(r.assignments), int(r.assignments["pallets"].sum()), r.summary["total_cost"]])
    progress(len(names) / (len(names) + 1), "All zones together")
    joint = replace(case, inputs=replace(case.inputs, zone=ALL_ZONES)).solve()
    progress(1.0, "Done")
    a = joint.assignments.assign(zone=joint.assignments["state"].map(zone_of))
    a["truck"] = a["inbound_shipment_id"].fillna(a["shipment_id"])
    groups = a.groupby("truck").agg(orders=("order_id", "count"), pallets=("pallets", "sum"),
                                    zones=("zone", lambda z: ", ".join(sorted(set(z))))).reset_index()
    groups = groups[groups["zones"].str.contains(",")]
    kind = joint.shipments.set_index("shipment_id")["type"]
    groups.insert(1, "type", groups["truck"].map(kind))
    zones = pd.DataFrame(rows, columns=["zone", "orders", "pallets", "cost"])
    return ZoneComparison(zones, round(float(zones["cost"].sum()), 2), joint.summary["total_cost"],
                          int(a["pallets"].sum()), groups.reset_index(drop=True),
                          shipped == set(a["order_id"]))
