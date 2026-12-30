"""MILP (Pyomo + HiGHS).

Direct and multistop shipments are chosen from a list. Pool trucks are counted by
the model: orders choose an inbound lane (pool, ship date, carrier) and the lane buys
as many whole trucks as it needs.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import ceil

import pyomo.environ as pyo
from pyomo.contrib.appsi.solvers import Highs

from .candidates import PoolOption, Shipment
from .config import Settings
from .data import Order
from .pricing import Price


@dataclass
class Solution:
    shipments: list[Shipment]
    pool_trucks: list[tuple[tuple, Price, list[PoolOption]]]  # lane, truck price, load
    unassigned: list[Order]
    status: str
    objective: float


def _solver(time_limit: float):
    solver = Highs()
    if not solver.available():
        raise RuntimeError("The HiGHS solver is not available. Install the highspy package.")
    solver.config.time_limit = time_limit
    solver.config.load_solution = False
    solver.highs_options = {"mip_rel_gap": 1e-6, "mip_abs_gap": 0.005}
    return solver


def _solve(m, time_limit: float) -> str:
    result = _solver(time_limit).solve(m)
    condition = result.termination_condition.name
    if result.best_feasible_objective is None:
        raise RuntimeError(f"The solver found no plan ({condition}). Increase the time limit.")
    result.solution_loader.load_vars()
    return "optimal" if condition == "optimal" else "time limit (best plan found)"


def pack(load: list[PoolOption], s: Settings, time_limit: float) -> list[list[PoolOption]]:
    """Put whole orders on the fewest trucks."""
    lower = max(ceil(sum(p.order.pallets for p in load) / s.truck_max_pallets),
                ceil(sum(p.order.weight for p in load) / s.truck_max_weight - 1e-9))
    trucks: list[list[PoolOption]] = []
    for p in sorted(load, key=lambda p: (-p.order.pallets, -p.order.weight, p.order.order_id)):
        for t in trucks:
            if (sum(q.order.pallets for q in t) + p.order.pallets <= s.truck_max_pallets
                    and sum(q.order.weight for q in t) + p.order.weight <= s.truck_max_weight):
                t.append(p)
                break
        else:
            trucks.append([p])
    if len(trucks) == lower:
        return trucks

    m = pyo.ConcreteModel()
    items, bins = range(len(load)), range(len(trucks))
    m.x = pyo.Var(items, bins, domain=pyo.Binary)
    m.u = pyo.Var(bins, domain=pyo.Binary)
    m.once = pyo.Constraint(items, rule=lambda m, i: sum(m.x[i, b] for b in bins) == 1)
    m.pallets = pyo.Constraint(bins, rule=lambda m, b: sum(
        load[i].order.pallets * m.x[i, b] for i in items) <= s.truck_max_pallets * m.u[b])
    m.weight = pyo.Constraint(bins, rule=lambda m, b: sum(
        load[i].order.weight * m.x[i, b] for i in items) <= s.truck_max_weight * m.u[b])
    m.sym = pyo.Constraint(bins, rule=lambda m, b: (
        pyo.Constraint.Skip if b == 0 else m.u[b] <= m.u[b - 1]))
    m.obj = pyo.Objective(expr=sum(m.u[b] for b in bins))
    _solve(m, time_limit)
    packed = [[load[i] for i in items if m.x[i, b].value > 0.5] for b in bins]
    return [t for t in packed if t]


def optimize(orders: list[Order], shipments: list[Shipment], options: list[PoolOption],
             trucks: dict[tuple, Price], s: Settings, require_pool: bool = False) -> Solution:
    if not orders:
        return Solution([], [], [], "optimal", 0.0)
    m = pyo.ConcreteModel()
    C, P = range(len(shipments)), range(len(options))
    lanes = sorted({p.lane for p in options})
    L = range(len(lanes))
    lane_index = {lane: i for i, lane in enumerate(lanes)}
    by_lane, choices = defaultdict(list), defaultdict(list)

    m.x = pyo.Var(C, domain=pyo.Binary)
    m.y = pyo.Var(P, domain=pyo.Binary)
    m.n = pyo.Var(L, domain=pyo.NonNegativeIntegers)
    for c in C:
        for o in shipments[c].orders:
            choices[o.order_id].append(m.x[c])
    for p in P:
        by_lane[lane_index[options[p].lane]].append(p)
        choices[options[p].order.order_id].append(m.y[p])

    # Orders that cannot travel alone may still be impossible to combine, so each has
    # an "unassigned" escape whose penalty is far above any real cost.
    ids = [o.order_id for o in orders]
    m.unassigned = pyo.Var(ids, domain=pyo.Binary)
    dearest = max([x.cost for x in shipments] + [trucks[l].total for l in lanes] + [0])
    penalty = 100 * (dearest + 1000)
    m.once = pyo.Constraint(ids, rule=lambda m, i: sum(choices[i]) + m.unassigned[i] == 1)
    m.pallets = pyo.Constraint(L, rule=lambda m, i: sum(
        options[p].order.pallets * m.y[p] for p in by_lane[i]) <= s.truck_max_pallets * m.n[i])
    m.weight = pyo.Constraint(L, rule=lambda m, i: sum(
        options[p].order.weight * m.y[p] for p in by_lane[i]) <= s.truck_max_weight * m.n[i])
    m.link = pyo.Constraint(P, rule=lambda m, p: m.y[p] <= m.n[lane_index[options[p].lane]])
    m.obj = pyo.Objective(expr=(
        sum(shipments[c].cost * m.x[c] for c in C)
        + sum(options[p].outbound.total * m.y[p] for p in P)
        + sum(trucks[lanes[i]].total * m.n[i] for i in L)
        + penalty * sum(m.unassigned[i] for i in ids)))

    if require_pool:
        m.use_pool = pyo.Constraint(expr=sum(m.y[p] for p in P) >= 1)

    # Truck counts from totals can be too low when whole orders do not fit together.
    # When that happens, tell the model how many trucks that load needs and re-solve.
    m.cuts = pyo.ConstraintList()
    while True:
        status = _solve(m, s.solver_time_limit)
        pool_trucks, short = [], False
        for i in L:
            chosen = [p for p in by_lane[i] if m.y[p].value > 0.5]
            if not chosen:
                continue
            packed = pack([options[p] for p in chosen], s, s.solver_time_limit)
            if len(packed) > round(m.n[i].value):
                short = True
                need = len(packed)
                m.cuts.add(m.n[i] >= need - need * sum(1 - m.y[p] for p in chosen))
            pool_trucks += [(lanes[i], trucks[lanes[i]], load) for load in packed]
        if not short:
            break

    picked = [shipments[c] for c in C if m.x[c].value > 0.5]
    left = [o for o in orders if m.unassigned[o.order_id].value > 0.5]
    total = (sum(x.cost for x in picked) + sum(t[1].total for t in pool_trucks)
             + sum(p.outbound.total for t in pool_trucks for p in t[2]))
    return Solution(picked, pool_trucks, left, status, round(total, 2))
