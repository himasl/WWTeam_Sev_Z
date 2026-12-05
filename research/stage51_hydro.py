"""Frozen temporal protocol for historical gauge experiments and offline products."""

import argparse
from bisect import bisect_right
from datetime import date
import json
from math import cos, sin, tau
from pathlib import Path
from statistics import median, mean
from time import perf_counter

import numpy as np

from research.forecast_stage5 import eda, plot_eda, write
from research.stage51_gmvo import audit_cache
from research.stage5_sources import gmvo_series
from zavoz.forecast import DAY
from zavoz.forecast_products import HARDENED_ARTIFACT, HARDENED_LEVELS, ForecastProducts, station_series
from zavoz.forecast_stage5 import HORIZONS, fit_ridge, predict, comparison, train
from zavoz.navigation_forecast import published_forecast

ROOT = Path("data/yana")
RESULTS = Path("research/results_stage5_1")
MODELS = ("persistence", "local_drift", "ridge_ar", "expanding_ridge", "ridge_calendar",
          "seasonal_median", "hist_gradient_boosting")
TUNING_YEARS = (2015, 2016)
CALIBRATION = (2017, 2018)
TEST_YEARS = (2019, 2020, 2021, 2022, 2023)
NOMINAL = .9


def seasonal(day):
    theta = tau * (day.timetuple().tm_yday - 1) / 365.25
    return sin(theta), cos(theta)


def regression(x, y, features):
    if len(x) < 5:
        return None
    center = x.mean(axis=0)
    scale = np.maximum(1e-6, x.std(axis=0))
    scale[:2] = np.maximum(1, scale[:2])
    z = (x - center) / scale
    coefficient = np.linalg.solve(z.T @ z + 10 * np.eye(z.shape[1]), z.T @ (y - y.mean()))
    return float(y.mean() + ((features - center) / scale) @ coefficient)


def history_rows(gauge, horizon):
    from sklearn.ensemble import HistGradientBoostingRegressor

    pairs = sorted(gauge.training_pairs(horizon))
    x = np.asarray([(*row[2], *seasonal(row[1])) for row in pairs])
    y = np.asarray([row[3] for row in pairs])
    years = {*TUNING_YEARS, *CALIBRATION, *TEST_YEARS}
    reports = []
    boosts, typicals = {}, {}
    for year in sorted(years):
        start = date(year, 1, 1)
        n = bisect_right(pairs, start - DAY, key=lambda row: row[0])
        if n >= 200:
            learner = HistGradientBoostingRegressor(max_iter=40, max_leaf_nodes=7, min_samples_leaf=20,
                                                     early_stopping=False, random_state=0)
            boosts[year] = learner.fit(x[:n, :2], y[:n])
        climatology = {}
        for target, rev in gauge.revisions.items():
            first = rev[0]
            if first.published < start:
                climatology.setdefault((target.month, target.day), []).append(first.value)
        typicals[year] = {key: median(series) for key, series in climatology.items() if len(series) >= 3}
    for issue in gauge.origins:
        target = issue + horizon * DAY
        if issue.year not in years or target.year != issue.year or target not in gauge.revisions:
            continue
        level, local = gauge.features(issue)
        if local is None:
            continue
        n = bisect_right(pairs, issue, key=lambda row: row[0])
        forecasts = predict(level, local, horizon + gauge.feature_lag, fit_ridge(pairs[max(0, n-730):n]))
        forecasts["expanding_ridge"] = level + regression(x[:n, :2], y[:n], np.array(local))
        forecasts["ridge_calendar"] = level + regression(x[:n], y[:n], np.array((*local, *seasonal(issue))))
        forecasts["seasonal_median"] = typicals[issue.year][target.month, target.day]
        forecasts["hist_gradient_boosting"] = level + float(boosts[issue.year].predict([local])[0])
        observed = gauge.revisions[target][0]
        reports.append({"issued_at": issue.isoformat(), "valid_time": target.isoformat(), "year": issue.year,
                        "label_available_at": observed.published.isoformat(), "actual": observed.value,
                        "origin_level": level, "predictions": forecasts, "intervals": {},
                        "latest_train_label": pairs[n-1][0].isoformat()})
    return reports


