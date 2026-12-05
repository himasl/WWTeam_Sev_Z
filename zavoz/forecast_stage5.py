"""Point-in-time training snapshots and offline inference for station levels."""

from bisect import bisect_right
from collections import defaultdict
from datetime import date
from hashlib import sha256
import json
from statistics import mean, median
from math import ceil, sqrt

import numpy as np

from .domain import InvalidInput
from .forecast import DAY, known_levels
from .navigation_forecast import HORIZONS, MODELS

SCHEMA = "zavoz.hydro-models.v1"
VERSION = "hydro-rolling-1"
ALPHA = 10.0
MIN_TRAIN = 5
MIN_CALIBRATION = 30
MIN_SELECTION = 20
MAX_TRAIN = 730
MAX_CALIBRATION = 120


def fingerprint(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                         separators=(",", ":")).encode()
    return sha256(encoded).hexdigest()


class GaugeSeries:
    """One station/datum. Historical features use the revision visible on their issue date."""

    def __init__(self, rows, *, feature_lag=0):
        self.feature_lag = feature_lag
        self.rows = tuple(sorted(rows, key=lambda row: (row.observed, row.published)))
        if not self.rows:
            raise InvalidInput("a gauge series requires observations")
        self.last_publication = max(row.published for row in self.rows)
        known_levels(self.rows, self.last_publication)
        self.revisions = defaultdict(list)
        for row in self.rows:
            self.revisions[row.observed].append(row)
        self.days = tuple(self.revisions)
        self.origins = tuple(day + feature_lag * DAY for day in self.days)
        self.station = self.rows[0].station
        self.unit = self.rows[0].unit
        self.years = sorted({day.year for day in self.days})

    def visible(self, day, cut):
        revisions = self.revisions.get(day, ())
        found = bisect_right(revisions, cut, key=lambda row: row.published)
        return revisions[found - 1] if found else None

    def features(self, origin):
        if origin.toordinal() <= self.feature_lag:
            return None, None
        anchor = origin - self.feature_lag * DAY
        today = self.visible(anchor, origin)
        if today is None:
            return None, None
        past = [self.visible(anchor - i * DAY, origin) for i in (1, 2)
                if anchor.toordinal() > i]
        if len(past) != 2 or any(row is None for row in past):
            return today.value, None
        return today.value, (today.value - past[0].value, past[0].value - past[1].value)

    def training_pairs(self, horizon):
        for origin in self.origins:
            target = origin + horizon * DAY
            revisions = self.revisions.get(target)
            level, features = self.features(origin)
            if features is not None and revisions:
                first = revisions[0]
                yield first.published, origin, features, first.value - level

    def snapshot_id(self, cut):
        return fingerprint([(r.station, r.observed.isoformat(), r.published.isoformat(),
                             r.value, r.unit, r.source) for r in self.rows if r.published <= cut])


def fit_ridge(rows):
    if len(rows) < MIN_TRAIN:
        return None
    samples = rows[-MAX_TRAIN:]
    x = np.asarray([row[2] for row in samples], dtype=float)
    y = np.asarray([row[3] for row in samples], dtype=float)
    center = x.mean(axis=0)
    scale = np.maximum(1., x.std(axis=0))
    z = (x - center) / scale
    slope = np.linalg.solve(z.T @ z + ALPHA * np.eye(z.shape[1]), z.T @ (y - y.mean())) / scale
    return {
        "offset": float(y.mean() - center @ slope), "slope": slope.tolist(),
        "n_train": len(samples),
        "last_label_available_at": samples[-1][0].isoformat(),
    }


def predict(level, features, horizon, ridge):
    if level is None:
        return {}
    estimates = {"persistence": level}
    if features is not None:
        estimates["local_drift"] = level + horizon * median(features)
        if ridge is not None:
            estimates["ridge_ar"] = float(
                level + ridge["offset"] + sum(x * w for x, w in zip(features, ridge["slope"]))
            )
    return estimates


def calibrated_range(ledger, cut, horizon):
    sample = []
    latest = None
    for target, available, error in reversed(ledger):
        if available > cut or latest is not None and latest - target < horizon * DAY:
            continue
        sample.append(abs(error))
        latest = target
        if len(sample) == MAX_CALIBRATION:
            break
    rank = ceil(0.9 * (len(sample) + 1))
    if len(sample) < MIN_CALIBRATION or rank > len(sample):
        return None
    return {"radius": sorted(sample)[rank - 1], "n": len(sample), "nominal_coverage": .9,
            "status": "empirical_dependent_time_series"}


