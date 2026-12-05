from dataclasses import replace

import pytest

from research.stage51_fleet import (
    CLOCK_H, HANDLING_POSITIONS, MIN_TRANSFER_H, RESERVE, SCENE, fixture, run,
)
from zavoz.domain import InfeasiblePlan, indexed
from zavoz.fleet_stage51 import verify_cycle, verify_fleet_plan, vessel_timelines


def checked(problem, plan, vessels, slots, **changes):
    options = {
        "vessels": vessels, "slots": slots, "clock": CLOCK_H,
        "minimum_transfer_h": MIN_TRANSFER_H, "handling_positions": HANDLING_POSITIONS,
    }
    return verify_fleet_plan(problem, plan, **(options | changes))


@pytest.fixture(scope="module")
def result():
    return run()


def test_matched_service_compares_existing_strong_heuristic_and_milp(result):
    experiment = result["with_reserve"]
    strong, milp = (experiment["checked_strategies"][item] for item in ("strong", "milp"))
    assert experiment["matched_service"]
    assert strong["receipts"] == milp["receipts"] == {
        "transfer": [{"hour": 16, "tonnes": 2}], "inland": [{"hour": 35, "tonnes": 12}],
    }
    assert all(row["on_time_t"] == row["delivered_t"] and not any(row["shortage_by_day_t"])
               for row in milp["service"].values())
    assert strong["plan"] == experiment["initial_plan"]
    assert milp["plan"][SCENE]["confirmed-hub"] == 2
    assert experiment["milp_status"] == "optimal"
    assert (strong["completed_voyage_cycles"], milp["completed_voyage_cycles"]) == (3, 2)
    assert (strong["empty_movements"], milp["empty_movements"]) == (3, 2)
    assert (strong["total_turnaround_vessel_hours"], milp["total_turnaround_vessel_hours"]) == (81, 53)
    assert (strong["modeled_waiting_vessel_hours"], milp["modeled_waiting_vessel_hours"]) == (7, 5)
    assert (strong["laden_leg_load_factor"], milp["laden_leg_load_factor"]) == (26/32, 1)
    assert (strong["controlled_carrier_cost_rub"], milp["controlled_carrier_cost_rub"]) == (31_500, 28_500)
    for policy in strong, milp:
        assert policy["independently_checked"] is True
        assert policy["operationally_authorized"] is False
        assert sum(policy["expenses_rub"].values()) == policy["controlled_carrier_cost_rub"]
        for cycle in policy["cycles"]:
            assert cycle["phases"][-1]["kind"] == "empty_return"
            assert cycle["loaded_draft_cm"] <= cycle["loaded_limit_cm"]
            assert cycle["empty_draft_cm"] <= cycle["empty_limit_cm"]


def test_unknown_reserve_is_absent_and_service_stays_the_same(result):
    experiment = result["without_reserve"]
    assert experiment["matched_service"]
    assert experiment["modeled_avoidable_carrier_expense_rub"] == 0
    assert all(v["controlled_carrier_cost_rub"] == 31_500
               and not any(c["vessel"] == RESERVE for c in v["cycles"])
               for v in experiment["checked_strategies"].values())


@pytest.mark.parametrize(("extension", "message"), [
    ({"empty_return": None}, "eligible empty return"),
    ({"return_target": "wrong_terminal"}, "invalid port"),
    ({"return_status": "unknown"}, "eligible empty return"),
    ({"return_limit": 40}, "draft limit"),
    ({"unload_end_h": 19}, "overlapping or reversed"),
])
def test_bad_empty_return_blocks_a_core_accepted_plan(extension, message):
    problem, vessels, slots = fixture()
    feeder, *others = slots
    return_fields = {
        key: extension[alias] for key, alias in (
            ("target", "return_target"), ("status", "return_status"), ("allowed_draft_cm", "return_limit")
        ) if alias in extension
    }
    slot_fields = {key: val for key, val in extension.items() if not key.startswith("return_")}
    broken = replace(feeder, **({"empty_return": replace(feeder.empty_return, **return_fields)} | slot_fields))
    with pytest.raises(InfeasiblePlan, match=message):
        checked(problem, problem.reference, vessels, (broken, *others))


