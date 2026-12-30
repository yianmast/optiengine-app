"""Replace lane mileages with truck road miles and re-price to match.

Miles come from data/lane_miles.csv (OpenRouteService, see fetch_roads.py). A lane the truck
network cannot reach uses straight-line distance + 30 %.

The original files contain impossible mileages (Chicago to Miami: 353). Prices in those
files follow simple functions of miles, measured from the files themselves. Each lane keeps
its own premium or discount against the function and moves to the price for its new miles:

  LTL base rate   proportional to 42.4 + 0.058 * miles; same factors by class and weight break
  TL rate/mile    falls with distance along TL_CURVE; region and carrier levels are kept
  Contracts       minimum = base + slope * miles. CARR_A and CARR_B have a short-haul and a
                  long-haul tier, each with its own minimum and discount range

Lanes to ZIP prefixes without coordinates (none has a customer) are left unchanged.
"""
from pathlib import Path

import numpy as np
import pandas as pd

LANE_MILES = Path(__file__).resolve().parents[1] / "data" / "lane_miles.csv"
ROAD = 1.3
ORIGIN = "60126"
LTL_BASE, LTL_PER_MILE = 42.4, 0.058
TL_CURVE = (
    [75, 125, 175, 225, 275, 350, 450, 550, 700, 900, 1200, 2000],
    [1.92, 1.858, 1.649, 1.515, 1.442, 1.376, 1.301, 1.271, 1.223, 1.190, 1.156, 1.093],
)
# carrier: list of (up to miles, minimum base, minimum per mile, lowest discount, highest discount)
TIERS = {
    "CARR_A": [(550, 90, 0.04, 0.83, 0.87), (np.inf, 175, 0.05, 0.64, 0.70)],
    "CARR_B": [(750, 125, 0.03, 0.73, 0.77), (np.inf, 135, 0.03, 0.81, 0.85)],
    "CARR_C": [(np.inf, 105, 0.025, 0.82, 0.86)],
}


def estimated_miles(origins: pd.Series, zip3: pd.Series, geo: pd.DataFrame) -> pd.Series:
    """Straight line from the origin ZIP to the middle of the ZIP prefix, + 30 %."""
    points = geo.assign(lat=geo["lat"].astype(float), lon=geo["lon"].astype(float))
    start = points.set_index("zip")[["lat", "lon"]].loc[origins]
    end = points.groupby(points["zip"].str[:3])[["lat", "lon"]].median().reindex(zip3)
    la1, lo1, la2, lo2 = (np.radians(v.to_numpy()) for v in
                          (start["lat"], start["lon"], end["lat"], end["lon"]))
    h = np.sin((la2 - la1) / 2) ** 2 + np.cos(la1) * np.cos(la2) * np.sin((lo2 - lo1) / 2) ** 2
    miles = 2 * 3958.8 * np.arcsin(np.sqrt(h)) * ROAD
    return pd.Series(np.maximum(1, miles.round()), index=zip3.index)


def lane_miles(origins: pd.Series, zip3: pd.Series, geo: pd.DataFrame) -> pd.Series:
    """Truck road miles, or the estimate where there is no truck route."""
    road = pd.read_csv(LANE_MILES, dtype={"origin_zip": str, "dest_zip3": str})
    road = road.set_index(["origin_zip", "dest_zip3"])["miles"]
    found = road.reindex(pd.MultiIndex.from_arrays([origins, zip3])).to_numpy()
    return pd.Series(found, index=zip3.index).fillna(estimated_miles(origins, zip3, geo))


def rebuild(tl: pd.DataFrame, ltl: pd.DataFrame, contracts: pd.DataFrame, geo: pd.DataFrame):
    tl, ltl, contracts = tl.copy(), ltl.copy(), contracts.copy()
    old_contract_miles = (ltl[ltl["origin_zip"] == ORIGIN].drop_duplicates("dest_zip3")
                          .set_index("dest_zip3")["est_miles"])

    old = tl["est_miles"]
    new = lane_miles(tl["origin_zip"], tl["dest_zip3"], geo).fillna(old)
    tl["ftl_rate_per_mile"] = (tl["ftl_rate_per_mile"] * np.interp(new, *TL_CURVE)
                               / np.interp(old, *TL_CURVE)).round(2)
    tl["est_miles"] = new.astype(int)

    old = ltl["est_miles"]
    new = lane_miles(ltl["origin_zip"], ltl["dest_zip3"], geo).fillna(old)
    factor = (LTL_BASE + LTL_PER_MILE * new) / (LTL_BASE + LTL_PER_MILE * old)
    rates = [c for c in ltl if c.startswith("rate_")]
    ltl[rates] = ltl[rates].mul(factor, axis=0).round(2)
    ltl["est_miles"] = new.astype(int)

    before = contracts["dest_zip3"].map(old_contract_miles)
    after = lane_miles(pd.Series(ORIGIN, index=contracts.index), contracts["dest_zip3"],
                       geo).fillna(before)
    for i, (carrier, discount, m0, m1) in enumerate(
            zip(contracts["carrier_id"], contracts["discount_pct"], before, after)):
        was, now = (next(t for t in TIERS[carrier] if m <= t[0]) for m in (m0, m1))
        place = (discount - was[3]) / (was[4] - was[3])  # position inside the tier's range
        row = contracts.index[i]
        contracts.loc[row, "discount_pct"] = round(now[3] + place * (now[4] - now[3]), 4)
        contracts.loc[row, "min_charge"] = round(now[1] + now[2] * m1, 2)
    return tl, ltl, contracts
