"""Regression tests for credential-bound SQLite isolation."""

import sqlite3
from pathlib import Path
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient

from zavoz.service.api import create_app
from zavoz.service.profiles import load_profile
from zavoz.service.tenancy import bind_database, create_tenant_app


DATA = Path(__file__).resolve().parents[1] / "data"
ORGS = ("lorp", "demo_river_b")
ROLES = ("dispatcher", "approver", "analyst", "admin")


def token(org, role):
    return f"test-only-{org}-{role}-credential-with-sufficient-length"


def auth(org, role="analyst", **headers):
    return {"Authorization": f"Bearer {token(org, role)}"} | headers


def prefix(org):
    return f"/organizations/{org}/api/v1"


def configured(tmp_path, **options):
    profiles = {name: load_profile(DATA, name) for name in ORGS}
    credentials = {token(org, role): (org, f"actor-{role}", role)
                   for org in ORGS for role in ROLES}
    return create_tenant_app(profiles, state_dir=tmp_path / "organizations",
                             credentials=credentials, **options)


def wait_for(api, path, headers):
    deadline = monotonic() + 15
    while monotonic() < deadline:
        reply = api.get(path, headers=headers)
        assert reply.status_code == 200
        result = reply.json()
        if result["status"] not in {"queued", "running"}:
            return result
        sleep(.025)
    pytest.fail("worker did not produce a terminal result")


def test_foreign_paths_and_headers_do_not_override_bearer_binding(tmp_path):
    with TestClient(configured(tmp_path)) as api:
        a, b = ORGS
        owned = api.get("/api/v1/profiles", headers=auth(a, **{"X-Organization-ID": b})).json()
        assert {item["organization_id"] for item in owned["items"]} == {a}
        assert api.get("/api/v1/profiles").status_code == 401
        assert api.get("/openapi.json").status_code == 401
        schema = api.get("/openapi.json", headers=auth(b))
        assert schema.status_code == 200
        assert schema.json()["servers"] == [{"url": f"/organizations/{b}"}]
        discovery = schema.json()["paths"]["/api/v1/profiles"]["get"]
        assert discovery["security"] == [{"HTTPBearer": []}] and "401" in discovery["responses"]
        assert "no-store" in api.get(prefix(a)+"/snapshots", headers=auth(a)).headers["Cache-Control"]
        for path in ("/snapshots", "/audit", "/retrospective/2026", "/economics/scenarios"):
            assert api.get(prefix(b)+path, headers=auth(a, "admin")).status_code == 404
        assert api.get(f"/organizations/{b}/openapi.json", headers=auth(a)).status_code == 404
        assert api.get(f"/organizations/{b}/health", headers=auth(a)).status_code == 404
        unknown_path = "/organizations/unconfigured/api/v1/snapshots"
        for headers in ({}, auth(a)):
            unknown = api.get(unknown_path, headers=headers)
            inaccessible = api.get(prefix(b)+"/snapshots", headers=headers)
            assert unknown.status_code == inaccessible.status_code
            assert unknown.json() == inaccessible.json()
            assert unknown.headers["Cache-Control"] == inaccessible.headers["Cache-Control"]
        duplicate = list(auth(a).items()) + list(auth(b).items())
        assert api.get(prefix(a)+"/snapshots", headers=duplicate).status_code == 401
        assert api.get("/api/v1/snapshots", headers=auth(a)).status_code == 200
        assert api.get("/api/v1/snapshots", headers=auth(b)).status_code == 404


def test_only_credentialed_profiles_are_started(tmp_path):
    org, disabled = ORGS
    profiles = {name: load_profile(DATA, name) for name in ORGS}
    credentials = {token(org, "analyst"): (org, "local-analyst", "analyst")}
    with TestClient(create_tenant_app(profiles, state_dir=tmp_path, credentials=credentials)) as api:
        assert api.get(prefix(org)+"/snapshots", headers=auth(org)).status_code == 200
        assert api.get(prefix(disabled)+"/snapshots", headers=auth(org)).status_code == 404
        assert {file.name for file in tmp_path.glob("*.sqlite")} == {f"{org}.sqlite"}


def create_and_complete(api, org, snapshot):
    root = prefix(org)
    started = api.post(root+"/runs", headers=auth(org, "dispatcher"), json={"snapshot_id": snapshot})
    assert started.status_code == 202, started.text
    run = started.json()["id"]
    assert wait_for(api, root+"/runs/"+run, auth(org))["status"] == "verified"
    return run


