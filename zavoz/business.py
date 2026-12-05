"""Carrier KPIs derived from a checked simulation and explicit economic assumptions."""

from collections.abc import Mapping
from math import fsum, isfinite

from .domain import InvalidInput, Problem, indexed
from .simulation import Evaluation, snapshot_hash


_METRICS = {
    "delivered_t": ("t", "Sum of final receipts across recipients", "Simulation branch tonnes"),
    "on_time_t": ("t", "Final receipts through each site's due day, inclusive",
                  "Simulation receipts and site due day (horizon when unspecified)"),
    "on_time_delivery_share": ("fraction", "On-time tonnes / delivered tonnes",
                               "Simulation receipts and site due days; volume-weighted"),
    "shortage_t": ("t", "Sum of unmet daily demand", "Simulation site shortages"),
    "transport_cost_rub": ("RUB", "Variable cost per leg plus activated-leg fixed costs",
                           "Simulation controllable transport cost, excluding sunk costs"),
    "cost_per_delivered_t_rub": ("RUB/t", "Transport cost / final delivered tonnes",
                                 "Simulation cost and final receipts"),
    "tonne_km": ("t*km", "Sum of loaded tonnes × supplied distance for each activated leg",
                 "Simulation leg loads and supplied leg distances"),
    "cost_per_tonne_km_rub": ("RUB/(t*km)", "Transport cost / tonne-kilometres",
                             "Simulation cost, leg loads and supplied leg distances"),
    "loaded_transport_legs": ("count", "Distinct activated cargo-carrying transport legs",
                              "Simulation activated legs (legs may form part of a larger voyage)"),
    "loaded_river_legs": ("count", "Distinct activated cargo-carrying river legs",
                          "Simulation activated legs with mode river"),
    "river_leg_cargo_t": ("t", "Sum of cargo tonnes on activated river legs",
                          "Simulation leg loads (transferred cargo counted on each leg)"),
    "river_leg_capacity_t": ("t", "Sum of effective capacities on activated river legs",
                             "Simulation leg capacity after scenario restrictions"),
    "fleet_load_factor": ("fraction", "River leg cargo / effective river leg capacity",
                          "Simulation capacities and loads for activated river legs only"),
    "river_movement_ticks": ("model_tick", "Sum of actual duration of activated river legs",
                             "Scheduled departure and scenario-adjusted arrival"),
}
_RATIOS = {
    "on_time_delivery_share": ("on_time_t", "delivered_t"),
    "cost_per_delivered_t_rub": ("transport_cost_rub", "delivered_t"),
    "cost_per_tonne_km_rub": ("transport_cost_rub", "tonne_km"),
    "fleet_load_factor": ("river_leg_cargo_t", "river_leg_capacity_t"),
}
_UNSUPPORTED = {
    "vessel_time_utilization": ("fraction", "Occupied vessel time / available vessel time",
                                "Requires availability calendars and complete voyage cycles"),
    "downtime_ticks": ("model_tick", "Sum of unproductive time by recorded cause",
                       "Requires loading, waiting and downtime logs"),
    "round_trip_count": ("count", "Count of complete vessel voyage cycles",
                         "Requires voyage identifiers and return or onward events"),
    "disrupted_voyages": ("count", "Count of cancelled or failed booked voyages",
                          "Requires linked voyage bookings and statuses"),
    "empty_movements": ("count", "Count of movements with zero manifested cargo",
                        "Requires return and repositioning movements"),
    "timely_payment_share": ("fraction", "Invoices settled by contractual due date / invoices due",
                             "Requires contractual acceptance, invoices, due dates and settlements"),
    "released_transport_capacity_t": ("t", "New feasible capacity over a common service period",
                                       "Requires a feasible additional schedule and matched demand"),
    "additional_transport_expense_rub": ("RUB", "Alternative cost minus baseline cost",
                                         "Requires a comparable baseline simulation"),
    "potential_contribution_margin_rub": ("RUB", "Additional paid tonnes × unit contribution margin",
                                          "Requires feasible capacity, paid demand and variable costs"),
}


def _metric(value, definition, status=None):
    unit, formula, source = definition
    return {"value": value, "unit": unit, "formula": formula, "source": source,
            "status": status or ("unavailable" if value is None else "model_calculated")}


def _number(value, name, *, minimum=0, maximum=None):
    if (type(value) not in {int, float}
        or (minimum is not None and value < minimum)
        or (maximum is not None and value > maximum)):
        raise InvalidInput(f"invalid numeric value for {name}")
    try:
        if isfinite(value):
            return value
    except OverflowError:
        pass
    raise InvalidInput(f"invalid numeric value for {name}")


