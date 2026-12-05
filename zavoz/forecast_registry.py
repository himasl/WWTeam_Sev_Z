"""Portable, date-scoped forecast selection and offline Ridge training."""

from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import date
import argparse
import json
from math import isfinite
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from .domain import InvalidInput
from .forecast import DAY, Level
from .forecast_stage5 import (
    GaugeSeries, HORIZONS, MAX_TRAIN, MIN_TRAIN, MODELS, VERSION,
    comparison, fingerprint, fit_ridge, predict,
)

SELECTABLE_HORIZONS = (1, 2, 3)
OBSERVATIONS_SCHEMA = "zavoz.gauge-observations.v1"
MODEL_SCHEMA = "zavoz.portable-hydro-model.v1"
FORECAST_SCHEMA = "zavoz.portable-forecast.v1"
PROVENANCE = frozenset({"SYNTHETIC", "OBSERVED_PUBLIC", "OBSERVED_PRIVATE"})
TARGET = "water_level"
UNIT = "cm"
BASELINE = "persistence"
FALLBACK = "same_series_persistence"
LIMITATIONS = (
    "Daily gauge level above its declared datum",
    "End of publication date cutoff",
    "No navigation clearance or calibrated delivery risk",
)
KEY_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_OBSERVATIONS = 25_000


@dataclass(frozen=True)
class ForecastKey:
    target: str
    station_id: str
    source_id: str
    unit: str
    vertical_datum: str
    horizon_days: int

    @property
    def series_key(self):
        return self.station_id, self.source_id, self.unit, self.vertical_datum


@dataclass(frozen=True)
class ObservationSeries:
    station_id: str
    source_id: str
    unit: str
    vertical_datum: str
    provenance: str
    gauge: GaugeSeries | None

    @property
    def key(self):
        return self.station_id, self.source_id, self.unit, self.vertical_datum

    def snapshot_id(self, cut):
        # Bind the date-scoped readings to the scale and provenance of this series.
        gauge_id = self.gauge.snapshot_id(cut) if self.gauge else None
        return fingerprint([self.key, self.provenance, gauge_id])


def _object(raw, fields, label):
    if not isinstance(raw, dict) or set(raw) != set(fields):
        raise InvalidInput(f"invalid {label} fields")
    return raw


def _identifier(value):
    if not isinstance(value, str) or not KEY_PATTERN.fullmatch(value):
        raise InvalidInput("forecast identifiers must be stable ASCII keys")
    return value


def _date(value):
    if not isinstance(value, str):
        raise InvalidInput("forecast dates must be ISO calendar dates")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise InvalidInput("forecast dates must be ISO calendar dates") from exc
    if parsed.isoformat() != value:
        raise InvalidInput("forecast dates must use YYYY-MM-DD")
    return parsed


def _number(value, maximum=10**6):
    if type(value) not in (int, float) or abs(value) > maximum or not isfinite(value):
        raise InvalidInput(f"forecast values must be finite numbers within ±{maximum}")
    return float(value)


def _path(root, name):
    relative = Path(name)
    if relative.is_absolute() or ".." in relative.parts or relative.suffix != ".json":
        raise InvalidInput("forecast paths must be relative JSON files inside the data root")
    resolved_root = Path(root).resolve()
    resolved = (resolved_root / relative).resolve()
    if not resolved.is_relative_to(resolved_root):
        raise InvalidInput("forecast file escapes the data root")
    return resolved


def _unique_json_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InvalidInput("duplicate JSON field in forecast file")
    return result


def _read_json(root, name):
    path = _path(root, name)
    try:
        if not path.is_file():
            raise InvalidInput("forecast file does not exist or is not a regular file")
        with path.open("rb") as stream:
            raw = stream.read(MAX_JSON_BYTES + 1)
        if len(raw) > MAX_JSON_BYTES:
            raise InvalidInput("forecast file exceeds the 4 MiB limit")
        return json.loads(raw, object_pairs_hook=_unique_json_fields)
    except InvalidInput:
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise InvalidInput("cannot read forecast JSON file") from exc