def test_separate_companies_concurrent_workers_and_no_direct_indirect_access(tmp_path):
    a, b = ORGS
    pa, pb = map(prefix, ORGS)
    with TestClient(configured(tmp_path)) as api:
        contexts = {org: api.get(prefix(org)+"/context", headers=auth(org)).json() for org in ORGS}
        assert contexts[a]["organization_id"] == a and contexts[b]["organization_id"] == b
        b_stations = api.get(pb+"/stations", headers=auth(b)).json()["items"]
        assert any(row["station_id"] == "private-gauge" for row in b_stations)
        assert not any(row["station_id"] == "private-gauge" for row in
                       api.get(pa+"/stations", headers=auth(a)).json()["items"])
        foreign_query = {"station_id": "private-gauge", "source_id": "demo-private",
                         "target": "water_level", "vertical_datum": "private-gauge-datum",
                         "horizon_days": 1}
        assert api.get(pb+"/forecast-selection", params=foreign_query, headers=auth(b)).status_code == 200
        assert api.get(pa+"/forecast-selection", params=foreign_query, headers=auth(a)).status_code == 404

        cases = {org: api.get(prefix(org)+"/corridor/early", headers=auth(org)).json() for org in ORGS}
        keys = {org: case["snapshot_id"] for org, case in cases.items()}
        assert len(set(keys.values())) == 2
        for query in (
            f"/snapshots/{keys[b]}", f"/snapshots/{keys[b]}/facts/plans",
            f"/snapshots/{keys[b]}/fleet/demo-main", f"/forecasts/{cases[b]['forecast_id']}",
        ):
            assert api.get(pa+query, headers=auth(a, "admin")).status_code == 404
        assert api.post(pa+"/runs", headers=auth(a, "admin"),
                        json={"snapshot_id": keys[b]}).status_code == 404
        assert api.post(pa+"/runs", headers=auth(a, "admin"),
                        json={"snapshot_id": keys[a], "organization_id": b}).status_code == 422

        starts = {org: api.post(prefix(org)+"/runs", headers=auth(org, "dispatcher"),
                                json={"snapshot_id": keys[org]}) for org in ORGS}
        assert all(reply.status_code == 202 for reply in starts.values())
        runs = {org: reply.json()["id"] for org, reply in starts.items()}
        rb = "/runs/"+runs[b]
        assert api.post(pa+rb+"/cancel", headers=auth(a, "admin")).status_code == 404
        assert api.post(pb+rb+"/cancel", headers=auth(a, "admin")).status_code == 404
        for path in (rb, rb+"/result", rb+"/original", rb+"/alternatives", rb+"/kpis",
                     rb+"/diagnosis", rb+"/forecast-impact", rb+"/alternatives/milp/verification"):
            assert api.get(pa+path, headers=auth(a, "admin")).status_code == 404

        costs = {}
        for org in ORGS:
            path = prefix(org)+"/runs/"+runs[org]
            assert wait_for(api, path, auth(org))["status"] == "verified"
            answer = api.get(path+"/result", headers=auth(org)).json()
            assert answer["snapshot_id"] == keys[org] and answer["forecast_id"] == cases[org]["forecast_id"]
            measured = api.get(path+"/alternatives/milp/verification", headers=auth(org)).json()
            assert measured["independent"]["physically_feasible"]
            costs[org] = (api.get(path+"/kpis", headers=auth(org)).json()["items"]["milp"]["expected"]
                          ["transport_cost_rub"]["value"])
            foreign = next(candidate for candidate in ORGS if candidate != org)
            audit_ids = {row["ref"] for row in api.get(prefix(org)+"/audit", headers=auth(org, "admin")).json()["items"]}
            assert runs[org] in audit_ids and runs[foreign] not in audit_ids
            listed = {row["id"] for row in api.get(prefix(org)+"/snapshots", headers=auth(org)).json()["items"]}
            assert keys[org] in listed and keys[foreign] not in listed
        assert costs == {a: 316_000, b: 8 * 1180 + 6 * 630}

        draft_body = {"run_id": runs[b], "alternative_id": "milp"}
        assert api.post(pa+"/drafts", headers=auth(a, "admin"), json=draft_body).status_code == 404
        draft = api.post(pb+"/drafts", headers=auth(b, "dispatcher"), json=draft_body)
        assert draft.status_code == 201
        key = "/drafts/"+draft.json()["id"]
        assert api.get(pa+key, headers=auth(a, "admin")).status_code == 404
        assert api.post(pa+key+"/submit", headers=auth(a, "admin")).status_code == 404
        assert api.post(pa+key+"/decisions", headers=auth(a, "approver"),
                        json={"decision": "approve"}).status_code == 404
        assert api.post(pb+key+"/submit", headers=auth(b, "dispatcher")).status_code == 200
        own = api.post(pb+key+"/decisions", headers=auth(b, "approver"), json={"decision":"approve"})
        assert own.status_code == 200 and not own.json()["operationally_authorized"]
        assert api.get(pb+"/retrospective/2026", headers=auth(b)).status_code == 404
        assert api.get(pa+"/retrospective/2026", headers=auth(a)).status_code == 200

        ea = api.get(pa+"/economics/scenarios", headers=auth(a)).json()
        eb = api.get(pb+"/economics/scenarios", headers=auth(b)).json()
        assert ea["inputs"]["base"]["pilot"]["period_days"] == 365
        assert eb["inputs"]["base"]["pilot"]["period_days"] == 30
        assert eb["effect"]["scenarios"]["base"]["pilot"]["net_effect_rub"] == -800


