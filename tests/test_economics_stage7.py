from copy import deepcopy
from dataclasses import asdict, replace
import json
from pathlib import Path

import pytest

from zavoz.business import calculate_economics, calculate_kpis, demo_economic_inputs
from zavoz.domain import InvalidInput, Leg, Lot, Problem, Route, Scenario, Site
from zavoz.economics_stage7 import (
    calculate_economics_v2, calculate_phase, compare_verified_plans, demo_inputs,
    demo_report, evidence, line_item, warning_policy_economics,
)
from zavoz.simulation import evaluate


def pilot():
    return demo_inputs(demo_economic_inputs(), organization_id="lorp")["base"]["pilot"]


def test_manual_cost_signs_break_even_and_legacy_preservation():
    old = demo_economic_inputs()
    inputs = deepcopy(old)
    report = demo_report(old, organization_id="lorp")
    phase = report["scenarios"]["base"]["pilot"]
    # Independent arithmetic: (60−30) × 2000 + (2−1) × 100000 −
    # 40000 − (10+2+3) × 12000 − (3×10000+4×10000+2×18000).
    manual_programme = 15 * 12_000 + 30_000 + 40_000 + 36_000
    assert manual_programme == 286_000
    assert phase["breakdown"] == {
        "avoided_incremental_carrier_cost_rub": 160_000, "avoided_contract_losses_rub": None,
        "incremental_contribution_margin_rub": 0, "incremental_transport_cost_rub": 40_000,
        "implementation_cost_rub": 180_000, "recurring_cost_rub": 106_000, "other_incremental_cost_rub": 0,
    }
    assert phase["net_effect_rub"] == 160_000 - 40_000 - manual_programme == -166_000
    assert phase["break_even"]["required_avoided_expenses_rub"] == 326_000
    assert phase["break_even"]["required_avoided_fraction"] == pytest.approx(326 / 320)
    assert phase["break_even"]["achievable_from_pool"] is False
    assert phase["break_even"]["events"]["minimum_qualifying_events"] == 4
    assert 3 * 90_000 < manual_programme <= 4 * 90_000
    assert phase["payback_days"] is None and phase["roi"] is None
    assert report["period_days"] == 90
    assert report["legacy_reference"] == calculate_economics(inputs)
    assert report["legacy_reference"]["scenarios"]["base"]["pilot"]["net_effect_rub"] == -600_000
    assert old == inputs
    economics_points = report["sensitivity"]
    assert any(p["dimension"] == "waiting_rate" and p["region"] == "zero" for p in economics_points)
    budget_points = [p for p in economics_points if p["dimension"] == "available_programme_budget"]
    assert next(p for p in budget_points if p["parameter_value"] == 325_000)["effect_rub"] is None
    assert next(p for p in budget_points if p["parameter_value"] == 326_000)["effect_rub"] == -166_000


@pytest.mark.parametrize(("field", "value"), [
    ("rate_rub", float("nan")), ("rate_rub", float("inf")), ("rate_rub", -1),
    ("before_quantity", True), ("after_quantity", -1), ("applicability", 1.01),
])
def test_bad_quantities_and_rates_rejected(field, value):
    phase = pilot()
    phase["line_items"][0][field] = value
    with pytest.raises(InvalidInput, match=field):
        calculate_phase(phase)


def test_missing_evidence_and_duplicate_included_cost_rejected():
    phase = pilot()
    phase["line_items"][0]["evidence"]["source"] = ""
    with pytest.raises(InvalidInput, match="source"):
        calculate_phase(phase)
    phase = pilot()
    # Reserve tariff already covers the waiting line's underlying charge.
    phase["line_items"][2]["cost_basis"] += phase["line_items"][0]["cost_basis"]
    with pytest.raises(InvalidInput, match="duplicate cost basis"):
        calculate_phase(phase)