def parse_observations(raw, allowed_provenance=PROVENANCE):
    _object(raw, ("schema", "station_id", "source_id", "unit", "vertical_datum",
                  "provenance", "observations"), "observation document")
    if raw["schema"] != OBSERVATIONS_SCHEMA or raw["unit"] != UNIT:
        raise InvalidInput("unsupported observation schema or gauge-level unit")
    station, source, datum = (
        _identifier(raw[field]) for field in ("station_id", "source_id", "vertical_datum")
    )
    provenance = _identifier(raw["provenance"])
    if provenance not in PROVENANCE or provenance not in allowed_provenance:
        raise InvalidInput("observation provenance is not allowed in this registry")
    values = raw["observations"]
    if not isinstance(values, list) or len(values) > MAX_OBSERVATIONS:
        raise InvalidInput("observations must be an array of at most 25000 entries")
    observed = []
    for row in values:
        _object(row, ("observed_at", "available_at", "level"), "observation")
        day, available = _date(row["observed_at"]), _date(row["available_at"])
        if day > available or date.max - day < max(HORIZONS) * DAY:
            raise InvalidInput("invalid observation or publication date")
        observed.append(Level(station, day, available, _number(row["level"]), UNIT, source))
    gauge = GaugeSeries(observed) if observed else None
    return ObservationSeries(station, source, UNIT, datum, provenance, gauge)


def _quality(gauge, horizon, validation_from, training_cutoff, pairs):
    if validation_from is None:
        return {"status": "not_evaluated", "limitations": ["No validation start supplied"]}

    training = [row for row in pairs if row[0] < validation_from]
    frozen = fit_ridge(training)
    scored, dates = [], []
    for origin in gauge.origins:
        if not validation_from <= origin <= training_cutoff:
            continue
        target = origin + horizon * DAY
        labels = gauge.revisions.get(target)
        level, features = gauge.features(origin)
        if not labels or labels[0].published > training_cutoff:
            continue
        estimates = predict(level, features, horizon, frozen)
        if all(name in estimates for name in MODELS):
            dates.append({"issued_at": origin.isoformat(), "valid_time": target.isoformat(),
                          "label_available_at": labels[0].published.isoformat()})
        scored.append({"actual": labels[0].value, "origin_level": level,
                       "predictions": estimates, "intervals": {}})
    stats = comparison(scored, MODELS)
    return {
        "status": "historical_holdout" if dates else "insufficient_common_dates",
        "validation_from": validation_from.isoformat(),
        "labels_available_through": training_cutoff.isoformat(),
        "frozen_training_pairs": frozen["n_train"] if frozen else 0,
        "frozen_last_label_available_at": frozen["last_label_available_at"] if frozen else None,
        "common_dates": dates, "comparison": stats,
        "limitations": ["Local historical evaluation only", "No probability or interval calibration",
                        "Deployment coefficients refit through training cutoff"],
    }


def train_artifact(series, horizon, *, training_cutoff, trained_at, valid_through,
                   available_at=None, valid_from=None, validation_from=None):
    """Fit one fixed coefficient set and optionally evaluate a chronological holdout."""
    available_at = trained_at if available_at is None else available_at
    valid_from = available_at if valid_from is None else valid_from
    if not (type(horizon) is int and horizon in HORIZONS):
        raise InvalidInput("unsupported training horizon")
    if not training_cutoff <= trained_at <= available_at <= valid_from <= valid_through:
        raise InvalidInput("training, publication and validity dates are out of order")
    if validation_from is not None and validation_from > training_cutoff:
        raise InvalidInput("validation must start on or before the training cutoff")
    if series.gauge is None:
        raise InvalidInput("no observations for training")
    pairs = sorted(pair for pair in series.gauge.training_pairs(horizon) if pair[0] <= training_cutoff)
    fitted = fit_ridge(pairs)
    if fitted is None:
        raise InvalidInput("insufficient published training pairs for Ridge")
    scope = ForecastKey(TARGET, *series.key, horizon)
    dataset_sha = series.snapshot_id(training_cutoff)
    version_id = fingerprint([asdict(scope), dataset_sha, training_cutoff.isoformat(),
                              trained_at.isoformat(), available_at.isoformat(),
                              valid_from.isoformat(), valid_through.isoformat(),
                              validation_from.isoformat() if validation_from else None])[:16]
    artifact = {
        "schema": MODEL_SCHEMA, "key": asdict(scope), "provenance": series.provenance,
        "model_id": "ridge_ar", "model_version": f"{VERSION}-{version_id}", "status": "research",
        "algorithm_version": VERSION, "trained_through": training_cutoff.isoformat(),
        "trained_at": trained_at.isoformat(), "available_at": available_at.isoformat(),
        "valid_from": valid_from.isoformat(), "valid_through": valid_through.isoformat(),
        "dataset_sha256": dataset_sha, "fallback_policy": FALLBACK, "fit": fitted,
        "quality": _quality(series.gauge, horizon, validation_from, training_cutoff, pairs),
    }
    return artifact | {"artifact_sha256": fingerprint(artifact)}


