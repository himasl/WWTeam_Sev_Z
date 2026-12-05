from dataclasses import replace

import pytest

from zavoz.business import (
    calculate_economics, calculate_kpis, compare_kpis, demo_economic_inputs,
    reliability_tradeoff, run_experiments,
)
from zavoz.domain import Condition, InvalidInput, Leg, Lot, Problem, Route, Scenario, Site
from zavoz.simulation import evaluate


def test_kpis_use_delayed_slots_and_do_not_double_count_transshipment():
    problem = Problem(
        "kpi-test", 3, (Site("site", 0, (0, 0, 10), 30, due_day=2),),
        (Lot("fuel", "port", 10),),
        (
            Leg("river", "port", "hub", 3, 5, 20, 100, vehicle="barge"),
            Leg("truck", "hub", "site", 7, 9, 15, 50, vehicle="truck", mode="road"),
        ),
        (Route("via", "fuel", ("river", "truck"), 3),),
        (Scenario("normal", .25, "normal"),
         Scenario("delay", .75, "delay", {"river": Condition(delay=1, capacity=10)})),
    )
    result = evaluate(problem, {"normal": {"via": 10}, "delay": {"via": 10}})
    kpis = calculate_kpis(problem, result, leg_distances_km={"river": 20, "truck": 5})
    expected = kpis["expected"]
    assert expected["delivered_t"]["value"] == 10
    assert expected["river_leg_cargo_t"]["value"] == 10
    assert expected["fleet_load_factor"]["value"] == pytest.approx(10 / 12.5)
    assert expected["river_movement_ticks"]["value"] == pytest.approx(2.75)
    assert expected["cost_per_delivered_t_rub"]["value"] == 150
    assert expected["tonne_km"]["value"] == 250
    assert expected["cost_per_tonne_km_rub"]["value"] == 6
    assert expected["on_time_delivery_share"]["value"] == 0
    assert expected["downtime_ticks"]["status"] == "unsupported"
    assert expected["timely_payment_share"]["value"] is None
    assert kpis["scenarios"]["delay"]["vessels"]["barge"]["legs"] == ["river"]
    incomplete = calculate_kpis(problem, result, leg_distances_km={"river": 20})
    assert incomplete["expected"]["tonne_km"]["value"] is None
    assert incomplete["expected"]["tonne_km"]["status"] == "unavailable"
    with pytest.raises(InvalidInput, match="scenario"):
        calculate_kpis(replace(problem, scenarios=(Scenario("other", 1, "other"),)), result)


def test_economic_calculator_caps_paid_volume_and_reports_break_even():
    scenarios = demo_economic_inputs()
    scenarios["cautious"]["pilot"]["available_extra_capacity_t"] = 20
    scenarios["cautious"]["pilot"]["paying_demand_t"] = 7
    scenarios["cautious"]["pilot"]["margin_per_t_rub"] = 200
    scenarios["base"]["pilot"]["available_extra_capacity_t"] = 25
    output = calculate_economics(scenarios)["scenarios"]
    assert output["cautious"]["before"]["net_effect_rub"] == 0
    assert output["cautious"]["pilot"]["additional_paid_volume_t"] == 7
    assert output["cautious"]["pilot"]["additional_contribution_margin_rub"] == 1400
    assert output["cautious"]["pilot"]["net_effect_rub"] == -4_098_600
    assert output["base"]["pilot"]["additional_contribution_margin_rub"] == 0
    assert output["base"]["scale"]["net_effect_rub"] == 5_000_000
    assert output["base"]["scale"]["break_even_avoided_fraction"] == pytest.approx(25 / 120)
    assert output["base"]["scale"]["net_effect_at_avoided_fraction_plus_5pp_rub"] == 11_000_000
    scenarios["base"]["pilot"]["avoided_fraction"] = float("nan")
    with pytest.raises(InvalidInput, match="avoided_fraction"):
        calculate_economics(scenarios)


def test_simulated_comparisons_and_reliability_tradeoff():
    report = run_experiments()
    assert report["consolidation"]["delta"]["delivered_t"] == 0
    assert report["consolidation"]["delta"]["shortage_t"] == 0
    assert report["consolidation"]["delta"]["transport_cost_rub"] < 0
    assert report["consolidation"]["delta"]["fleet_load_factor"] > 0
    assert report["consolidation"]["delta"]["loaded_river_legs"] < 0
    assert report["consolidation"]["released_movement_vessel_ticks"]["value"] > 0
    assert report["reserve"]["delta"]["shortage_t"] < 0
    assert report["reserve"]["delta"]["transport_cost_rub"] > 0
    assert report["reserve"]["released_movement_vessel_ticks"]["value"] is None
    tradeoff = reliability_tradeoff(316_000, 192_000, 0, 6)
    assert tradeoff["additional_cost_rub"] == 124_000
    assert tradeoff["break_even_prevented_loss_rub"] == 124_000
    assert tradeoff["cost_per_prevented_shortage_t_rub"] == pytest.approx(20_666.66667)
    assert reliability_tradeoff(10, 5, 2, 2)["cost_per_prevented_shortage_t_rub"] is None


def test_zero_denominators_are_explicit_and_comparisons_require_same_snapshot():
    problem = Problem("empty", 1, (Site("site", 0, (0,), 1),), (), (), (),
                      (Scenario("regular", 1, "regular"),))
    result = evaluate(problem, {})
    original = calculate_kpis(problem, result)
    assert original["expected"]["delivered_t"]["value"] == 0
    assert original["expected"]["fleet_load_factor"]["status"] == "unavailable"
    assert original["expected"]["cost_per_delivered_t_rub"]["value"] is None
    with pytest.raises(InvalidInput, match="snapshot"):
        compare_kpis(original, calculate_kpis(replace(problem, version="new"), result))


def test_kpis_reject_different_inputs_with_same_human_version():
    problem = Problem("empty", 1, (Site("site", 0, (0,), 1),), (), (), (),
                      (Scenario("regular", 1, "regular"),))
    different = replace(problem, budget=10)
    one = evaluate(problem,{})
    two = evaluate(different,{})
    with pytest.raises(InvalidInput,match="snapshot"):
        calculate_kpis(different,one)
    with pytest.raises(InvalidInput,match="snapshot"):
        compare_kpis(calculate_kpis(problem,one),calculate_kpis(different,two))
