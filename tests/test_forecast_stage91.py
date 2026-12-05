from dataclasses import replace
from datetime import date, timedelta

import pytest

from research.stage91_backtest import run
from zavoz.forecast_stage9 import DailyWeather, HYDRO_MODELS, WeatherHistory
from zavoz.forecast_stage91 import ice_degree_days

DAY = timedelta(days=1)


def test_equal_real_water_cohorts_for_all_four_model_families():
    pytest.importorskip("sklearn", exc_type=ImportError)
    report = run()
    assert report["independent_holdout"] is False
    for station in ("yana-ust-kuyga", "yana-nizhneyansk"):
        for horizon in ("1", "2", "3"):
            row = report["stations"][station][horizon]
            assert row["training_pairs"] >= 40
            for split in ("validation", "archive_replay"):
                cohort = row[split]["common"]
                assert set(cohort) == set(HYDRO_MODELS)
                assert len({entry["n"] for entry in cohort.values()}) == 1
                assert all(entry["n"] > 20 and "bias" in entry and "rmse" in entry for entry in cohort.values())


def test_degree_days_require_visible_air_history_and_never_substitute_snow():
    cut = date(2026, 9, 22)
    rows = [DailyWeather(cut-i*DAY, cut-i*DAY, -6 if i<2 else 1, 0, 0, 0, "scenario")
            for i in range(14)]
    result = ice_degree_days(WeatherHistory(rows), cut, 3, initial_state="open_water")
    assert result["status"] == "scenario"
    assert result["points"][0]["scenario_state"] == "freeze_up"
    assert all(point["hazardous_ice_probability"] is None for point in result["points"])
    late = WeatherHistory([replace(rows[0], published=cut+DAY), *rows[1:]])
    assert ice_degree_days(late, cut, 1, initial_state="open_water")["status"] == "unavailable"
    snowy = WeatherHistory([replace(row, air_c=2, snowfall_cm=30) for row in rows])
    assert ice_degree_days(snowy, cut, 1, initial_state="open_water")["points"][0]["scenario_state"] == "open_water"