def _load_model(raw, series_by_key):
    _object(raw, ("schema", "key", "provenance", "model_id", "model_version", "status",
                  "algorithm_version", "trained_through", "trained_at", "available_at", "valid_from",
                  "valid_through", "dataset_sha256", "fallback_policy", "fit", "quality",
                  "artifact_sha256"), "model artifact")
    if (raw["schema"] != MODEL_SCHEMA or raw["algorithm_version"] != VERSION
            or raw["model_id"] != "ridge_ar" or raw["status"] != "research"
            or raw["fallback_policy"] != FALLBACK):
        raise InvalidInput("unsupported forecast artifact version, method or policy")
    _identifier(raw["model_version"])
    key_payload = _object(raw["key"], ForecastKey.__dataclass_fields__, "forecast model key")
    key = ForecastKey(**key_payload)
    if (key.target != TARGET or key.unit != UNIT or type(key.horizon_days) is not int
            or key.horizon_days not in HORIZONS):
        raise InvalidInput("unsupported forecast artifact target, unit or horizon")
    for value in (key.station_id, key.source_id, key.vertical_datum):
        _identifier(value)
    series = series_by_key.get(key.series_key)
    if series is None or raw["provenance"] != series.provenance:
        raise InvalidInput("model artifact does not match an allowed observation series")
    cutoff, trained, published, start, end = (
        _date(raw[name]) for name in ("trained_through", "trained_at", "available_at",
                                     "valid_from", "valid_through")
    )
    if not cutoff <= trained <= published <= start <= end:
        raise InvalidInput("model artifact dates are out of order")
    if series.snapshot_id(cutoff) != raw["dataset_sha256"]:
        raise InvalidInput("forecast artifact training data no longer matches the observation snapshot")
    fit = _object(raw["fit"], ("offset", "slope", "n_train", "last_label_available_at"), "Ridge fit")
    if (not isinstance(fit["slope"], list) or len(fit["slope"]) != 2 or type(fit["n_train"]) is not int
            or not MIN_TRAIN <= fit["n_train"] <= MAX_TRAIN or _date(fit["last_label_available_at"]) > cutoff):
        raise InvalidInput("invalid Ridge weights or training metadata")
    for value in [fit["offset"], *fit["slope"]]:
        _number(value, maximum=10**14)
    payload = {field: value for field, value in raw.items() if field != "artifact_sha256"}
    if not isinstance(raw["quality"], dict) or fingerprint(payload) != raw["artifact_sha256"]:
        raise InvalidInput("forecast artifact integrity check failed")
    return key, raw