def frozen_intervals(rows, *, spacing):
    cutoff = f"{min(TEST_YEARS)}-01-01"
    calibration = [row for row in rows if row["year"] in CALIBRATION
                   and row["label_available_at"] < cutoff]
    previous = None
    usable = []
    for row in calibration:
        day = date.fromisoformat(row["valid_time"])
        if previous is None or day - previous >= spacing * DAY:
            usable.append(row)
            previous = day
    if len(usable) < 30:
        return {}, len(usable)
    offsets = {key: float(np.quantile([abs(r["predictions"][key] - r["actual"]) for r in usable],
                                     NOMINAL, method="higher")) for key in MODELS}
    return offsets, len(usable)


def summarize(rows, horizon, lag, extreme_cm):
    validation = [row for row in rows if row["year"] in TUNING_YEARS
                  and row["label_available_at"] < f"{min(CALIBRATION)}-01-01"]
    preliminary = comparison(validation, MODELS)
    candidate = min(MODELS, key=lambda key: preliminary["metrics"][key]["mae"])
    offsets, n = frozen_intervals(rows, spacing=horizon + lag)
    test = [row | {"intervals": {name: {"radius": radius} for name, radius in offsets.items()}}
            for row in rows if row["year"] in TEST_YEARS]
    seasonal_scores = {str(year): comparison([row for row in test if row["year"] == year], MODELS)
                       for year in TEST_YEARS}
    severe = [row for row in test if row["origin_level"] - row["actual"] >= 30*horizon]
    extrema = [row for row in test if row["actual"] <= extreme_cm]
    return {"selected_on_validation": candidate, "validation": preliminary,
            "test": comparison(test, MODELS), "per_season": seasonal_scores,
            "rapid_fall_threshold_cm": 30*horizon, "rapid_fall": comparison(severe, MODELS),
            "low_level_threshold_cm": extreme_cm, "low_extrema": comparison(extrema, MODELS),
            "calibration": {"years": list(CALIBRATION), "n_blocks": n,
                            "spacing_days": horizon + lag, "nominal_coverage": NOMINAL,
                            "radius_cm": offsets, "formal_coverage_guarantee": False},
            "selection_scope": "historical reuse only; baseline still active in operational products"}


def evaluate_gmvo(cache, lag=1):
    started = perf_counter()
    audit = audit_cache(cache)
    if audit["status"] != "verified":
        raise RuntimeError("GMVO upstream revision must be reviewed before training")
    series, _ = gmvo_series(cache, lag)
    result = {}
    for station, gauge in series.items():
        threshold = float(np.quantile([r.value for r in gauge.rows if r.published.year < min(TUNING_YEARS)], .1))
        result[station] = {str(h): summarize(history_rows(gauge, h), h, lag, threshold)
                           for h in HORIZONS}
    return {
        "status": "retrospective_assumed_lag", "assumed_lag_days": lag,
        "validation_years": list(TUNING_YEARS), "test_years": list(TEST_YEARS),
        "test_reuses_previously_analyzed_2023": True,
        "runtime_training": False, "deploys_gmvo_weights": False, "seed": 0,
        "independent_prospective_seasons": 0, "seconds": perf_counter() - started,
        "stations": result, "source_audit": audit,
    }