def _ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def _metrics(values):
    return {
        name: _metric(_ratio(*(values[key] for key in _RATIOS[name]))
                      if name in _RATIOS else values[name], definition)
        for name, definition in _METRICS.items()
    }


def _branch_metrics(legs, scenario, branch, distances):
    river = [legs[key] for key in branch.activated_legs if legs[key].mode == "river"]
    durations = {
        leg.id: leg.arrive - leg.depart + (scenario.conditions[leg.id].delay
                                          if leg.id in scenario.conditions else 0)
        for leg in river
    }
    per_ship = {}
    for leg in river:
        if leg.vehicle is None:
            continue
        row = per_ship.setdefault(leg.vehicle, {
            "legs": [], "cargo_t": 0, "effective_capacity_t": 0, "movement_ticks": 0,
        })
        row["legs"].append(leg.id)
        row["cargo_t"] += branch.leg_load[leg.id]
        row["effective_capacity_t"] += branch.leg_capacity[leg.id]
        row["movement_ticks"] += durations[leg.id]
    for row in per_ship.values():
        row["legs"].sort(key=lambda key: (legs[key].depart, key))
        row["load_factor"] = _ratio(row["cargo_t"], row["effective_capacity_t"])
    tonne_km = None
    if distances is not None and all(key in distances for key in branch.activated_legs):
        tonne_km = fsum(branch.leg_load[key] * distances[key] for key in branch.activated_legs)
    return {
        "delivered_t": branch.tonnes,
        "on_time_t": sum(site.on_time for site in branch.sites.values()),
        "shortage_t": sum(site.shortage for site in branch.sites.values()),
        "transport_cost_rub": branch.cost,
        "tonne_km": tonne_km,
        "loaded_transport_legs": len(branch.activated_legs),
        "loaded_river_legs": len(river),
        "river_leg_cargo_t": sum(branch.leg_load[leg.id] for leg in river),
        "river_leg_capacity_t": sum(branch.leg_capacity[leg.id] for leg in river),
        "river_movement_ticks": sum(durations.values()),
    }, per_ship


def calculate_kpis(problem: Problem, evaluation: Evaluation, *,
                   leg_distances_km: Mapping[str, float] | None = None,
                   replanning_seconds: float | None = None) -> dict:
    """Report branch values and ratios of expected totals over active scenarios."""
    scenarios = indexed(problem.active)
    legs = indexed(problem.legs)
    if evaluation.branches.keys() != scenarios.keys():
        raise InvalidInput("evaluation scenario set does not match the problem")
    fingerprint = snapshot_hash(problem)
    if evaluation.snapshot_sha256 != fingerprint:
        raise InvalidInput("evaluation requires a verified link to the same snapshot")
    if leg_distances_km is not None:
        if not leg_distances_km.keys() <= legs.keys():
            raise InvalidInput("distance supplied for unknown leg")
        for key, distance in leg_distances_km.items():
            _number(distance, f"distance for {key}")
    if replanning_seconds is not None:
        _number(replanning_seconds, "replanning_seconds")
    branches = {}
    totals = {name: [] for name in _METRICS if name not in _RATIOS}
    for key, scenario in scenarios.items():
        branch = evaluation.branches[key]
        values, vessels = _branch_metrics(legs, scenario, branch, leg_distances_km)
        branches[key] = {
            "probability": scenario.probability, "metrics": _metrics(values), "vessels": vessels,
            "river_legs_without_vessel_id": [
                leg_id for leg_id in branch.activated_legs
                if legs[leg_id].mode == "river" and legs[leg_id].vehicle is None
            ],
            "receivers": {
                site_id: {"delivered_t": site.delivered, "on_time_t": site.on_time,
                          "arrivals_by_day_t": list(site.arrivals), "stock_by_day_t": list(site.stock),
                          "shortage_by_day_t": list(site.missed), "reserve_gap": site.reserve_gap,
                          "terminal_gap": site.terminal_gap, "contract_gap": site.contract_gap}
                for site_id, site in branch.sites.items()
            },
        }
        for name, value in values.items():
            totals[name].append(None if value is None else scenario.probability * value)
    expected = _metrics({
        name: None if None in values else fsum(values) for name, values in totals.items()
    })
    expected.update({name: _metric(None, definition, "unsupported")
                     for name, definition in _UNSUPPORTED.items()})
    expected["replanning_time_seconds"] = _metric(
        replanning_seconds, ("s", "Elapsed wall time in the caller's replanning scope",
                             "Caller timing measurement"),
        "measured" if replanning_seconds is not None else "unavailable",
    )
    return {"schema": "zavoz.business-kpis.v1", "problem_version": problem.version,
            "snapshot_sha256": fingerprint, "provenance": problem.provenance, "expected": expected, "scenarios": branches}


