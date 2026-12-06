#!/usr/bin/env python3
"""Temporal validation of Ridge autoregression and HistGradientBoosting on RECH-22."""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import date, timedelta
from math import sqrt
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge

from research.extended_depth_backtest import load_depths, predict_depth

DEFAULT_DEPTHS = ROOT / "research/results_extended_season/rech22_depth_width_2026_all.csv"
OUTPUT_DIR = ROOT / "research/results_extended_season"
VALIDATION_START = date(2026, 8, 1)
TEST_START = date(2026, 9, 1)
TEST_END = date(2026, 9, 30)
HORIZONS = (1, 2, 3)
MIN_TRAIN_SAMPLES = 20
LAG_COUNT = 3


def _features(observations: dict[date, dict], issue: date, horizon: int) -> list[float] | None:
    visible = sorted(
        (day, row["depth_cm"])
        for day, row in observations.items()
        if day <= issue and row["relation"] == "="
    )
    if len(visible) < LAG_COUNT:
        return None
    recent = visible[-LAG_COUNT:][::-1]
    return [
        horizon,
        *(float(depth) for _, depth in recent),
        *((issue - day).days for day, _ in recent),
    ]


def _samples(observations: dict[date, dict], horizon: int) -> list[dict]:
    samples = []
    for target, row in sorted(observations.items()):
        if row["relation"] != "=":
            continue
        issue = target - timedelta(days=horizon)
        features = _features(observations, issue, horizon)
        if features is not None:
            samples.append({
                "issue_date": issue,
                "target_date": target,
                "features": features,
                "actual_cm": float(row["depth_cm"]),
            })
    return samples


def evaluate(series: dict[str, dict[date, dict]]) -> tuple[list[dict], list[dict]]:
    prediction_rows = []
    metric_rows = []
    for reach_id, observations in sorted(series.items()):
        for horizon in HORIZONS:
            samples = _samples(observations, horizon)
            train = [row for row in samples if row["target_date"] < VALIDATION_START]
            validation = [
                row for row in samples
                if VALIDATION_START <= row["target_date"] < TEST_START
            ]
            heldout = [
                row for row in samples
                if TEST_START <= row["target_date"] <= TEST_END
            ]
            for model_name in ("persistence", "trend", "ridge_ar", "hist_gradient_boosting"):
                if model_name in {"ridge_ar", "hist_gradient_boosting"} and len(train) < MIN_TRAIN_SAMPLES:
                    metric_rows.append({
                        "reach_id": reach_id, "horizon_days": horizon, "model": model_name,
                        "train_n": len(train), "validation_n": len(validation), "test_n": len(heldout),
                        "status": "insufficient_train_samples",
                        "validation_mae_cm": None, "validation_rmse_cm": None,
                        "test_mae_cm": None, "test_rmse_cm": None,
                        "test_bias_cm_predicted_minus_actual": None,
                    })
                    continue
                if model_name in {"persistence", "trend"}:
                    def baseline(rows: list[dict]) -> list[float]:
                        result = []
                        for sample in rows:
                            value = predict_depth(
                                list(observations.values()), sample["issue_date"],
                                sample["target_date"], model_name,
                            )
                            if value is None:
                                raise AssertionError("baseline has no visible exact observation")
                            result.append(value[0])
                        return result

                    val_predictions = baseline(validation)
                    test_predictions = baseline(heldout)
                else:
                    model = (
                        Ridge(alpha=10.0)
                        if model_name == "ridge_ar"
                        else HistGradientBoostingRegressor(
                            max_iter=100, learning_rate=0.05, max_leaf_nodes=5,
                            min_samples_leaf=8, l2_regularization=1.0, random_state=93,
                        )
                    )
                    model.fit(
                        [row["features"] for row in train],
                        [row["actual_cm"] for row in train],
                    )
                    val_predictions = model.predict([row["features"] for row in validation]) if validation else []
                    test_predictions = model.predict([row["features"] for row in heldout]) if heldout else []
                for split, rows, predictions in (
                    ("validation", validation, val_predictions),
                    ("test", heldout, test_predictions),
                ):
                    for row, prediction in zip(rows, predictions, strict=True):
                        prediction_rows.append({
                            "reach_id": reach_id,
                            "horizon_days": horizon,
                            "model": model_name,
                            "split": split,
                            "issue_date": row["issue_date"].isoformat(),
                            "target_date": row["target_date"].isoformat(),
                            "known_through": max(
                                day for day, value in observations.items()
                                if day <= row["issue_date"] and value["relation"] == "="
                            ).isoformat(),
                            "forecast_depth_cm": round(float(prediction), 3),
                            "actual_depth_cm": row["actual_cm"],
                            "error_cm_predicted_minus_actual": round(float(prediction) - row["actual_cm"], 3),
                            "provenance": "MODEL; train through prior split; exact RECH-22 target",
                        })
                def split_metrics(rows: list[dict], predictions) -> tuple[float | None, float | None, float | None]:
                    if not rows:
                        return None, None, None
                    errors = [float(prediction) - row["actual_cm"] for row, prediction in zip(rows, predictions, strict=True)]
                    return (
                        round(mean(abs(error) for error in errors), 3),
                        round(sqrt(mean(error * error for error in errors)), 3),
                        round(mean(errors), 3),
                    )

                validation_mae, validation_rmse, _ = split_metrics(validation, val_predictions)
                test_mae, test_rmse, test_bias = split_metrics(heldout, test_predictions)
                metric_rows.append({
                    "reach_id": reach_id, "horizon_days": horizon, "model": model_name,
                    "train_n": len(train), "validation_n": len(validation), "test_n": len(heldout),
                    "train_target_end": max(row["target_date"] for row in train).isoformat() if train else "",
                    "validation_target_range": (
                        f"{min(row['target_date'] for row in validation)}..{max(row['target_date'] for row in validation)}"
                        if validation else ""
                    ),
                    "test_target_range": (
                        f"{min(row['target_date'] for row in heldout)}..{max(row['target_date'] for row in heldout)}"
                        if heldout else ""
                    ),
                    "status": "evaluated" if heldout else "no_heldout_targets",
                    "validation_mae_cm": validation_mae,
                    "validation_rmse_cm": validation_rmse,
                    "test_mae_cm": test_mae,
                    "test_rmse_cm": test_rmse,
                    "test_bias_cm_predicted_minus_actual": test_bias,
                    "notes": "single 2026 season; censored >N labels excluded; no cross-season validation",
                })
    return metric_rows, prediction_rows


def _write(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        raise ValueError(f"refusing to write empty result: {path}")
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--depth-csv", type=Path, default=DEFAULT_DEPTHS)
    parser.add_argument("--out-dir", type=Path, default=OUTPUT_DIR)
    args = parser.parse_args()
    series = load_depths(args.depth_csv)
    metrics, predictions = evaluate(series)
    _write(args.out_dir / "temporal_model_metrics.csv", metrics)
    _write(args.out_dir / "temporal_model_predictions.csv", predictions)
    print(f"metrics={len(metrics)} temporal_predictions={len(predictions)}")
    for row in metrics:
        print(
            row["reach_id"], row["horizon_days"], row["model"],
            f"train={row['train_n']} validation={row['validation_n']} test={row['test_n']}",
            f"test_mae={row.get('test_mae_cm')}",
        )


if __name__ == "__main__":
    main()