def matched(old, new):
    evidence = {}
    for station, horizons in old.items():
        evidence[station] = {}
        for horizon, original in horizons.items():
            revised = {(r["issued_at"], r["valid_time"]): r for r in new[station][horizon]["origins"]}
            pairs = [(r, revised[(r["issued_at"], r["valid_time"])])
                     for r in original["origins"] if (r["issued_at"], r["valid_time"]) in revised
                     and all(name in r["predictions"] and name in revised[(r["issued_at"],r["valid_time"])]["predictions"]
                             for name in MODELS[:3])]
            if any(a["actual"] != b["actual"] for a, b in pairs):
                raise ValueError("published labels changed in shared evaluation dates")
            evidence[station][horizon] = {
                "stage5": comparison([a for a, _ in pairs], MODELS[:3]),
                "expanded_on_same_dates": comparison([b for _, b in pairs], MODELS[:3]),
                "expanded_all_dates": new[station][horizon]["all_origins_exploratory"],
            }
    return evidence


def bulletin_holdout(report, start="2026-08-17"):
    """2026 early releases calibrate fixed residual widths for already studied late issues."""
    result = {}
    for station, horizons in report.items():
        result[station] = {}
        for horizon, sample in horizons.items():
            calibrated = []
            prior = None
            for row in sample["origins"]:
                if (row["label_available_at"] >= start
                        or not all(name in row["predictions"] for name in MODELS[:3])):
                    continue
                target = date.fromisoformat(row["valid_time"])
                if prior is None or (target - prior).days >= int(horizon):
                    calibrated.append(row)
                    prior = target
            widths = {name: {"radius": float(np.quantile(
                [abs(row["predictions"][name] - row["actual"]) for row in calibrated],
                NOMINAL, method="higher"))} for name in MODELS[:3]} if len(calibrated) >= 30 else {}
            test = [row | {"intervals": widths} for row in sample["origins"] if row["issued_at"] >= start]
            result[station][horizon] = {
                "calibration_labels_before": start, "test_origins_from": start,
                "calibration_n": len(calibrated), "nominal_coverage": NOMINAL,
                "radii_cm": widths, "test": comparison(test, MODELS[:3]),
            }
    return result


def fit_bulletins(root, destination):
    series, sources = station_series(root, extra=HARDENED_LEVELS)
    started = perf_counter()
    artifact, report = train(series, sources)
    fit_seconds = perf_counter() - started
    write(root / HARDENED_ARTIFACT, artifact)
    provider = ForecastProducts(root, hardened=True)
    started = perf_counter()
    example = provider.report(provider.default_cut)
    inference_seconds = perf_counter() - started
    previous = json.loads((RESULTS.parent/"results_stage5/bulletins-models.json").read_text())["models"]
    write(destination/"bulletins.json", {"artifact_sha256": artifact["artifact_sha256"],
          "sources": sources, "stage5_matched": matched(previous, report),
          "evaluation": report, "fixed_interval_holdout": bulletin_holdout(report),
          "fit_evaluate_s": fit_seconds,
          "inference_s": inference_seconds, "example": example, "independent_seasons": 0})
    write(destination/"bulletins-eda.json", eda(series))
    plot_eda(destination/"bulletins-eda.png", series, "РЕЧ-22 — расширенный ряд 2026 года")
    print(f"ALBВVP: {sum(len(s.rows) for s in series.values())} rows; fit {fit_seconds:.3f}s; inference {inference_seconds:.3f}s")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, default=RESULTS)
    parser.add_argument("--gmvo-dir", type=Path)
    parser.add_argument("--gmvo-only", action="store_true")
    parser.add_argument("--lag", type=int, choices=(0, 1, 3), default=1)
    parser.add_argument("--as-of", type=date.fromisoformat)
    args = parser.parse_args()
    if args.as_of:
        print(json.dumps(ForecastProducts(args.root, hardened=True).report(
            args.as_of, external=published_forecast(args.as_of)), ensure_ascii=False))
        return
    if not args.gmvo_only:
        fit_bulletins(args.root, args.out)
    if args.gmvo_dir:
        filename = "gmvo-seasons.json" if args.lag == 1 else f"gmvo-seasons-lag{args.lag}.json"
        write(args.out/filename, evaluate_gmvo(args.gmvo_dir, args.lag))


if __name__ == "__main__":
    main()
