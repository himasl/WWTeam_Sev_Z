"""Full-season, non-operational RECH-22 depth archive trajectory."""

import csv
from datetime import date, timedelta
from math import isfinite
from pathlib import Path
from statistics import quantiles
from urllib.parse import urlparse

from .domain import InvalidInput


REACHES = {
    "batagay-adycha": "Батагай — устье р. Адыча",
    "adycha-ust-kuyga": "устье р. Адыча — Усть-Куйга",
    "ust-kuyga-severny": "Усть-Куйга — Северный",
    "severny-nizhneyansk": "Северный — Нижнеянск",
    "nizhneyansk-udey": "Нижнеянск — Уэдей",
    "udey-yana-gulf": "Уэдей — залив Янский",
}
HORIZONS = (1, 2, 3)
MIN_CALIBRATION_ERRORS = 10
SOURCE_KIND = "official_rech22_bulletin"


def _read_rows(path: Path) -> list[dict]:
    records = []
    seen = set()
    with path.open(newline="", encoding="utf-8-sig") as file:
        for row in csv.DictReader(file):
            if row["extraction_status"] != "parsed":
                continue
            if row["reach_id"] not in REACHES or row["reach"] != REACHES[row["reach_id"]]:
                raise InvalidInput("unknown reach in the extended RECH-22 archive")
            published = date.fromisoformat(row["published_date"])
            bulletin = date.fromisoformat(row["bulletin_date"])
            if published != bulletin:
                raise InvalidInput("bulletin date and publication date differ")
            if row["depth_relation"] not in {"=", ">"}:
                raise InvalidInput("unsupported depth relation in the RECH-22 archive")
            try:
                depth = float(row["depth_cm"])
                width = float(row["width_m"])
            except ValueError as error:
                raise InvalidInput("invalid numeric depth or width in the RECH-22 archive") from error
            source = row["source_pdf_url"]
            digest = row["source_pdf_sha256"]
            if (
                not isfinite(depth) or depth < 0 or not isfinite(width) or width <= 0
                or urlparse(source).scheme != "https"
                or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest.lower())
            ):
                raise InvalidInput("invalid source or measurement in the RECH-22 archive")
            key = row["reach_id"], bulletin
            if key in seen:
                raise InvalidInput("duplicate reach/date in the RECH-22 archive")
            seen.add(key)
            records.append({
                "reach_id": row["reach_id"],
                "reach": row["reach"],
                "bulletin_date": bulletin,
                "published_date": published,
                "sounding_location": row["sounding_location"],
                "depth_relation": row["depth_relation"],
                "depth_cm": depth,
                "width_m": width,
                "source_pdf_url": source,
                "source_pdf_sha256": digest,
                "page": row["page"],
            })
    return sorted(records, key=lambda row: (row["reach_id"], row["published_date"]))


def _predict(exact_rows: list[dict], issue: date, target: date, method: str) -> tuple[float, bool] | None:
    visible = [row for row in exact_rows if row["published_date"] <= issue
               and row["bulletin_date"] <= issue and row["depth_relation"] == "="]
    if not visible:
        return None
    latest = visible[-1]
    if method == "persistence" or len(visible) < 3:
        return latest["depth_cm"], method == "trend" and len(visible) < 3
    if method != "trend":
        raise InvalidInput("unknown extended depth forecast method")
    prior = visible[-3]
    elapsed = (latest["bulletin_date"] - prior["bulletin_date"]).days
    if elapsed <= 0:
        return latest["depth_cm"], True
    lead = (target - latest["bulletin_date"]).days
    return max(0.0, latest["depth_cm"] +
               (latest["depth_cm"] - prior["depth_cm"]) / elapsed * lead), False


def _rolling_margin(rows: list[dict], issue: date, method: str, horizon: int) -> dict:
    exact = [row for row in rows if row["depth_relation"] == "="]
    actual = {row["bulletin_date"]: row for row in exact}
    errors = []
    for origin in sorted(actual):
        if origin >= issue:
            break
        target = origin + timedelta(days=horizon)
        observation = actual.get(target)
        if observation is None or observation["published_date"] >= issue:
            continue
        prediction = _predict(exact, origin, target, method)
        if prediction is not None:
            errors.append(prediction[0] - observation["depth_cm"])
    if len(errors) < MIN_CALIBRATION_ERRORS:
        return {
            "status": "insufficient_history",
            "margin_cm": None,
            "sample_count": len(errors),
            "basis": "one-sided historical overprediction q90; minimum 10 matured exact pairs",
        }
    margin = max(0.0, quantiles(errors, n=10, method="inclusive")[8])
    return {
        "status": "estimated",
        "margin_cm": margin,
        "sample_count": len(errors),
        "basis": "one-sided q90 of prior forecast overprediction; single 2026 season",
    }


