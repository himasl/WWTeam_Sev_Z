from datetime import date, timedelta
from pathlib import Path
import shutil

import pytest

from research.stage5_replay import STATION, classify, create_case
from zavoz.corridor import load
from zavoz.forecast import Level
from zavoz.forecast_products import ARTIFACT, ForecastProducts, SUPPLEMENT, station_series
from zavoz.forecast_stage5 import GaugeSeries, calibrated_range, comparison, level_products, rolling, train
from zavoz.navigation_forecast import ARCHIVE, NavigationArchive, navigation_report
from zavoz.optimization import solve
from zavoz.simulation import evaluate

ROOT = Path(__file__).resolve().parents[1] / "data" / "yana"
START = date(2026, 8, 1)


def series_row(i, value, *, lag=0):
    day = START + timedelta(days=i)
    return Level(STATION, day, day + timedelta(days=lag), value, "cm", "unit fixture")


def test_late_labels_and_revisions_do_not_change_as_of_model_or_prediction():
    old = [series_row(i, 600 - i * 6 + i % 3) for i in range(16)]
    corrected = [*old, series_row(7, 320, lag=7), series_row(4, 800, lag=13),
                 series_row(18, 30)]
    cut = START + timedelta(days=13)
    original, newer = GaugeSeries(old), GaugeSeries(corrected)
    left, _ = train({STATION: original}, {})
    right, _ = train({STATION: newer}, {})
    left_at = level_products(original, left["models"][STATION], cut, 1)
    right_at = level_products(newer, right["models"][STATION], cut, 1)
    assert left_at == right_at
    assert left["artifact_sha256"] != right["artifact_sha256"]
    assert newer.features(START + timedelta(days=8)) == original.features(START + timedelta(days=8))
    _, observations = rolling(newer, 3)
    assert all(row["ridge_last_label_at"] is None or row["ridge_last_label_at"] <= row["issued_at"]
               for row in observations)


def test_common_cohorts_and_stale_points():
    rows = [series_row(i, 500 - i * 3) for i in range(16) if i != 10]
    sample = GaugeSeries(rows)
    stored, scored = rolling(sample, 1)
    result = comparison(scored, ("persistence", "local_drift", "ridge_ar"))
    assert 0 < result["common_dates"] < result["candidate_dates"]
    assert all(item["n"] == result["common_dates"] for item in result["metrics"].values())
    assert result["metrics"]["local_drift"]["mae"] == 0
    predictions = level_products(sample, {"1": {"fits": stored}}, START + timedelta(days=10), 1)
    assert all(row["status"] == "stale" and row["point"] is None for row in predictions)


def test_intervals_use_only_available_nonoverlapping_residuals():
    ledger = [(START + timedelta(days=i), START + timedelta(days=i), 2)
              for i in range(121)]
    future = START + timedelta(days=300)
    ledger.extend((START + timedelta(days=i), future, 999) for i in range(121, 160))
    cut = START + timedelta(days=120)
    assert calibrated_range(ledger, cut, 5) is None
    estimate = calibrated_range(ledger, cut, 3)
    assert estimate["n"] == 41 and estimate["radius"] == 2


def test_published_bulletins_and_immutable_stage4_compatibility():
    archive = NavigationArchive(ROOT)
    assert archive.default == navigation_report(ROOT)
    for cut in (date(2026, 9, 14), date(2026, 9, 21), date(2026, 12, 4)):
        assert archive.at(cut) == navigation_report(ROOT, cut)
    stations, _ = station_series(ROOT)
    assert sorted(len(series.rows) for series in stations.values()) == [44, 45]
    assert stations[STATION].visible(date(2026, 9, 6), date(2026, 9, 6)) is None


def test_artifact_missing_or_changed_uses_baseline_without_online_training(tmp_path):
    for location in (ARCHIVE, SUPPLEMENT):
        asset = tmp_path / location
        asset.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(ROOT / location, asset)
    service = ForecastProducts(tmp_path)
    assert service.model_status == "artifact_missing"
    data = service.report(date(2026, 9, 21))
    assert {row["model_id"] for row in data["products"] if row["selected"]} == {"persistence"}
    (tmp_path / ARTIFACT).write_text('{"schema":"broken"}')
    assert ForecastProducts(tmp_path).model_status == "artifact_incompatible"


