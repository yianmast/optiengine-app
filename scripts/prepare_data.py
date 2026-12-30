"""Turn the original OptiEngine files into the clean CSVs the app ships with.

Usage: python scripts/prepare_data.py <OptiEngine folder> <GeoNames US.txt>

Corrections made here (the originals are never modified):
  * "Tansit Days" header -> transit_days
  * Texas pool territory "O" -> "OK"
  * MD listed twice in Zone 5 -> once
  * lane miles recalculated and rates re-priced to match (see rebuild_lanes.py)
  * fsc_pct removed from carrier contracts (fuel is a run input)
"""
import sys
from pathlib import Path

import pandas as pd

from rebuild_lanes import rebuild

OUT = Path(__file__).resolve().parents[1] / "data"


def main(src: Path, geonames: Path) -> None:
    OUT.mkdir(exist_ok=True)

    customers = pd.read_csv(src / "Customer.csv", dtype=str)[["Account", "Location", "Zip"]]
    customers.columns = ["account", "location", "zip"]
    customers["zip"] = customers["zip"].str.zfill(5)
    customers.to_csv(OUT / "customers.csv", index=False)

    transit = pd.read_excel(src / "Transit_Times.xlsx", dtype=str)
    transit.columns = [c.strip() for c in transit.columns]
    transit = transit.rename(
        columns={"State": "state", "Tansit Days": "transit_days", "Mode": "mode"}
    )[["state", "mode", "transit_days"]]
    transit.to_csv(OUT / "transit_times.csv", index=False)

    zones = pd.read_excel(src / "Shipping_Zones.xlsx", dtype=str)
    rows = {
        (row["Zone"].strip(), state.strip())
        for _, row in zones.iterrows()
        for state in row["States"].split(",")
    }
    pd.DataFrame(sorted(rows), columns=["zone", "state"]).to_csv(
        OUT / "shipping_zones.csv", index=False
    )

    pools = pd.read_excel(src / "Pool_Points.xlsx", dtype=str)
    pools.columns = ["pool_point", "city", "zip", "states_served"]
    pools["zip"] = pools["zip"].str.zfill(5)
    pools["states_served"] = pools["states_served"].map(
        lambda s: ", ".join("OK" if x.strip() == "O" else x.strip() for x in s.split(","))
    )
    pools.to_csv(OUT / "pool_points.csv", index=False)

    keys = {"origin_zip": str, "dest_zip3": str}
    tl = pd.read_csv(src / "Pricing" / "tl_lane_rates.csv", dtype=keys)
    ltl = pd.read_csv(src / "Pricing" / "ltl_base_tariff_rates.csv", dtype=keys)
    ltl.columns = [c.lower() for c in ltl.columns]
    contracts = pd.read_csv(src / "Pricing" / "carrier_contract_rules.csv", dtype=keys)
    contracts = contracts.drop(columns="fsc_pct")

    geo = pd.read_csv(geonames, sep="\t", header=None, dtype=str, usecols=[1, 2, 4, 9, 10])
    geo.columns = ["zip", "city", "state", "lat", "lon"]
    geo = geo.dropna().drop_duplicates("zip").sort_values("zip")
    geo.to_csv(OUT / "zip_centroids.csv", index=False)

    tl, ltl, contracts = rebuild(tl, ltl, contracts, geo)
    tl.to_csv(OUT / "tl_lane_rates.csv", index=False)
    ltl.to_csv(OUT / "ltl_base_rates.csv", index=False)
    contracts.to_csv(OUT / "carrier_contracts.csv", index=False)

    for f in sorted(OUT.glob("*.csv")):
        print(f"{f.name:25} {len(pd.read_csv(f)):>6} rows")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
