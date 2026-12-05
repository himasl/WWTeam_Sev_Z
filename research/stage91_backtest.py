"""Reproduce the common-cohort water comparison and explicitly synthetic ice control."""
from datetime import date, timedelta
import csv
import json
from pathlib import Path

from zavoz.forecast import Level
from zavoz.forecast_stage5 import GaugeSeries
from zavoz.forecast_stage9 import DailyWeather, GAUGES, WeatherHistory
from zavoz.forecast_stage9 import HORIZONS, _phase_backtest
from zavoz.forecast_stage91 import TEST_FROM, VALIDATE_FROM, ice_degree_days, river_season_comparison
from zavoz.stage9_data import catalogue, gauge_series


def depth_replay(path):
    targets = ("Куйгинский", "Ледяной")
    groups = {name: [] for name in targets}
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            name = row["sounding_location"]
            if name not in groups or row["depth_relation"] != "=":
                continue
            groups[name].append(Level(name, date.fromisoformat(row["bulletin_date"]),
                                      date.fromisoformat(row["published_date"]), float(row["depth_cm"]),
                                      "cm", row["source_pdf_url"]))
    result = {}
    for name, readings in groups.items():
        series = GaugeSeries(readings)
        result[name] = {"observations": len(readings), "source": str(path),
                        "horizons": {str(h): _phase_backtest(series, h, (None, None), series.days[0], series.days[-1],
                                                             depth=True, weather=None) for h in HORIZONS}}
    return result


def run(root=Path("data/yana")):
    dataset = catalogue(root)
    gauges = {}
    for station in GAUGES:
        series = gauge_series(dataset, station)
        gauges[station] = river_season_comparison(series) if series else {"status": "unavailable"}
    cut = date(2026, 9, 22)
    days = [cut - timedelta(days=offset) for offset in range(13, -1, -1)]
    weather = WeatherHistory([DailyWeather(day, day, -6 if day > cut-timedelta(days=2) else 1,
                                           0, 0, 0, "synthetic scenario") for day in days])
    return {"schema": "zavoz.stage91.archive-comparison.v1", "input_fingerprint": dataset["fingerprint"],
            "validation_from": str(VALIDATE_FROM), "test_from": str(TEST_FROM),
            "independent_holdout": False, "weather_used_for_water": False, "stations": gauges,
            "fixed_sounding_depth_replay": depth_replay(root / "stage9_1/rech22_depth_width_202609.csv"),
            "ice": {"real_status": "unavailable", "synthetic_control": ice_degree_days(
                weather, cut, 3, initial_state="open_water")}}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2, allow_nan=False))
