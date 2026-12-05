"""Chronological forecasts from dated observations; separate from navigation authority."""

from dataclasses import dataclass
from datetime import date, timedelta
from math import isfinite, sqrt
from statistics import median

import numpy as np

from .domain import Condition, InvalidInput

DAY = timedelta(days=1)


@dataclass(frozen=True)
class Level:
    station: str
    observed: date
    published: date
    value: float
    unit: str
    source: str


@dataclass(frozen=True)
class Ice:
    station: str
    event: str
    occurred: date
    published: date
    source: str


def known_levels(rows, cut):
    known = {}
    for row in sorted(rows, key=lambda x: (x.observed, x.published)):
        if (row.observed > row.published or not isfinite(row.value)
            or not row.station or not row.unit or not row.source):
            raise InvalidInput("invalid hydro observation")
        if row.published <= cut:
            if row.observed in known and known[row.observed].published == row.published:
                raise InvalidInput("duplicate daily gauge value without revision timestamp")
            known[row.observed] = row
    if len({(x.station, x.unit) for x in known.values()}) > 1:
        raise InvalidInput("forecast requires one station and one level unit")
    return {d: x.value for d, x in known.items()}


def _lag_features(values, t):
    if any(t-i*DAY not in values for i in range(3)):
        return None
    x, y, z = (values[t-i*DAY] for i in range(3))
    return (x-y, y-z)


def forecast(rows, as_of, horizon=1, *, ridge_alpha=10.):
    """Persistence, recent drift and direct regularized regression of future change."""
    if type(horizon) is not int or horizon < 1 or ridge_alpha <= 0:
        raise InvalidInput("invalid forecast horizon or regularization")
    values = known_levels(rows, as_of)
    if not values:
        return {"status": "insufficient_data", "as_of": as_of.isoformat(), "forecasts": {}}
    last = max(values)
    target = as_of+horizon*DAY
    estimates = {"persistence": values[last]}
    if last != as_of:
        return {"status": "stale_latest_observation", "as_of": as_of.isoformat(),
                "last_observed": last.isoformat(), "target": target.isoformat(),
                "forecasts": estimates}
    features = _lag_features(values, last)
    if features is not None:
        estimates["local_drift"] = values[last]+horizon*median(features)
    training = []
    for t in sorted(values):
        future = t+horizon*DAY
        state = _lag_features(values, t)
        if state is not None and future in values and future <= as_of:
            training.append((state, values[future]-values[t]))
    if len(training) >= 5 and features is not None:
        inputs, target_delta = zip(*training)
        x = np.asarray(inputs, dtype=float)
        y = np.asarray(target_delta, dtype=float)
        center = x.mean(axis=0)
        norm = np.maximum(1., x.std(axis=0))
        z = (x-center)/norm
        beta = np.linalg.solve(z.T@z+ridge_alpha*np.eye(z.shape[1]), z.T@(y-y.mean()))
        estimates["ridge_ar"] = float(values[last]+y.mean()+((features-center)/norm)@beta)
    return {"status": "forecast", "as_of": as_of.isoformat(), "last_observed": last.isoformat(),
            "target": target.isoformat(), "training_pairs": len(training), "forecasts": estimates}


def backtest(rows, *, horizon=1, last_origin=None):
    """Evaluate every model on identical chronological test dates."""
    rows = tuple(rows)
    if not rows:
        return {"n": 0, "metrics": {}, "predictions": []}
    truth = known_levels(rows, max(r.published for r in rows))
    predictions = []
    baselines = []
    for origin in sorted(truth):
        if last_origin is not None and origin > last_origin or origin+horizon*DAY not in truth:
            continue
        fit = forecast(rows, origin, horizon)
        if fit["status"] != "forecast":
            continue
        point = fit | {"observed_target": truth[origin+horizon*DAY]}
        baselines.append(point)
        if "ridge_ar" in fit["forecasts"] and "local_drift" in fit["forecasts"]:
            predictions.append(point)

    def errors(dates, kind):
        vals = [row["forecasts"][kind]-row["observed_target"] for row in dates]
        return {"n": len(vals), "mae": sum(map(abs, vals))/len(vals),
                "rmse": sqrt(sum(v*v for v in vals)/len(vals))} if vals else None

    metrics = {k: errors(predictions, k)
               for k in ("persistence", "local_drift", "ridge_ar")}
    return {"n": len(predictions), "metrics": metrics, "predictions": predictions,
            "persistence_all_dates": errors(baselines, "persistence"), "unit": rows[0].unit}


def ice_window(events, *, station, event, season, as_of):
    """Climatological baseline for freeze-up and breakup from prior comparable seasons."""
    data = {}
    for row in events:
        if row.station != station or row.event != event:
            continue
        if row.occurred > row.published:
            raise InvalidInput("ice observation published before it occurred")
        if row.occurred.year < season and row.published <= as_of:
            if row.occurred.year in data:
                raise InvalidInput("duplicate ice event for a single season")
            data[row.occurred.year] = (date(2000, row.occurred.month, row.occurred.day)
                                       -date(2000, 1, 1)).days
    if len(data) < 3:
        return {"status": "insufficient_comparable_seasons", "n": len(data)}
    samples = list(data.values())
    earlier = []
    errors = []
    for _, value in sorted(data.items()):
        if len(earlier) >= 3:
            errors.append(abs(value-median(earlier)))
        earlier.append(value)
    return {"status": "climatological_baseline", "n": len(data), "month_day": [
        (date(2000, 1, 1)+int(x)*DAY).strftime("%m-%d")
        for x in np.quantile(samples, [.1, .5, .9])],
        "rolling_n": len(errors), "rolling_mae_days": sum(errors)/len(errors) if errors else None}


def brier(pairs):
    """Score only independent dated outcome labels available to the verifier."""
    pairs = tuple(pairs)
    if any(not 0 <= p <= 1 or outcome not in (0, 1) for p, outcome in pairs):
        raise InvalidInput("invalid probability/outcome pair")
    if len(pairs) < 8 or len({o for _, o in pairs}) < 2:
        return {"status": "insufficient_labels", "n": len(pairs), "brier": None}
    bins = {key: [] for key in range(4)}
    for p, outcome in pairs:
        bins[min(3, int(4*p))].append((p, outcome))
    return {"status": "evaluated", "n": len(pairs),
            "brier": sum((p-y)**2 for p, y in pairs)/len(pairs),
            "calibration_bins": [
                {"n": len(values), "forecast": sum(p for p, _ in values)/len(values),
                 "frequency": sum(y for _, y in values)/len(values)}
                for values in bins.values() if values]}


def transport_condition(*, issued, as_of, official, delay=0, cap=None):
    """Published safety/dispatch decision. A gauge reading cannot create permission."""
    if issued > as_of:
        return Condition("unknown")
    if official not in {"confirmed", "closed", "forecast", "unknown"}:
        raise InvalidInput("invalid authority state")
    return Condition(official, delay, cap)