def test_import_change_keeps_local_history_and_cannot_reassign_via_body(tmp_path):
    org, foreign = ORGS
    root = prefix(org)
    with TestClient(configured(tmp_path)) as api:
        seed = api.get(root+"/corridor/early", headers=auth(org)).json()["snapshot_id"]
        raw = api.get(root+"/snapshots/"+seed, headers=auth(org)).json()["payload"]
        request = lambda payload: api.post(root+"/snapshots", headers=auth(org, "dispatcher"), json=payload)
        assert request(raw | {"organization_id": foreign}).status_code == 422
        first = request(raw)
        assert first.status_code == 201, first.text
        old_id = first.json()["snapshot_id"]
        run = create_and_complete(api, org, old_id)
        archived_path = root+f"/runs/{run}/result"
        archived = api.get(archived_path, headers=auth(org)).json()
        drafted = api.post(root+"/drafts", headers=auth(org, "dispatcher"),
                           json={"run_id": run, "alternative_id": "milp"})
        assert drafted.status_code == 201, drafted.text
        draft_path = root+"/drafts/"+drafted.json()["id"]
        assert api.post(draft_path+"/submit", headers=auth(org, "dispatcher")).status_code == 200
        changed = request(raw | {"problem": raw["problem"] | {"version":"updated-tenant-snapshot"}})
        assert changed.status_code == 201 and changed.json()["snapshot_id"] != old_id
        assert request(raw).json()["snapshot_id"] == old_id
        assert api.get(root+"/corridor/imported", headers=auth(org)).json()["snapshot_id"] == changed.json()["snapshot_id"]
        assert api.get(archived_path, headers=auth(org)).json() == archived
        assert api.post(draft_path+"/decisions", headers=auth(org, "approver"),
                        json={"decision":"approve"}).status_code == 409
        assert api.get(prefix(foreign)+"/snapshots/"+old_id, headers=auth(foreign)).status_code == 404


def test_legacy_copy_adoption_and_safe_path_guards(tmp_path):
    original = tmp_path / "legacy.sqlite"
    copied = tmp_path / "legacy-copy.sqlite"
    claims = {token("lorp", role): (f"actor-{role}", role) for role in ROLES}
    root = "/api/v1"
    with pytest.raises(ValueError, match="copy must exist"):
        bind_database(copied, "lorp", adopt_legacy=True)
    assert not copied.exists()
    with TestClient(create_app(db_path=original, tokens=claims)) as legacy:
        with pytest.raises(ValueError, match="still served"):
            bind_database(original, "lorp", adopt_legacy=True)
        context = legacy.get(root+"/corridor/early", headers=auth("lorp")).json()
        snapshot, forecast = context["snapshot_id"], context["forecast_id"]
        started = legacy.post(root+"/runs", headers=auth("lorp", "dispatcher"), json={"snapshot_id": snapshot})
        assert started.status_code == 202
        run = started.json()["id"]
        assert wait_for(legacy, root+f"/runs/{run}", auth("lorp"))["status"] == "verified"
        drafted = legacy.post(root+"/drafts", headers=auth("lorp", "dispatcher"),
                              json={"run_id": run, "alternative_id": "milp"})
        assert drafted.status_code == 201
        paths = (f"/snapshots/{snapshot}", f"/forecasts/{forecast}", f"/runs/{run}/result",
                 f"/runs/{run}/alternatives/milp/verification", f"/drafts/{drafted.json()['id']}")
        stored = {path: legacy.get(root+path, headers=auth("lorp")).json() for path in paths}
        audit = legacy.get(root+"/audit", headers=auth("lorp", "admin")).json()
    with sqlite3.connect(original) as src, sqlite3.connect(copied) as dst:
        src.backup(dst)
    with pytest.raises(ValueError, match="trusted organization"):
        bind_database(copied, "demo_river_b")
    with TestClient(configured(tmp_path, legacy_db=copied)) as api:
        for path, before in stored.items():
            archived = api.get(prefix("lorp")+path, headers=auth("lorp"))
            assert archived.status_code == 200 and archived.json() == before
            assert api.get(prefix("demo_river_b")+path, headers=auth("demo_river_b")).status_code == 404
        assert api.get(prefix("lorp")+"/audit", headers=auth("lorp", "admin")).json() == audit
    with sqlite3.connect(original) as src:
        assert src.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='organization_owner'").fetchone()[0] == 0
    with pytest.raises(ValueError, match="another organization"):
        bind_database(copied, "demo_river_b")
    alias = tmp_path / "alias.sqlite"
    alias.symlink_to(copied)
    with pytest.raises(ValueError, match="unaliased"):
        bind_database(alias, "lorp", adopt_legacy=True)