def test_different_period_break_even_without_denominators_and_negative_event():
    inputs = demo_inputs(demo_economic_inputs(), organization_id="lorp")
    phase = inputs["base"]["before"]
    for row in phase["line_items"]:
        row["before_quantity"] = row["after_quantity"] = 0
    phase["event_sensitivity"] = {
        "net_per_qualifying_event_rub": -100,
        "evidence": evidence(90, "RUB/event", "Synthetic negative event margin."),
    }
    result = calculate_phase(phase)
    assert result["net_effect_rub"] == 0
    assert result["break_even"]["required_avoided_fraction"] is None
    assert result["break_even"]["events"]["minimum_qualifying_events"] is None
    phase["period_days"] = 91
    for row in phase["line_items"]:
        row["evidence"]["period_days"] = 91
    phase["contribution_margin"]["evidence"]["period_days"] = 91
    phase["event_sensitivity"]["evidence"]["period_days"] = 91
    with pytest.raises(InvalidInput, match="comparable periods"):
        calculate_economics_v2(inputs, organization_id="lorp")


def test_margin_requires_verified_paid_demand_and_preserves_negative_sign():
    phase = pilot()
    margin = phase["contribution_margin"]
    margin.update(status="ASSUMPTION", capacity_t=8, paying_demand_t=3, unit_margin_rub=-100,
                  evidence=evidence(90, "RUB/t", "Synthetic negative contribution."))
    assumed = calculate_phase(phase)
    assert assumed["net_effect_rub"] == -166_000
    assert assumed["conditional_net_effect_rub"] == -166_300
    margin.update(status="VERIFIED")
    with pytest.raises(InvalidInput, match="schedule_reference"):
        calculate_phase(phase)
    margin.update(schedule_reference="checked-extra-plan", demand_reference="synthetic-control-contract",
                  evidence=evidence(90, "RUB/t", "Checked fixture extra demand and separated unit cost.",
                                    status="MODEL_CALCULATED"))
    checked = calculate_phase(phase)
    assert checked["net_effect_rub"] == -166_300
    assert checked["contribution_margin"]["additional_paid_t"] == 3
    assert checked["conditional_net_effect_rub"] is None


def test_contract_cap_and_applicability_used_once():
    phase = pilot()
    contract = line_item("synthetic-sale-penalty", "Условная неустойка", "contract", 4, 1, 200,
                         evidence(90, "день просрочки", "Only the example penalty clause applies, probability 25%."),
                         applicability=.25, cap_rub=500)
    phase["line_items"].append(contract)
    result = calculate_phase(phase)
    assert result["breakdown"]["avoided_contract_losses_rub"] == (500 - 200) * .25
    assert result["net_effect_rub"] == -166_000 + 75
    contract["cap_rub"] = None
    with pytest.raises(InvalidInput, match="contractual cap"):
        calculate_phase(phase)


def test_profile_b_keeps_30_day_v1_assumption_separate_from_main_margin():
    data = json.loads((Path(__file__).parents[1] / "data/demo_river_b/profile.json").read_text())
    output = demo_report(data["economics"], organization_id="demo_river_b")
    phase = output["scenarios"]["base"]["pilot"]
    assert output["period_days"] == 30
    assert phase["conditional_net_effect_rub"] == -800
    assert phase["net_effect_rub"] == -1500
    assert phase["contribution_margin"]["conditional_margin_rub"] == 700
    assert all(row["evidence"]["scope"] == "demo_river_b" for row in phase["line_items"])
    assert all(row["evidence"]["scope"] == "demo_river_b" for row in output["sensitivity"])
    assert {row["dimension"] for row in output["sensitivity"]} == {
        "avoided_pool_fraction", "paid_margin_per_t", "available_programme_budget",
    }


def _problem():
    return Problem(
        "manual-stage-7", 2, (Site("settlement", 0, (0, 12), 30),),
        (Lot("fuel", "port", 12, sunk=2000),),
        (Leg("first", "port", "settlement", 3, 5, 12, 1000, fixed_cost=4000),
         Leg("second", "port", "settlement", 3, 5, 12, 1000, fixed_cost=4000)),
        (Route("first", "fuel", ("first",), 3), Route("second", "fuel", ("second",), 3)),
        (Scenario("steady", 1, "steady"),), budget=20_000, guard_reference=False,
    )