def rolling(series, horizon):
    """Fit on published outcomes, score against first releases, and persist fit provenance."""
    pairs = sorted(series.training_pairs(horizon))
    models, ledger = {}, {name: [] for name in MODELS}
    scored = []
    for origin in series.origins:
        n = bisect_right(pairs, origin, key=lambda row: row[0])
        ridge = fit_ridge(pairs[max(0, n - MAX_TRAIN):n])
        level, features = series.features(origin)
        estimates = predict(level, features, horizon + series.feature_lag, ridge)
        intervals = {name: calibrated_range(ledger[name], origin, horizon + series.feature_lag)
                     for name in estimates}
        cut_text = origin.isoformat()
        known = [row for row in scored[-MAX_CALIBRATION:] if row["label_available_at"] <= cut_text]
        matched = [row for row in known if all(name in row["predictions"] for name in MODELS)]
        models[cut_text] = {"ridge": ridge, "intervals": intervals, "methods": list(estimates), "quality": {
            name: {"common_n": len(matched),
                   "common_mae": mean(abs(row["predictions"][name] - row["actual"])
                                      for row in matched) if matched else None}
            for name in MODELS
        }}
        target = origin + horizon * DAY
        labels = series.revisions.get(target)
        if not labels:
            continue
        observed = labels[0]
        record = {"issued_at": origin.isoformat(), "valid_time": target.isoformat(),
                  "label_available_at": observed.published.isoformat(), "actual": observed.value,
                  "origin_level": level, "predictions": estimates, "intervals": intervals,
                  "ridge_last_label_at": ridge["last_label_available_at"] if ridge else None}
        scored.append(record)
        for name, value in estimates.items():
            ledger[name].append((target, observed.published, value - observed.value))
    return models, scored


def errors(rows, name):
    err = [row["predictions"][name] - row["actual"] for row in rows]
    falling = [abs(e) for e, row in zip(err, rows) if row["actual"] < row["origin_level"]]
    intervals = [(e, row["intervals"][name]["radius"]) for e, row in zip(err, rows)
                 if row["intervals"].get(name) is not None]
    pinball = []
    for error, radius in intervals:
        for quantile, residual in ((.05, radius - error), (.95, -radius - error)):
            pinball.append(max(quantile * residual, (quantile - 1) * residual))
    return None if not err else {
        "n": len(err), "mae": mean(map(abs, err)), "rmse": sqrt(mean(x*x for x in err)),
        "bias": mean(err), "falling_n": len(falling), "falling_mae": mean(falling) if falling else None,
        "interval_n": len(intervals),
        "interval_coverage": mean(abs(e) <= r for e, r in intervals) if intervals else None,
        "mean_interval_width": mean(2 * r for _, r in intervals) if intervals else None,
        "pinball_mean": mean(pinball) if pinball else None,
    }


def comparison(rows, methods):
    common = [row for row in rows if all(name in row["predictions"] for name in methods)]
    metric = {name: errors(common, name) for name in methods}
    baseline = metric.get("persistence")
    if baseline and baseline["mae"] > 0:
        for value in metric.values():
            value["relative_mae_improvement"] = 1 - value["mae"] / baseline["mae"]
    common_intervals = [row for row in common if all(row["intervals"].get(name) for name in methods)]
    return {"candidate_dates": len(rows), "common_dates": len(common),
            "interval_common_dates": len(common_intervals),
            "interval_common_metrics": {name: errors(common_intervals, name) for name in methods},
            "coverage": {name: (sum(name in row["predictions"] for row in rows) / len(rows)
                                 if rows else None) for name in methods},
            "metrics": metric}


