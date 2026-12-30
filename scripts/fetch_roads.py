"""Fetch truck miles and road shapes once and save them with the app.

Usage: python scripts/fetch_roads.py lanes    miles for every rate lane   -> data/lane_miles.csv
       python scripts/fetch_roads.py samples  miles between sample ZIPs   -> data/road_miles.csv
       python scripts/fetch_roads.py shapes   road lines for the samples  -> data/road_shapes.csv

The key is read from .streamlit/secrets.toml. Existing answers are kept, so a run that stops at
the daily limit can be continued the next day. After "lanes", run prepare_data.py again.
"""
import csv
import sys
import time
import tomllib
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from optiengine.config import RunInputs, Settings  # noqa: E402
from optiengine.data import load_dataset, read_orders  # noqa: E402
from optiengine.engine import run_plan  # noqa: E402
from optiengine.report import shipment_routes  # noqa: E402
from optiengine.roads import DATA, RoadBook, RouteError, RouteService  # noqa: E402

ORIGIN = "60126"


def service() -> RouteService:
    secrets = tomllib.loads((ROOT / ".streamlit" / "secrets.toml").read_text(encoding="utf-8"))
    return RouteService(secrets["openrouteservice"]["key"])


def lanes(data) -> None:
    """Each ZIP prefix is measured to the real ZIP nearest its middle. If the truck network
    does not reach that one, the next nearest is tried."""
    api, zips = service(), data.zips
    prefix = zips.index.str[:3]
    middle = zips.groupby(prefix)[["lat", "lon"]].median()
    off = np.hypot(zips["lat"] - prefix.map(middle["lat"]), zips["lon"] - prefix.map(middle["lon"]))
    ranked = pd.DataFrame({"zip": zips.index, "z3": prefix, "off": off.to_numpy()}).sort_values(["z3", "off"])
    choices = ranked.groupby("z3")["zip"].apply(list).to_dict()
    rows = []
    for origin, group in data.ltl_base_rates.drop_duplicates(["origin_zip", "dest_zip3"]).groupby("origin_zip"):
        todo = [z for z in group["dest_zip3"] if z in choices]
        for attempt in range(6):
            tried = [(z3, choices[z3][attempt]) for z3 in todo if len(choices[z3]) > attempt]
            if not tried:
                break
            answer = api.matrix([tuple(zips.loc[origin, ["lat", "lon"]])],
                                [tuple(zips.loc[z, ["lat", "lon"]]) for _, z in tried])[0]
            rows += [(origin, z3, z, max(1, round(v))) for (z3, z), v in zip(tried, answer) if v is not None]
            todo = [z3 for (z3, _), v in zip(tried, answer) if v is None]
        print(origin, "no truck route:", todo)
    with open(DATA / "lane_miles.csv", "w", newline="") as f:
        csv.writer(f).writerows([("origin_zip", "dest_zip3", "measured_to", "miles"), *sorted(rows)])
    print(len(rows), "lanes")


def sample_zips(data) -> dict[str, list[str]]:
    """Destination ZIPs by zone across every sample file."""
    zone = dict(zip(data.shipping_zones["state"], data.shipping_zones["zone"]))
    found = set()
    for f in sorted((ROOT / "sample_orders").glob("*.csv")):
        found |= set(read_orders(f)["dest_zip"].str.zfill(5))
    by_zone = {}
    for z in sorted(found):
        by_zone.setdefault(zone[data.zips.loc[z, "state"]], []).append(z)
    return by_zone


def samples(data) -> None:
    """Every pair of sample ZIPs, across zones too, for comparing zone plans with a joint plan."""
    book = RoadBook(data.zips, service())
    group = sorted(z for zs in sample_zips(data).values() for z in zs)
    points = [ORIGIN, *group]
    for i in range(0, len(points), 8):  # 8 x 420 pairs fits one request
        started = time.time()
        book.ensure_miles(points[i:i + 8], group)
        if book.error:
            sys.exit(f"Stopped at {i} of {len(points)}: {book.error}")
        time.sleep(max(0, 1.6 - (time.time() - started)))  # at most 40 requests a minute
    pairs = {(a, b): book.miles(a, b) for a in points for b in group if a != b}
    with open(DATA / "road_miles.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(("from_zip", "to_zip", "miles"))
        w.writerows((a, b, "" if v is None else v) for (a, b), v in sorted(pairs.items()))
    print(len(pairs), "pairs,", sum(v is None for v in pairs.values()), "without a route")


def shapes(data) -> None:
    book = RoadBook(data.zips, service())
    group = [z for zs in sample_zips(data).values() for z in zs]
    routes = [[ORIGIN, z] for z in group]
    for p in data.pool_points.itertuples():
        served = {s.strip() for s in p.states_served.split(",")}
        routes += [[ORIGIN, p.zip]] + [[p.zip, z] for z in group if data.zips.loc[z, "state"] in served]
    for f in sorted((ROOT / "sample_orders").glob("*.csv")):  # shared trucks at typical fuel costs
        for name in sample_zips(data):
            plan = run_plan(read_orders(f), data, RunInputs(name, 0.5, 25), Settings(), roads=book)
            routes += shipment_routes(plan, ["Multistop"]).values()
    book._shapes = {k: line for k, line in book._shapes.items() if line}  # retry failed ones
    todo = book.missing_shapes(routes)
    print(len(todo), "to fetch", flush=True)
    for i in range(0, len(todo), 20):
        started = time.time()
        book.fetch_shapes(todo[i:i + 20])
        with open(DATA / "road_shapes.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(("route", "line"))
            w.writerows(sorted(book._shapes.items()))
        print(i + 20, book.error or "ok", flush=True)
        if book.error:
            sys.exit(1)
        time.sleep(max(0, 32 - (time.time() - started)))  # at most 40 requests a minute


if __name__ == "__main__":
    try:
        {"lanes": lanes, "samples": samples, "shapes": shapes}[sys.argv[1]](load_dataset())
    except RouteError as e:
        sys.exit(str(e))
