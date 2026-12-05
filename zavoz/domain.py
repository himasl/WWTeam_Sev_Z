"""Units are integer tonnes, integer roubles and three event ticks per day."""

from dataclasses import dataclass, field
from math import isclose, isfinite

Plan = dict[str, dict[str, int]]
UNITS = "t,RUB,event_tick"


class InvalidInput(ValueError):
    pass


class InfeasiblePlan(ValueError):
    pass


def tick(day: int, *, after: bool = False) -> int:
    return 3 * day + (2 if after else 0)


@dataclass(frozen=True)
class Site:
    id: str
    stock: int
    demand: tuple[int, ...]
    capacity: int
    observed_at: int = 0
    priority: int = 1
    reserve: int = 0
    terminal: int = 0
    commitment: int = 0
    mandatory: int = 0
    due_day: int | None = None


@dataclass(frozen=True)
class Lot:
    id: str
    node: str
    quantity: int
    release: int = 0
    destination: str | None = None
    performed: tuple[str, ...] = ()
    sunk: int = 0


@dataclass(frozen=True)
class Leg:
    id: str
    origin: str
    target: str
    depart: int
    arrive: int
    capacity: int
    cost: int
    resource: str | None = None
    vehicle: str | None = None
    mode: str = "river"
    status: str = "confirmed"
    draft_cm: int = 0
    allowed_cm: int = 0
    compatible: bool = True
    fixed_cost: int = 0


@dataclass(frozen=True)
class Route:
    id: str
    lot: str
    legs: tuple[str, ...]
    book: int
    approval: str = "internal"
    transfer: int = 0


@dataclass(frozen=True)
class Condition:
    status: str = "confirmed"
    delay: int = 0
    capacity: int | None = None