def _verified(problem, alternative_id, quantity):
    policy = {"steady": quantity}
    evaluated = evaluate(problem, policy)
    return {
        "id": alternative_id, "status": "verified",
        "kpis": calculate_kpis(problem, evaluated), "plan": policy,
        "independent": {
            "evaluation": asdict(evaluated), "physically_feasible": True,
            "deployment_contract_checked": True,
        },
    }


def test_run_costs_match_independent_mass_fixed_cost_and_sunk():
    p = _problem()
    before = _verified(p, "fixed", {"first": 6, "second": 6})
    after = _verified(p, "milp", {"first": 12})
    result = compare_verified_plans(p, before, after, snapshot_id="test-snapshot", run_id="test-run")
    assert result["comparison_mode"] == "matched_service_cost_comparison"
    assert result["baseline"]["variable_transport_cost_rub"] == result["alternative"]["variable_transport_cost_rub"] == 12_000
    assert result["baseline"]["activated_leg_fixed_cost_rub"] == 8_000
    assert result["alternative"]["activated_leg_fixed_cost_rub"] == 4_000
    assert result["break_even"]["modeled_transport_cost_reduction_rub"] == 4_000
    assert result["break_even"]["cost_per_prevented_shortage_t_rub"] is None
    assert result["baseline"]["sunk_cost_rub"] == result["alternative"]["sunk_cost_rub"] == 2000
    assert result["scenarios"]["steady"]["alternative"]["unused_controllable_budget_rub"] == 4000

    rejected = deepcopy(after)
    rejected["status"] = "rejected"
    with pytest.raises(InvalidInput, match="verified plan"):
        compare_verified_plans(p, before, rejected, snapshot_id="test", run_id="test")
    with pytest.raises(InvalidInput, match="immutable problem"):
        compare_verified_plans(replace(p, budget=20_001), before, after, snapshot_id="test", run_id="test")
    after["independent"]["evaluation"]["branches"]["steady"]["cost"] += 1
    with pytest.raises(InvalidInput, match="reconciliation"):
        compare_verified_plans(p, before, after, snapshot_id="test", run_id="test")


def test_paid_reliability_not_transport_savings():
    p = _problem()
    before = _verified(p, "fixed", {})
    after = _verified(p, "milp", {"first": 12})
    result = compare_verified_plans(p, before, after, snapshot_id="test", run_id="test")
    assert result["comparison_mode"] == "planned_reliability_tradeoff"
    assert result["break_even"]["modeled_transport_cost_reduction_rub"] is None
    assert result["break_even"]["prevented_shortage_t"] == 12
    assert result["break_even"]["cost_per_prevented_shortage_t_rub"] == pytest.approx(16_000 / 12)


def test_warning_policy_uses_one_event_tree_and_feasibility():
    inputs = dict(detection=.8, false_alarm=.2, wait_clear=204_000, wait_stress=492_000,
                  early_clear=316_000, early_stress=316_000)
    out = warning_policy_economics(stressed_weight=.25, **inputs)
    # P(clear, alert)=.75*.2, P(stress, alert)=.25*.8; misses take wait cost.
    assert out["false_alert_joint_weight"] == pytest.approx(.15)
    assert out["missed_alert_joint_weight"] == pytest.approx(.05)
    assert out["wait_expected_cost_rub"] == 276_000
    assert out["alert_policy_delta_rub"] == pytest.approx(.15 * 112_000 - .2 * 176_000)
    threshold = out["break_even_stressed_weight"]
    assert warning_policy_economics(stressed_weight=threshold, **inputs)["alert_policy_delta_rub"] == pytest.approx(0, abs=1e-8)
    unavailable = warning_policy_economics(stressed_weight=.25, can_act=False, **inputs)
    assert unavailable["status"] == "infeasible_action" and unavailable["alert_policy_expected_cost_rub"] is None
    no_alert = warning_policy_economics(stressed_weight=0, **(inputs | {"false_alarm": 0}))
    assert no_alert["stress_given_alert"] is None
    with pytest.raises(InvalidInput, match="stressed_weight"):
        warning_policy_economics(stressed_weight=1.5, **inputs)