def test_replay_constraints_refuse_unknown_and_beat_future_information():
    provider = ForecastProducts(ROOT)
    cut = date(2026, 9, 21)
    bundle = provider.report(cut)
    transit = date(2026, 9, 27)
    assert classify(bundle, "selected", transit)["state"] == "no_gauge_alert"
    assert classify(bundle, "trend_candidate", transit)["state"] == "predicted_restriction"
    assert classify(bundle, "external", transit)["state"] == "unknown"
    unknown = bundle | {"products": [{**row, "available_at": "2026-09-22"}
                                     for row in bundle["products"]]}
    assert classify(unknown, "trend_candidate", transit)["state"] == "unknown"
    dataset = load(ROOT)
    for policy, source, status in (
        ("trend_candidate", bundle, "forecast"), ("trend_candidate", unknown, "unknown"),
        ("selected", provider.report(date(2026, 9, 25)), "closed"),
    ):
        _, problem, context = create_case(dataset, source, policy)
        assert context["scenarios"][0]["conditions"]["regular-upper"]["status"] == status
        if any(leg.id == "regular-upper" for leg in problem.legs):
            assert problem.active[0].conditions["regular-upper"].status == status
        solved = solve(problem)
        assert solved.plan
        evaluate(problem, solved.plan)
        blocked = {route.id for route in problem.routes if "regular-upper" in route.legs}
        assert not any(quantity for orders in solved.plan.values() for route, quantity in orders.items()
                       if route in blocked)


def test_ice_dates_and_external_targets_are_separate():
    provider = ForecastProducts(ROOT)
    archive = NavigationArchive(ROOT)
    before = provider.report(date(2026, 5, 26))["ice"]["evidence"]
    after = provider.report(date(2026, 5, 27))["ice"]["evidence"]
    assert not any(row["valid_time"] == "2026-05-26" for row in before)
    assert any(row["valid_time"] == "2026-05-26" for row in after)
    cut = date(2026, 9, 21)
    result = provider.report(cut, external=archive.at(cut)["public_forecast"])
    external = [row for row in result["products"] if row["origin"] == "published_external"]
    assert len(external) == 2 and all(row["target"] == "water_level_window_minimum"
                                      and row["horizon_days"] is None for row in external)
    assert not result["authorizes_navigation"]
    assert result["passage_window"]["status"] == "unknown"


def test_replay_artifact_detects_route_input_revision(tmp_path):
    import json
    from fastapi.testclient import TestClient
    from zavoz.service.api import create_app

    data = tmp_path / "yana"
    shutil.copytree(ROOT, data)
    schedule = data / "schedule.json"
    revision = json.loads(schedule.read_text())
    revision["slots"][0]["tariff_rub_per_t"] += 100
    schedule.write_text(json.dumps(revision, ensure_ascii=False))
    app = create_app(data_dir=data, db_path=tmp_path / "state.sqlite",
                     tokens={"analysis": ("analyst", "analyst")})
    headers = {"Authorization": "Bearer analysis"}
    with TestClient(app) as client:
        summary = client.get("/api/v1/corridor/stage5-2026-09-21-external", headers=headers).json()
        signal = summary["forecast_scenario"]["signal"]
        assert signal["state"] == "predicted_restriction"
        assert signal["earliest_signal_valid_time"] is None
        assert signal["external_signal_window"] == ["2026-09-21", "2026-09-30"]
        assert "regular-upper" not in {slot["id"] for slot in summary["confirmed_slots"]}
        response = client.get("/api/v1/retrospective/2026/forecast-policies", headers=headers)
        assert response.status_code == 409 and "rebuild" in response.json()["detail"]


def test_http_can_start_without_local_hydrology_and_fails_closed(tmp_path):
    from fastapi.testclient import TestClient
    from zavoz.service.api import create_app

    data = tmp_path / "yana"
    shutil.copytree(ROOT, data)
    (data / ARCHIVE).unlink()
    (data / SUPPLEMENT).unlink()
    app = create_app(data_dir=data, db_path=tmp_path / "state.sqlite",
                     tokens={"analysis": ("analyst", "analyst")})
    headers = {"Authorization": "Bearer analysis"}
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        forecasts = client.get("/api/v1/forecast-products?as_of=2026-09-21", headers=headers).json()
        assert forecasts["status"] == "insufficient_data"
        assert forecasts["model_status"] == "artifact_incompatible"
        assert client.get("/api/v1/retrospective/2026", headers=headers).status_code == 404
        case = client.get("/api/v1/corridor/stage5-2026-09-21-selected", headers=headers).json()
        assert case["forecast_scenario"]["signal"]["state"] == "unknown"
        assert not any(row["id"] == "regular-upper" for row in case["confirmed_slots"])
