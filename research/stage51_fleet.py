"""Reproduce the synthetic fleet cycle and matched-service economics experiment."""

from dataclasses import asdict, replace
from itertools import product
import json
from pathlib import Path

from zavoz.business import calculate_economics, demo_economic_inputs
from zavoz.domain import Condition, Leg, Lot, Problem, Route, Scenario, Site, indexed
from zavoz.fleet_stage51 import CycleSlot, EmptyReturn, Vessel, verify_fleet_plan
from zavoz.planning import compare

RESULT = Path("research/results_stage5_1/fleet.json")
SCENE = "fleet-demo"
RESERVE = "reserve"
CLOCK_H = {0: 0, 2: 8, 3: 14, 4: 18, 5: 21, 6: 33, 7: 42, 8: 44, 10: 66}
MIN_TRANSFER_H = 2
HANDLING_POSITIONS = {"origin": 1, "transfer": 2, "inland": 2}


def fixture(*, reserve=True, reserve_tariff_percent=100):
    vessels = (
        Vessel("feeder", "origin", 0, 60, 16, 70, 170),
        Vessel("regular-a", "transfer", 0, 60, 12, 70, 160),
        Vessel("regular-b", "transfer", 0, 60, 12, 80, 150),
        Vessel(RESERVE, "transfer", 0, 60, 15, 55, 145),
    )
    slots = (
        CycleSlot("feeder", 4, 8, 14, 16, EmptyReturn("transfer", "origin", 18, 24, 120),
                  3_000, 1_500, 2_000, 500),
        CycleSlot("regular-a", 19, 21, 33, 35, EmptyReturn("inland", "transfer", 37, 49, 100),
                  2_000, 1_000, 1_500, 500),
        CycleSlot("regular-b", 19, 21, 33, 35, EmptyReturn("inland", "transfer", 38, 50, 105),
                  2_000, 1_000, 1_500, 500),
        CycleSlot(RESERVE, 19, 21, 33, 35, EmptyReturn("inland", "transfer", 38, 52, 110),
                  3_000, 1_500, 2_000, 500),
    )
    expenses = indexed(slots)
    legs = []
    for vessel, (target, depart, arrive, limit, unit_cost) in zip(vessels, (
        ("transfer", 2, 3, 158, 350),
        ("inland", 5, 6, 140, 800),
        ("inland", 5, 6, 135, 800),
        ("inland", 5, 6, 130, 800 * reserve_tariff_percent // 100),
    )):
        capacity = vessel.capacity_at(limit)
        legs.append(Leg(vessel.id, vessel.home, target, depart, arrive, capacity, unit_cost,
                        vehicle=vessel.id, draft_cm=vessel.draft_at(capacity), allowed_cm=limit,
                        fixed_cost=expenses[vessel.id].fixed_rub))
    lots = (
        Lot("locked-hub", "origin", 2, destination="transfer"),
        Lot("lot-a", "origin", 6, destination="inland"),
        Lot("lot-b", "origin", 6, destination="inland"),
    )
    routes = (Route("confirmed-hub", "locked-hub", ("feeder",), 0),) + tuple(
        Route(f"{lot.id}-{leg.id}", lot.id, ("feeder", leg.id), 0, transfer=2)
        for lot in lots[1:] for leg in legs[1:]
    )
    return Problem(
        f"fleet-stage51-r{int(reserve)}-tariff{reserve_tariff_percent}", 3,
        (Site("transfer", 0, (2, 0, 0), 2, commitment=2, mandatory=2, due_day=1),
         Site("inland", 0, (0, 12, 0), 12, commitment=12, mandatory=12, due_day=2)),
        lots, tuple(legs), routes,
        (Scenario(SCENE, 1, SCENE, {} if reserve else {RESERVE: Condition("unknown", capacity=0)}),),
        reference={SCENE: {"confirmed-hub": 2, "lot-a-regular-a": 6, "lot-b-regular-b": 6}},
        locks={"confirmed-hub": 2},
    ), vessels, slots


def experiment(*, reserve=True, reserve_tariff_percent=100):
    problem, vessels, slots = fixture(reserve=reserve, reserve_tariff_percent=reserve_tariff_percent)
    solved, plans, _ = compare(problem, time_limit=2)
    if solved.plan is None:
        raise RuntimeError(f"fleet experiment proposal unavailable: {solved.status}")
    result = {}
    for key in ("strong", "milp"):
        result[key] = verify_fleet_plan(problem, plans[key], vessels=vessels, slots=slots,
                                        clock=CLOCK_H, minimum_transfer_h=MIN_TRANSFER_H,
                                        handling_positions=HANDLING_POSITIONS)
        result[key]["plan"] = plans[key]
    strong, milp = result["strong"], result["milp"]
    matched = strong["service"] == milp["service"] and strong["receipts"] == milp["receipts"]
    delta_cost = strong["controlled_carrier_cost_rub"] - milp["controlled_carrier_cost_rub"]
    return {
        "input": {
            "problem": asdict(problem), "vessels": [asdict(vessel) for vessel in vessels],
            "cycle_slots": [asdict(slot) for slot in slots], "hour_at_event_tick": CLOCK_H,
            "minimum_transfer_h": MIN_TRANSFER_H, "handling_positions": HANDLING_POSITIONS,
        },
        "initial_plan": problem.reference, "reserve_available": reserve,
        "milp_status": solved.status, "milp_objectives_completed": solved.completed_levels,
        "checked_strategies": result,
        "matched_service": matched,
        "controlled_carrier_cost_difference_rub": delta_cost,
        "modeled_avoidable_carrier_expense_rub": max(0, delta_cost) if matched else None,
        "regional_and_utility_expenses_rub": None,
        "receivables_effect_rub": None,
    }


def finance(tariffs):
    """Use matched expense differences once, with separate illustrative commercial inputs."""
    inputs = demo_economic_inputs()
    for case, (pilot_events, scale_events, availability) in {
        "cautious": (10, 30, .5), "base": (20, 60, .75),
    }.items():
        for phase, events, implementation, overhead in (
            ("pilot", pilot_events, 75_000, 25_000),
            ("scale", scale_events, 110_000, 70_000),
        ):
            inputs[case][phase] = {
                "period_days": 365,
                "avoidable_expense_pool_rub": tariffs[100] * events,
                "avoided_fraction": availability,
                "available_extra_capacity_t": 0, "paying_demand_t": 0, "margin_per_t_rub": 0,
                "additional_opex_rub": 0, "implementation_rub": implementation,
                "recurring_cost_rub": overhead,
            }
    sensitivity = []
    for (events, availability, tariff, system_cost) in product(
            (0, 10, 30), (0, .5, 1), sorted(tariffs), (25_000, 100_000)):
        prevented = events * availability * tariffs[tariff]
        sensitivity.append({
            "matched_events": events, "reserve_available_fraction": availability,
            "reserve_tariff_percent": tariff, "system_cost_rub": system_cost,
            "modeled_avoidable_carrier_expense_rub": prevented,
            "net_before_unproven_margin_rub": prevented - system_cost,
        })
    calculated = calculate_economics(inputs)
    pilot_net = calculated["scenarios"]["base"]["pilot"]["net_effect_rub"]
    marginal = []
    for demand, eligible, unit_margin in ((0, 8, 600), (6, 0, 600), (6, 8, 600), (6, 8, -200)):
        extra = min(demand, eligible)
        marginal.append({
            "paying_demand_t": demand, "independently_assumed_feasible_by_deadline_t": eligible,
            "additional_paid_t": extra, "unit_contribution_margin_rub": unit_margin,
            "incremental_contribution_margin_rub": extra * unit_margin,
            "illustrative_base_pilot_net_with_margin_rub": pilot_net + extra * unit_margin,
        })
    return {
        "status": "sensitivity_synthetic_only",
        "unit": "RUB per 365-day scenario",
        "historical_case_assumptions": calculate_economics(demo_economic_inputs()),
        "matched_service_demo_calculator": calculated,
        "reserve_tariff_replay_avoidable_expense_rub": tariffs,
        "event_availability_tariff_system_cost_sensitivity": sensitivity,
        "hypothetical_margin_sensitivity": marginal,
        "volume_rule": "min(paying demand, independently feasible capacity deliverable by the deadline)",
        "margin_basis": "paid volume × unit contribution after variable cost",
        "payment_events_needed": ["acceptance", "invoice", "contractual due date", "payment"],
    }


def run():
    base = experiment()
    tariffs = {100: base["modeled_avoidable_carrier_expense_rub"]}
    for price in (80, 130, 160):
        tariff_case = experiment(reserve_tariff_percent=price)
        tariffs[price] = tariff_case["modeled_avoidable_carrier_expense_rub"]
    return {
        "schema": "zavoz.stage51-fleet.v1", "provenance": "SYNTHETIC",
        "scope": "calendar verification and KPI over fixed core plans; no fleet-wide optimization or real authority",
        "model_hour_basis": "explicit synthetic event calendar; stage 4 core ticks are not vessel-hours",
        "load_factor_denominator": "sum of permitted payload on activated laden legs",
        "with_reserve": base, "without_reserve": experiment(reserve=False),
        "economics": finance(tariffs), "operationally_authorized": False,
    }


if __name__ == "__main__":
    report = run()
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                      encoding="utf-8")
    print(f"Fleet experiment written to {RESULT}")
