"""Stage 9 archive product; public records never come from another tenant's store."""
from datetime import date
from functools import lru_cache
from pathlib import Path

from .forecast import DAY
from .forecast_stage9 import GAUGES, ice_trajectory, water_trajectory
from .stage9_data import catalogue, gauge_series
from .stage9_transport import ForecastPoint

REACHES = {
    "yana-nizhneyansk": "severny-nizhneyansk",
    "yana-severny": "severny-nizhneyansk",
    "yana-ust-kuyga": "ust-kuyga-severny",
}


@lru_cache(maxsize=2)
def checked_dataset(path: Path):
    dataset = catalogue(path)
    return dataset, {key: gauge_series(dataset, key) for key in GAUGES}


def archived_trajectory(data_dir, station, cut, horizon):
    dataset, series = checked_dataset(data_dir)
    gauge = series[station]
    if cut is None:
        cut = gauge.days[-1] if gauge else date.fromisoformat(max(row["observation_date"] for row in dataset["levels"]))
    days = water_trajectory(gauge, cut, horizon)
    report = []
    for day in days:
        for name, value in day["models"].items():
            sources = ()
            if value["point_cm"] is not None:
                sources = tuple(dict.fromkeys(gauge.visible(cut - offset * DAY, cut).source
                                              for offset in (range(1) if name == "persistence" else range(3))))
            report.append(ForecastPoint(
                station_id=station, segment_id=REACHES[station], issue_date=cut, available_on=cut,
                target_date=day["target_date"], horizon_days=day["horizon_days"], status=value["status"],
                water_level_cm=value["point_cm"], provenance="MODEL_ON_PUBLIC_OBSERVATIONS",
                model_version=f"{name}.stage9.v1:{dataset['fingerprint'][:16]}", sources=sources,
            ).model_dump(mode="json"))
    ice = [row for row in dataset["ice_events"] if row["station_id"] == GAUGES[station]
           and row["available_at"] <= str(cut)]
    observations = []
    if gauge:
        for offset in range(13, -1, -1):
            day = cut - offset * DAY
            if (row := gauge.visible(day, cut)) is not None:
                observations.append({"day": str(day), "level_cm": row.value, "source": row.source})
    reach = "Усть-Куйга — Северный" if station == "yana-ust-kuyga" else "Северный — Нижнеянск"
    depths = [row for row in dataset["spot_depths"] if row["reach"] == reach and row["published_date"] <= str(cut)]
    return {"schema": "zavoz.stage9.forecast-trajectory.v1", "as_of": str(cut), "stations": GAUGES,
            "selected_station": station, "points": report, "data_fingerprint": dataset["fingerprint"],
            "coverage": dataset["level_coverage"][station],
            "quality": "archive_replay_only", "depth_status": "unavailable", "ice_status": "unavailable",
            "observations": observations, "spot_depths": depths, "ice_events": ice,
            "ice_trajectory": ice_trajectory((), cut, horizon),
            "operationally_authorized": False}
