"""Builds every feasible, priced shipment option before optimization."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from itertools import combinations, permutations, product
from math import asin, cos, radians, sin, sqrt

from .config import FTL, LTL, MULTISTOP, POOL, PTL, Settings
from .data import Dataset, Order
from .dates import (add_business_days, arrival, business_days_between, in_window, ship_dates)
from .pricing import Price, Pricer
from .restrictions import Rules


@dataclass(frozen=True)
class Stop:
    location: str
    zip: str
    orders: tuple[Order, ...]
    arrival: date


@dataclass(frozen=True)
class Shipment:
    service: str
    carrier: str
    ship_date: date
    stops: tuple[Stop, ...]
    price: Price

    @property
    def orders(self) -> list[Order]:
        return [o for s in self.stops for o in s.orders]

    @property
    def cost(self) -> float:
        return self.price.total


@dataclass(frozen=True)
class PoolOption:
    """One order travelling through one pool on one inbound lane (pool, ship date, carrier)."""

    order: Order
    pool: str
    ship_date: date
    tl_carrier: str
    ltl_carrier: str
    pool_arrival: date
    pool_departure: date
    delivery: date
    outbound: Price

    @property
    def lane(self) -> tuple:
        return (self.pool, self.ship_date, self.tl_carrier)


@dataclass(frozen=True)
class Override:
    """Planner instruction for one order in this run only."""

    service: str | None = None
    strict: bool | None = None


class CandidateBuilder:
    def __init__(self, data: Dataset, pricer: Pricer, rules: Rules, settings: Settings,
                 overrides: dict[str, Override] | None = None, roads=None):
        self.roads = roads  # RoadBook, or None to estimate every distance
        self.road_groups = self.estimated_groups = 0
        self.data, self.pricer, self.rules, self.s = data, pricer, rules, settings
        self.overrides = overrides or {}
        self.transit = {
            (r.state, r.mode): int(r.transit_days) for r in data.transit_times.itertuples()
        }
        self.reasons: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        self.best_single: dict[str, float] = {}
        self._dist: dict[tuple[str, str], float] = {}

    # ---------- shared checks ----------

    def _reject(self, orders, service: str, reason: str) -> None:
        for o in orders:
            self.reasons[o.order_id][service].add(reason)

    def _strict(self, o: Order) -> bool:
        forced = self.overrides.get(o.order_id, Override()).strict
        return self.rules.is_strict(o.account, o.customer) if forced is None else forced

    def _service_ok(self, o: Order, service: str) -> bool:
        forced = self.overrides.get(o.order_id, Override()).service
        return forced is None or forced == service

    def _delivery_ok(self, o: Order, delivered: date) -> bool:
        return in_window(delivered, o.preferred, self._strict(o), self.s.flex_business_days)

    def _ship_dates(self, o: Order) -> list[date]:
        return ship_dates(o.ship_date, self.s.max_ship_delay_business_days)

    def _carriers(self, orders, carriers: list[str], service: str, log: bool = True) -> list[str]:
        allowed = []
        for c in carriers:
            blocks = {o: self.rules.denied(o.account, o.customer, c, service) for o in orders}
            blocks = {o: why for o, why in blocks.items() if why}
            if not blocks:
                allowed.append(c)
            elif log:
                for o, why in blocks.items():
                    self._reject([o], service, why)
        return allowed

    def _schedule(self, route: list[tuple[Order, ...]], mode: str) -> tuple[date, list[date]] | None:
        """Best common ship date: least total deviation from preferred dates, then earliest."""
        transits, longest = [], 0
        for orders in route:
            days = self.transit.get((orders[0].state, mode))
            if days is None:
                return None
            longest = max(longest, days)  # a later stop cannot arrive before an earlier one
            transits.append(longest)
        everyone = [o for orders in route for o in orders]
        common = set.intersection(*(set(self._ship_dates(o)) for o in everyone))
        best = None
        for d in sorted(common):
            arrivals = [arrival(d, t) for t in transits]
            pairs = [(o, a) for orders, a in zip(route, arrivals) for o in orders]
            if all(self._delivery_ok(o, a) for o, a in pairs):
                off = sum(abs(business_days_between(o.preferred, a)) for o, a in pairs)
                if best is None or off < best[0]:
                    best = (off, d, arrivals)
        return best and (best[1], best[2])

    # ---------- direct and same-location ----------

    def direct(self, orders: tuple[Order, ...], service: str | None = None) -> Shipment | None:
        """Cheapest shipment for one location. Service follows the pallet bands unless given."""
        s = self.s
        pallets, weight = sum(o.pallets for o in orders), sum(o.weight for o in orders)
        if service is None:
            forced_ftl = (len(orders) == 1 and
                          self.overrides.get(orders[0].order_id, Override()).service == FTL)
            service = (FTL if forced_ftl or pallets > s.ptl_max_pallets
                       else LTL if pallets <= s.ltl_max_pallets else PTL)
        log = len(orders) == 1
        first = orders[0]

        if pallets > s.truck_max_pallets or weight > s.truck_max_weight:
            if log:
                self._reject(orders, service, f"{pallets} pallets / {weight:,.0f} lb exceeds one truck")
            return None
        wrong = [o for o in orders if not self._service_ok(o, service)]
        if wrong:
            if log:
                want = self.overrides[first.order_id].service
                note = (f"must ship {want} this run, but {pallets} pallets is priced as {service}"
                        if want in (LTL, PTL) else f"must ship {want} this run")
                self._reject(orders, service, note)
            return None

        mode = "LTL" if service == LTL else "TL"
        pool = self.data.ltl_carriers if service == LTL else self.data.tl_carriers
        carriers = self._carriers(orders, pool, service, log)
        schedule = self._schedule([orders], mode)
        if schedule is None and log:
            self._reject(orders, service,
                         "no allowed ship date meets the delivery window"
                         if (first.state, mode) in self.transit
                         else f"no {mode} transit time for {first.state}")
        priced = []
        for c in carriers:
            if service == LTL:
                price = self.pricer.ltl(c, s.origin_zip, first.zip3, weight)
            elif service == PTL:
                price = self.pricer.ptl(c, first.zip3, pallets, weight)
            else:
                price = self.pricer.ftl(c, first.zip3)
            if price is not None:
                priced.append((price.total, c, price))
            elif log:
                self._reject(orders, service, f"no {c} rate to {first.zip3}")
        if not priced or schedule is None:
            return None
        _, carrier, price = min(priced, key=lambda p: p[:2])
        ship, arrivals = schedule
        return Shipment(service, carrier, ship,
                        (Stop(first.customer, first.zip, orders, arrivals[0]),), price)

    def singles(self, orders: list[Order]) -> list[Shipment]:
        found = [x for o in orders if (x := self.direct((o,)))]
        self.best_single = {x.orders[0].order_id: x.cost for x in found}
        return found

    def _worth_it(self, orders, cost: float) -> bool:
        """False when shipping each order alone is at least as cheap, so the
        combination can never improve the plan. Orders with no option of their own
        always keep the combination."""
        return cost < sum(self.best_single.get(o.order_id, float("inf")) for o in orders) - 0.005

    @staticmethod
    def _subsets(orders: list[Order], min_size: int, s: Settings) -> list[tuple[Order, ...]]:
        found: list[tuple[tuple[Order, ...], int, float]] = [((), 0, 0.0)]
        for o in orders:
            found += [((*g, o), p + o.pallets, w + o.weight) for g, p, w in found
                      if p + o.pallets <= s.truck_max_pallets
                      and w + o.weight <= s.truck_max_weight]
        return [g for g, _, _ in found if len(g) >= min_size]

    @staticmethod
    def _by_location(orders: list[Order]) -> dict[tuple[str, str], list[Order]]:
        groups = defaultdict(list)
        for o in orders:
            groups[(o.customer, o.zip)].append(o)
        return groups

    def same_location(self, orders: list[Order]) -> list[Shipment]:
        found = []
        for group in self._by_location(orders).values():
            for combo in self._subsets(group, 2, self.s):
                services = {FTL}
                if self.s.combine_same_location:
                    services.add(None)
                for service in services:
                    x = self.direct(combo, service)
                    if x and self._worth_it(combo, x.cost):
                        found.append(x)
        return found

    # ---------- multistop ----------

    def distance(self, a: str, b: str) -> float:
        """Estimated road miles between two ZIP centers."""
        if a == b:
            return 0.0
        key = (a, b) if a < b else (b, a)
        if key not in self._dist:
            p, q = self.data.zips.loc[a], self.data.zips.loc[b]
            la1, lo1, la2, lo2 = map(radians, (p["lat"], p["lon"], q["lat"], q["lon"]))
            h = sin((la2 - la1) / 2) ** 2 + cos(la1) * cos(la2) * sin((lo2 - lo1) / 2) ** 2
            self._dist[key] = 2 * 3958.8 * asin(sqrt(h)) * self.s.road_factor
        return self._dist[key]

    def route(self, zips: list[str]) -> tuple[list[int], float] | None:
        """Order the stops, ending at the farthest. Each added stop may add at most
        max_detour_miles to the route it joins. Returns (stop order, extra miles)."""
        origin = self.s.origin_zip
        # One basis per route: truck miles when every leg is known, otherwise the estimate.
        # Mixing the two would distort the detour, which is a difference of legs.
        distance = self.distance
        if self.roads:
            points = [origin, *zips]
            if all(self.roads.miles(a, b) is not None for a in points for b in zips):
                distance = self.roads.miles
                self.road_groups += 1
            else:
                self.estimated_groups += 1
        last = max(range(len(zips)), key=lambda i: (distance(origin, zips[i]), i))
        best = None
        for sequence in permutations([i for i in range(len(zips)) if i != last]):
            path, extra = [last], 0.0
            for i in sequence:
                options = []
                for pos in range(len(path)):
                    before = origin if pos == 0 else zips[path[pos - 1]]
                    after = zips[path[pos]]
                    added = max(0.0, distance(before, zips[i]) + distance(zips[i], after)
                                - distance(before, after))
                    options.append((added, pos))
                added, pos = min(options)
                if added > self.s.max_detour_miles:
                    break
                path.insert(pos, i)
                extra += added
            else:
                if best is None or extra < best[1]:
                    best = (path, extra)
        return best

    def stop_groups(self, zips: list[str]) -> list[tuple[tuple[int, ...], list[int], float]]:
        """Every set of locations that makes a legal route: (members, stop order, extra miles).

        A legal route of k stops, minus its last inserted stop, is a legal route of k - 1 stops.
        So larger groups are only grown from smaller legal ones instead of trying every
        combination. That holds when all routes use the same distances; with a mix of road
        miles and estimates, every combination is tried."""
        n = range(len(zips))
        before = self.estimated_groups
        found, level = [], []
        for size in range(2, self.s.max_stops + 1):
            mixed = bool(self.roads) and self.estimated_groups > before
            if size == 2 or mixed:
                groups = combinations(n, size)
            else:
                groups = sorted({tuple(sorted((*g, i))) for g in level for i in n if i not in g})
            level = []
            for g in groups:
                routed = self.route([zips[i] for i in g])
                if routed:
                    level.append(g)
                    found.append((g, *routed))
        return found

    def multistop(self, orders: list[Order]) -> list[Shipment]:
        usable = [o for o in orders if self._service_ok(o, MULTISTOP)
                  and o.pallets <= self.s.truck_max_pallets
                  and o.weight <= self.s.truck_max_weight]
        locations = list(self._by_location(usable).items())
        carriers = self.data.tl_carriers
        found = []
        for members_at, path, extra in self.stop_groups([key[1] for key, _ in locations]):
            size = len(path)
            ordered = [locations[members_at[i]] for i in path]
            last3 = ordered[-1][0][1][:3]
            prices = [(p.total, c, p) for c in carriers
                      if (p := self.pricer.ftl(c, last3, extra, size - 1))]
            everyone = [o for _, members in ordered for o in members]
            if not prices or not self._worth_it(everyone, min(prices)[0]):
                continue
            for combo in product(*(self._subsets(m, 1, self.s) for _, m in ordered)):
                flat = [o for part in combo for o in part]
                if (sum(o.pallets for o in flat) > self.s.truck_max_pallets
                        or sum(o.weight for o in flat) > self.s.truck_max_weight):
                    continue
                allowed = self._carriers(flat, carriers, MULTISTOP, log=False)
                options = [p for p in prices if p[1] in allowed]
                if not options:
                    continue
                cost, carrier, price = min(options, key=lambda p: p[:2])
                if not self._worth_it(flat, cost):
                    continue
                schedule = self._schedule(list(combo), "TL")
                if schedule is None:
                    continue
                ship, arrivals = schedule
                stops = tuple(
                    Stop(key[0], key[1], part, a)
                    for (key, _), part, a in zip(ordered, combo, arrivals)
                )
                found.append(Shipment(MULTISTOP, carrier, ship, stops, price))
        return found

    # ---------- pool ----------

    def pool(self, orders: list[Order]) -> tuple[list[PoolOption], dict[tuple, Price]]:
        s = self.s
        options: list[PoolOption] = []
        trucks: dict[tuple, Price] = {}
        points = []
        for p in self.data.pool_points.itertuples():
            state = self.data.zips["state"].get(p.zip)
            served = {x.strip().upper() for x in p.states_served.split(",")}
            points.append((p.pool_point, p.zip, self.transit.get((state, "TL")), served))
        for o in orders:
            eligible = [p for p in points if o.state in p[3]]
            if not self._service_ok(o, POOL):
                self._reject([o], POOL, f"must ship {self.overrides[o.order_id].service} this run")
                continue
            if not eligible:
                self._reject([o], POOL, f"no pool point serves {o.state}")
                continue
            if o.pallets > s.truck_max_pallets or o.weight > s.truck_max_weight:
                self._reject([o], POOL, "exceeds one truck")
                continue
            inbound = self._carriers([o], self.data.tl_carriers, POOL)
            outbound = self._carriers([o], self.data.ltl_carriers, POOL)
            for name, zip_, days, _ in eligible:
                if days is None:
                    self._reject([o], POOL, f"no TL transit time to {name}")
                    continue
                priced = [(p.total, c, p) for c in outbound
                          if (p := self.pricer.ltl(c, zip_, o.zip3, o.weight))]
                if outbound and not priced:
                    self._reject([o], POOL, f"no LTL rate from {name} to {o.zip3}")
                lanes = {c: p for c in inbound if (p := self.pricer.ftl(c, zip_[:3]))}
                if inbound and not lanes:
                    self._reject([o], POOL, f"no TL rate to {name}")
                if not priced or not lanes:
                    continue
                cost, ltl_carrier, price = min(priced, key=lambda p: p[:2])
                on_time = False
                for d in self._ship_dates(o):
                    at_pool = arrival(d, days)
                    leaves = add_business_days(at_pool, s.pool_handling_business_days)
                    delivered = arrival(leaves, s.pool_outbound_transit_days)
                    if not self._delivery_ok(o, delivered):
                        continue
                    on_time = True
                    if not self._worth_it([o], cost):
                        continue  # the outbound leg alone already costs more than direct
                    for c, truck in lanes.items():
                        options.append(PoolOption(o, name, d, c, ltl_carrier, at_pool, leaves,
                                                  delivered, price))
                        trucks[(name, d, c)] = truck
                if not on_time:
                    self._reject([o], POOL, f"{name} cannot meet the delivery window")
        return options, trucks
