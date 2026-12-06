#!/usr/bin/env python3
"""Leakage-checked walk-forward depth forecast evaluation for 2026 RECH-22."""

from __future__ import annotations

import argparse
import csv
from datetime import date, timedelta
from math import sqrt
from pathlib import Path
from statistics import mean, quantiles


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DEPTHS = ROOT / "research/results_extended_season/rech22_depth_width_2026_all.csv"
OUTPUT_DIR = ROOT / "research/results_extended_season"
HORIZONS = (1, 2, 3)
METHODS = ("persistence", "trend")
SENSITIVITY_MARGINS_CM = (0, 5, 10, 15, 20)
MIN_CALIBRATION_ERRORS = 10


def load_depths(path: Path) -> dict[str, dict[date, dict]]:
    result: dict[str, dict[date, dict]] = {}
    with path.open(newline="", encoding="utf-8") as file:
        for row in csv.DictReader(file):
            if row["extraction_status"] != "parsed":
                continue
            day = date.fromisoformat(row["bulletin_date"])
            published = date.fromisoformat(row["published_date"])
            if published != day or not row["source_pdf_sha256"]:
                raise ValueError(f"{day}: invalid publication date or missing source hash")
            reach = row["reach_id"]
            if day in result.setdefault(reach, {}):
                raise ValueError(f"{day}: duplicate parsed depth for {reach}")
            result[reach][day] = {
                "date": day,
                "published": published,
                "depth_cm": float(row["depth_cm"]),
                "relation": row["depth_relation"],
                "source_pdf_sha256": row["source_pdf_sha256"],
                "reach": row["reach"],
            }
    return result


def predict_depth(
    rows: list[dict], issue: date, target: date, method: str,
) -> tuple[float, bool, date] | None:
    if method not in METHODS:
        raise ValueError(f"unknown forecast method: {method}")
    visible = sorted(
        (row for row in rows if row["published"] <= issue and row["date"] <= issue
         and row["relation"] == "="),
        key=lambda row: row["date"],
    )
    if not visible:
        return None
    latest = visible[-1]
    if method == "persistence" or len(visible) < 3:
        return latest["depth_cm"], method == "trend" and len(visible) < 3, latest["date"]
    sample = visible[-3:]
    first, last = sample[0], sample[-1]
    elapsed = (last["date"] - first["date"]).days
    if elapsed <= 0:
        raise ValueError("trend sample must contain increasing dates")
    daily_slope = (last["depth_cm"] - first["depth_cm"]) / elapsed
    lead = (target - issue).days
    return max(0.0, last["depth_cm"] + daily_slope * lead), False, latest["date"]


def _p90_positive_error(errors: list[float]) -> float | None:
    if len(errors) < MIN_CALIBRATION_ERRORS:
        return None
    return max(0.0, quantiles(errors, n=10, method="inclusive")[8])


def evaluate(series: dict[str, dict[date, dict]]) -> tuple[list[dict], list[dict], list[dict]]:
    forecast_rows = []
    censored_targets: dict[tuple[str, int, str], int] = {}
    for reach_id, observations in sorted(series.items()):
        days = sorted(observations)
        all_rows = list(observations.values())
        for issue in days:
            for horizon in HORIZONS:
                target = issue + timedelta(days=horizon)
                actual = observations.get(target)
                if actual is None:
                    continue
                if actual["relation"] != "=":
                    for method in METHODS:
                        key = (reach_id, horizon, method)
                        censored_targets[key] = censored_targets.get(key, 0) + 1
                    continue
                for method in METHODS:
                    prediction = predict_depth(all_rows, issue, target, method)
                    if prediction is None:
                        continue
                    point, fallback, known_through = prediction
                    residual = point - actual["depth_cm"]
                    earlier = [
                        row["error_cm_predicted_minus_actual"] for row in forecast_rows
                        if row["reach_id"] == reach_id
                        and row["method"] == method
                        and row["horizon_days"] == horizon
                        and date.fromisoformat(row["target_date"]) < issue
                    ]
                    margin = _p90_positive_error(earlier)
                    forecast_rows.append({
                        "reach_id": reach_id,
                        "reach": actual["reach"],
                        "issue_date": issue.isoformat(),
                        "known_through": known_through.isoformat(),
                        "target_date": target.isoformat(),
                        "horizon_days": horizon,
                        "method": method,
                        "forecast_depth_cm": round(point, 3),
                        "actual_depth_threshold_cm": actual["depth_cm"],
                        "actual_depth_relation": actual["relation"],
                        "error_cm_predicted_minus_actual": round(residual, 3),
                        "trend_fallback": fallback,
                        "margin_p90_cm": "" if margin is None else round(margin, 3),
                        "margin_sample_n": len(earlier),
                        "lower_depth_p90_cm": "" if margin is None else round(point - margin, 3),
                        "source_pdf_sha256": actual["source_pdf_sha256"],
                    })

    metrics = []
    calibration = []
    groups: dict[tuple[str, int, str], list[dict]] = {}
    for row in forecast_rows:
        groups.setdefault((row["reach_id"], row["horizon_days"], row["method"]), []).append(row)
    for (reach_id, horizon, method), rows in sorted(groups.items()):
        errors = [row["error_cm_predicted_minus_actual"] for row in rows]
        overestimates = [max(0.0, error) for error in errors]
        metrics.append({
            "reach_id": reach_id,
            "horizon_days": horizon,
            "method": method,
            "n": len(errors),
            "censored_target_rows_excluded": censored_targets.get(
                (reach_id, horizon, method), 0,
            ),
            "mae_cm": round(mean(abs(error) for error in errors), 3),
            "rmse_cm": round(sqrt(mean(error * error for error in errors)), 3),
            "bias_cm_predicted_minus_actual": round(mean(errors), 3),
            "overprediction_q90_cm_descriptive": (
                round(max(0.0, quantiles(overestimates, n=10, method="inclusive")[8]), 3)
                if len(errors) >= 10 else ""
            ),
            "actual_thresholds_include_greater_than_rows": any(
                row["actual_depth_relation"] == ">" for row in rows
            ),
            "validation_scope": "single 2026 bulletin season; retrospective pseudo-walk-forward",
        })
        for margin in SENSITIVITY_MARGINS_CM:
            covered = sum(error <= margin for error in errors)
            calibration.append({
                "reach_id": reach_id,
                "horizon_days": horizon,
                "method": method,
                "scenario_margin_cm": margin,
                "n": len(errors),
                "lower_bound_coverage_pct": round(100 * covered / len(errors), 2),
                "interpretation": "scenario sensitivity; not an operationally calibrated margin",
            })
    return forecast_rows, metrics, calibration


def _write_rows(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--depth-csv", type=Path, default=DEFAULT_DEPTHS)
    parser.add_argument("--forecasts", type=Path, default=OUTPUT_DIR / "depth_walkforward_forecasts.csv")
    parser.add_argument("--metrics", type=Path, default=OUTPUT_DIR / "depth_forecast_metrics.csv")
    parser.add_argument("--sensitivity", type=Path, default=OUTPUT_DIR / "depth_margin_sensitivity.csv")
    args = parser.parse_args()
    series = load_depths(args.depth_csv)
    rows, metrics, sensitivity = evaluate(series)
    _write_rows(args.forecasts, rows)
    _write_rows(args.metrics, metrics)
    _write_rows(args.sensitivity, sensitivity)
    print(f"walk-forward forecasts={len(rows)} metrics={len(metrics)} sensitivity_rows={len(sensitivity)}")


if __name__ == "__main__":
    main()
