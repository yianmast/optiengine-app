"""Business settings. Every number the engine uses lives here, not in the logic."""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields

LTL, PTL, FTL, MULTISTOP, POOL = "LTL", "PTL", "FTL", "MULTISTOP", "POOL"
SERVICES = [LTL, PTL, FTL, MULTISTOP, POOL]
ANY = "*"
ALL_ZONES = "All zones"  # only for comparing with zone plans, never offered for real planning


@dataclass(frozen=True)
class Settings:
    origin_zip: str = "60126"
    freight_class: float = 85.0

    # Direct-shipment pricing bands (hard rules)
    ltl_max_pallets: int = 6
    ptl_max_pallets: int = 18

    # Truck capacity
    truck_max_pallets: int = 30
    truck_max_weight: float = 45000.0

    # PTL price = multiplier * FTL all-in * max(ft_per_pallet * pallets / trailer_ft,
    #                                          weight / ptl_weight_basis)
    # and never below ptl_min_pct_of_ftl * FTL all-in
    ptl_multiplier: float = 1.15
    ptl_ft_per_pallet: float = 2.0
    ptl_trailer_ft: float = 53.0
    ptl_weight_basis: float = 45000.0
    ptl_min_pct_of_ftl: float = 0.40

    # Multistop
    max_stops: int = 3
    max_detour_miles: float = 30.0
    stop_fee: float = 75.0
    road_factor: float = 1.3

    # Dates
    flex_business_days: int = 2
    max_ship_delay_business_days: int = 2
    pool_handling_business_days: int = 1
    pool_outbound_transit_days: int = 1

    # Combine several orders for one location into a single LTL/PTL shipment.
    combine_same_location: bool = True

    solver_time_limit: int = 60

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, values: dict | None) -> "Settings":
        def as_bool(v):
            return str(v).strip().lower() in ("true", "1")

        known = {f.name: as_bool if isinstance(f.default, bool) else type(f.default)
                 for f in fields(cls)}
        return cls(**{k: known[k](v) for k, v in (values or {}).items() if k in known})


@dataclass(frozen=True)
class RunInputs:
    """What the planner must enter before every run."""

    zone: str
    tl_fuel_per_mile: float
    ltl_fuel_pct: float  # 25.5 means 25.5 %

    def __post_init__(self):
        if not self.zone:
            raise ValueError("Choose a shipping zone.")
        if self.tl_fuel_per_mile is None or self.tl_fuel_per_mile < 0:
            raise ValueError("Enter the TL fuel cost per mile (0 or more).")
        if self.ltl_fuel_pct is None or self.ltl_fuel_pct < 0:
            raise ValueError("Enter the LTL fuel percentage (0 or more).")