class ForecastRegistry:
    """A registry owns one scope of files; callers enforce binding and access policy."""

    def __init__(self):
        self._series = {}
        self._models = {}

    @classmethod
    def load(cls, root, *, observation_files=(), model_files=(), allowed_provenance=None):
        instance = cls()
        allowed = PROVENANCE if allowed_provenance is None else frozenset(allowed_provenance)
        for file in observation_files:
            series = parse_observations(_read_json(root, file), allowed)
            if series.key in instance._series:
                raise InvalidInput("duplicate observation series")
            instance._series[series.key] = series
        versions = set()
        for file in model_files:
            try:
                key, raw = _load_model(_read_json(root, file), instance._series)
            except InvalidInput:
                raise
            except (TypeError, ValueError, RecursionError) as exc:
                raise InvalidInput("invalid forecast model artifact") from exc
            version = (key, raw["model_id"], raw["model_version"])
            if version in versions:
                raise InvalidInput("duplicate forecast artifact version")
            versions.add(version)
            instance._models.setdefault(key, []).append(raw)
        return instance

    def _active_model(self, key, as_of):
        cutoff = as_of.isoformat()
        eligible = (model for model in self._models.get(key, ())
                    if model["available_at"] <= cutoff
                    and model["valid_from"] <= cutoff <= model["valid_through"])
        return max(eligible, default=None, key=lambda model: (
            model["available_at"], model["trained_at"], model["model_version"]
        ))

    def catalog(self, as_of: date, *, keys=None) -> list[dict]:
        if keys is None:
            keys = (ForecastKey(TARGET, *key, horizon) for key in sorted(self._series)
                    for horizon in SELECTABLE_HORIZONS)
        entries = []
        for key in keys:
            series = self._series.get(key.series_key)
            if series is None or key.target != TARGET or key.horizon_days not in SELECTABLE_HORIZONS:
                continue
            entries.append(asdict(key) | {
                "model_id": BASELINE, "model_version": VERSION, "status": "baseline",
                "provenance": series.provenance, "fallback_policy": FALLBACK,
                "artifact_sha256": None, "quality": {"status": "not_evaluated"},
            })
            artifact = self._active_model(key, as_of)
            if artifact is not None:
                entries.append(asdict(key) | {
                    field: deepcopy(value) for field, value in artifact.items()
                    if field not in {"key", "fit", "schema"}
                })
        return entries

    def forecast(self, key: ForecastKey, as_of: date, model_id=None) -> dict:
        if type(as_of) is not date:
            raise InvalidInput("forecast as_of must be a calendar date")
        date_text = as_of.isoformat()
        output = asdict(key) | {
            "schema": FORECAST_SCHEMA, "as_of": date_text, "issued_at": date_text,
            "available_at": None, "valid_time": None, "observation_time": None,
            "status": "unavailable", "point": None, "interval": None, "model_id": None,
            "model_version": None, "model_status": "unavailable", "artifact_sha256": None,
            "dataset_sha256": None, "provenance": None, "quality": None,
            "fallback": {"policy": FALLBACK, "used": False, "reason": None},
            "reason": None, "limitations": list(LIMITATIONS), "authorizes_navigation": False,
        }
        if (key.target != TARGET or key.unit != UNIT or type(key.horizon_days) is not int
                or key.horizon_days not in SELECTABLE_HORIZONS):
            return output | {"reason": "unsupported_target_unit_or_horizon"}
        if date.max - as_of < key.horizon_days * DAY:
            raise InvalidInput("forecast valid date is outside the calendar")
        output["valid_time"] = (as_of + key.horizon_days * DAY).isoformat()
        series = self._series.get(key.series_key)
        if series is None:
            return output | {"reason": "no_matching_series"}
        output.update(provenance=series.provenance, dataset_sha256=series.snapshot_id(as_of))
        gauge = series.gauge
        if gauge is None:
            return output | {"reason": "no_observation_available"}

        level, features = gauge.features(as_of)
        if level is None:
            newest = max((row.observed for row in gauge.rows if row.published <= as_of), default=None)
            if newest is None:
                return output | {"reason": "no_observation_available"}
            return output | {"status": "stale", "reason": "missing_as_of_observation",
                             "observation_time": newest.isoformat()}

        output.update(status="available", point=level, observation_time=date_text,
                      available_at=date_text, model_id=BASELINE, model_version=VERSION,
                      model_status="baseline", quality={"status": "not_evaluated"})
        if model_id in (None, BASELINE):
            return output

        artifact = self._active_model(key, as_of) if model_id == "ridge_ar" else None
        if model_id == "local_drift" and features is not None:
            return output | {"model_id": model_id,
                             "point": predict(level, features, key.horizon_days, None)[model_id]}
        if artifact and features is not None:
            return output | {
                "model_id": artifact["model_id"], "model_version": artifact["model_version"],
                "model_status": artifact["status"], "artifact_sha256": artifact["artifact_sha256"],
                "quality": deepcopy(artifact["quality"]),
                "point": predict(level, features, key.horizon_days, artifact["fit"])[model_id],
            }
        reason = "insufficient_recent_features" if artifact or model_id == "local_drift" else "no_applicable_model"
        return output | {"fallback": {"policy": FALLBACK, "used": True, "reason": reason}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--observations", required=True, help="relative observation JSON path")
    parser.add_argument("--output", required=True, help="relative model JSON path")
    parser.add_argument("--horizon", type=int, choices=HORIZONS, required=True)
    parser.add_argument("--training-cutoff", type=_date, required=True)
    parser.add_argument("--trained-at", type=_date, required=True)
    parser.add_argument("--available-at", type=_date)
    parser.add_argument("--valid-from", type=_date, help="first issue date for operational selection")
    parser.add_argument("--valid-through", type=_date, required=True,
                        help="last issue date for operational selection")
    parser.add_argument("--validation-from", type=_date)
    args = parser.parse_args()
    temporary = None
    try:
        destination = _path(args.data_root, args.output)
        if destination == _path(args.data_root, args.observations):
            raise InvalidInput("model output must differ from the observation input")
        series = parse_observations(_read_json(args.data_root, args.observations))
        artifact = train_artifact(
            series, args.horizon, training_cutoff=args.training_cutoff, trained_at=args.trained_at,
            available_at=args.available_at, valid_from=args.valid_from, valid_through=args.valid_through,
            validation_from=args.validation_from,
        )
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(artifact, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
        temporary.replace(destination)
        temporary = None
        print(artifact["artifact_sha256"])
    except (InvalidInput, OSError) as exc:
        parser.exit(1, f"Forecast training failed: {exc}\n")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
