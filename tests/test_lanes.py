"""Bundled lane miles are truck road miles, and rates still follow the original pricing."""
import sys

import numpy as np
import pandas as pd
import pytest

from conftest import ROOT

sys.path.insert(0, str(ROOT / "scripts"))
from rebuild_lanes import (LANE_MILES, LTL_BASE, LTL_PER_MILE, TIERS,  # noqa: E402
                           estimated_miles)


@pytest.mark.parametrize("table", ["tl_lane_rates", "ltl_base_rates"])
def test_miles_are_truck_road_miles(data, table):
    df = getattr(data, table)
    road = pd.read_csv(LANE_MILES, dtype=str).set_index(["origin_zip", "dest_zip3"])["miles"].astype(float)
    want = road.reindex(pd.MultiIndex.from_frame(df[["origin_zip", "dest_zip3"]])).to_numpy()
    known = pd.notna(want)
    assert known.mean() > 0.9 and (df["est_miles"][known] == want[known]).all()
    customers = set(data.customers["zip"].str[:3])
    assert customers <= set(df["dest_zip3"][known & (df["origin_zip"] == "60126")])


def test_no_lane_is_shorter_than_a_straight_line(data):
    df = data.ltl_base_rates[data.ltl_base_rates["freight_class"] == 85]
    straight = estimated_miles(df["origin_zip"], df["dest_zip3"], data.zips.reset_index()) / 1.3
    far = straight > 50
    assert ((df["est_miles"] / straight)[far]).between(1.0, 2.0).all()

def test_ltl_rates_follow_miles_within_the_original_spread(data):
    df = data.ltl_base_rates[data.ltl_base_rates["freight_class"] == 50]
    ratio = df["rate_l5c"] / (LTL_BASE + LTL_PER_MILE * df["est_miles"])
    assert ratio.between(0.92, 1.07).all()  # the source files range from 0.931 to 1.056


def test_tl_rate_per_mile_stays_in_a_realistic_range_and_longer_costs_more(data):
    df = data.tl_lane_rates
    assert df["ftl_rate_per_mile"].between(1.3, 4.6).all()
    cost = (df["ftl_rate_per_mile"] * df["est_miles"]).groupby(
        pd.cut(df["est_miles"], [0, 250, 500, 1000, 1500, 2000, 3000])).mean()
    assert cost.is_monotonic_increasing


def test_contracts_match_their_distance_tier(data):
    miles = (data.ltl_base_rates[data.ltl_base_rates["origin_zip"] == "60126"]
             .drop_duplicates("dest_zip3").set_index("dest_zip3")["est_miles"])
    c = data.carrier_contracts.assign(miles=lambda d: d["dest_zip3"].map(miles))
    for r in c.itertuples():
        _, base, slope, low, high = next(t for t in TIERS[r.carrier_id] if r.miles <= t[0])
        assert r.min_charge == pytest.approx(base + slope * r.miles, abs=0.02)
        assert low - 0.001 <= r.discount_pct <= high + 0.001
    assert not np.isnan(c["miles"]).any()
