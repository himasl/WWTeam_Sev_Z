"""Reproduce the Yana gauge forecasts from dated public bulletins."""

import csv
from datetime import date
from hashlib import sha256
from io import StringIO
from math import sqrt
from pathlib import Path
from statistics import mean

from .domain import InvalidInput
from .forecast import DAY, Level, brier, forecast, ice_window, known_levels

ARCHIVE = Path("raw/hydro_archive.csv")
HORIZONS = (1, 3, 5, 7)
MODELS = ("persistence", "local_drift", "ridge_ar")
PUBLIC_ISSUE = date(2026, 9, 21)
PUBLIC_END = date(2026, 9, 30)
PUBLIC_MINIMA = {"Усть-Куйга": 430, "Нижнеянск": 75}
PUBLIC_SOURCE = (
    "https://www.albvvp.ru/activity/sudovoditelyam/download.php?element_id=1983&file_id=1723"
)


def _read_archive(data_dir: Path):
    return read_level_csv(data_dir / ARCHIVE)


def read_level_csv(path: Path):
    try:
        contents = path.read_bytes()
    except FileNotFoundError:
        return [], None
    expected = {"station", "observation_date", "published_date", "level_raw", "unit", "source_url"}
    rows = []
    try:
        reader = csv.DictReader(StringIO(contents.decode("utf-8-sig"), newline=""), strict=True)
        if not expected.issubset(reader.fieldnames or ()):
            raise InvalidInput("hydro archive is missing required columns")
        for raw in reader:
            if raw["unit"] != "cm":
                raise InvalidInput("hydro archive requires centimetres above station datum")
            try:
                rows.append(Level(
                    raw["station"], date.fromisoformat(raw["observation_date"]),
                    date.fromisoformat(raw["published_date"]), float(raw["level_raw"]),
                    raw["unit"], raw["source_url"],
                ))
            except (TypeError, ValueError) as exc:
                raise InvalidInput(f"invalid hydro archive row {reader.line_num}") from exc
    except (csv.Error, UnicodeError) as exc:
        raise InvalidInput("invalid hydro archive encoding or CSV syntax") from exc
    return rows, sha256(contents).hexdigest()


def _errors(predictions, method):
    residuals = [row["forecasts"][method] - row["observed_target_cm"] for row in predictions]
    if not residuals:
        return None
    return {"n": len(residuals), "mae": mean(map(abs, residuals)),
            "rmse": sqrt(mean(value ** 2 for value in residuals))}


def _comparison(predictions, methods):
    common = [row for row in predictions if all(method in row["forecasts"] for method in methods)]
    return {
        "status": "evaluated_single_archive" if common else "insufficient_test_origins",
        "n": len(common),
        "metrics": {method: _errors(common, method) for method in methods},
    }


def _rolling(rows, truth, horizon):
    predictions = []
    for origin in sorted(truth):
        target = origin + horizon * DAY
        if target not in truth:
            continue
        fit = forecast(rows, origin, horizon)
        if fit["status"] == "forecast":
            predictions.append(fit | {"observed_target_cm": truth[target]})

    return {
        "predictions": predictions,
        "persistence_all_dates": _errors(predictions, "persistence"),
        "baselines": _comparison(predictions, MODELS[:2]),
        "all_models": _comparison(predictions, MODELS),
    }


def _station_report(rows, truth, cutoff):
    ordered = sorted(truth)
    last = ordered[-1] if ordered else None
    if last is None:
        status = "insufficient_data"
    elif last != cutoff:
        status = "stale_latest_observation"
    else:
        status = "archive_replay"
    points = {
        str(horizon): forecast(rows, cutoff, horizon) if status == "archive_replay" else
        {"status": status, "forecasts": {}}
        for horizon in HORIZONS
    }
    return {
        "status": status,
        "unit": "cm",
        "observed_days": len(ordered),
        "first_observed": ordered[0].isoformat() if ordered else None,
        "last_observed": last.isoformat() if last else None,
        "latest_level_cm": truth[last] if last else None,
        "latest_source": max(
            (row for row in rows if row.observed == last), key=lambda row: row.published
        ).source if last else None,
        "point_forecasts": points,
        "rolling_backtest": {str(horizon): _rolling(rows, truth, horizon) for horizon in HORIZONS},
        "prediction_interval": {
            "status": "insufficient_data", "bounds_cm": None,
            "reason": "no independent multi-season calibration or coverage evidence",
        },
    }


