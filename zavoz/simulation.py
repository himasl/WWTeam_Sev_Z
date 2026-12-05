"""Execute scheduled movements without a solver or its balance constraints."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
import json

from .codec import snapshot_data
from .domain import InfeasiblePlan, Plan, Problem, demand, indexed, nonnegative, tick, validate


@dataclass(frozen=True)
class SiteResult:
    stock: tuple[int, ...]
    missed: tuple[int, ...]
    arrivals: tuple[int, ...]
    billed: int
    delivered: int
    on_time: int
    reserve_gap: int
    terminal_gap: int
    contract_gap: int

    @property
    def shortage(self):
        return sum(self.missed)


@dataclass(frozen=True)
class BranchResult:
    sites: dict[str, SiteResult]
    cost: int
    sunk: int
    tonnes: int
    resource_peak: dict[str, int]
    activated_legs: tuple[str, ...]
    tonne_ticks: int
    cost_by_mode: dict[str, int]
    leg_load: dict[str, int]
    leg_capacity: dict[str, int]


@dataclass(frozen=True)
class Evaluation:
    branches: dict[str, BranchResult]
    cost: float
    shortage: float
    probability: float
    worst: float
    targets: float
    changes: float
    snapshot_sha256: str | None = field(default=None, compare=False)


def snapshot_hash(p: Problem) -> str:
    return sha256(json.dumps(snapshot_data(p), sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def execute(p, scenario, orders, *, enforce_contract=True):
    sites, lots, legs, routes = (indexed(items) for items in
                                (p.sites, p.lots, p.legs, p.routes))
    receipts = defaultdict(Counter)
    usage = Counter()
    occupied = Counter()
    stored = Counter()
    allocated, leg_tonnage = Counter(), Counter()
    events = {}
    costs = Counter()
    leg_limits = {}
    tonne_ticks = 0
    for lot in p.lots:
        if lot.node in p.storage:
            for time in range(lot.release, tick(p.days, after=True) + 1):
                stored[lot.node, time] += lot.quantity
    if not orders.keys() <= routes.keys() or not nonnegative(*orders.values()):
        raise InfeasiblePlan("unknown route or invalid shipment quantity")
    if any(orders.get(key, 0) != value for key, value in p.locks.items()):
        raise InfeasiblePlan("locked booking changed")
    for key, amount in orders.items():
        if not amount:
            continue
        route = routes[key]
        lot = lots[route.lot]
        if (route.book < p.as_of and key not in p.locks) or route.approval == "forbidden":
            raise InfeasiblePlan(f"expired or unauthorized route {key}")
        allocated[lot.id] += amount
        if allocated[lot.id] > lot.quantity:
            raise InfeasiblePlan(f"oversold lot {lot.id}")
        last_node, ready = lot.node, lot.release
        for i, leg_key in enumerate(route.legs):
            leg = legs[leg_key]
            condition = scenario.conditions.get(leg_key)
            if (leg.status != "confirmed" or not leg.compatible
                or leg.draft_cm > leg.allowed_cm
                or p.operational_policy == "criticality_v1" and leg.mode == "river"
                   and (not leg.draft_cm or not leg.allowed_cm)
                or condition is not None and condition.status != "confirmed"
                or leg.origin != last_node or leg.depart < ready):
                raise InfeasiblePlan(f"closed, unsupported or disconnected leg {leg_key}")
            arrive = leg.arrive + (condition.delay if condition else 0)
            if arrive > tick(p.days, after=True):
                raise InfeasiblePlan(f"arrival outside horizon {leg_key}")
            capacity = leg.capacity
            if condition and condition.capacity is not None:
                capacity = min(capacity, condition.capacity)
            leg_tonnage[leg_key] += amount
            leg_limits[leg_key] = capacity
            if leg_tonnage[leg_key] > capacity:
                raise InfeasiblePlan(f"overloaded leg {leg_key}")
            if leg.origin in p.storage:
                if i:
                    for time in range(ready - route.transfer, leg.depart):
                        stored[leg.origin, time] += amount
                else:
                    for time in range(leg.depart, tick(p.days, after=True) + 1):
                        stored[leg.origin, time] -= amount
            for time in range(leg.depart, arrive):
                if leg.resource:
                    usage[leg.resource, time] += amount
                if leg.vehicle and leg_key not in events:
                    occupied[leg.vehicle, time] += 1
            tonne_ticks += amount * (arrive - leg.depart)
            costs[leg.mode] += amount * leg.cost
            if leg_key not in events:
                costs[leg.mode] += leg.fixed_cost
            events[leg_key] = arrive
            last_node, ready = leg.target, arrive + route.transfer
        if arrive < tick(p.first_day):
            raise InfeasiblePlan(f"arrival before modeled receiving horizon {key}")
        receipts[last_node][arrive] += amount
    if any(value > p.resources[key] for (key, _), value in usage.items()):
        raise InfeasiblePlan("shared transport capacity exceeded")
    if any(value > 1 for value in occupied.values()):
        raise InfeasiblePlan("vehicle booked on overlapping legs")
    vehicle_paths = defaultdict(list)
    for key in events:
        leg = legs[key]
        if leg.vehicle:
            vehicle_paths[leg.vehicle].append(leg)
    for used in vehicle_paths.values():
        ordered = sorted(used, key=lambda leg: leg.depart)
        if any(left.target != right.origin for left, right in zip(ordered, ordered[1:])):
            raise InfeasiblePlan("vehicle position is disconnected between slots")

    if any(not 0 <= value <= p.storage[node] for (node, _), value in stored.items()):
        raise InfeasiblePlan("transfer or origin storage capacity exceeded")
    cost = sum(costs.values())
    if p.budget is not None and cost > p.budget:
        raise InfeasiblePlan("controllable budget exceeded")

    result = {}
    for site in p.sites:
        quantity = site.stock
        missed, stocks, arrivals = [0], [quantity], [0]
        consumed = 0
        needs = demand(scenario, site)
        for day in range(1, p.days+1):
            received = 0
            lost = 0
            if day >= p.first_day:
                for moment in range(tick(day), tick(day, after=True)+1):
                    intake = receipts[site.id][moment]
                    quantity += intake
                    received += intake
                    if quantity > site.capacity:
                        raise InfeasiblePlan(f"receiving stock capacity exceeded at {site.id}")
                    if moment == tick(day)+1:
                        served = min(quantity, needs[day-1])
                        quantity -= served
                        consumed += served
                        lost = needs[day-1]-served
            stocks.append(quantity)
            missed.append(lost)
            arrivals.append(received)
        delivered = sum(arrivals)
        if delivered < site.mandatory and enforce_contract:
            raise InfeasiblePlan(f"mandatory delivery unmet for {site.id}")
        assert site.stock + delivered == quantity + consumed
        result[site.id] = SiteResult(
            tuple(stocks), tuple(missed), tuple(arrivals), consumed, delivered,
            sum(arrivals[:(site.due_day or p.days)+1]),
            sum(max(0, site.reserve-x) for x in stocks[p.first_day:]),
            max(0, site.terminal-quantity), max(0, site.commitment-delivered),
        )
    assert sum(row.delivered for row in result.values()) == sum(allocated.values())
    peaks = {key: max((value for (resource, _), value in usage.items()
                      if resource == key), default=0) for key in p.resources}
    return BranchResult(result, cost, sum(lot.sunk for lot in p.lots),
                        sum(allocated.values()), peaks, tuple(sorted(events)), tonne_ticks,
                        dict(costs), dict(leg_tonnage), leg_limits)


def evaluate(p: Problem, plan: Plan, *, enforce_contract: bool = True,
             validate_input: bool = True,
             bind_snapshot: bool = False) -> Evaluation:
    if validate_input:
        validate(p)
    if plan.keys() - {s.id for s in p.scenarios}:
        raise InfeasiblePlan("unknown scenario in plan")
    booked = {}
    branches = {}
    cost = shortage = probability = worst = targets = changes = 0.0
    for s in p.active:
        orders = plan.get(s.id, {})
        for r in p.routes:
            information = s.signal if r.book >= p.reveal else None
            key = (r.id, information)
            q = orders.get(r.id, 0)
            if booked.setdefault(key, q) != q:
                raise InfeasiblePlan("different bookings for identical information")
        branch = execute(p, s, orders, enforce_contract=enforce_contract)
        branches[s.id] = branch
        for site in p.sites:
            row = branch.sites[site.id]
            total = sum(demand(s, site)[p.first_day-1:])
            if total and site.priority:
                worst = max(worst, row.shortage/total)
            shortage += s.probability * row.shortage
            targets += s.probability * (row.reserve_gap+row.terminal_gap+row.contract_gap)
        value = sum(x.shortage for x in branch.sites.values())
        probability += s.probability * (value > 0)
        cost += s.probability * branch.cost
        base = p.reference.get(s.id, {})
        changes += s.probability * sum(abs(orders.get(key, 0)-base.get(key, 0))
                                       for key in orders.keys() | base.keys())
    snapshot = snapshot_hash(p) if validate_input or bind_snapshot else None
    return Evaluation(branches, cost, shortage, probability, worst, targets, changes, snapshot)


def score(value: Evaluation) -> tuple[float, ...]:
    return value.worst, value.shortage, value.targets, value.cost, value.changes
