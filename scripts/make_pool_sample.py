"""Create a synthetic order week in which pool points are worth using.

Usage: python scripts/make_pool_sample.py

Pools pay off for many small, dense orders spread across a pool's territory: they fill
an inbound truck by weight and are too far apart for a multistop route. This week has
that profile (1-3 pallets at 1,150-1,480 lb each). Rates are not changed. A few ordinary
lighter orders outside the pool territories are mixed in.
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from optiengine.data import load_dataset  # noqa: E402
from optiengine.dates import arrival  # noqa: E402

SHIP = pd.Timestamp("2027-01-25").date()
OUT = ROOT / "sample_orders" / "orders_pool_demo_2027-01-25.csv"
DENSE = {"CA": 34, "TX": 22, "LA": 7, "AR": 4, "OK": 5, "NJ": 13, "NY": 16, "MD": 7, "PA": 24,
         "FL": 12}
ORDINARY = {"WA": 4, "OR": 3, "AZ": 4, "UT": 2, "CO": 4, "MO": 4, "KS": 2, "IL": 6, "OH": 5, "MI": 4,
            "GA": 6, "NC": 5, "TN": 3, "VA": 4, "MA": 4, "CT": 2}


def main() -> None:
    rng = np.random.default_rng(2027)
    data = load_dataset()
    customers = data.customers.assign(state=data.customers["zip"].map(data.zips["state"]))
    transit = data.transit_times[data.transit_times["mode"] == "LTL"].set_index("state")["transit_days"]
    rows = []
    for profile, plan in (("dense", DENSE), ("ordinary", ORDINARY)):
        for state, count in plan.items():
            pool = customers[customers["state"] == state].sort_values("location")
            for i in rng.choice(len(pool), size=min(count, len(pool)), replace=False):
                c = pool.iloc[int(i)]
                if profile == "dense":
                    pallets, low, high = int(rng.choice([1, 2, 3], p=[0.3, 0.4, 0.3])), 1150, 1480
                else:
                    pallets, low, high = int(rng.integers(1, 7)), 450, 850
                rows.append({
                    "Dest Zip": c["zip"], "Pallets": pallets,
                    "Weight": round(float(rng.uniform(low, high, pallets).sum()), 1),
                    "ShipDate": SHIP, "PreferedDelivery": arrival(SHIP, transit[state]),
                    "Account": c["account"], "Customer": c["location"]})
    rng.shuffle(rows)
    df = pd.DataFrame(rows)
    df.insert(0, "OrderID", [f"P0125-{i:05d}" for i in range(1, len(df) + 1)])
    for c in ("ShipDate", "PreferedDelivery"):
        df[c] = pd.to_datetime(df[c]).map(lambda d: f"{d.month}/{d.day}/{d.year}")
    df.to_csv(OUT, index=False)
    print(f"{len(df)} orders, {df['Pallets'].sum()} pallets, {df['Weight'].sum():,.0f} lb -> {OUT.name}")


if __name__ == "__main__":
    main()
