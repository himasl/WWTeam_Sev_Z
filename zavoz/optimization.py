"""Scenario-linked integer flows over candidate onward journeys."""

from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
from math import isclose, isfinite, lcm
from time import perf_counter

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_array

from .criticality import POLICY, critical_ids, policy_score
from .domain import InfeasiblePlan, InvalidInput, Network, Plan, Problem, demand, history, tick, validate
from .heuristics import fixed
from .simulation import Evaluation, evaluate

LEVELS = ("worst", "shortage", "targets", "cost", "changes")
EPS = 1e-7


@dataclass(frozen=True)
class SolveResult:
    status: str
    plan: Plan | None
    evaluation: Evaluation | None
    completed_levels: tuple[str, ...]
    solver_status: str
    gap: float | None
    build_seconds: float
    solve_seconds: float
    variables: int
    constraints: int


class Matrix:
    def __init__(self):
        self.lb, self.ub, self.integer = [], [], []
        self.rows, self.lower, self.upper = [], [], []

    def var(self, upper, *, lower=0, integer=True):
        idx = len(self.lb)
        self.lb.append(lower)
        self.ub.append(upper)
        self.integer.append(int(integer))
        return idx

    def row(self, coefficients, *, lower=-np.inf, upper=np.inf):
        self.rows.append(dict(coefficients))
        self.lower.append(lower)
        self.upper.append(upper)

    def constraint(self):
        row, col, data = [], [], []
        for i, items in enumerate(self.rows):
            for j, value in items.items():
                if value:
                    row.append(i)
                    col.append(j)
                    data.append(value)
        shape = (len(self.rows), len(self.lb))
        a = coo_array((np.array(data, dtype=float),
                       (np.array(row, dtype=np.int32), np.array(col, dtype=np.int32))),
                      shape=shape).tocsc()
        return LinearConstraint(a, self.lower, self.upper)


def baseline_limits(p):
    if not p.guard_reference or not p.reference:
        return {}
    try:
        result = evaluate(p, fixed(p), validate_input=False)
    except InfeasiblePlan:
        return {}
    return {(s, site.id): branch.sites[site.id].shortage
            for s, branch in result.branches.items() for site in p.sites
            if site.priority}


def site_constraints(m, p, s, site, arrivals, objectives, worst, guard, weight, scale,
                     critical_worst=None, critical_expected=None):
    needs = demand(s, site)
    denominator = sum(needs[p.first_day-1:])
    sets = []
    prev = None
    for day in range(p.first_day, p.days+1):
        d = needs[day-1]
        left = m.var(site.capacity)
        end = m.var(site.capacity)
        missing = m.var(d)
        sets.append(missing)
        opening = site.stock if prev is None else 0
        before = {**arrivals.get((site.id, tick(day)), {}),
                  **arrivals.get((site.id, tick(day)+1), {})}
        after = arrivals.get((site.id, tick(day, after=True)), {})
        main = {key: -1 for key in before}
        main.update({left: 1, missing: -1})
        if prev is not None:
            main[prev] = -1
        m.row(main, lower=opening-d, upper=opening-d)
        m.row({left: 1, missing: -1}, upper=site.capacity-d)
        m.row({end: 1, left: -1, **{key: -1 for key in after}}, lower=0, upper=0)
        if d:
            flag = m.var(1)
            m.row({missing: 1, flag: -d}, upper=0)
            m.row({left: 1, flag: site.capacity}, upper=site.capacity)
        if site.reserve:
            deficit = m.var(site.reserve)
            m.row({end: 1, deficit: 1}, lower=site.reserve)
            objectives[2][deficit] = weight
        objectives[1][missing] = weight
        if critical_expected is not None:
            critical_expected[missing] = weight
        prev = end
    if site.terminal:
        deficit = m.var(site.terminal)
        m.row({prev: 1, deficit: 1}, lower=site.terminal)
        objectives[2][deficit] = weight
    delivered = {v: 1 for (key, _), quantities in arrivals.items()
                 if key == site.id for v in quantities}
    if site.mandatory:
        m.row(delivered, lower=site.mandatory)
    if site.commitment:
        deficit = m.var(site.commitment)
        m.row({deficit: 1, **delivered}, lower=site.commitment)
        objectives[2][deficit] = weight
    if denominator and critical_worst is not None:
        m.row({critical_worst: -denominator, **{x: scale for x in sets}}, upper=0)
    if denominator and site.priority:
        m.row({worst: -denominator, **{x: scale for x in sets}}, upper=0)
        if (s.id, site.id) in guard:
            m.row({x: 1 for x in sets}, upper=guard[s.id, site.id])


