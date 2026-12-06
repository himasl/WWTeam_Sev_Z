from datetime import date
from pathlib import Path

import pytest

from zavoz.domain import InvalidInput
from zavoz.stage93_corridor import REACHES, conservative_forecast_depth, demo_max_load, load_series
from zavoz.stage93_replay import historical_uncertainty_margin, rolling_depth_replay

DATA = Path(__file__).resolve().parents[1] / "data/yana/stage9_1/rech22_depth_width_202609.csv"


def test_uncertainty_margin_is_separate_from_under_keel_clearance():
    assert demo_max_load(160) == 33
    lower_depth = conservative_forecast_depth(160, 5)
    assert lower_depth == 155
    assert demo_max_load(lower_depth) == 30
    assert demo_max_load(160, clearance_cm=15) == 30
    assert demo_max_load(160) == 33


@pytest.mark.parametrize("depth,margin", [(-1, 0), (100, -1), (float("inf"), 0), (100, float("nan"))])
def test_uncertainty_adjustment_rejects_invalid_values(depth, margin):
    with pytest.raises(InvalidInput):
        conservative_forecast_depth(depth, margin)


def test_rolling_replay_adds_opt_in_robust_capacity_without_changing_default():
    baseline = rolling_depth_replay(DATA, date(2026, 9, 22), "demo-main")
    robust = rolling_depth_replay(
        DATA, date(2026, 9, 22), "demo-main", uncertainty_margin_cm=10,
    )

    trend = next(row for row in baseline["forecasts"]
                 if row["method"] == "trend" and row["horizon_days"] == 1)
    robust_trend = next(row for row in robust["forecasts"]
                        if row["method"] == "trend" and row["horizon_days"] == 1)
    assert trend["depth_cm"] == 160
    assert trend["allowed_load_t"] == 33
    assert "robust_capacity" not in trend
    assert robust_trend["allowed_load_t"] == 33
    assert robust_trend["robust_capacity"] == {
        "uncertainty_margin_cm": 10,
        "lower_depth_cm": 150,
        "allowed_load_t": 26,
        "under_keel_clearance_cm": 10,
        "type": "сценарное снижение прогноза; запас под килем учитывается отдельно",
    }


def test_historical_margin_uses_only_errors_matured_at_the_decision_cut():
    series, _, _ = load_series(DATA)
    dates = sorted(set.intersection(*(set(series[reach]) for reach in REACHES)))
    corridor = [(day, min(series[reach][day][0] for reach in REACHES)) for day in dates]
    cut = date(2026, 9, 22)
    margin = historical_uncertainty_margin(corridor, cut, "trend", 1)
    changed_future = [(day, depth + 1000 if day > cut else depth) for day, depth in corridor]
    changed = historical_uncertainty_margin(changed_future, cut, "trend", 1)

    assert margin == changed
    assert margin["sample_count"] > 0
    assert margin["sample_through"] <= cut.isoformat()


def test_historical_margin_uses_scenario_assumption_without_matured_errors():
    series, _, _ = load_series(DATA)
    dates = sorted(set.intersection(*(set(series[reach]) for reach in REACHES)))
    corridor = [(day, min(series[reach][day][0] for reach in REACHES)) for day in dates]

    margin = historical_uncertainty_margin(
        corridor, date(2026, 9, 15), "trend", 3, fallback_cm=10,
    )

    assert margin == {
        "uncertainty_margin_cm": 10,
        "sample_count": 0,
        "sample_through": None,
        "basis": "scenario assumption",
    }
