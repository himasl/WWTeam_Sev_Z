"""Verify closed vessel cycles for fixed, independently checked synthetic cargo plans."""

from collections import Counter, defaultdict
from dataclasses import dataclass

from .business import calculate_kpis
from .domain import InfeasiblePlan, InvalidInput, indexed, nonnegative, tick
from .simulation import evaluate


@dataclass(frozen=True)
class Vessel:
    id: str
    home: str
    available_from_h: int
    available_until_h: int
    rated_cargo_t: int
    empty_draft_cm: int
    rated_draft_cm: int

    def __post_init__(self):
        if (not self.id or not self.home or not nonnegative(
                self.available_from_h, self.available_until_h, self.rated_cargo_t,
                self.empty_draft_cm, self.rated_draft_cm)
                or self.available_until_h <= self.available_from_h
                or self.rated_cargo_t == 0 or self.rated_draft_cm <= self.empty_draft_cm):
            raise InvalidInput("invalid synthetic vessel specification")

    def draft_at(self, cargo_t):
        if not nonnegative(cargo_t) or cargo_t > self.rated_cargo_t:
            raise InfeasiblePlan(f"cargo exceeds rating of vessel {self.id}")
        change = (self.rated_draft_cm - self.empty_draft_cm) * cargo_t
        return self.empty_draft_cm + (change + self.rated_cargo_t - 1) // self.rated_cargo_t

    def capacity_at(self, limit_cm):
        if not nonnegative(limit_cm):
            raise InvalidInput("draft limit must be a nonnegative integer")
        if limit_cm < self.empty_draft_cm:
            return 0
        change = self.rated_draft_cm - self.empty_draft_cm
        return min(self.rated_cargo_t, (limit_cm - self.empty_draft_cm) * self.rated_cargo_t // change)


@dataclass(frozen=True)
class EmptyReturn:
    origin: str
    target: str
    depart_h: int
    arrive_h: int
    allowed_draft_cm: int
    status: str = "confirmed"


@dataclass(frozen=True)
class CycleSlot:
    id: str
    load_start_h: int
    depart_h: int
    arrive_h: int
    unload_end_h: int
    empty_return: EmptyReturn | None
    laden_fixed_rub: int
    handling_rub: int
    return_rub: int
    waiting_rub: int

    @property
    def fixed_rub(self):
        return self.laden_fixed_rub + self.handling_rub + self.return_rub + self.waiting_rub


def verify_cycle(leg, slot, vessel, load_t, capacity_t):
    """Check the selected hours and physical bounds for one predefined closed cycle."""
    if leg.id != slot.id or leg.vehicle != vessel.id or leg.mode != "river":
        raise InvalidInput("cycle must match its assigned river leg and vessel")
    back = slot.empty_return
    if back is None or back.status != "confirmed":
        raise InfeasiblePlan(f"{leg.id} lacks an eligible empty return")
    if (back.origin, back.target) != (leg.target, leg.origin):
        raise InfeasiblePlan(f"{leg.id} empties to an invalid port or starts at the wrong node")
    if not nonnegative(
            slot.load_start_h, slot.depart_h, slot.arrive_h, slot.unload_end_h,
            back.depart_h, back.arrive_h, back.allowed_draft_cm, slot.laden_fixed_rub,
            slot.handling_rub, slot.return_rub, slot.waiting_rub):
        raise InvalidInput("cycle times, return draft limit and expenses must be nonnegative integers")
    if not slot.load_start_h < slot.depart_h < slot.arrive_h < slot.unload_end_h <= back.depart_h < back.arrive_h:
        raise InfeasiblePlan(f"{leg.id} has overlapping or reversed cycle phases")
    if slot.fixed_rub != leg.fixed_cost:
        raise InvalidInput(f"{leg.id} expense breakdown differs from the kernel tariff")
    permitted_t = min(capacity_t, vessel.capacity_at(leg.allowed_cm))
    if (not 0 < load_t <= permitted_t or vessel.draft_at(load_t) > leg.allowed_cm
            or vessel.empty_draft_cm > back.allowed_draft_cm):
        raise InfeasiblePlan(f"{leg.id} exceeds the synthetic cargo or draft limit")
    phases = [
        ("load", slot.load_start_h, slot.depart_h, leg.origin, leg.origin),
        ("laden_movement", slot.depart_h, slot.arrive_h, leg.origin, leg.target),
        ("unload", slot.arrive_h, slot.unload_end_h, leg.target, leg.target),
        ("wait_for_return", slot.unload_end_h, back.depart_h, leg.target, leg.target),
        ("empty_return", back.depart_h, back.arrive_h, back.origin, back.target),
    ]
    return {
        "leg": leg.id, "vessel": vessel.id, "origin": leg.origin, "end_node": back.target,
        "start_h": slot.load_start_h, "end_h": back.arrive_h, "load_t": load_t,
        "permitted_cargo_t": permitted_t, "loaded_draft_cm": vessel.draft_at(load_t),
        "loaded_limit_cm": leg.allowed_cm, "empty_draft_cm": vessel.empty_draft_cm,
        "empty_limit_cm": back.allowed_draft_cm,
        "phases": [
            {"kind": kind, "start_h": start, "end_h": end, "origin": origin, "target": target}
            for kind, start, end, origin, target in phases if end > start
        ],
        "expenses_rub": {
            "laden_variable": leg.cost * load_t, "laden_fixed": slot.laden_fixed_rub,
            "handling": slot.handling_rub, "empty_return": slot.return_rub,
            "waiting": slot.waiting_rub,
        },
    }


def vessel_timelines(vessels, cycles):
    by_vessel = defaultdict(list)
    for cycle in cycles:
        if cycle["vessel"] not in vessels:
            raise InfeasiblePlan("cycle requires an available named vessel")
        by_vessel[cycle["vessel"]].append(cycle)
    timelines = {}
    for vessel in vessels.values():
        available_at, location = vessel.available_from_h, vessel.home
        ordered = sorted(by_vessel[vessel.id], key=lambda item: (item["start_h"], item["leg"]))
        for cycle in ordered:
            if cycle["start_h"] < available_at or cycle["end_h"] > vessel.available_until_h:
                raise InfeasiblePlan(f"overlap or unavailable vessel calendar: {vessel.id}")
            if cycle["origin"] != location:
                raise InfeasiblePlan(f"disconnected vessel position: {vessel.id}")
            available_at, location = cycle["end_h"], cycle["end_node"]
        timelines[vessel.id] = {
            "available_hours": vessel.available_until_h - vessel.available_from_h,
            "occupied_hours": sum(cycle["end_h"] - cycle["start_h"] for cycle in ordered),
            "available_again_at_h": available_at,
            "node": location, "cycles": [cycle["leg"] for cycle in ordered],
        }
    return timelines


def check_handling_positions(cycles, positions):
    """Check concurrent cargo handling at synthetic nodes using half-open intervals."""
    intervals = defaultdict(Counter)
    for cycle in cycles:
        for phase in cycle["phases"]:
            if phase["kind"] in {"load", "unload"}:
                events = intervals[phase["origin"]]
                events[phase["start_h"]] += 1
                events[phase["end_h"]] -= 1
    for node, events in intervals.items():
        concurrent = 0
        for moment in sorted(events):
            concurrent += events[moment]
            if concurrent > positions.get(node, 0):
                raise InfeasiblePlan(f"handling positions exceeded at {node}")


def verify_fleet_plan(problem, plan, *, vessels, slots, clock, minimum_transfer_h, handling_positions):
    """Apply the schedule overlay to a fixed plan using the core simulator's approved cargo loads."""
    if problem.provenance != "SYNTHETIC" or len(problem.active) != 1:
        raise InvalidInput("fleet cycle demo requires one explicit synthetic branch")
    vessels_by_id, slots_by_id = indexed(vessels), indexed(slots)
    if len(vessels_by_id) != len(vessels) or len(slots_by_id) != len(slots):
        raise InvalidInput("duplicate vessel or cycle slot")
    hours = [clock[key] for key in sorted(clock)]
    if (not nonnegative(minimum_transfer_h, *clock, *hours, *handling_positions.values())
            or any(left >= right for left, right in zip(hours, hours[1:]))):
        raise InvalidInput("invalid synthetic hour calendar or handling capacity")

    evaluated = evaluate(problem, plan)
    scene = problem.active[0]
    branch = evaluated.branches[scene.id]
    legs, routes, lots = (indexed(rows) for rows in (problem.legs, problem.routes, problem.lots))
    cycles = []
    for key in branch.activated_legs:
        leg = legs[key]
        slot = slots_by_id.get(key)
        vessel = vessels_by_id.get(leg.vehicle)
        if slot is None or vessel is None:
            raise InfeasiblePlan(f"{key} lacks a named vessel and complete cycle")
        condition = scene.conditions.get(key)
        arrival_tick = leg.arrive + (condition.delay if condition else 0)
        if (clock.get(leg.depart), clock.get(arrival_tick)) != (slot.depart_h, slot.arrive_h):
            raise InfeasiblePlan(f"{key} departures or arrivals differ from the approved scenario")
        cycles.append(verify_cycle(leg, slot, vessel, branch.leg_load[key], branch.leg_capacity[key]))

    timelines = vessel_timelines(vessels_by_id, cycles)
    check_handling_positions(cycles, handling_positions)
    receipts = {site.id: Counter() for site in problem.sites}
    transfer_records = []
    for route_id, amount in plan.get(scene.id, {}).items():
        if not amount:
            continue
        route = routes[route_id]
        traversed = [slots_by_id[key] for key in route.legs]
        first, last = traversed[0], traversed[-1]
        lot_ready = clock.get(lots[route.lot].release)
        if lot_ready is None or first.load_start_h < lot_ready:
            raise InfeasiblePlan(f"{route_id} would load unavailable cargo")
        for arriving, leaving in zip(traversed, traversed[1:]):
            wait_h = leaving.load_start_h - arriving.unload_end_h
            if wait_h < minimum_transfer_h:
                raise InfeasiblePlan(f"{route_id} cannot complete transfer before loading")
            transfer_records.append({
                "route": route_id, "node": legs[arriving.id].target, "cargo_t": amount,
                "unloaded_at_h": arriving.unload_end_h, "next_loading_at_h": leaving.load_start_h,
                "hours_available_for_transfer": wait_h, "minimum_transfer_h": minimum_transfer_h,
            })
        final_leg = legs[last.id]
        final_condition = scene.conditions.get(last.id)
        final_tick = final_leg.arrive + (final_condition.delay if final_condition else 0)
        receipt_day, phase = divmod(final_tick, 3)
        demand_cutoff = clock.get(tick(receipt_day) + 1)
        if demand_cutoff is None:
            raise InvalidInput("synthetic calendar requires daily demand cutoffs")
        if ((last.unload_end_h <= demand_cutoff) != (phase < 2)
                or last.unload_end_h // 24 + 1 != receipt_day):
            raise InfeasiblePlan(f"{route_id} would miss its modeled receipt event")
        receipts[final_leg.target][last.unload_end_h] += amount
    arrivals = {site: [{"hour": hour, "tonnes": amount} for hour, amount in sorted(rows.items())]
                for site, rows in receipts.items()}
    for site, rows in receipts.items():
        days = Counter()
        for hour, amount in rows.items():
            days[hour // 24 + 1] += amount
        if any(days[day] != amount for day, amount in enumerate(branch.sites[site].arrivals)):
            raise InfeasiblePlan(f"{site} hour receipts disagree with the core's modeled receipt day")

    expenses = Counter()
    phase_hours = Counter()
    for cycle in cycles:
        expenses.update(cycle["expenses_rub"])
        for phase in cycle["phases"]:
            phase_hours[phase["kind"]] += phase["end_h"] - phase["start_h"]
    if sum(expenses.values()) != branch.cost:
        raise InvalidInput("cycle expenses and the checked kernel cost do not reconcile")
    kpis = calculate_kpis(problem, evaluated)
    permitted = sum(cycle["permitted_cargo_t"] for cycle in cycles)
    loaded = sum(cycle["load_t"] for cycle in cycles)
    return {
        "service": kpis["scenarios"][scene.id]["receivers"], "receipts": arrivals,
        "delivered_t": branch.tonnes,
        "on_time_t": sum(site.on_time for site in branch.sites.values()),
        "unmet_demand_t": sum(site.shortage for site in branch.sites.values()),
        "cycles": cycles, "vessels": timelines, "transfers": transfer_records,
        "cargo_leg_t": loaded, "permitted_laden_leg_capacity_t": permitted,
        "laden_leg_load_factor": loaded / permitted if permitted else None,
        "completed_voyage_cycles": len(cycles), "laden_movements": len(cycles),
        "empty_movements": len(cycles),
        "hours_by_phase": dict(phase_hours),
        "total_turnaround_vessel_hours": sum(phase_hours.values()),
        "modeled_waiting_vessel_hours": phase_hours["wait_for_return"],
        "controlled_carrier_cost_rub": branch.cost, "expenses_rub": dict(expenses),
        "earned_revenue_rub": None,
        "independently_checked": True, "operationally_authorized": False,
    }