def enforce_vehicle_path(matrix, movements):
    """Choose at most one physical chronological path for an individual vehicle."""
    incoming = defaultdict(dict)
    outgoing = defaultdict(dict)
    starts = {}
    for first, i in movements:
        starts[i] = matrix.var(1)
        for second, j in movements:
            if first.arrive <= second.leg.depart and first.leg.target == second.leg.origin:
                connection = matrix.var(1)
                outgoing[i][connection] = 1
                incoming[j][connection] = 1
    matrix.row({start: 1 for start in starts.values()}, upper=1)
    for _, i in movements:
        matrix.row({**incoming[i], starts[i]: 1, i: -1}, lower=0, upper=0)
        matrix.row({**outgoing[i], i: -1}, upper=0)


def compile_problem(p, weights, severity_scale, critical=frozenset()):
    network = Network(p)
    m = Matrix()
    worst = m.var(severity_scale, integer=False)
    objectives = [{worst: 1}, {}, {}, defaultdict(float), {}]
    critical_worst = m.var(severity_scale, integer=False) if p.operational_policy == POLICY else None
    critical_expected = {}
    choices = {}
    guard = baseline_limits(p)
    final = tick(p.days, after=True)
    for s in p.active:
        for r in p.routes:
            key = (r.id, history(p, s, r))
            if key not in choices:
                choices[key] = m.var(network.lots[r.lot].quantity)
    for s in p.active:
        lots = defaultdict(dict)
        legs = defaultdict(dict)
        capacities, schedules = {}, {}
        holds = defaultdict(dict)
        transfers = defaultdict(int)
        received = defaultdict(dict)
        cost = defaultdict(int)
        for r in p.routes:
            q = choices[r.id, history(p, s, r)]
            journey = network.journey(r, s)
            if r.id in p.locks:
                m.row({q: 1}, lower=p.locks[r.id], upper=p.locks[r.id])
            if journey is None or journey.arrival < tick(p.first_day):
                m.ub[q] = 0
            else:
                lot = journey.lot
                lots[lot.id][q] = 1
                received[journey.site, journey.arrival][q] = 1
                cost[q] += journey.cost
                for movement in journey.movements:
                    leg = movement.leg
                    legs[leg.id][q] = 1
                    capacities[leg.id] = movement.capacity
                    schedules[leg.id] = movement
                first = journey.movements[0].leg.depart
                if lot.node in p.storage:
                    for time in range(first, final+1):
                        holds[lot.node, time][q] = -1
                for node, start, stop in journey.waits[1:]:
                    if node in p.storage:
                        for time in range(start, stop):
                            holds[node, time][q] = holds[node, time].get(q, 0)+1
            ref = p.reference.get(s.id, {}).get(r.id, 0)
            changed = m.var(max(ref, network.lots[r.lot].quantity))
            m.row({changed: 1, q: 1}, lower=ref)
            m.row({changed: 1, q: -1}, lower=-ref)
            objectives[4][changed] = weights[s.id]
        for lot in p.lots:
            m.row(lots[lot.id], upper=lot.quantity)
            if lot.node in p.storage:
                for time in range(lot.release, final+1):
                    transfers[lot.node, time] += lot.quantity
        for node, time in holds.keys() | transfers.keys():
            m.row(holds[node, time], upper=p.storage[node]-transfers[node, time])
        shared, vehicles = defaultdict(dict), defaultdict(list)
        for leg_id, loads in legs.items():
            limit = capacities[leg_id]
            move = schedules[leg_id]
            leg = move.leg
            if leg.fixed_cost or leg.vehicle:
                use = m.var(1)
                m.row({**loads, use: -limit}, upper=0)
                m.row({**loads, use: -1}, lower=0)
                cost[use] += leg.fixed_cost
                if leg.vehicle:
                    vehicles[leg.vehicle].append((move, use))
            else:
                m.row(loads, upper=limit)
            for time in range(leg.depart, move.arrive):
                if leg.resource:
                    row = shared[leg.resource, time]
                    for q, count in loads.items():
                        row[q] = row.get(q, 0)+count
        for (resource, _), row in shared.items():
            m.row(row, upper=p.resources[resource])
        for movements in vehicles.values():
            enforce_vehicle_path(m, movements)
        if p.budget is not None:
            m.row(cost, upper=p.budget)
        for q, amount in cost.items():
            objectives[3][q] += weights[s.id] * amount
        for site in p.sites:
            site_constraints(m, p, s, site, received, objectives, worst, guard,
                             weights[s.id], severity_scale,
                             critical_worst if site.id in critical else None,
                             critical_expected if site.id in critical else None)
    if critical_worst is not None:
        objectives = [{critical_worst: 1}, critical_expected, *objectives]
    return m, objectives, choices, guard