def _public_forecast(cutoff, gauge_truth):
    if cutoff is None or cutoff < PUBLIC_ISSUE:
        return None
    evaluated = {}
    expected_days = (PUBLIC_END - PUBLIC_ISSUE).days + 1
    for station, predicted in PUBLIC_MINIMA.items():
        sample = [value for day, value in gauge_truth[station].items()
                  if PUBLIC_ISSUE <= day <= PUBLIC_END]
        complete = len(sample) == expected_days
        observed_min = min(sample) if complete else None
        evaluated[station] = {
            "status": "evaluated_daily_sample" if complete else "insufficient_observed_days",
            "forecast_minimum_cm": predicted,
            "observed_days": len(sample),
            "observed_daily_minimum_cm": observed_min,
            "forecast_minus_daily_minimum_cm": predicted - observed_min if complete else None,
        }
    return {
        "type": "published_window_minimum",
        "publisher": "АЛБВВП, РЕЧ-22",
        "published_date": PUBLIC_ISSUE.isoformat(),
        "published_time_as_listed": "12:14:56",
        "published_timezone": "unspecified",
        "window_start": PUBLIC_ISSUE.isoformat(),
        "window_end": PUBLIC_END.isoformat(),
        "expected_days": expected_days,
        "source": PUBLIC_SOURCE,
        "stations": evaluated,
    }


def navigation_report(data_dir: Path, as_of: date | None = None) -> dict:
    """Replay information known by end of the cutoff date, defaulting to the last bulletin."""
    data, digest = _read_archive(data_dir)
    cutoff = as_of if as_of is not None else max((row.published for row in data), default=None)
    available = [row for row in data if cutoff is not None and row.published <= cutoff]
    rows = {name: [] for name in sorted(PUBLIC_MINIMA.keys() | {row.station for row in available})}
    for row in available:
        if not row.station or not row.station.strip() or not row.source or not row.source.strip():
            raise InvalidInput("hydro archive requires station name and source")
        rows[row.station].append(row)
    truth = {name: known_levels(values, cutoff) for name, values in rows.items()}
    stations = {name: _station_report(rows[name], values, cutoff) for name, values in truth.items()}
    available_dates = [row.published for row in available]
    if not available_dates:
        status = "insufficient_data"
    elif any(report["status"] == "archive_replay" for report in stations.values()):
        status = "archive_replay"
    else:
        status = "stale_latest_observation"
    return {
        "schema": "zavoz.yana-navigation-forecast.v1",
        "status": status,
        "as_of": cutoff.isoformat() if cutoff else None,
        "cutoff_basis": "end_of_publication_date",
        "horizons_days": list(HORIZONS),
        "archive": {
            "path": ARCHIVE.as_posix(),
            "sha256": digest,
            "published_rows": len(available),
            "first_publication": min(available_dates).isoformat() if available_dates else None,
            "last_publication": max(available_dates).isoformat() if available_dates else None,
            "unit_basis": "cm above station datum inferred from AT-442-r",
        },
        "stations": stations,
        "public_forecast": _public_forecast(cutoff, truth),
        "ice": {
            event: ice_window((), station="Усть-Куйга", event=event,
                              season=cutoff.year if cutoff else 2026, as_of=cutoff)
            for event in ("freeze_up", "breakup")
        },
        "passage_window": {
            "status": "insufficient_data", "window": None,
            "reason": "requires dated authority notices, channel depth and vessel clearance",
        },
        "eta": {
            "status": "insufficient_data", "arrival": None,
            "reason": "requires timestamped movement, waiting and arrival records",
        },
        "fuel_consumption": {
            "status": "insufficient_data", "litres": None,
            "reason": "requires timestamped bunker, vessel load and voyage telemetry",
        },
        "delivery_risk": brier(()) | {
            "probability": None,
            "reason": "requires paired pre-voyage forecasts and independent delivery outcomes",
        },
        "authorizes_navigation": False,
    }


class NavigationArchive:
    """Compatibility reports evaluated during startup, never fitted by HTTP reads."""

    def __init__(self, root):
        rows, _ = _read_archive(root)
        self.last = max((row.published for row in rows), default=None)
        meaningful = {date.min, PUBLIC_ISSUE} | {row.published for row in rows}
        self.cuts = sorted(meaningful)
        self.reports = {cut: navigation_report(root, cut) for cut in self.cuts}
        self.default = self.reports[self.last] if self.last else navigation_report(root)

    def at(self, cut):
        from bisect import bisect_right

        reference = self.cuts[bisect_right(self.cuts, cut) - 1]
        previous = self.reports[reference]
        if cut == reference:
            return previous
        stations = {}
        for name, row in previous["stations"].items():
            status = "stale_latest_observation" if row["last_observed"] else "insufficient_data"
            stations[name] = row | {"status": status, "point_forecasts": {
                str(horizon): {"status": status, "forecasts": {}} for horizon in HORIZONS}}
        return previous | {
            "as_of": cut.isoformat(),
            "status": ("stale_latest_observation" if previous["archive"]["published_rows"]
                       else "insufficient_data"),
            "stations": stations,
        }


def published_forecast(cut):
    return _public_forecast(cut, {station: {} for station in PUBLIC_MINIMA})
