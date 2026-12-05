"""Stage 9 archive product; public records never come from another tenant's store."""
from datetime import date
from functools import lru_cache
from pathlib import Path

from .forecast import DAY, Level
from .forecast_stage5 import GaugeSeries, fingerprint
from .forecast_stage9 import GAUGES, HYDRO_MODELS, ice_trajectory, water_trajectory
from .forecast_stage91 import VALIDATE_FROM
from .stage9_data import catalogue, depth_observations, gauge_series
from .stage9_transport import ForecastPoint
from .stage93_corridor import SOURCE_CSV

REACHES = {
    "yana-nizhneyansk": "severny-nizhneyansk",
    "yana-severny": "severny-nizhneyansk",
    "yana-ust-kuyga": "ust-kuyga-severny",
}


@lru_cache(maxsize=2)
def checked_dataset(path: Path):
    dataset = catalogue(path)
    return dataset, {key: gauge_series(dataset, key) for key in GAUGES}


def _forecast_points(station, gauge, cut, horizon, fingerprint_id, train_before, *, depth=False):
    days = water_trajectory(gauge, cut, horizon, depth=depth, train_before=train_before)
    field = "fairway_depth_cm" if depth else "water_level_cm"
    report = []
    for day in days:
        for name, value in day["models"].items():
            sources = ()
            if depth:
                version = "depth.v1"
            else:
                version = "stage9.v2" if name in HYDRO_MODELS[2:] else "stage9.v1"
            if value["point_cm"] is not None:
                sources = tuple(dict.fromkeys(gauge.visible(cut - offset * DAY, cut).source
                                              for offset in (range(1) if name == "persistence" else range(3))))
            report.append(ForecastPoint(
                station_id=station, segment_id=REACHES[station], issue_date=cut, available_on=cut,
                target_date=day["target_date"], horizon_days=day["horizon_days"], status=value["status"],
                provenance="MODEL_ON_PUBLIC_OBSERVATIONS",
                model_version=f"{name}.{version}:{fingerprint_id[:16]}", sources=sources,
                **{field: value["point_cm"]},
            ).model_dump(mode="json"))
    return report


@lru_cache(maxsize=2)
def _archive_depths(data_dir):
    dataset, _ = checked_dataset(data_dir)
    return depth_observations(data_dir / SOURCE_CSV, dataset["spot_depths"])


def archived_trajectory(data_dir, station, cut, horizon):
    dataset, series = checked_dataset(data_dir)
    gauge = series[station]
    if cut is None:
        cut = gauge.days[-1] if gauge else date.fromisoformat(max(row["observation_date"] for row in dataset["levels"]))
    report = _forecast_points(station, gauge, cut, horizon, dataset["fingerprint"], VALIDATE_FROM)
    ice = [row for row in dataset["ice_events"] if row["station_id"] == GAUGES[station]
           and row["available_at"] <= str(cut)]
    observations = []
    if gauge:
        for offset in range(13, -1, -1):
            day = cut - offset * DAY
            if (row := gauge.visible(day, cut)) is not None:
                observations.append({"day": str(day), "level_cm": row.value, "source": row.source})
    reach = "Усть-Куйга — Северный" if station == "yana-ust-kuyga" else "Северный — Нижнеянск"
    depths = [row for row in _archive_depths(data_dir) if row["reach"] == reach and row["published_date"] <= str(cut)]
    depth_series = GaugeSeries([
        Level(station, date.fromisoformat(row["observed_date"]), date.fromisoformat(row["published_date"]),
              row["depth_cm"], "cm", row["source_pdf_url"]) for row in depths
    ]) if depths else None
    depth_points = _forecast_points(station, depth_series, cut, horizon, fingerprint(depths), cut, depth=True)
    return {"schema": "zavoz.stage9.forecast-trajectory.v1", "as_of": str(cut), "stations": GAUGES,
            "selected_station": station, "points": report, "data_fingerprint": dataset["fingerprint"],
            "coverage": dataset["level_coverage"][station],
            "quality": "archive_replay_only", "learned_models_from": str(VALIDATE_FROM),
            "depth_status": "available" if any(row["status"] == "available" for row in depth_points) else "unavailable",
            "depth_reach": reach, "depth_points": depth_points, "ice_status": "unavailable",
            "observations": observations, "spot_depths": depths, "ice_events": ice,
            "ice_trajectory": ice_trajectory((), cut, horizon),
            "operationally_authorized": False}