def probability_grid(scenarios):
    """Express common operational probabilities as exact integer objective weights."""
    limit = 10**6
    fractions = [Fraction(s.probability).limit_denominator(limit) for s in scenarios]
    if any(q <= 0 or abs(float(q)-s.probability) > 1e-15
           for q, s in zip(fractions, scenarios)) or sum(fractions) != 1:
        return None
    denominator = 1
    for q in fractions:
        denominator = lcm(denominator, q.denominator)
        if denominator > limit:
            return None
    return denominator, {s.id: int(q*denominator)
                         for q, s in zip(fractions, scenarios)}


def run_level(matrix, objective, deadline, upper=None):
    rows = matrix.constraint()
    return milp(
        objective, integrality=matrix.integer,
        bounds=Bounds(matrix.lb, matrix.ub if upper is None else upper),
        constraints=rows, options={"time_limit": max(EPS, deadline-perf_counter()),
                                   "mip_rel_gap": 0.0},
    )


def decode_plan(p, choices, solution):
    return {
        s.id: {r.id: int(round(solution[choices[r.id, history(p, s, r)]]))
               for r in p.routes if solution[choices[r.id, history(p, s, r)]] > 0.5}
        for s in p.active
    }


def incumbent_key(p, plan, evaluated, weights, critical=frozenset()):
    worst = critical_worst = Fraction(0)
    critical_shortage = 0
    shortage = targets = cost = changes = 0
    for s in p.active:
        factor = weights[s.id]
        branch = evaluated.branches[s.id]
        for site in p.sites:
            row = branch.sites[site.id]
            total = sum(demand(s, site)[p.first_day-1:])
            if total and site.priority:
                worst = max(worst, Fraction(row.shortage, total))
            if site.id in critical:
                if total:
                    critical_worst = max(critical_worst, Fraction(row.shortage, total))
                critical_shortage += factor * row.shortage
            shortage += factor*row.shortage
            targets += factor*(row.reserve_gap+row.terminal_gap+row.contract_gap)
        cost += factor*branch.cost
        base = p.reference.get(s.id, {})
        orders = plan[s.id]
        changes += factor*sum(abs(orders.get(k, 0)-base.get(k, 0))
                              for k in orders.keys() | base.keys())
    legacy = (worst, shortage, targets, cost, changes)
    return (critical_worst, critical_shortage, *legacy) if p.operational_policy == POLICY else legacy


def checked_candidate(p, plan, guard, service_limit, *, bind_snapshot=False):
    measured = evaluate(p, plan, validate_input=False, bind_snapshot=bind_snapshot)
    if any(measured.branches[s].sites[site].shortage > cap
           for (s, site), cap in guard.items()):
        raise InfeasiblePlan("reference protection not met")
    if service_limit is not None and any(
            actual > cap+EPS for actual, cap in zip(policy_score(p, measured), service_limit)):
        raise InfeasiblePlan("service limit not met")
    return measured