@dataclass(frozen=True)
class Scenario:
    id: str
    probability: float
    signal: str
    conditions: dict[str, Condition] = field(default_factory=dict)
    demand: dict[str, tuple[int, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class Problem:
    version: str
    days: int
    sites: tuple[Site, ...]
    lots: tuple[Lot, ...]
    legs: tuple[Leg, ...]
    routes: tuple[Route, ...]
    scenarios: tuple[Scenario, ...]
    reveal: int = 0
    as_of: int = 0
    budget: int | None = None
    resources: dict[str, int] = field(default_factory=dict)
    storage: dict[str, int] = field(default_factory=dict)
    reference: Plan = field(default_factory=dict)
    locks: dict[str, int] = field(default_factory=dict)
    max_age: int = 9
    units: str = UNITS
    provenance: str = "SYNTHETIC"
    guard_reference: bool = True
    previous_version: str | None = None
    reconciled: tuple[tuple[str, int, str, str | None], ...] = ()
    operational_policy: str | None = None

    @property
    def active(self) -> tuple[Scenario, ...]:
        return tuple(s for s in self.scenarios if s.probability > 0)

    @property
    def first_day(self) -> int:
        return max(1, (self.as_of + 1) // 3)


@dataclass(frozen=True)
class Movement:
    leg: Leg
    arrive: int
    capacity: int


@dataclass(frozen=True)
class Journey:
    lot: Lot
    movements: tuple[Movement, ...]

    @property
    def site(self) -> str:
        return self.movements[-1].leg.target

    @property
    def arrival(self) -> int:
        return self.movements[-1].arrive

    @property
    def cost(self) -> int:
        return sum(m.leg.cost for m in self.movements)

    @property
    def waits(self) -> tuple[tuple[str, int, int], ...]:
        first = self.movements[0].leg
        return ((self.lot.node, self.lot.release, first.depart),) + tuple(
            (left.leg.target, left.arrive, right.leg.depart)
            for left, right in zip(self.movements, self.movements[1:])
        )


def indexed(items):
    return {item.id: item for item in items}


def history(p: Problem, s: Scenario, r: Route) -> str:
    return s.signal if r.book >= p.reveal else ""


def demand(s: Scenario, site: Site) -> tuple[int, ...]:
    return s.demand.get(site.id, site.demand)


class Network:
    def __init__(self, problem: Problem):
        self.problem = problem
        self.legs = indexed(problem.legs)
        self.lots = indexed(problem.lots)
        self.routes = indexed(problem.routes)

    def journey(self, route: Route, scenario: Scenario) -> Journey | None:
        p = self.problem
        if route.approval == "forbidden":
            return None
        if route.book < p.as_of and route.id not in p.locks:
            return None
        lot = self.lots[route.lot]
        available_at = lot.release
        movements = []
        for leg_id in route.legs:
            leg = self.legs[leg_id]
            condition = scenario.conditions.get(leg_id, Condition())
            late = leg.arrive + condition.delay
            if (leg.status != "confirmed" or condition.status != "confirmed"
                or not leg.compatible or leg.draft_cm > leg.allowed_cm
                or p.operational_policy == "criticality_v1" and leg.mode == "river"
                   and (not leg.draft_cm or not leg.allowed_cm)
                or leg.depart < available_at or late > tick(p.days, after=True)):
                return None
            limit = leg.capacity if condition.capacity is None else min(
                leg.capacity, condition.capacity
            )
            movements.append(Movement(leg, late, limit))
            available_at = late + route.transfer
        return Journey(lot, tuple(movements))


def nonnegative(*values):
    return all(type(value) is int and value >= 0 for value in values)


def validate(p: Problem) -> None:
    if (not p.version or p.units != UNITS or not nonnegative(
            p.days, p.as_of, p.reveal, p.max_age) or p.days < 1
            or p.as_of > tick(p.days) or p.as_of % 3 != 0):
        raise InvalidInput("invalid version, units, horizon or decision tick")
    for group in (p.sites, p.lots, p.legs, p.routes, p.scenarios):
        if any(not item.id for item in group) or len(indexed(group)) != len(group):
            raise InvalidInput("empty or duplicate identifiers")
    if not p.sites or not p.scenarios or not p.active:
        raise InvalidInput("empty site or scenario set")
    if p.operational_policy not in (None, "criticality_v1"):
        raise InvalidInput("unsupported operational policy")
    if p.budget is not None and not nonnegative(p.budget):
        raise InvalidInput("invalid budget")
    if not nonnegative(*p.resources.values(), *p.storage.values()):
        raise InvalidInput("invalid shared or storage capacity")
    if any(not isfinite(s.probability) or s.probability < 0
           for s in p.scenarios) or not isclose(
               sum(s.probability for s in p.scenarios), 1, abs_tol=1e-10
           ):
        raise InvalidInput("invalid scenario probabilities")
    for site in p.sites:
        if (not nonnegative(site.observed_at) or site.observed_at != p.as_of):
            if isinstance(site.observed_at, int) and p.as_of - site.observed_at > p.max_age:
                raise InvalidInput(f"stale stock for {site.id}")
            raise InvalidInput(f"stock for {site.id} must be reconciled to as_of")
        if (len(site.demand) != p.days or not nonnegative(site.stock,
                site.capacity, site.priority, site.reserve, site.terminal,
                site.commitment, site.mandatory, *site.demand)
            or site.stock > site.capacity or site.due_day is not None
            and (not nonnegative(site.due_day) or not 1 <= site.due_day <= p.days)):
            raise InvalidInput(f"invalid stock, demand or capacity for {site.id}")
    sites = indexed(p.sites)
    n = Network(p)
    for lot in p.lots:
        if (not nonnegative(lot.quantity, lot.release, lot.sunk)
            or lot.release < p.as_of or not lot.node
            or lot.destination is not None and lot.destination not in sites):
            raise InvalidInput(f"invalid lot {lot.id}")
    states = {"confirmed", "forecast", "closed", "unknown"}
    for leg in p.legs:
        if (not nonnegative(leg.depart, leg.arrive, leg.cost, leg.capacity,
                            leg.draft_cm, leg.allowed_cm, leg.fixed_cost)
            or not leg.origin or not leg.target or leg.arrive <= leg.depart
            or leg.status not in states
            or leg.resource is not None and leg.resource not in p.resources):
            raise InvalidInput(f"invalid leg {leg.id}")
    for route in p.routes:
        if (not route.legs or len(set(route.legs)) != len(route.legs)
            or route.lot not in n.lots or not nonnegative(route.book, route.transfer)
            or route.approval not in {"internal", "requires_consent", "forbidden"}
            or any(key not in n.legs for key in route.legs)):
            raise InvalidInput(f"invalid route {route.id}")
        legs = tuple(n.legs[key] for key in route.legs)
        lot = n.lots[route.lot]
        if (legs[0].origin != lot.node or legs[0].depart < max(route.book, lot.release)
            or legs[-1].target not in sites
            or lot.destination not in (None, legs[-1].target)
            or set(route.legs).intersection(lot.performed)
            or any(left.target != right.origin or left.arrive + route.transfer > right.depart
                   for left, right in zip(legs, legs[1:]))):
            raise InvalidInput(f"disconnected or already executed route {route.id}")
    for s in p.scenarios:
        if (not s.signal or not s.conditions.keys() <= n.legs.keys()
            or not s.demand.keys() <= sites.keys()
            or any(len(row) != p.days or not nonnegative(*row) for row in s.demand.values())
            or any(c.status not in states or not nonnegative(c.delay)
                   or c.capacity is not None and not nonnegative(c.capacity)
                   for c in s.conditions.values())):
            raise InvalidInput(f"invalid scenario {s.id}")
    if (p.reference.keys() - indexed(p.scenarios).keys()
        or any(not orders.keys() <= n.routes.keys() or not nonnegative(*orders.values())
               for orders in p.reference.values())):
        raise InvalidInput("invalid reference plan")
    if any(key not in n.routes or not nonnegative(q) for key, q in p.locks.items()):
        raise InvalidInput("invalid locked route quantity")
