"""Portable fixture, physical gates and profile-version lifecycle regressions."""

import json
from pathlib import Path
import shutil
from time import monotonic, sleep

from fastapi.testclient import TestClient
import pytest

from zavoz.domain import InvalidInput
from zavoz.planning import report
from zavoz.service.profiles import compile_cases, load_profile
from zavoz.service.tenancy import create_tenant_app

ROOT = Path(__file__).resolve().parents[1]
DEMO = "demo_river_b"
ALT = "demo_alt"
DISPATCHER = "X" * 36
APPROVER = "P" * 36
OTHER = "S" * 36


@pytest.fixture
def local_data(tmp_path):
    root = tmp_path / "data"
    shutil.copytree(ROOT / "data" / DEMO, root / DEMO)
    shutil.copytree(ROOT / "data" / "public", root / "public")
    return root


def change(path, edit):
    value = json.loads(path.read_bytes())
    edit(value)
    path.write_text(json.dumps(value), encoding="utf-8")


@pytest.mark.parametrize(("filename", "edit", "match"), [
    ("profile.json", lambda d: d["vessels"].append(d["vessels"][0]), "invalid profile"),
    ("profile.json", lambda d: d["stations"][0].update(reach_ids=["unmapped"]), "unknown reach"),
    ("profile.json", lambda d: d["stations"][0].update(observations="../gauge.json"), "invalid profile"),
    ("profile.json", lambda d: d["stations"][0].update(unit="m"), "invalid profile"),
    ("profile.json", lambda d: d.update(timezone="Asia/Yakutsk"), "UTC offset"),
    ("profile.json", lambda d: d["economics"]["base"]["pilot"].update(period_days=31), "invalid profile"),
    ("profile.json", lambda d: d.update(allowed_actions=["internal"]), "organization policy"),
    ("map.geojson", lambda d: d["features"][0]["geometry"].update(coordinates=[-180.1, 0]), "WGS84"),
    ("map.geojson", lambda d: d["features"][-1]["properties"].update(mode="road"), "impossible elapsed travel"),
    ("map.geojson", lambda d: d["features"][-1]["properties"].update(to="missing"), "known different nodes"),
    ("schedule.json", lambda d: d.update(units="kg,RUB,m,km,event_tick"), "schema, cargo or units"),
    ("schedule.json", lambda d: d["slots"][0].update(vehicle="outsider"), "vessel envelope"),
    ("schedule.json", lambda d: d["slots"][0].update(cargo=["different-cargo"]), "vessel envelope"),
    ("schedule.json", lambda d: d["slots"][0].update(capacity_t=11), "vessel envelope"),
    ("schedule.json", lambda d: d["slots"][0].update(draft_cm=1), "vessel envelope"),
    ("scenarios.json", lambda d: d["cases"].append(d["cases"][0]), "case identifier"),
    ("scenarios.json", lambda d: d["cases"][0]["branches"][0].update(probability=True), "finite number"),
])
def test_bad_configuration_rejected(local_data, filename, edit, match):
    change(local_data / DEMO / filename, edit)
    with pytest.raises(InvalidInput, match=match):
        compile_cases(load_profile(local_data, DEMO))


def test_external_profile_and_source_links_rejected(local_data, tmp_path):
    private = local_data / DEMO / "private-gauge.json"
    private.rename(tmp_path / "beyond.json")
    private.symlink_to(tmp_path / "beyond.json")
    from zavoz.service.products import ProfileProducts

    with pytest.raises(InvalidInput, match="unsafe profile data location"):
        ProfileProducts(load_profile(local_data, DEMO))
    with pytest.raises(InvalidInput, match="invalid organization"):
        load_profile(local_data, "../data")
    (local_data / "redirect").symlink_to(local_data / DEMO, target_is_directory=True)
    with pytest.raises(InvalidInput, match="unsafe profile data location"):
        load_profile(local_data, "redirect")