def _backtest_metrics(rows: list[dict], reach_id: str) -> list[dict]:
    exact = [
        row for row in rows
        if row["reach_id"] == reach_id and row["depth_relation"] == "="
    ]
    metrics = []
    for method in ("persistence", "trend"):
        for horizon in HORIZONS:
            errors = []
            for observation in exact:
                target = observation["bulletin_date"]
                issue = target - timedelta(days=horizon)
                prediction = _predict(rows, issue, target, method)
                if prediction is not None:
                    errors.append(prediction[0] - observation["depth_cm"])
            metrics.append({
                "method": method,
                "horizon_days": horizon,
                "sample_count": len(errors),
                "mae_cm": (
                    round(sum(abs(error) for error in errors) / len(errors), 3)
                    if errors else None
                ),
                "rmse_cm": (
                    round((sum(error * error for error in errors) / len(errors)) ** 0.5, 3)
                    if errors else None
                ),
                "bias_cm_predicted_minus_actual": (
                    round(sum(errors) / len(errors), 3) if errors else None
                ),
                "scope": "full 2026 season retrospective; diagnostic only, not forecast input",
            })
    return metrics


def extended_depth_trajectory(
    path: Path,
    reach_id: str,
    as_of: date,
    horizon_days: int = 3,
) -> dict:
    if reach_id not in REACHES:
        raise InvalidInput("unknown extended RECH-22 reach")
    if type(horizon_days) is not int or horizon_days not in HORIZONS:
        raise InvalidInput("horizon must be 1–3 days")
    records = [row for row in _read_rows(path) if row["reach_id"] == reach_id]
    visible = [row for row in records if row["published_date"] <= as_of]
    exact = [row for row in visible if row["depth_relation"] == "="]
    forecasts = []
    for method in ("persistence", "trend"):
        for horizon in range(1, horizon_days + 1):
            target = as_of + timedelta(days=horizon)
            point = _predict(records, as_of, target, method)
            if point is None:
                forecasts.append({
                    "method": method,
                    "horizon_days": horizon,
                    "target_date": target.isoformat(),
                    "status": "unavailable",
                    "depth_cm": None,
                    "fallback_to_persistence": False,
                    "uncertainty_margin_cm": None,
                    "margin_status": "unavailable",
                    "margin_sample_count": 0,
                    "planning_lower_depth_cm": None,
                })
                continue
            depth, fallback = point
            margin = _rolling_margin(records, as_of, method, horizon)
            forecasts.append({
                "method": method,
                "horizon_days": horizon,
                "target_date": target.isoformat(),
                "status": "available",
                "depth_cm": round(depth, 3),
                "fallback_to_persistence": fallback,
                "uncertainty_margin_cm": (
                    None if margin["margin_cm"] is None else round(margin["margin_cm"], 3)
                ),
                "margin_status": margin["status"],
                "margin_sample_count": margin["sample_count"],
                "margin_basis": margin["basis"],
                "planning_lower_depth_cm": (
                    None if margin["margin_cm"] is None
                    else round(max(0.0, depth - margin["margin_cm"]), 3)
                ),
            })
    history = [
        {
            "bulletin_date": row["bulletin_date"].isoformat(),
            "published_date": row["published_date"].isoformat(),
            "sounding_location": row["sounding_location"],
            "depth_relation": row["depth_relation"],
            "depth_cm": row["depth_cm"],
            "width_m": row["width_m"],
            "source_pdf_url": row["source_pdf_url"],
            "source_pdf_sha256": row["source_pdf_sha256"],
            "page": row["page"],
        }
        for row in visible
    ]
    return {
        "schema": "zavoz.stage9.extended-depth-trajectory.v1",
        "as_of": as_of.isoformat(),
        "selected_reach": reach_id,
        "reach_label": REACHES[reach_id],
        "history": history,
        "known_through": history[-1]["published_date"] if history else None,
        "exact_training_rows": len(exact),
        "forecasts": forecasts,
        "quality_metrics": _backtest_metrics(records, reach_id),
        "data_provenance": {
            "source": SOURCE_KIND,
            "data_range": (
                [records[0]["published_date"].isoformat(), records[-1]["published_date"].isoformat()]
                if records else None
            ),
            "archive_scope": "published bulletin rows; lower-bound measurements remain censored",
            "model_metrics_are_operationally_validated": False,
        },
        "quality": "single-season archive replay; not independent operational validation",
        "depth_note": "Rows marked '>' are lower bounds; shown as reported but excluded from point forecasts and calibration.",
        "margin_note": "Uncertainty margin is separate from under-keel clearance; no vessel/UKC is asserted.",
        "operationally_authorized": False,
    }
