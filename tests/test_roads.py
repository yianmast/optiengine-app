"""Truck miles, road shapes and their cache, tested with a stand-in for the routing service."""
import json
from itertools import combinations

import httpx
import pandas as pd
import pytest

from optiengine.candidates import CandidateBuilder
from optiengine.config import RunInputs, Settings
from optiengine.data import read_orders
from optiengine.engine import run_plan
from optiengine.report import plan_map, shipment_routes, used_miles
from optiengine.restrictions import Rules
from optiengine.roads import (MAX_PAIRS, RoadBook, RouteError, RouteService, SavedMiles, decode,
                              encode, route_key, thin)
from conftest import ROOT


class FakeService:
    def __init__(self, fail_after=None):
        self.calls, self.sizes, self.fail_after = 0, [], fail_after

    def _count(self):
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise RouteError("limit used up")

    def matrix(self, starts, ends):
        self._count()
        self.sizes.append(len(starts) * len(ends))
        return [[abs(a[0] - b[0]) * 69 + abs(a[1] - b[1]) * 55 for b in ends] for a in starts]

    def shape(self, points):
        self._count()
        return [points[0], (40.0, -95.0), points[-1]]


class FakeStore:
    def __init__(self): self.saved = {}
    def load_cache(self, keys): return {k: self.saved[k] for k in keys if k in self.saved}
    def save_cache(self, values): self.saved.update(json.loads(json.dumps(values)))


def book(data, tmp_path, service=None, store=None):
    return RoadBook(data.zips, service, store, folder=tmp_path)  # empty folder: no bundled answers


def test_lines_survive_encoding_and_thinning():
    line = [(41.8901, -87.9402), (40.0, -95.5), (34.0899, -117.4606)]
    assert decode(encode(line)) == line
    straight = [(40 + i / 100, -90 + i / 100) for i in range(200)]
    assert len(thin(straight)) == 2
    assert len(thin([(0, 0), (1, 1), (0, 2)])) == 3


def test_large_requests_are_split_and_never_repeated(data, tmp_path):
    api = FakeService()
    b = book(data, tmp_path, api)
    zips = list(data.zips.index[5000:5120])
    b.ensure_miles(zips, zips)
    assert max(api.sizes) <= MAX_PAIRS and b.error is None
    assert all(b.miles(x, y) is not None for x in zips for y in zips)
    before = api.calls
    b.ensure_miles(zips[:50], zips)
    assert api.calls == before


def test_answers_are_kept_in_the_database(data, tmp_path):
    store, first = FakeStore(), FakeService()
    b = book(data, tmp_path, first, store)
    b.ensure_miles(["60126"], ["90001", "90002"])
    b.fetch_shapes(b.missing_shapes([["60126", "90001"]]))
    second = FakeService()
    again = book(data, tmp_path, second, store)
    again.ensure_miles(["60126"], ["90001", "90002"])
    assert again.missing_shapes([["60126", "90001"]]) == [] and second.calls == 0
    assert again.miles("60126", "90001") == b.miles("60126", "90001")


def test_failure_leaves_unknown_not_invented(data, tmp_path):
    b = book(data, tmp_path, FakeService(fail_after=0))
    b.ensure_miles(["60126"], ["90001"])
    assert b.miles("60126", "90001") is None and b.error == "limit used up"
    b.fetch_shapes(["60126>90001"])
    assert b.shape(["60126", "90001"]) is None


def test_zip_without_truck_access_is_measured_from_a_neighbor(data, tmp_path):
    bad = (float(data.zips.loc["83716", "lat"]), float(data.zips.loc["83716", "lon"]))

    class Stuck(FakeService):
        def matrix(self, starts, ends):
            return [[None if bad in (a, b) else v for b, v in zip(ends, row)]
                    for a, row in zip(starts, super().matrix(starts, ends))]

        def shape(self, points):
            return None if bad in points else super().shape(points)
    b = book(data, tmp_path, Stuck())
    zips = ["60126", "83716", "83642"]
    b.ensure_miles(zips, zips)
    assert all(b.miles(x, y) is not None for x in zips for y in zips)
    fresh = book(data, tmp_path, Stuck())
    fresh.fetch_shapes(["60126>83716"])
    assert fresh.shape(["60126", "83716"])