def test_synthetic_tariff_draft_and_calendar_change_result(local_data):
    def run():
        _, cases = compile_cases(load_profile(local_data, DEMO))
        return report(cases["early"][0])["solution"]["evaluation"]

    original = run()
    assert original["cost"] == 8 * 1180 + 6 * 630
    assert original["shortage"] == 0
    schedule = local_data / DEMO / "schedule.json"
    change(schedule, lambda d: d["slots"][1].update(tariff_rub_per_t=1500))
    more_expensive = run()
    assert more_expensive["cost"] == 8 * 1500 + 6 * 630
    change(schedule, lambda d: d["slots"][1].update(capacity_t=5, draft_cm=123))
    blocked = run()
    assert blocked["cost"] == 6 * 630 and blocked["shortage"] == 8
    change(schedule, lambda d: d["slots"][2].update(season_end="2027-07-03"))
    out_of_season = run()
    assert out_of_season["cost"] == 0 and out_of_season["shortage"] == 14


def tenant(local_data, tmp_path, *, other=False):
    profiles = {DEMO: load_profile(local_data, DEMO)}
    tokens = {DISPATCHER: (DEMO, "dispatcher", "dispatcher"), APPROVER: (DEMO, "approver", "approver")}
    if other:
        profiles[ALT] = load_profile(local_data, ALT)
        tokens[OTHER] = (ALT, "dispatcher", "dispatcher")
    return create_tenant_app(profiles, state_dir=tmp_path / "store", credentials=tokens)


def request(client, path, *, org=DEMO, token=DISPATCHER, status=200, method="GET", **kwargs):
    response = client.request(method, f"/organizations/{org}/api/v1{path}",
                              headers={"Authorization": f"Bearer {token}"}, **kwargs)
    assert response.status_code == status, response.text
    return response.json()


def test_shared_public_post_does_not_share_private_products(local_data, tmp_path):
    shutil.copytree(local_data / DEMO, local_data / ALT)
    def adapt(manifest):
        manifest["organization_id"] = ALT
        manifest["stations"] = [s for s in manifest["stations"] if s["visibility"] == "public"]
    change(local_data / ALT / "profile.json", adapt)
    (local_data / ALT / "private-gauge.json").unlink()
    (local_data / ALT / "private-ridge-h1.json").unlink()
    query = {"station_id": "demo-gauge", "source_id": "shared-synthetic", "unit": "cm",
             "vertical_datum": "demo-gauge-datum", "target": "water_level", "horizon_days": 1}
    with TestClient(tenant(local_data, tmp_path, other=True)) as client:
        ours = request(client, "/forecast-selection", params=query)
        theirs = request(client, "/forecast-selection", org=ALT, token=OTHER, params=query)
        assert ours["dataset_sha256"] == theirs["dataset_sha256"]
        assert ours["point"] == theirs["point"] and ours["status"] == "available"
        theirs_list = request(client, "/stations", org=ALT, token=OTHER)["items"]
        assert [x["station_id"] for x in theirs_list] == ["demo-gauge"]
        request(client, "/forecast-selection", org=ALT, token=OTHER, status=404,
                params=query | {"station_id": "private-gauge", "source_id": "demo-private"})
        snapshot_a = request(client, "/corridor/early")["snapshot_id"]
        snapshot_b = request(client, "/corridor/early", org=ALT, token=OTHER)["snapshot_id"]
        assert snapshot_a != snapshot_b
        request(client, f"/snapshots/{snapshot_a}", org=ALT, token=OTHER, status=404)


def test_forecast_selection_accepts_only_one_to_three_day_horizons(local_data, tmp_path):
    query = {"station_id": "demo-gauge", "source_id": "shared-synthetic", "unit": "cm",
             "vertical_datum": "demo-gauge-datum", "target": "water_level"}
    with TestClient(tenant(local_data, tmp_path)) as client:
        assert request(client, "/forecast-selection", params=query)["horizon_days"] == 3
        for horizon in (1, 2, 3):
            request(client, "/forecast-selection", params=query | {"horizon_days": horizon})
        for horizon in (0, 4, 5, 7):
            request(client, "/forecast-selection", params=query | {"horizon_days": horizon}, status=422)


def test_midnight_cut_and_closed_slots(local_data, tmp_path):
    with TestClient(tenant(local_data, tmp_path)) as client:
        case = request(client, "/corridor/early")
        assert "regular-lower" not in {slot["id"] for slot in case["confirmed_slots"]}
        assert case["excluded_slots"]["regular-lower"] == "closed_in_all_scenarios"
        forecast = request(client, "/forecasts/" + case["forecast_id"])["forecast"]
        assert case["as_of"] == "2027-07-03T00:00:00+08:00"
        assert forecast["as_of"] == "2027-07-02"
        visible = [row for row in forecast["products"] if row["point"] is not None]
        assert visible and all(row["observation_time"] < "2027-07-03" for row in visible)