def solve(p: Problem, *, time_limit: float = 30.0, earliest: int | None = None,
          fallback: Plan | None = None,
          service_limit: tuple[float, ...] | None = None,
          wall_deadline: float | None = None) -> SolveResult:
    validate(p)
    if not isfinite(time_limit) or time_limit < 0:
        raise InvalidInput("time_limit must be a finite nonnegative number")
    start = perf_counter()
    grid = probability_grid(p.active)
    scale = max(1, *(sum(demand(s, i)[p.first_day-1:])
                     for s in p.active for i in p.sites))
    denominator, weights = grid or (1, {s.id: s.probability for s in p.active})
    critical = critical_ids(p)
    levels = ("critical_worst", "critical_shortage", *LEVELS) if p.operational_policy == POLICY else LEVELS
    m, objectives, choices, guard = compile_problem(p, weights, scale, critical)
    service_shortage = objectives[levels.index("shortage")]
    precise = grid is not None and scale <= 100_000 and all(
        sum(abs(v)*m.ub[k] for k, v in terms.items()) < 10**13
        for terms in objectives[1:]
    )
    if earliest is not None:
        for r in p.routes:
            if r.book < earliest and r.id not in p.locks:
                for s in p.active:
                    m.ub[choices[r.id, history(p, s, r)]] = 0
    if service_limit is not None:
        count = 4 if p.operational_policy == POLICY else 2
        if len(service_limit) != count or any(not isfinite(cap) or cap < 0 for cap in service_limit):
            raise InvalidInput(f"service_limit requires {count} nonnegative finite values")
        for level, terms, cap in zip(levels[:count], objectives[:count], service_limit, strict=True):
            ratio = level.endswith("worst")
            m.row(terms, upper=cap * (scale if ratio else denominator) + EPS)
            if not ratio and cap == 0:
                for missing in terms:
                    m.ub[missing] = 0
    n = len(m.lb)
    done = []
    best_plan = best_evaluation = best_key = None
    gap = None
    status = "limit"
    began = perf_counter()
    deadline = began + time_limit
    if wall_deadline is not None:
        deadline = min(deadline, wall_deadline)
    if not precise and deadline > perf_counter():
        cap = m.ub.copy()
        for missing in service_shortage:
            cap[missing] = 0
        result = run_level(m, np.zeros(n), deadline, upper=cap)
        if result.x is not None:
            candidate = decode_plan(p, choices, result.x)
            try:
                measured = checked_candidate(p, candidate, guard, service_limit)
            except InfeasiblePlan:
                pass
            else:
                if measured.shortage == 0:
                    m.ub = cap
                    best_plan, best_evaluation = candidate, measured
                    best_key = incumbent_key(p, candidate, measured, weights, critical)
    for index, (level, terms) in enumerate(zip(levels, objectives)):
        remaining = deadline-perf_counter()
        if remaining <= 0:
            break
        objective = np.zeros(n)
        for idx, coefficient in terms.items():
            objective[idx] = coefficient
        result = run_level(m, objective, deadline)
        status = {0: "optimal", 1: "limit", 2: "infeasible", 3: "unbounded"}.get(
            result.status, "numerical")
        gap = getattr(result, "mip_gap", None)
        if result.x is None:
            break
        candidate = decode_plan(p, choices, result.x)
        try:
            independent = checked_candidate(p, candidate, guard, service_limit)
        except InfeasiblePlan:
            status = "numerical"
            break
        ratio_level = level.endswith("worst")
        factor = scale if ratio_level else denominator
        if status == "optimal" and not isclose(
                policy_score(p, independent, critical)[index], result.fun/factor, abs_tol=EPS, rel_tol=1e-9):
            status = "numerical"
            break
        rank = incumbent_key(p, candidate, independent, weights, critical)
        if best_key is None or rank < best_key:
            best_plan, best_evaluation, best_key = candidate, independent, rank
        if status != "optimal":
            break
        if (precise or ratio_level and scale <= 100_000
            or level in ("shortage", "critical_shortage") and independent.shortage == 0):
            done.append(level)
        if level == "shortage" and independent.shortage == 0:
            for missing in terms:
                m.ub[missing] = 0
        if terms:
            upper = round(result.fun) if grid is not None and not ratio_level else float(result.fun)+EPS
            m.row(terms, upper=upper)
    solver_status = "precision_limited" if status == "optimal" and not precise else status
    if len(done) < len(levels) and best_plan is not None:
        status = "feasible"
    if best_plan is None and fallback is not None:
        try:
            measured = checked_candidate(p, fallback, guard, service_limit)
            if earliest is not None and any(
                    orders.get(r.id, 0) for orders in fallback.values() for r in p.routes
                    if r.book < earliest and r.id not in p.locks):
                raise InfeasiblePlan("fallback uses expired decision")
        except InfeasiblePlan:
            pass
        else:
            best_plan, best_evaluation, status = fallback, measured, "fallback"
    return SolveResult(status, best_plan, best_evaluation, tuple(done),
                       solver_status, gap, began-start, perf_counter()-began, n, len(m.rows))
