from dataclasses import replace
from datetime import date, timedelta
import json
from pathlib import Path
import subprocess
import sys

import pytest

from zavoz.domain import InvalidInput
from zavoz.forecast_registry import (
    ForecastKey, ForecastRegistry, OBSERVATIONS_SCHEMA, parse_observations, train_artifact,
)

START = date(2027, 6, 1)
KEY = ForecastKey("water_level", "sample-gauge", "source-a", "cm", "datum-1", 1)


def day(number):
    return START + timedelta(days=number - 1)


def fixture_data(days=19):
    return {
        "schema": OBSERVATIONS_SCHEMA, "station_id": KEY.station_id, "source_id": KEY.source_id,
        "vertical_datum": KEY.vertical_datum, "unit": KEY.unit, "provenance": "SYNTHETIC",
        "observations": [
            {"observed_at": day(n).isoformat(), "available_at": day(n).isoformat(), "level": 200 - n**1.25}
            for n in range(1, days + 1)
        ],
    }


def save(root, name, data):
    (root / name).write_text(json.dumps(data), encoding="utf-8")


def fit(data):
    return train_artifact(
        parse_observations(data), 1, training_cutoff=day(13), trained_at=day(14),
        available_at=day(15), valid_from=day(16), valid_through=day(17), validation_from=day(9),
    )


def test_exact_scope_required_and_unavailable_does_not_inherit_other_forecasts(tmp_path):
    save(tmp_path, "gauges.json", fixture_data())
    registry = ForecastRegistry.load(tmp_path, observation_files=("gauges.json",))
    valid = registry.forecast(KEY, day(10))
    assert valid["status"] == "available" and valid["model_id"] == "persistence"
    assert valid["point"] == pytest.approx(200 - 10**1.25)
    assert valid["provenance"] == "SYNTHETIC"
    assert valid["valid_time"] == day(11).isoformat()
    assert registry.forecast(KEY, day(10), "local_drift")["point"] != valid["point"]
    two_day = registry.forecast(replace(KEY, horizon_days=2), day(10))
    assert two_day["status"] == "available"
    assert two_day["valid_time"] == day(12).isoformat()
    for change in (
        {"source_id": "unregistered-source"}, {"station_id": "another-river"},
        {"target": "channel_depth"}, {"unit": "m"}, {"vertical_datum": "other-zero"}, {"horizon_days": 4},
    ):
        query = registry.forecast(replace(KEY, **change), day(10), "ridge_ar")
        assert query["status"] == "unavailable"
        assert query["point"] is None and query["dataset_sha256"] is None
        assert query["authorizes_navigation"] is False
    assert registry.forecast(KEY, day(20))["status"] == "stale"
    assert registry.forecast(KEY, day(20))["point"] is None
    assert registry.forecast(KEY, day(0))["reason"] == "no_observation_available"
    assert registry.catalog(day(10), keys=[replace(KEY, source_id="another")]) == []


@pytest.mark.parametrize("release, expected", (
    (14, "baseline"), (15, "baseline"), (16, "research"), (17, "research"), (18, "baseline"),
))
def test_offline_artifact_is_available_only_for_matching_dates_and_horizon(tmp_path, release, expected):
    data = fixture_data()
    artifact = fit(data)
    save(tmp_path, "gauges.json", data)
    save(tmp_path, "fit.json", artifact)
    registry = ForecastRegistry.load(
        tmp_path, observation_files=("gauges.json",), model_files=("fit.json",),
        allowed_provenance={"SYNTHETIC"},
    )
    choice = registry.forecast(KEY, day(release), "ridge_ar")
    active = expected == "research"
    assert choice["status"] == "available"
    assert choice["model_status"] == expected
    assert choice["artifact_sha256"] == (artifact["artifact_sha256"] if active else None)
    assert choice["fallback"]["used"] is not active
    assert registry.forecast(KEY, day(release))["model_id"] == "persistence"
    other_horizon = registry.forecast(replace(KEY, horizon_days=3), day(release), "ridge_ar")
    assert other_horizon["model_id"] == "persistence" and other_horizon["fallback"]["used"]
    assert {row["status"] for row in registry.catalog(day(release), keys=[KEY])} == (
        {"baseline", "research"} if active else {"baseline"}
    )


