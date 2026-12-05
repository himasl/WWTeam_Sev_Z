"""Build a deterministic evidence and temporal validation artefact from checked archives."""
import argparse
import json
from pathlib import Path

from zavoz.forecast_stage9 import GAUGES, HORIZONS, HYDRO_MODELS, ice_backtest, water_backtest
from zavoz.stage9_data import catalogue, gauge_series


def evaluate_archive(dataset):
    water = {}
    for station in GAUGES:
        gauge = gauge_series(dataset, station)
        water[station] = water_backtest(gauge) if gauge else {
            str(h): {"training_pairs": 0, "validation_2025": {"individual": {}},
                     "archive_2026": {"individual": {model: {"status": "unavailable", "n": 0}
                                                       for model in HYDRO_MODELS}}} for h in HORIZONS}
    return {"schema": "zavoz.stage9.backtest.v1", "data_fingerprint": dataset["fingerprint"],
            "protocol": {"training": 2024, "validation": 2025, "archive_replay": 2026,
                         "archive_is_untouched_holdout": False,
                         "reason": "2026 Rech-22 data was inspected by earlier stages",
                         "weather_features_used": False, "cutoff": dataset["cutoff"]},
            "level_coverage": dataset["level_coverage"], "water_level": water,
            "channel_depth": {"status": "unavailable", "spot_observations": len(dataset["spot_depths"])},
            "ice": {"status": "unavailable", "events": len(dataset["ice_events"]),
                    "reason": "event and reach evidence is not a complete daily labelled state series",
                    "metrics": ice_backtest(())}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--yana-dir", type=Path, default=Path("data/yana"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    dataset = catalogue(args.yana_dir)
    payload = json.dumps(evaluate_archive(dataset), ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")


if __name__ == "__main__":
    main()
