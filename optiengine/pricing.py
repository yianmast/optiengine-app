"""Rate lookups and price formulas. A missing rate returns None; nothing is ever guessed."""
from __future__ import annotations

from dataclasses import dataclass

from .config import RunInputs, Settings
from .data import Dataset

BREAKS = [(500, "rate_l5c"), (1000, "rate_5c"), (2000, "rate_1m"), (5000, "rate_2m"),
          (10000, "rate_5m"), (float("inf"), "rate_10m")]


@dataclass(frozen=True)
class Price:
    linehaul: float
    fuel: float
    fees: float = 0.0
    miles: float = 0.0

    @property
    def total(self) -> float:
        return round(self.linehaul + self.fuel + self.fees, 2)


def _price(linehaul: float, fuel: float, fees: float = 0.0, miles: float = 0.0) -> Price:
    return Price(round(linehaul, 2), round(fuel, 2), round(fees, 2), round(miles, 1))


class Pricer:
    def __init__(self, data: Dataset, inputs: RunInputs, settings: Settings):
        self.inputs, self.s = inputs, settings
        self.tl = {
            (r.carrier_id, r.origin_zip, r.dest_zip3): r
            for r in data.tl_lane_rates.itertuples(index=False)
        }
        self.contracts = {
            (r.carrier_id, r.dest_zip3): r for r in data.carrier_contracts.itertuples(index=False)
        }
        # Carriers with a class ceiling may be rated at that lower class.
        classes = {float(settings.freight_class)} | {
            min(float(settings.freight_class), float(c))
            for c in data.carrier_contracts["fak_ceiling"].unique() if c > 0
        }
        base = data.ltl_base_rates[data.ltl_base_rates["freight_class"].isin(classes)]
        self.ltl_base = {
            (r.origin_zip, r.dest_zip3, float(r.freight_class)): r
            for r in base.itertuples(index=False)
        }

    def ltl(self, carrier: str, origin_zip: str, zip3: str, weight: float) -> Price | None:
        contract = self.contracts.get((carrier, zip3))
        if contract is None:
            return None
        cls = float(self.s.freight_class)
        if contract.fak_ceiling > 0:
            cls = min(cls, float(contract.fak_ceiling))
        base = self.ltl_base.get((origin_zip, zip3, cls))
        if base is None:
            return None
        rate = getattr(base, next(col for limit, col in BREAKS if weight < limit))
        linehaul = max(weight / 100 * rate * (1 - contract.discount_pct), contract.min_charge)
        return _price(linehaul, linehaul * self.inputs.ltl_fuel_pct / 100, miles=base.est_miles)

    def lane_miles(self, carrier: str, zip3: str) -> float | None:
        lane = self.tl.get((carrier, self.s.origin_zip, zip3))
        return None if lane is None else float(lane.est_miles)

    def ftl(self, carrier: str, zip3: str, extra_miles: float = 0, extra_stops: int = 0) -> Price | None:
        lane = self.tl.get((carrier, self.s.origin_zip, zip3))
        if lane is None:
            return None
        miles = lane.est_miles + extra_miles
        linehaul = max(lane.ftl_rate_per_mile * miles, lane.ftl_min_charge)
        return _price(linehaul, self.inputs.tl_fuel_per_mile * miles,
                      self.s.stop_fee * extra_stops, miles)

    def ptl(self, carrier: str, zip3: str, pallets: int, weight: float) -> Price | None:
        full = self.ftl(carrier, zip3)
        if full is None:
            return None
        s = self.s
        share = max(s.ptl_ft_per_pallet * pallets / s.ptl_trailer_ft, weight / s.ptl_weight_basis)
        factor = max(s.ptl_multiplier * share, s.ptl_min_pct_of_ftl)
        return _price(full.linehaul * factor, full.fuel * factor, miles=full.miles)