def test_service_uses_the_truck_profile_and_hides_the_key():
    seen = {}

    def answer(request):
        seen.update(url=str(request.url), body=json.loads(request.content))
        return httpx.Response(403, text="bad key SECRET")
    api = RouteService("SECRET", httpx.Client(transport=httpx.MockTransport(answer)))
    with pytest.raises(RouteError) as e:
        api.matrix([(41.0, -87.0)], [(34.0, -118.0)])
    assert "SECRET" not in str(e.value) and seen["url"].endswith("/matrix/driving-hgv")
    assert seen["body"]["locations"][0] == [-87.0, 41.0] and "SECRET" not in seen["url"]


def test_route_uses_road_miles_only_when_every_leg_is_known(data):
    legs = [["60126", "A", 100], ["60126", "B", 200], ["A", "B", 110], ["B", "A", 110]]
    b = CandidateBuilder(data, None, Rules(), Settings(), roads=SavedMiles(legs))
    assert b.route(["A", "B"]) == ([0, 1], 10) and b.road_groups == 1
    b = CandidateBuilder(data, None, Rules(), Settings(), roads=SavedMiles(legs[:3]))
    b.distance = lambda x, y: {("60126", "A"): 100, ("60126", "B"): 200}.get((x, y), 120)
    assert b.route(["A", "B"]) == ([0, 1], 20) and b.estimated_groups == 1


@pytest.mark.parametrize("roads", [True, False])
def test_growing_groups_finds_every_legal_route(data, roads):
    raw = read_orders(ROOT / "sample_orders" / "orders_mixed_1_2027-02-08.csv")
    zips = [z for z in sorted(raw["dest_zip"].unique()) if data.zips.loc[z, "state"] in ("CA", "AZ", "NV")][:16]
    b = CandidateBuilder(data, None, Rules(), Settings(max_stops=4, max_detour_miles=60),
                         roads=RoadBook(data.zips) if roads else None)
    everything = {}
    for size in (2, 3, 4):
        for g in combinations(range(len(zips)), size):
            if (r := b.route([zips[i] for i in g])):
                everything[g] = r
    grown = {g: (path, extra) for g, path, extra in b.stop_groups(zips)}
    assert grown == everything and any(len(g) == 4 for g in grown)


def test_same_zip_stops_collapse():
    assert route_key(["1", "2", "2", "3"]) == "1>2>3"


@pytest.mark.parametrize("name", sorted(p.name for p in (ROOT / "sample_orders").glob("*.csv")))
def test_samples_run_on_bundled_truck_miles(data, name):
    raw = read_orders(ROOT / "sample_orders" / name)
    roads = RoadBook(data.zips)  # no service: anything missing would fall back to estimates
    for z in ("Zone 1", "Zone 3", "Zone 4"):
        r = run_plan(raw, data, RunInputs(z, 0.5, 25), Settings(), roads=roads)
        assert r.summary["detour_miles"] == "truck roads" and r.summary["orders_unassigned"] == 0


def test_run_repeats_from_its_saved_miles(data, week1):
    inputs = RunInputs("Zone 1", 0.5, 25)
    roads = RoadBook(data.zips)
    first = run_plan(week1, data, inputs, Settings(), roads=roads)
    saved = json.loads(json.dumps(used_miles(roads, sorted(first.assignments["zip"].unique()), "60126")))
    again = run_plan(week1, data, inputs, Settings(), roads=SavedMiles(saved))
    assert again.summary["total_cost"] == first.summary["total_cost"]
    pd.testing.assert_frame_equal(again.shipments, first.shipments)


def test_map_draws_arrows_or_roads(data, week1, tmp_path):
    r = run_plan(week1, data, RunInputs("Zone 1", 0.5, 25), Settings(), roads=RoadBook(data.zips))
    everything = ["Direct", "Multistop", "Pool"]
    straight = plan_map(r, data.zips).get_root().render()
    assert "rotate(" in straight and "6 8" not in straight
    for order in r.assignments["order_id"]:  # every order can be found by pointing at the map
        assert order in straight
    assert "Carrier" in straight and "Requested" in straight and "TL to the pool point" in straight
    b = book(data, tmp_path, FakeService())
    routes = shipment_routes(r, everything)
    assert "6 8" in plan_map(r, data.zips, roads=b).get_root().render()  # not loaded: dashed
    b.fetch_shapes(b.missing_shapes(list(routes.values())))
    road = plan_map(r, data.zips, roads=b).get_root().render()
    assert "6 8" not in road and "[40.0, -95.0]" in road