def validate_horizon(series, records):
    result = {"all_origins_exploratory": comparison(records, MODELS),
              "baselines_exploratory": comparison(records, MODELS[:2])}
    selection = {"method": "persistence", "status": "baseline_insufficient_seasons", "available_at": None}
    if len(series.years) >= 3:
        validation_year, test_year = series.years[-2:]
        test_start = f"{test_year}-01-01"
        validation = [row for row in records if row["issued_at"].startswith(str(validation_year))
                      and row["valid_time"] < test_start and row["label_available_at"] < test_start]
        test = [row for row in records if row["issued_at"].startswith(str(test_year))
                and row["valid_time"].startswith(str(test_year))]
        scored = comparison(validation, MODELS)
        if scored["common_dates"] >= MIN_SELECTION and all(
                value is not None and value >= .8 for value in scored["coverage"].values()):
            winner = min(MODELS, key=lambda name: scored["metrics"][name]["mae"])
            selection = {"method": winner, "status": "selected_on_validation",
                         "available_at": test_start}
        else:
            selection["status"] = "baseline_insufficient_validation"
        result.update(validation_year=validation_year, test_year=test_year,
                      validation=scored, test=comparison(test, MODELS))
    return result, selection


def train(series_by_station, sources):
    models, evidence = {}, {}
    for station, series in sorted(series_by_station.items()):
        models[station], evidence[station] = {}, {}
        for horizon in HORIZONS:
            fits, scored = rolling(series, horizon)
            stats, selection = validate_horizon(series, scored)
            models[station][str(horizon)] = {"fits": fits, "selection": selection}
            evidence[station][str(horizon)] = stats | {
                "selection": selection, "origins": scored,
                "available_predictions": {name: sum(name in fit["methods"] for fit in fits.values())
                                          for name in MODELS},
                "observed_origin_days": len(fits),
            }
    artifact = {"schema": SCHEMA, "version": VERSION, "sources": sources, "models": models,
                "configuration": {"horizons_days": list(HORIZONS), "ridge_alpha": ALPHA,
                                  "max_training_pairs": MAX_TRAIN, "minimum_pairs": MIN_TRAIN,
                                  "min_calibration": MIN_CALIBRATION, "min_selection": MIN_SELECTION}}
    return artifact | {"artifact_sha256": fingerprint(artifact)}, evidence


def level_products(series, models, cut, horizon):
    if date.max - cut < horizon * DAY:
        raise InvalidInput("forecast valid date is outside the calendar")
    available = [row.observed for row in series.rows if row.published <= cut]
    latest = max(available, default=None)
    level, features = series.features(cut)
    entry = models.get(str(horizon), {})
    fit = entry.get("fits", {}).get(cut.isoformat(), {})
    estimates = predict(level, features, horizon + series.feature_lag, fit.get("ridge"))
    choice = entry.get("selection", {})
    active = choice.get("method") if choice.get("available_at") and choice["available_at"] <= cut.isoformat() else None
    selected = active if active in estimates else "persistence"
    status = "available" if estimates else "stale" if latest is not None else "insufficient_data"
    source_id = series.snapshot_id(cut)
    output = []
    for method in MODELS:
        point = estimates.get(method)
        uncertainty = fit.get("intervals", {}).get(method)
        quality = (fit.get("quality", {}).get(method) or {"common_n": 0, "common_mae": None}) | {
                   "scope": "past matched first-release outcomes; same-episode dependent",
                   "training_pairs": (fit["ridge"]["n_train"] if method == "ridge_ar"
                                      and fit.get("ridge") else None),
                   "interval_calibration_n": uncertainty["n"] if uncertainty else 0,
                   "selection": choice.get("status", "baseline_insufficient_seasons")
                   if active else "default_baseline"}
        output.append({
            "station_id": series.station, "target": "water_level", "unit": series.unit,
            "issued_at": cut.isoformat(), "available_at": cut.isoformat(),
            "availability_basis": "reconstructed_as_of_end_of_publication_date",
            "valid_time": (cut + horizon * DAY).isoformat(), "horizon_days": horizon,
            "point": point, "interval": (uncertainty | {"lower": point - uncertainty["radius"],
                         "upper": point + uncertainty["radius"]}
                         if point is not None and uncertainty else None),
            "model_id": method, "model_version": VERSION, "dataset_sha256": source_id,
            "quality": quality, "origin": "own_model", "source": (
                series.visible(latest, cut).source if latest else None),
            "observation_time": latest.isoformat() if latest else None,
            "status": "insufficient_features_or_fit" if point is None and estimates else status,
            "selected": method == selected and point is not None,
            "limitations": ["Date precision, end of publication day cutoff", "No navigation clearance"],
        })
    return output