def compare_kpis(before: dict, after: dict) -> dict:
    if (before["snapshot_sha256"] != after["snapshot_sha256"]
        or before["problem_version"] != after["problem_version"]
        or before["scenarios"].keys() != after["scenarios"].keys()
        or any(row["probability"] != after["scenarios"][key]["probability"]
               for key, row in before["scenarios"].items())):
        raise InvalidInput("KPI comparison requires the same scenario snapshot")
    pairs = ((name, row["value"], after["expected"][name]["value"])
             for name, row in before["expected"].items())
    delta = {name: right - left if left is not None and right is not None else None
             for name, left, right in pairs}
    delta["additional_transport_expense_rub"] = delta["transport_cost_rub"]
    matched_service = all(row["receivers"] == after["scenarios"][key]["receivers"]
                          for key, row in before["scenarios"].items())
    released = None
    if matched_service and not any(
        row["river_legs_without_vessel_id"]
        for report in (before, after) for row in report["scenarios"].values()
    ):
        released = max(0, -delta["river_movement_ticks"])
    return {
        "problem_version": before["problem_version"],
        "before": before, "after": after, "delta": delta,
        "matched_recipient_service": matched_service,
        "released_movement_vessel_ticks": _metric(
            released, ("model_tick", "Positive reduction in river leg duration at matched service",
                       "Simulated movement per leg; availability and reuse require a schedule"),
        ),
    }


_EXPENSES = ("additional_opex_rub", "implementation_rub", "recurring_cost_rub")
_ECONOMIC_FIELDS = {
    "period_days", "avoidable_expense_pool_rub", "avoided_fraction",
    "available_extra_capacity_t", "paying_demand_t", "margin_per_t_rub", *_EXPENSES,
}


def _phase_economics(raw):
    if not isinstance(raw, Mapping) or raw.keys() != _ECONOMIC_FIELDS:
        raise InvalidInput(f"economic phase requires exactly these fields: {sorted(_ECONOMIC_FIELDS)}")
    for field in sorted(_ECONOMIC_FIELDS):
        _number(raw[field], field, minimum=None if field == "margin_per_t_rub" else 0,
                maximum=1 if field == "avoided_fraction" else None)
    if type(raw["period_days"]) is not int or raw["period_days"] < 1:
        raise InvalidInput("period_days must be a positive whole number")
    pool = raw["avoidable_expense_pool_rub"]
    avoided = pool * raw["avoided_fraction"]
    volume = min(raw["available_extra_capacity_t"], raw["paying_demand_t"])
    margin = volume * raw["margin_per_t_rub"]
    expense = sum(raw[field] for field in _EXPENSES)
    for field, value in (("avoided expenses", avoided), ("margin", margin),
                         ("expenses", expense)):
        _number(value, field, minimum=None)
    threshold = max(0, _number(expense - margin, "break-even amount", minimum=None))
    effect = _number((margin - expense) + avoided, "net effect", minimum=None)
    return {
        "inputs": dict(raw),
        "avoided_expenses_rub": avoided,
        "additional_paid_volume_t": volume,
        "additional_contribution_margin_rub": margin,
        "incremental_expenses_rub": expense,
        "net_effect_rub": effect,
        "break_even_avoided_expenses_rub": threshold,
        "break_even_avoided_fraction": _ratio(threshold, pool),
        "break_even_feasible_from_expense_pool": threshold <= pool,
        "net_effect_at_avoided_fraction_plus_5pp_rub":
            effect + pool * min(.05, 1 - raw["avoided_fraction"]),
        "sensitivity_avoided_fraction_plus_one_pp_rub": pool * min(.01, 1 - raw["avoided_fraction"]),
        "sensitivity_additional_opex_plus_one_rub": -1,
        "sensitivity_margin_per_t_plus_one_rub": volume,
    }


