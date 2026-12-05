import json

import pytest

from zavoz.domain import InvalidInput
from zavoz.economics_stage9 import pilot_economics


def test_base_pilot_reconciles_costs_and_break_even():
    phase = pilot_economics()["scenarios"]["base"]["pilot_90d"]
    assert phase["period_days"] == phase["active_days"] == 90
    assert phase["modeled_avoided_cost_rub"] == 165_000
    assert phase["expected_avoided_cost_rub"] == 123_750
    assert phase["implementation_cost_rub"] == 180_000
    assert phase["operating_cost_rub"] == 106_000
    assert phase["alternative_transport_cost_rub"] == 62_000
    assert phase["incremental_cost_rub"] == 348_000
    assert phase["shadow_program_budget_rub"] == 286_000
    assert phase["expected_net_effect_rub"] == -224_250
    assert phase["roi"] == pytest.approx(-224_250 / 348_000)
    assert phase["break_even"]["required_realization"] == pytest.approx(348_000 / 165_000)
    assert phase["payback_days"] is None


def test_annual_budget_and_season_remain_distinct_from_pilot():
    result = pilot_economics()
    assert result["schema"] == "zavoz.stage9.economics.v1"
    assert set(result["scenarios"]) == {"cautious", "base", "optimistic"}
    base = result["scenarios"]["base"]
    year = base["year_12m"]
    assert (year["period_days"], year["active_days"], year["season_start_day"]) == (365, 150, 61)
    assert year["modeled_avoided_cost_rub"] == pytest.approx(165_000 * 150 / 90)
    assert year["implementation_cost_rub"] == 252_000
    assert year["operating_cost_rub"] == 262_000
    assert base["pilot_90d"] != year
    assert result["observed_effect"]["net_effect_rub"] is None
    assert year["shadow_program_budget_rub"] is None
    assert all(
        line["evidence"]["status"] == "ASSUMPTION"
        for case in result["scenarios"].values() for phase in case.values()
        for line in phase["line_items"]
    )
    json.dumps(result, allow_nan=False)


def test_realization_does_not_reduce_expenses_and_shorter_season_does_not_reduce_fixed_costs():
    normal = pilot_economics()["scenarios"]["base"]["year_12m"]
    no_effect = pilot_economics(realization=0)["scenarios"]["base"]["year_12m"]
    short = pilot_economics(annual_active_days=90)["scenarios"]["base"]["year_12m"]
    assert no_effect["incremental_cost_rub"] == normal["incremental_cost_rub"]
    assert no_effect["expected_net_effect_rub"] == -normal["incremental_cost_rub"]
    assert short["operating_cost_rub"] == normal["operating_cost_rub"]
    assert short["modeled_avoided_cost_rub"] < normal["modeled_avoided_cost_rub"]


def test_conditional_payback_uses_calendar_and_reconciles_cash_flow():
    year = pilot_economics()["scenarios"]["optimistic"]["year_12m"]
    assert year["expected_net_effect_rub"] > 0
    day = year["payback_days"]
    assert year["season_start_day"] < day <= year["season_start_day"] + year["active_days"]
    active_before_payback = day - year["season_start_day"] + 1
    flow = ((year["expected_avoided_cost_rub"] - year["alternative_transport_cost_rub"])
            / year["active_days"] * active_before_payback)
    expenses = year["implementation_cost_rub"] + year["operating_cost_rub"] / year["period_days"] * day
    assert flow == pytest.approx(expenses)


@pytest.mark.parametrize("overrides", [
    {"realization": True}, {"realization": float("nan")}, {"realization": -0.1},
    {"realization": 1.1}, {"annual_active_days": 306}, {"annual_active_days": 0},
    {"annual_active_days": 90.5},
])
def test_invalid_calculator_parameters_are_rejected(overrides):
    with pytest.raises(InvalidInput):
        pilot_economics(**overrides)
