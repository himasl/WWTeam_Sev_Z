"""Offline forecast fitting, evaluation, and exploratory archive comparisons."""

import argparse
from collections import Counter
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from time import perf_counter

import numpy as np

from research.stage5_sources import gmvo_series
from zavoz.forecast import DAY
from zavoz.forecast_products import ARTIFACT, ForecastProducts, station_series
from zavoz.forecast_stage5 import MAX_TRAIN, MODELS, comparison, fit_ridge, predict, rolling, train, validate_horizon
from zavoz.navigation_forecast import HORIZONS, published_forecast

ROOT = Path("data/yana")
RESULTS = Path("research/results_stage5")


def write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8")


def eda(series):
    output = {}
    daily = {}
    for station, gauge in series.items():
        values = {day: rows[0].value for day, rows in gauge.revisions.items()}
        daily[station] = values
        delta = [value - values[day - DAY] for day, value in values.items() if day - DAY in values]
        years = {}
        for year in gauge.years:
            observed = [day for day in values if day.year == year]
            by_month = dict(sorted(Counter(str(day.month) for day in observed).items()))
            span = (max(observed) - min(observed)).days + 1
            years[str(year)] = {"observed_days": len(observed), "missing_within_span": span - len(observed),
                                "months": by_month}
        monthly = {str(month): float(np.median([v for d, v in values.items() if d.month == month]))
                   for month in sorted({d.month for d in values})}
        acf = {}
        for lag in (1, 3, 5, 7):
            pairs = [(value, values[day - lag * DAY]) for day, value in values.items()
                     if day - lag * DAY in values]
            acf[str(lag)] = {"paired_days": len(pairs), "pearson": correlation(pairs)}
        output[station] = {
            "days": len(values), "years": years, "first": min(values).isoformat(),
            "last": max(values).isoformat(), "min_cm": min(values.values()),
            "max_cm": max(values.values()), "monthly_median_cm": monthly, "autocorrelation": acf,
            "daily_change_quantiles_cm": np.quantile(delta, [0, .1, .5, .9, 1]).tolist() if delta else None,
            "future_or_unavailable_values_in_operational_features": False,
        }
    overlap = set.intersection(*(set(series) for series in daily.values())) if daily else set()
    station_names = list(daily)
    cross = [(daily[station_names[0]][day], daily[station_names[1]][day]) for day in sorted(overlap)] if len(daily) == 2 else []
    return {"stations": output, "cross_station": {"overlap": len(overlap), "pearson": correlation(cross),
                                                   "used_as_feature": False}}


def correlation(pairs):
    if len(pairs) < 3:
        return None
    x, y = zip(*pairs)
    return float(np.corrcoef(x, y)[0, 1]) if min(np.std(x), np.std(y)) > 0 else None


def plot_eda(path, series, title):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(len(series), 3, figsize=(13, 3.25 * len(series)), squeeze=False)
    for (station, gauge), (level, delta, coverage) in zip(series.items(), axes):
        values = {d: rows[0].value for d, rows in gauge.revisions.items()}
        for year in gauge.years:
            dates = [d for d in values if d.year == year]
            level.plot(dates, [values[d] for d in dates], lw=.9, marker=".", markersize=2)
        level.set_title(f"{station}: уровень, см")
        level.tick_params(axis="x", labelrotation=25)
        changes = [v - values[d - DAY] for d, v in values.items() if d - DAY in values]
        if changes:
            delta.hist(changes, bins=min(25, len(changes)), color="#22665c")
        delta.set_title("Изменения за сутки, см")
        years = Counter(d.year for d in values)
        coverage.bar(years.keys(), years.values(), color="#456da5")
        coverage.set_title("Наблюдения по годам")
        coverage.xaxis.get_major_locator().set_params(integer=True)
        for ax in (level, delta, coverage):
            ax.grid(alpha=.22)
    fig.suptitle(title)
    fig.tight_layout()
    fig.savefig(path, dpi=140)
    plt.close(fig)


