import csv
import json
from datetime import date
from pathlib import Path

import pytest

from zavoz.domain import InvalidInput
from zavoz.navigation_forecast import navigation_report


YANA = Path(__file__).resolve().parents[1] / "data" / "yana"


def test_real_archive_replay_keeps_rolling_cohorts_and_public_minimum_separate():
    result = navigation_report(YANA)
    assert result["as_of"] == "2026-09-30"
    assert result["archive"]["published_rows"] == 32
    assert result["horizons_days"] == [1, 3, 5, 7]
    kuyga = result["stations"]["Усть-Куйга"]
    expected = [(15, 13, 8), (13, 11, 4), (11, 9, 0), (9, 7, 0)]
    for horizon, (all_dates, baseline_dates, common_dates) in zip((1, 3, 5, 7), expected):
        rolling = kuyga["rolling_backtest"][str(horizon)]
        assert rolling["persistence_all_dates"]["n"] == all_dates
        assert rolling["baselines"]["n"] == baseline_dates
        assert rolling["all_models"]["n"] == common_dates
        assert (rolling["all_models"]["metrics"]["ridge_ar"] is not None) == bool(common_dates)
    assert kuyga["rolling_backtest"]["1"]["all_models"]["metrics"]["ridge_ar"]["mae"] == (
        pytest.approx(2.68, abs=0.01)
    )
    official = result["public_forecast"]["stations"]
    assert official["Усть-Куйга"]["forecast_minus_daily_minimum_cm"] == 18
    assert official["Нижнеянск"]["forecast_minus_daily_minimum_cm"] == 22
    assert not result["authorizes_navigation"]
    json.dumps(result, allow_nan=False)


def test_historical_cutoff_and_stale_status():
    before_publication = navigation_report(YANA, date(2026, 9, 20))
    assert before_publication["public_forecast"] is None
    publication_day = navigation_report(YANA, date(2026, 9, 21))
    kuyga = publication_day["stations"]["Усть-Куйга"]
    official = publication_day["public_forecast"]["stations"]["Усть-Куйга"]
    assert official["observed_days"] == 1
    assert official["forecast_minimum_cm"] == 430
    assert official["forecast_minus_daily_minimum_cm"] is None
    assert kuyga["latest_level_cm"] == 463
    assert kuyga["point_forecasts"]["3"]["target"] == "2026-09-24"
    assert kuyga["point_forecasts"]["3"]["forecasts"]["persistence"] == 463
    assert all(
        row["target"] <= "2026-09-21"
        for horizon in kuyga["rolling_backtest"].values()
        for row in horizon["predictions"]
    )

    stale = navigation_report(YANA, date(2026, 12, 4))
    kuyga = stale["stations"]["Усть-Куйга"]
    assert stale["status"] == "stale_latest_observation"
    assert kuyga["last_observed"] == "2026-09-30"
    assert not kuyga["point_forecasts"]["1"]["forecasts"]
    assert all(result["status"].startswith("insufficient") for result in (
        kuyga["prediction_interval"], stale["ice"]["freeze_up"], stale["ice"]["breakup"],
        stale["passage_window"], stale["eta"], stale["delivery_risk"],
    ))


def test_publication_date_controls_scoring_and_forecast(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    with (raw / "hydro_archive.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["station", "observation_date", "published_date", "level_raw",
                         "unit", "source_url"])
        writer.writerows([
            ["Усть-Куйга", "2026-09-19", "2026-09-19", 481, "cm", "test"],
            ["Усть-Куйга", "2026-09-20", "2026-09-22", 470, "cm", "test"],
            ["Усть-Куйга", "2026-09-21", "2026-09-21", 463, "cm", "test"],
        ])
    before = navigation_report(tmp_path, date(2026, 9, 21))["stations"]["Усть-Куйга"]
    after = navigation_report(tmp_path, date(2026, 9, 22))["stations"]["Усть-Куйга"]
    assert before["rolling_backtest"]["1"]["persistence_all_dates"] is None
    assert "local_drift" not in before["point_forecasts"]["1"]["forecasts"]
    assert after["rolling_backtest"]["1"]["persistence_all_dates"]["n"] == 1
    assert after["rolling_backtest"]["1"]["predictions"][0]["target"] == "2026-09-20"
    assert after["point_forecasts"]["1"]["status"] == "stale_latest_observation"


def test_missing_archive_is_insufficient_and_invalid_unit_is_rejected(tmp_path):
    result = navigation_report(tmp_path)
    assert result["status"] == "insufficient_data"
    assert result["as_of"] is None
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "hydro_archive.csv").write_text(
        "station,observation_date,published_date,level_raw,unit,source_url\n"
        "Усть-Куйга,2026-09-21,2026-09-21,4.63,m,test\n",
        encoding="utf-8",
    )
    with pytest.raises(InvalidInput, match="centimetres"):
        navigation_report(tmp_path)