def test_validation_is_fixed_chronological_and_future_values_do_not_change_model(tmp_path):
    data = fixture_data()
    artifact = fit(data)
    quality = artifact["quality"]
    assert quality["frozen_last_label_available_at"] < quality["validation_from"]
    assert quality["comparison"]["common_dates"] == len(quality["common_dates"]) == 4
    for row in quality["common_dates"]:
        assert (quality["validation_from"] <= row["issued_at"] < row["valid_time"]
                <= row["label_available_at"] <= artifact["trained_through"])
    for row in data["observations"]:
        if row["available_at"] > artifact["trained_through"]:
            row["level"] *= 2
    assert fit(data) == artifact
    save(tmp_path, "updated.json", data)
    save(tmp_path, "fit.json", artifact)
    registry = ForecastRegistry.load(tmp_path, observation_files=("updated.json",), model_files=("fit.json",))
    assert registry.forecast(KEY, day(16), "ridge_ar")["model_status"] == "research"
    data["observations"][0]["level"] += 1
    save(tmp_path, "updated.json", data)
    with pytest.raises(InvalidInput, match="training data"):
        ForecastRegistry.load(tmp_path, observation_files=("updated.json",), model_files=("fit.json",))


def test_ingestion_rejects_bad_schema_records_scope_and_paths(tmp_path):
    directory = tmp_path / "private"
    directory.mkdir()
    data = fixture_data()
    save(tmp_path, "outside.json", data)
    save(directory, "gauges.json", data)
    (directory / "alias.json").symlink_to(tmp_path / "outside.json")
    for path in ("../outside.json", str(tmp_path / "outside.json"), "alias.json"):
        with pytest.raises(InvalidInput, match="data root"):
            ForecastRegistry.load(directory, observation_files=(path,))
    with pytest.raises(InvalidInput, match="provenance"):
        ForecastRegistry.load(directory, observation_files=("gauges.json",),
                              allowed_provenance={"OBSERVED_PUBLIC"})
    with pytest.raises(InvalidInput, match="duplicate observation series"):
        ForecastRegistry.load(directory, observation_files=("gauges.json", "gauges.json"))
    for change in (
        {"level": True}, {"level": float("inf")}, {"level": "456"},
        {"available_at": "2027-06-01T01:00:00"}, {"available_at": "2027-05-01"}, {"unit": "m"},
    ):
        altered = data | {"observations": [data["observations"][0] | change]}
        with pytest.raises(InvalidInput):
            parse_observations(altered)
    for altered in (
        data | {"provenance": []},
        data | {"observations": [data["observations"][0]] * 2},
        data | {"unit": "m"},
    ):
        with pytest.raises(InvalidInput):
            parse_observations(altered)


def test_late_publication_and_revisions_are_separate_from_observed_date(tmp_path):
    data = fixture_data()
    data["observations"][2]["available_at"] = day(4).isoformat()
    prior = parse_observations(data)
    revision = {"observed_at": day(2).isoformat(), "available_at": day(4).isoformat(), "level": 300}
    data["observations"].append(revision)
    after = parse_observations(data)
    assert after.snapshot_id(day(3)) == prior.snapshot_id(day(3))
    assert after.snapshot_id(day(4)) != prior.snapshot_id(day(4))
    save(tmp_path, "observed.json", data)
    registry = ForecastRegistry.load(tmp_path, observation_files=("observed.json",))
    missing = registry.forecast(KEY, day(3))
    assert missing["status"] == "stale" and missing["observation_time"] == day(2).isoformat()
    assert registry.forecast(KEY, day(4), "local_drift")["model_id"] == "local_drift"
    with pytest.raises(InvalidInput, match="insufficient published training pairs"):
        fit(fixture_data(2))


def test_offline_cli_writes_an_artifact_the_registry_can_load(tmp_path):
    save(tmp_path, "gauges.json", fixture_data())
    command = [
        sys.executable, "-m", "zavoz.forecast_registry", "--data-root", str(tmp_path),
        "--observations", "gauges.json", "--output", "fit.json", "--horizon", "1",
        "--training-cutoff", day(13).isoformat(), "--trained-at", day(14).isoformat(),
        "--valid-through", day(17).isoformat(), "--validation-from", day(9).isoformat(),
    ]
    completed = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], check=True,
                               text=True, capture_output=True)
    artifact = json.loads((tmp_path / "fit.json").read_text(encoding="utf-8"))
    assert completed.stdout.strip() == artifact["artifact_sha256"]
    registry = ForecastRegistry.load(tmp_path, observation_files=("gauges.json",), model_files=("fit.json",))
    assert registry.forecast(KEY, day(16), "ridge_ar")["artifact_sha256"] == completed.stdout.strip()
    artifact["fit"]["offset"] = 0
    save(tmp_path, "fit.json", artifact)
    with pytest.raises(InvalidInput, match="integrity"):
        ForecastRegistry.load(tmp_path, observation_files=("gauges.json",), model_files=("fit.json",))