def boosted_holdout(gauge, horizon):
    from sklearn.ensemble import HistGradientBoostingRegressor

    result = {}
    for label, year in zip(("validation", "test"), gauge.years[-2:]):
        cut = date(year, 1, 1)
        available = sorted(row for row in gauge.training_pairs(horizon) if row[0] < cut)
        if len(available) < 200:
            result[label] = {"status": "insufficient_training_samples", "n_train": len(available)}
            continue
        available = available[-MAX_TRAIN:]
        model = HistGradientBoostingRegressor(max_iter=40, max_leaf_nodes=7, min_samples_leaf=20,
                                              early_stopping=False, random_state=0)
        x, y = [row[2] for row in available], [row[3] for row in available]
        model.fit(x, y)
        ridge = fit_ridge(available)
        season_levels = {}
        for observed, revisions in gauge.revisions.items():
            first = revisions[0]
            if first.published < cut:
                season_levels.setdefault((observed.month, observed.day), []).append(first.value)
        rows = []
        for origin in gauge.origins:
            target = origin + horizon * DAY
            level, features = gauge.features(origin)
            if origin.year != year or target.year != year or target not in gauge.revisions or features is None:
                continue
            estimates = predict(level, features, horizon + gauge.feature_lag, ridge)
            estimates["hist_gradient_boosting"] = level + float(model.predict([features])[0])
            same_date = season_levels.get((target.month, target.day), ())
            if len(same_date) >= 3:
                estimates["seasonal_climatology"] = median(same_date)
            rows.append({"actual": gauge.revisions[target][0].value, "origin_level": level,
                         "predictions": estimates, "intervals": {}})
        result[label] = {"n_train": len(available), "last_training_release": available[-1][0].isoformat(),
                         "ridge_window_limit": 730, "evaluation_year": year,
                         "metrics": comparison(rows, (*MODELS, "hist_gradient_boosting", "seasonal_climatology"))}
    return result


def gmvo_evaluation(cache, output, *, boosting):
    results = {}
    matched_rows = {}
    for lag in (0, 1, 3):
        start = perf_counter()
        series, sources = gmvo_series(cache, lag)
        stations = {}
        for name, gauge in series.items():
            stations[name] = {}
            for horizon in HORIZONS:
                _, scored = rolling(gauge, horizon)
                stats, selected = validate_horizon(gauge, scored)
                entry = stats | {"selection": selected}
                matched_rows.setdefault((name, str(horizon)), {})[lag] = {
                    (row["issued_at"], row["valid_time"]): row for row in scored
                    if row["issued_at"].startswith(str(gauge.years[-1]))
                    and all(method in row["predictions"] for method in MODELS)
                }
                if boosting and lag == 1:
                    entry["boosted_frozen_comparison"] = boosted_holdout(gauge, horizon)
                stations[name][str(horizon)] = entry
        results[str(lag)] = {"assumed_lag_days": lag, "sources": sources, "metrics": stations,
                             "elapsed_s": perf_counter() - start}
        if lag == 1:
            write(output / "gmvo-eda.json", eda(series))
            plot_eda(output / "gmvo-eda.png", series, "АИС ГМВО — архивный исследовательский ряд")
    matched_comparison = {}
    for (name, horizon), lag_groups in matched_rows.items():
        common = set.intersection(*(set(rows) for rows in lag_groups.values()))
        matched_comparison.setdefault(name, {})[horizon] = {
            str(lag): comparison([rows[key] for key in sorted(common)], MODELS)
            for lag, rows in lag_groups.items()
        }
    return {"status": "pseudo_realtime_under_assumed_publication_delay", "data_in_runtime": False,
            "raw_files_in_delivery": False, "lags": results, "matched_cross_lag_test": matched_comparison,
            "boosting": {"enabled": boosting, "random_state": 0, "max_iter": 40,
                         "max_leaf_nodes": 7, "min_samples_leaf": 20}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, default=RESULTS)
    parser.add_argument("--gmvo-dir", type=Path)
    parser.add_argument("--boosting", action="store_true")
    parser.add_argument("--as-of", type=date.fromisoformat, help="inference only, without fitting")
    args = parser.parse_args()
    if args.as_of:
        predictor = ForecastProducts(args.root)
        print(json.dumps(predictor.report(args.as_of, external=published_forecast(args.as_of)), ensure_ascii=False, indent=2))
        return
    series, sources = station_series(args.root)
    start = perf_counter()
    artifact, report = train(series, sources)
    fitting = perf_counter() - start
    for name in sources:
        assert sources[name] == sha256((args.root / name).read_bytes()).hexdigest()
    write(args.root / ARTIFACT, artifact)
    predictor = ForecastProducts(args.root)
    mark = perf_counter()
    example = predictor.report(predictor.default_cut)
    inference = perf_counter() - mark
    write(args.out / "bulletins-models.json", {"models": report, "sources": sources,
          "artifact_sha256": artifact["artifact_sha256"], "training_and_rolling_evaluation_s": fitting,
          "inference_s": inference, "example": example})
    write(args.out / "bulletins-eda.json", eda(series))
    plot_eda(args.out / "bulletins-eda.png", series, "АЛБВВП — датированные выпуски РЕЧ-22")
    if args.gmvo_dir:
        write(args.out / "gmvo-models.json", gmvo_evaluation(args.gmvo_dir, args.out, boosting=args.boosting))
    print(f"Bulletin artifact {artifact['artifact_sha256']} | fit/evaluate {fitting:.3f}s | offline inference {inference:.3f}s")


if __name__ == "__main__":
    main()