def test_turnaround_prevents_overlapping_followup_or_teleport():
    problem, vessels, slots = fixture()
    vessel = vessels[0]
    leg = indexed(problem.legs)["feeder"]
    slot = slots[0]

    def voyage(template, vessel_leg, *, shift):
        bounced = replace(
            template.empty_return, depart_h=template.empty_return.depart_h + shift,
            arrive_h=template.empty_return.arrive_h + shift,
        )
        shifted = replace(
            template, id=vessel_leg.id, empty_return=bounced,
            load_start_h=template.load_start_h + shift, depart_h=template.depart_h + shift,
            arrive_h=template.arrive_h + shift, unload_end_h=template.unload_end_h + shift,
        )
        return verify_cycle(vessel_leg, shifted, vessel, load_t=14, capacity_t=14)

    first = voyage(slot, leg, shift=0)
    second_leg = replace(leg, id="second-feeder")
    early = voyage(slot, second_leg, shift=12)
    with pytest.raises(InfeasiblePlan, match="overlap"):
        vessel_timelines({vessel.id: vessel}, [first, early])
    on_time = voyage(slot, second_leg, shift=20)
    assert vessel_timelines({vessel.id: vessel}, [first, on_time])[vessel.id]["available_again_at_h"] == 44
    wrong_origin = on_time | {"origin": "elsewhere"}
    with pytest.raises(InfeasiblePlan, match="disconnected vessel position"):
        vessel_timelines({vessel.id: vessel}, [first, wrong_origin])


def test_lock_transfer_handling_and_receipt_cut_are_independent_requirements():
    problem, vessels, slots = fixture()
    not_booked = {SCENE: {key: val for key, val in problem.reference[SCENE].items()
                         if key != "confirmed-hub"}}
    with pytest.raises(InfeasiblePlan, match="locked booking changed"):
        checked(problem, not_booked, vessels, slots)
    with pytest.raises(InfeasiblePlan, match="cannot complete transfer"):
        checked(problem, problem.reference, vessels, slots, minimum_transfer_h=4)
    with pytest.raises(InfeasiblePlan, match="handling positions exceeded"):
        checked(problem, problem.reference, vessels, slots,
                handling_positions=HANDLING_POSITIONS | {"inland": 1})
    with pytest.raises(InfeasiblePlan, match="modeled receipt event"):
        checked(problem, problem.reference, vessels, slots, clock=CLOCK_H | {4: 15})


def test_laden_draft_can_invalidate_the_core_slot():
    problem, vessels, slots = fixture()
    vessel = vessels[0]
    replacement = replace(vessel, empty_draft_cm=100, rated_draft_cm=220)
    with pytest.raises(InfeasiblePlan, match="draft limit"):
        checked(problem, problem.reference, (replacement, *vessels[1:]), slots)


def test_finance_uses_matched_carrier_savings_once_and_preserves_original_assumptions(result):
    economy = result["economics"]
    phased = economy["matched_service_demo_calculator"]["scenarios"]
    assert phased["cautious"]["pilot"]["avoided_expenses_rub"] == 15_000
    assert phased["cautious"]["pilot"]["net_effect_rub"] == -85_000
    assert phased["base"]["scale"]["avoided_expenses_rub"] == 135_000
    assert phased["base"]["scale"]["net_effect_rub"] == -45_000
    assert economy["historical_case_assumptions"]["scenarios"]["base"]["scale"]["net_effect_rub"] == 5_000_000
    assert economy["reserve_tariff_replay_avoidable_expense_rub"] == {100: 3000, 80: 4920, 130: 120, 160: 0}
    assert [row["incremental_contribution_margin_rub"] for row in
            economy["hypothetical_margin_sensitivity"]] == [0, 0, 3600, -1200]
    zero_reserve = [row for row in economy["event_availability_tariff_system_cost_sensitivity"]
                    if row["reserve_available_fraction"] == 0]
    assert all(row["modeled_avoidable_carrier_expense_rub"] == 0 for row in zero_reserve)
    assert result["with_reserve"]["regional_and_utility_expenses_rub"] is None
    assert result["with_reserve"]["receivables_effect_rub"] is None