def calculate_economics(scenarios: Mapping) -> dict:
    """Calculate carrier-only scenarios; phase inputs describe incremental amounts."""
    if not isinstance(scenarios, Mapping) or scenarios.keys() != {"cautious", "base"}:
        raise InvalidInput("economics requires cautious and base scenarios")
    computed = {}
    periods = set()
    for name in ("cautious", "base"):
        raw = scenarios[name]
        if not isinstance(raw, Mapping) or raw.keys() != {"before", "pilot", "scale"}:
            raise InvalidInput("each economic scenario requires before, pilot and scale phases")
        phases = {phase: _phase_economics(raw[phase]) for phase in ("before", "pilot", "scale")}
        periods.update(row["inputs"]["period_days"] for row in phases.values())
        before = phases["before"]["net_effect_rub"]
        for row in phases.values():
            row["net_effect_delta_from_before_rub"] = row["net_effect_rub"] - before
        computed[name] = phases
    if len(periods) != 1:
        raise InvalidInput("economic scenarios require comparable periods")
    return {"schema": "zavoz.economics.v1", "currency": "RUB", "perspective": "carrier",
            "status": "assumption_based", "scenarios": computed,
            "scope": "Carrier expenses and contribution margin only. Regional budget and social effects are excluded.",
            "input_rule": "Use distinct avoidable expenses and extra operating costs. Paid-cargo "
                          "unit margin must already deduct its variable cost; do not enter that cost twice."}


def demo_economic_inputs() -> dict:
    """Illustrative scenarios from the existing project economics note."""
    before = dict(period_days=365, avoidable_expense_pool_rub=0, avoided_fraction=0,
                  available_extra_capacity_t=0, paying_demand_t=0, margin_per_t_rub=0,
                  additional_opex_rub=0, implementation_rub=0, recurring_cost_rub=0)

    def phase(pool, fraction, additional, implementation, recurring):
        return before | {
            "avoidable_expense_pool_rub": pool, "avoided_fraction": fraction,
            "additional_opex_rub": additional, "implementation_rub": implementation,
            "recurring_cost_rub": recurring,
        }

    return {
        "cautious": {"before": before.copy(),
                     "pilot": phase(12_000_000, .10, 700_000, 3_600_000, 1_000_000),
                     "scale": phase(60_000_000, .10, 4_000_000, 14_000_000, 4_000_000)},
        "base": {"before": before.copy(),
                 "pilot": phase(20_000_000, .25, 1_000_000, 3_600_000, 1_000_000),
                 "scale": phase(120_000_000, .25, 7_000_000, 14_000_000, 4_000_000)},
    }


def reliability_tradeoff(early_cost_rub, late_cost_rub, early_shortage_t, late_shortage_t):
    for name, value in (("early_cost_rub", early_cost_rub), ("late_cost_rub", late_cost_rub),
                        ("early_shortage_t", early_shortage_t), ("late_shortage_t", late_shortage_t)):
        _number(value, name)
    additional = early_cost_rub - late_cost_rub
    prevented = late_shortage_t - early_shortage_t
    return {"additional_cost_rub": additional, "prevented_shortage_t": prevented,
            "break_even_prevented_loss_rub": max(0, additional),
            "cost_per_prevented_shortage_t_rub": additional / prevented if prevented > 0 else None}


def run_experiments() -> dict:
    """Independently simulate two fixed synthetic plan pairs without invoking a solver."""
    from .domain import Condition, Leg, Lot, Route, Scenario, Site
    from .simulation import evaluate

    problem = Problem(
        "business-demo-v1", 3, (Site("settlement", 0, (0, 0, 12), 24),),
        (Lot("fuel", "port", 12),),
        (
            Leg("first", "port", "settlement", 3, 5, 12, 1000, vehicle="first", fixed_cost=4000),
            Leg("second", "port", "settlement", 3, 5, 12, 1000, vehicle="second", fixed_cost=4000),
            Leg("reserve", "port", "settlement", 4, 6, 12, 2000, vehicle="reserve", fixed_cost=4000),
        ),
        tuple(Route(key, "fuel", (key,), 3) for key in ("first", "second", "reserve")),
        (Scenario("regular", 1, "regular"),),
    )

    def compare_on(snapshot, scenario, before, after):
        distances = {leg.id: 20 for leg in snapshot.legs}
        return compare_kpis(
            calculate_kpis(snapshot, evaluate(snapshot, {scenario: before}), leg_distances_km=distances),
            calculate_kpis(snapshot, evaluate(snapshot, {scenario: after}), leg_distances_km=distances),
        )

    blocked = Problem(
        "business-reserve-demo-v1", problem.days, problem.sites, problem.lots, problem.legs,
        problem.routes, (Scenario("closed", 1, "closed", {
            "first": Condition(status="closed"), "second": Condition(status="closed"),
        }),),
    )
    return {
        "provenance": "SYNTHETIC",
        "consolidation": compare_on(problem, "regular", {"first": 6, "second": 6}, {"first": 12}),
        "reserve": compare_on(blocked, "closed", {}, {"reserve": 12}),
    }
