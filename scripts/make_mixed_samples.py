"""Create synthetic order weeks with a bit of everything in every zone.

Usage: python scripts/make_mixed_samples.py

Each zone gets small LTL orders, mid-size PTL orders, full truckloads, groups of nearby
customers that suit a multistop truck, locations with several orders, and small dense orders
in the pool territory. Customers come from the other samples, whose truck miles and routes
are already bundled. Rates are not changed.
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from optiengine.data import load_dataset, read_orders  # noqa: E402
from optiengine.dates import arrival  # noqa: E402

FOLDER = ROOT / "sample_orders"
BASE = ["orders_week_1_2027-01-18.csv", "orders_week_2_2027-01-25.csv",
        "orders_week_3_2027-02-01.csv", "orders_pool_demo_2027-01-25.csv"]
WEEKS = [("2027-02-08", 58), ("2027-02-15", 215), ("2027-02-22", 822)]
POOL_STATES = {"Zone 1": ["CA"], "Zone 2": ["TX", "LA", "AR", "OK"], "Zone 3": ["PA"],
               "Zone 4": ["FL"], "Zone 5": ["NJ", "NY", "MD"]}


def miles(a, b) -> np.ndarray:
    return np.hypot(a["lat"] - b["lat"], (a["lon"] - b["lon"]) * np.cos(np.radians(b["lat"]))) * 69


def make_week(ship: pd.Timestamp, seed: int, people: pd.DataFrame, transit: dict) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rows = []

    def order(c, pallets: int, low: float, high: float) -> None:
        mode = "LTL" if pallets <= 6 else "TL"
        rows.append({"Dest Zip": c["zip"], "Pallets": pallets,
                     "Weight": round(float(rng.uniform(low, high, pallets).sum()), 1),
                     "ShipDate": ship.date(),
                     "PreferedDelivery": arrival(ship.date(), transit[c["state"], mode]),
                     "Account": c["account"], "Customer": c["location"]})

    for zone, group in people.groupby("zone"):
        left = group.sample(frac=1, random_state=int(rng.integers(1 << 31)))

        def take(n: int, states=None) -> pd.DataFrame:
            nonlocal left
            pool = left if states is None else left[left["state"].isin(states)]
            picked = pool.head(n)
            left = left.drop(picked.index)
            return picked

        for _ in range(2):  # multistop: neighbors with 8-12 pallets each
            for _, c in left.iterrows():
                away = miles(left, c)
                near = left[(away < 18) & (left["zip"] != c["zip"])].drop_duplicates("zip")
                if len(near) >= 2:
                    stops = pd.concat([c.to_frame().T, near.head(2)])
                    left = left.drop(stops.index)
                    for _, s in stops.iterrows():
                        order(s, int(rng.integers(8, 11)), 500, 950)
                    break
        for _, c in take(16, POOL_STATES[zone]).iterrows():  # pool: small and dense
            order(c, int(rng.choice([1, 2, 3], p=[0.25, 0.45, 0.3])), 1100, 1480)
        for _, c in take(2).iterrows():
            order(c, int(rng.integers(19, 31)), 600, 1300)
        for _, c in take(4).iterrows():
            order(c, int(rng.integers(7, 19)), 500, 1100)
        for _, c in take(2).iterrows():  # several orders for one location
            for _ in range(int(rng.integers(2, 4))):
                order(c, int(rng.integers(1, 5)), 450, 900)
        for _, c in take(int(rng.integers(12, 19))).iterrows():
            order(c, int(rng.integers(1, 7)), 450, 950)

    rng.shuffle(rows)
    df = pd.DataFrame(rows)
    df.insert(0, "OrderID", [f"M{ship:%m%d}-{i:05d}" for i in range(1, len(df) + 1)])
    return df


def main() -> None:
    data = load_dataset()
    used = set().union(*(read_orders(FOLDER / f)["customer"] for f in BASE))
    people = data.customers[data.customers["location"].isin(used)].sort_values("location")
    people = people.join(data.zips[["state", "lat", "lon"]], on="zip")
    people["zone"] = people["state"].map(dict(zip(data.shipping_zones["state"], data.shipping_zones["zone"])))
    transit = {(r.state, r.mode): int(r.transit_days) for r in data.transit_times.itertuples()}
    for i, (week, seed) in enumerate(WEEKS, 1):
        df = make_week(pd.Timestamp(week), seed, people.reset_index(drop=True), transit)
        name = f"orders_mixed_{i}_{week}.csv"
        df.to_csv(FOLDER / name, index=False)
        print(name, len(df), "orders,", df["Pallets"].sum(), "pallets")


if __name__ == "__main__":
    main()