def test_version_activation_preserves_history_and_invalidates_drafts(local_data, tmp_path):
    def post(client, route, value=None, *, status=200, token=DISPATCHER):
        return request(client, route, status=status, token=token, method="POST", json=value)

    with TestClient(tenant(local_data, tmp_path)) as client:
        case = request(client, "/corridor/early")
        run = post(client, "/runs", {"snapshot_id": case["snapshot_id"]}, status=202)
        run_path = "/runs/" + run["id"]
        deadline = monotonic() + 10
        while request(client, run_path)["status"] in {"queued", "running"}:
            assert monotonic() < deadline
            sleep(.01)
        historical = request(client, run_path + "/result")
        draft = post(client, "/drafts", {"run_id": run["id"], "alternative_id": "milp"}, status=201)
        draft_path = "/drafts/" + draft["id"]
        post(client, draft_path + "/submit")
    profile = local_data / DEMO / "profile.json"
    schedule = local_data / DEMO / "schedule.json"
    original_profile, original_schedule = profile.read_bytes(), schedule.read_bytes()
    change(profile, lambda d: d.update(configuration_version="demo-b-v2"))
    def reprice(d):
        d["version"] = "demo-b-v2"
        d["slots"][1]["tariff_rub_per_t"] = 1500
    change(schedule, reprice)
    with TestClient(tenant(local_data, tmp_path)) as client:
        current = request(client, "/corridor/early")
        assert current["snapshot_id"] != case["snapshot_id"]
        assert request(client, "/context")["configuration_version"] == "demo-b-v2"
        assert request(client, "/snapshots/" + case["snapshot_id"])["context"]["configuration_version"] == "demo-b-v1"
        assert request(client, run_path + "/result") == historical
        assert request(client, draft_path)["status"] == "stale"
        post(client, draft_path + "/decisions", {"decision": "approve"}, status=409, token=APPROVER)
    profile.write_bytes(original_profile)
    schedule.write_bytes(original_schedule)
    with TestClient(tenant(local_data, tmp_path)) as client:
        assert request(client, "/corridor/early")["snapshot_id"] == case["snapshot_id"]
        assert request(client, draft_path)["status"] == "stale"


def test_removed_case_head_is_retired_without_erasing_snapshot(local_data, tmp_path):
    with TestClient(tenant(local_data, tmp_path)) as client:
        case = request(client, "/corridor/no_resources")["snapshot_id"]
    change(local_data / DEMO / "scenarios.json", lambda data: data["cases"].pop())
    stocks = local_data / DEMO / "stocks.csv"
    stocks.write_text("".join(line for line in stocks.read_text().splitlines(keepends=True)
                              if ",no_resources," not in line), encoding="utf-8")
    with TestClient(tenant(local_data, tmp_path)) as client:
        request(client, "/corridor/no_resources", status=404)
        request(client, f"/snapshots/{case}")
        assert next(row for row in request(client, "/snapshots")["items"] if row["id"] == case)["current"] == 0


def test_result_commit_rechecks_database_and_snapshot_binding(local_data, tmp_path):
    from zavoz.service.store import Conflict, Store

    with TestClient(tenant(local_data, tmp_path)) as client:
        case = request(client, "/corridor/early")
    db_path = tmp_path / "store" / f"{DEMO}.sqlite"
    store = Store(db_path, organization_id=DEMO)
    bound = case["snapshot_id"], case["forecast_id"]
    queued = store.enqueue(*bound, "dispatcher", "unit", {}, 4)
    other = Store(db_path, organization_id=ALT)
    with pytest.raises(Conflict, match="organization binding changed"):
        other.finish(queued, "verified", result={}, binding=bound)
    with pytest.raises(Conflict, match="snapshot binding changed"):
        store.finish(queued, "verified", result={}, binding=(bound[0], "0" * 64))
    assert store.run(queued)["status"] == "queued"
