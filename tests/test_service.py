from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient

from zavoz.service.api import create_app

TOKENS = {role: (role, role) for role in ("dispatcher", "approver", "analyst", "admin")}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(db_path=tmp_path/"test.sqlite", tokens=TOKENS)) as api:
        yield api


def auth(role):
    return {"Authorization": f"Bearer {role}"}


def wait_for(client, url, seconds=15):
    until = monotonic()+seconds
    while monotonic() < until:
        result = client.get(url, headers=auth("analyst")).json()
        if result["status"] not in ("queued", "running"):
            return result
        sleep(.025)
    pytest.fail("run did not reach a terminal state")


def test_sketchy_upload_rejected_and_roles_enforced(client):
    assert client.get("/api/v1/snapshots").status_code == 401
    assert client.post("/api/v1/snapshots", headers=auth("analyst"), json={}).status_code == 403
    assert client.post("/api/v1/snapshots", headers=auth("admin"), json={}).status_code == 422


def test_dispatch_to_internal_approval_without_real_operations(client):
    snapshot = client.get("/api/v1/corridor/early", headers=auth("analyst")).json()["snapshot_id"]
    response = client.post("/api/v1/runs", headers=auth("dispatcher"),
                           json={"snapshot_id": snapshot,"budget_seconds":10})
    assert response.status_code == 202
    run = response.json()
    done = wait_for(client, f"/api/v1/runs/{run['id']}")
    assert done["status"] == "verified"
    report = client.get(f"/api/v1/runs/{run['id']}/result", headers=auth("analyst")).json()
    assert report["report"]["solution"]["evaluation"]["shortage"] == 0
    draft = client.post("/api/v1/drafts", headers=auth("dispatcher"),
                        json={"run_id": run["id"], "alternative_id": "milp"})
    assert draft.status_code == 201
    url = f"/api/v1/drafts/{draft.json()['id']}"
    assert client.post(url+"/submit",headers=auth("dispatcher")).json()["status"] == "requires_approval"
    assert client.post(url+"/decisions",headers=auth("dispatcher"), json={"decision":"approve"}).status_code == 403
    decision = client.post(url+"/decisions",headers=auth("approver"),json={"decision":"approve"})
    assert decision.json()["status"] == "prototype_approved"
    assert decision.json()["operationally_authorized"] is False


def run_job(client, snapshot, budget=10):
    response = client.post("/api/v1/runs", headers=auth("dispatcher"),
                           json={"snapshot_id":snapshot,"budget_seconds":budget})
    assert response.status_code == 202
    return "/api/v1/runs/"+response.json()["id"]


def import_snapshot(client, raw):
    response = client.post("/api/v1/snapshots",headers=auth("dispatcher"),json=raw)
    assert response.status_code == 201, response.text
    return response.json()["snapshot_id"]


def snapshot_payload(client):
    key = client.get("/api/v1/corridor/early",headers=auth("analyst")).json()["snapshot_id"]
    return client.get("/api/v1/snapshots/"+key,headers=auth("analyst")).json()["payload"]


def test_import_forecast_risk_milp_kpis_and_stale_draft(client):
    raw = snapshot_payload(client)
    key = import_snapshot(client,raw)
    summary = client.get("/api/v1/corridor/imported",headers=auth("analyst")).json()
    assert summary["snapshot_id"] == key
    assert summary["forecast_status"] == "unavailable"
    assert summary["preflight"]["affected"]
    assert client.get("/api/v1/forecasts/"+summary["forecast_id"],headers=auth("analyst")).json()[
        "forecast"]["authorizes_navigation"] is False
    url = run_job(client,key)
    done = wait_for(client,url)
    assert done["status"] == "verified"
    kpis = client.get(url+"/kpis",headers=auth("analyst")).json()
    assert kpis["items"]["milp"]["expected"]["shortage_t"]["value"] == 0
    assert kpis["against_fixed"]["milp"]["delta"]["replanning_time_seconds"] is None
    ids = {x["id"] for x in client.get(url+"/alternatives",headers=auth("analyst")).json()["items"]
           if x["status"]=="verified"}
    assert {"milp","strong"} <= ids
    verified = client.get(url+"/alternatives/milp/verification",headers=auth("analyst")).json()
    assert verified["independent"]["physically_feasible"]
    before = client.get(url+"/result",headers=auth("analyst")).json()
    draft = client.post("/api/v1/drafts",headers=auth("dispatcher"),
                        json={"run_id":done["id"],"alternative_id":"milp"}).json()
    path = "/api/v1/drafts/"+draft["id"]
    assert client.post(path+"/submit",headers=auth("dispatcher")).status_code == 200
    updated = import_snapshot(client,raw | {"problem":raw["problem"] | {"version":"stage4-v2"}})
    assert updated != key
    assert import_snapshot(client,raw) == key
    assert client.get("/api/v1/corridor/imported",headers=auth("analyst")).json()["snapshot_id"] == updated
    assert client.get(path,headers=auth("analyst")).json()["status"] == "stale"
    assert client.post(path+"/decisions",headers=auth("approver"),json={"decision":"approve"}).status_code == 409
    assert client.get(url+"/result",headers=auth("analyst")).json() == before


def test_cancel_timeout_concurrent_reads_and_audit(client):
    from concurrent.futures import ThreadPoolExecutor

    key = client.get("/api/v1/corridor/early",headers=auth("analyst")).json()["snapshot_id"]
    url = run_job(client,key,.05)
    assert wait_for(client,url)["status"] == "timed_out"
    assert client.get(url+"/result",headers=auth("analyst")).status_code == 409
    url = run_job(client,key)
    with ThreadPoolExecutor(4) as threads:
        reads = [threads.submit(client.get,"/api/v1/corridor/early",headers=auth("analyst")) for _ in range(4)]
        assert client.post(url+"/cancel",headers=auth("dispatcher")).json()["status"] == "cancelled"
        assert all(r.result().status_code == 200 for r in reads)
    assert wait_for(client,url)["status"] == "cancelled"
    assert client.get(url+"/result",headers=auth("analyst")).status_code == 409
    assert client.get("/api/v1/audit",headers=auth("dispatcher")).status_code == 403
    actions = client.get("/api/v1/audit",headers=auth("admin")).json()["items"]
    assert {"run_cancelled","run_timed_out"} <= {x["action"] for x in actions}


def test_infeasible_diagnostics_hide_unverified_plans(client):
    raw = {"schema":"zavoz.snapshot.v1","problem":{
        "version":"infeasible","days":1,"sites":[{"id":"s","stock":0,"demand":[0],
                                                "capacity":10,"mandatory":1}],
        "lots":[],"legs":[],"routes":[],"scenarios":[{"id":"s","probability":1,"signal":"s"}]
    }}
    key = import_snapshot(client,raw)
    url = run_job(client,key)
    assert wait_for(client,url)["status"] == "infeasible"
    result = client.get(url+"/result",headers=auth("analyst")).json()["report"]
    assert result["recommended"] is None
    assert result["alternatives"] and all(plan is None for plan in result["alternatives"].values())
    records = client.get(url+"/alternatives",headers=auth("analyst")).json()["items"]
    assert records and all(x["plan"] is None and x["status"]=="rejected" for x in records)
    for record in records:
        assert client.post("/api/v1/drafts",headers=auth("dispatcher"),
                           json={"run_id":url.split("/")[-1],"alternative_id":record["id"]}).status_code == 409


def test_upload_limits_types_versions_and_historical_projection(client):
    raw = snapshot_payload(client)
    for invalid in ({"version":{"unexpected":1}},{"days":True},{"days":91},{"guard_reference":"false"}):
        response = client.post("/api/v1/snapshots",headers=auth("dispatcher"),
                               json=raw | {"problem":raw["problem"] | invalid})
        assert response.status_code == 422
    assert client.post("/api/v1/snapshots",headers=auth("dispatcher"),
                       files={"file":("a.json",b"{}")}).status_code == 415
    assert client.post("/api/v1/snapshots",headers=auth("dispatcher"),
                       content=(part for part in (b" "*262144,b" "*262144,b"{}"))).status_code == 413
    assert client.post("/api/v1/runs",headers=auth("dispatcher"),content=b" "*17000).status_code == 413
    early = client.get("/api/v1/retrospective/2026?signal_date=2026-09-21",headers=auth("analyst")).json()
    assert set(early["public_facts_available"]) == {"public_hydrological_forecast"}
    assert early["selected_scenario"]["counterfactual"]["shortage"] == 0
    report = client.get("/api/v1/retrospective/2026",headers=auth("analyst")).json()
    assert report["effect"]["additional_cost_rub"] == 124000
    assert len(report["receipt_delay_experiments"]) == 3
    assert len(client.get("/api/v1/forecasts",headers=auth("analyst")).json()["forecast"]["stations"]) == 2
    assert "/api/v1/runs" in client.get("/openapi.json").json()["paths"]


def test_migrations_history_foreign_keys_and_expired_commit(tmp_path):
    import sqlite3
    from time import monotonic
    from zavoz.service.store import Store

    store = Store(tmp_path/"db.sqlite")
    store.migrate()
    store.migrate()
    payload = {"problem":{"version":"v","as_of":0,"provenance":"SYNTHETIC"}}
    key = store.put_snapshot("test",payload,{},[],actor="fixture")
    forecast = store.put_forecast({})
    run = store.enqueue(key,forecast,"dispatcher","test",{},1)
    assert store.start(run)
    assert store.finish(run,"verified",result={"discard":True},deadline=monotonic()-1)
    assert store.run(run,result=True)["status"] == "timed_out"
    assert store.run(run,result=True)["result"] is None
    with store.transaction() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 3
        assert list(connection.execute("PRAGMA foreign_key_check")) == []
        with pytest.raises(sqlite3.IntegrityError,match="immutable snapshot"):
            connection.execute("DELETE FROM snapshots WHERE id=?",(key,))
    with pytest.raises(sqlite3.IntegrityError,match="FOREIGN KEY"):
        store.enqueue("missing",forecast,"dispatcher","test",{},1)


def test_deadline_is_checked_after_sqlite_write_contention(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from zavoz.service.store import Store

    store = Store(tmp_path/"db.sqlite")
    store.migrate()
    snapshot = store.put_snapshot("test",{"problem":{"version":"v","as_of":0,"provenance":"SYNTHETIC"}},
                                  {},[],actor="fixture")
    forecast = store.put_forecast({})
    key = store.enqueue(snapshot,forecast,"dispatcher","test",{},1)
    reached = Event()

    def finish_with_short_budget():
        deadline = monotonic()+.05
        reached.set()
        return store.finish(key,"verified",result={"discard":True},deadline=deadline)

    with ThreadPoolExecutor(1) as threads:
        with store.transaction(write=True):
            future = threads.submit(finish_with_short_budget)
            assert reached.wait(1)
            sleep(.12)
        assert future.result()
    assert store.run(key,result=True)["status"]=="timed_out"
    assert store.run(key,result=True)["result"] is None


def test_validation_error_with_nonfinite_json_does_not_return_500(client):
    key = client.get("/api/v1/corridor/early", headers=auth("analyst")).json()["snapshot_id"]
    response = client.post(
        "/api/v1/runs",
        headers=auth("dispatcher") | {"Content-Type": "application/json"},
        content=f'{{"snapshot_id":"{key}","budget_seconds":1e999}}',
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "budget_seconds"]


def test_economics_http_and_calculator_accept_a_signed_contribution_margin(client):
    headers = auth("analyst")
    inputs = client.get("/api/v1/economics/scenarios", headers=headers).json()["inputs"]
    inputs["base"]["pilot"].update(
        available_extra_capacity_t=20, paying_demand_t=7, margin_per_t_rub=-200,
    )
    response = client.post("/api/v1/economics/calculate", headers=headers, json=inputs)
    assert response.status_code == 200
    assert response.json()["scenarios"]["base"]["pilot"]["additional_contribution_margin_rub"] == -1400


def test_close_finalizes_waiting_jobs(tmp_path, monkeypatch):
    from threading import Event, Thread

    from zavoz.service.jobs import Jobs
    from zavoz.service.store import Store

    store = Store(tmp_path/"closing.sqlite")
    store.migrate()
    forecast = store.put_forecast({})
    snapshot = store.put_snapshot(
        "test", {"problem": {"version": "v", "as_of": 0, "provenance": "SYNTHETIC"}},
        {"forecast_id": forecast}, [], actor="fixture",
    )
    entered, release = Event(), Event()
    run = Jobs.run

    def gated_worker(self, key, *args):
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        return run(self, key, *args)

    monkeypatch.setattr(Jobs, "run", gated_worker)
    jobs = Jobs(store, workers=1, queue_capacity=1)
    jobs.enqueue(store.snapshot(snapshot), "dispatcher", 10)
    assert entered.wait(1)
    waiting = jobs.enqueue(store.snapshot(snapshot), "dispatcher", 10)
    stopped = jobs.pending[waiting]
    shutdown = Thread(target=jobs.close)
    shutdown.start()
    try:
        assert stopped.wait(2)
    finally:
        release.set()
        shutdown.join(5)
    assert not shutdown.is_alive()
    assert store.run(waiting)["status"] == "cancelled"
    assert any(event["action"] == "run_cancelled" and event["ref"] == waiting
               for event in store.audit(20))


def test_upgrade_existing_database_and_audit_history(tmp_path):
    import sqlite3
    from pathlib import Path
    from zavoz.service import store as persistence

    database = tmp_path/"legacy.sqlite"
    first = Path(persistence.__file__).with_name("migrations")/"001_initial.sql"
    with sqlite3.connect(database) as connection:
        connection.executescript(first.read_text(encoding="utf-8"))
        connection.execute("PRAGMA user_version=1")
    store = persistence.Store(database)
    key = store.put_snapshot(
        "legacy", {"problem": {"version": "legacy", "as_of": 0, "provenance": "SYNTHETIC"}},
        {}, [], actor="fixture",
    )
    store.migrate()
    store.migrate()
    assert store.snapshot_head("legacy") == key
    assert store.audit(1)[0]["action"] == "snapshot_created"
    with store.transaction(write=True) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 3
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError, match="immutable snapshot"):
            connection.execute("DELETE FROM snapshots WHERE id=?", (key,))
        with pytest.raises(sqlite3.IntegrityError, match="immutable audit"):
            connection.execute("UPDATE audit SET actor='other'")


def test_worker_stops_child_before_recording_timeout(tmp_path, monkeypatch):
    from subprocess import TimeoutExpired
    from threading import Event

    from zavoz.service import jobs as supervision
    from zavoz.service.store import Store

    store = Store(tmp_path/"timeout.sqlite")
    store.migrate()
    forecast = store.put_forecast({})
    key = store.put_snapshot(
        "test", {"problem": {"version": "v", "as_of": 0, "provenance": "SYNTHETIC"}},
        {"forecast_id": forecast}, [], actor="fixture",
    )
    operation = store.enqueue(key, forecast, "dispatcher", "test", {}, 1)
    ticks = iter((0.0, 0.0, 2.0))
    monkeypatch.setattr(supervision, "monotonic", lambda: next(ticks))

    class Child:
        returncode = None

        def communicate(self, timeout=None):
            if self.returncode is None:
                raise TimeoutExpired("worker", timeout)
            return b"", None

        def poll(self):
            return self.returncode

        def kill(self):
            self.returncode = -9

    child = Child()
    monkeypatch.setattr(supervision.subprocess, "Popen", lambda *args, **kwargs: child)
    finish = store.finish
    child_status_on_finish = []

    def recording_finish(run_id, status, *args, **kwargs):
        if status == "timed_out":
            child_status_on_finish.append(child.poll())
        return finish(run_id, status, *args, **kwargs)

    monkeypatch.setattr(store, "finish", recording_finish)
    jobs = supervision.Jobs(store)
    try:
        jobs.run(operation, store.snapshot(key), 0.0, 1.0, Event())
    finally:
        jobs.close()
    assert store.run(operation)["status"] == "timed_out"
    assert child_status_on_finish == [-9]


def test_snapshot_restrictions_keep_distinct_scenario_and_leg_identifiers(client):
    leg = {"origin": "port", "target": "s", "depart": 0, "arrive": 2, "capacity": 4, "cost": 1}
    raw = {"schema": "zavoz.snapshot.v1", "problem": {
        "version": "compound-identifiers", "days": 1,
        "sites": [{"id": "s", "stock": 0, "demand": [0], "capacity": 10}],
        "lots": [], "legs": [leg | {"id": "leg"}, leg | {"id": "b:leg"}], "routes": [],
        "scenarios": [
            {"id": "a:b", "probability": .5, "signal": "first",
             "conditions": {"leg": {"status": "closed"}}},
            {"id": "a", "probability": .5, "signal": "second",
             "conditions": {"b:leg": {"status": "forecast"}}},
        ],
    }}
    key = import_snapshot(client, raw)
    facts = client.get("/api/v1/snapshots/"+key+"/facts/restrictions", headers=auth("analyst")).json()
    assert {row["id"]: row["data"]["status"] for row in facts["items"]} == {
        "a%3Ab:leg": "closed", "a:b%3Aleg": "forecast",
    }


@pytest.mark.parametrize("fixture", ["control", "onward"])
def test_import_accepts_exported_kernel_fixtures(client, fixture):
    import json
    from zavoz import examples
    from zavoz.codec import encode

    raw = json.loads(encode(getattr(examples, fixture)()))
    key = import_snapshot(client, raw)
    saved = client.get("/api/v1/snapshots/"+key, headers=auth("analyst")).json()
    assert saved["payload"] == raw


def test_stage91_prepares_immutable_forecast_driven_snapshot_and_runs_pipeline(client):
    key = client.get("/api/v1/corridor/early", headers=auth("analyst")).json()["snapshot_id"]
    route = "/api/v1/stage91/prepare"
    body = {
        "base_snapshot_id": key, "network": "multimodal", "cut": "2026-09-22",
        "horizon_days": 3, "model": "local_drift", "ice": "open_water", "clearance_cm": 10,
        "readings": [{"station": station, "date": f"2026-09-{day}", "depth_cm": depth}
                     for station in ("severny", "ust-kuiga")
                     for day, depth in ((20, 170), (21, 160), (22, 150))],
    }
    assert client.post(route, headers=auth("analyst"), json=body).status_code == 403
    preview = client.post(route, headers=auth("dispatcher"), json=body)
    assert preview.status_code == 201, preview.text
    preview = preview.json()
    forecast = client.get("/api/v1/forecasts/" + preview["forecast_id"], headers=auth("analyst"))
    assert forecast.status_code == 200, forecast.text
    assert forecast.json()["forecast"]["schema"] == "zavoz.stage91.depth-stress.v1"
    assert preview["original_plan"]["delivered_t"] == 10
    assert preview["snapshot_id"] != key
    assert preview["constraint_mode"] == "dated_slots"
    assert not preview["operationally_authorized"]
    river = lambda item: next(row for row in item["restrictions"] if row["leg"] == "river")
    assert river(preview)["capacity_t"] == 1
    later = client.post(route, headers=auth("dispatcher"), json=body | {"horizon_days": 1}).json()
    assert later["snapshot_id"] != preview["snapshot_id"]
    assert later["constraint_mode"] == "dated_slots"
    assert river(later)["capacity_t"] == 0
    legacy = client.post(route, headers=auth("dispatcher"),
                         json=body | {"horizon_days": 1, "static_scenario": True}).json()
    assert legacy["constraint_mode"] == "static_minimum"
    assert river(legacy)["capacity_t"] == 5
    assert client.post(route, headers=auth("dispatcher"), json=body).json()["snapshot_id"] == preview["snapshot_id"]
    assert client.post(route, headers=auth("dispatcher"), json=body | {"readings": [
        *body["readings"], {"station": "severny", "date": "2026-09-23", "depth_cm": 200}
    ]}).status_code == 422
    ice = client.post(route, headers=auth("dispatcher"), json=body | {"ice": "freeze_up"}).json()
    assert river(ice)["reason"] == "ice_outside_vessel_envelope"
    snapshot = client.get("/api/v1/snapshots/" + preview["snapshot_id"], headers=auth("analyst")).json()
    assert snapshot["payload"] == preview["snapshot"]
    assert client.post("/api/v1/snapshots", headers=auth("dispatcher"), json=snapshot["payload"]).status_code == 422
    assert "hydrology-stress" not in {row["scope"] for row in client.get(
        "/api/v1/corridors", headers=auth("analyst")).json()["cases"]}
    assert client.get("/api/v1/corridor/early", headers=auth("analyst")).json()["snapshot_id"] == key

    job = run_job(client, ice["snapshot_id"])
    assert wait_for(client, job)["status"] == "verified"
    kpis = client.get(job + "/kpis", headers=auth("analyst")).json()["items"]
    assert kpis["milp"]["expected"]["delivered_t"]["value"] == 8
    assert kpis["milp"]["expected"]["shortage_t"]["value"] == 2
    assert kpis["milp"]["expected"]["transport_cost_rub"]["value"] == 55_200
    assert client.get(job+"/alternatives/milp/verification", headers=auth("analyst")).json()[
        "independent"]["physically_feasible"]


def test_stage93_corridor_closure_uses_real_bulletins_and_preserves_profile_limits(client):
    demo = client.get(
        "/api/v1/stage93/corridor-closure?vessel_class=demo-main",
        headers=auth("analyst"),
    )
    assert demo.status_code == 200
    demo_report = demo.json()
    assert demo_report["first_load_restriction_date"] == "2026-09-20"
    assert demo_report["first_closure_date"] == "2026-09-25"
    assert demo_report["rows"][0]["depth_type"] == "факт; бюллетень РЕЧ-22"

    tz = client.get(
        "/api/v1/stage93/corridor-closure?vessel_class=tz-empty",
        headers=auth("analyst"),
    )
    assert tz.status_code == 200
    tz_report = tz.json()
    assert tz_report["first_closure_date"] == "2026-09-15"
    assert all(row["capacity_t"] is None for row in tz_report["rows"])


def test_stage93_replay_filters_future_bulletins_and_keeps_after_facts_separate(client):
    endpoint = "/api/v1/stage93/rolling-replay?decision_date=2026-09-22&vessel_class=demo-main"
    response = client.get(endpoint, headers=auth("analyst"))
    assert response.status_code == 200
    replay = response.json()
    assert replay["training_through"] == "2026-09-22"
    assert all(day <= replay["decision_date"] for day in replay["bulletins_used"])
    assert {row["horizon_days"] for row in replay["forecasts"]} == {1, 2, 3}
    assert replay["future_facts"] == []
    assert replay["first_closure_date"] is None
    assert all(row["bulletin_date"] <= replay["decision_date"] for row in replay["rows"])
    assert all(row["delivery_risk"]["sample_through"] <= replay["decision_date"]
               for row in replay["forecasts"])
    assert all(row["delivery_risk"]["status"] == "few_errors" for row in replay["forecasts"])
    assert all("robust_capacity" not in row for row in replay["forecasts"])

    robust = client.get(
        endpoint + "&uncertainty_margin_cm=10",
        headers=auth("analyst"),
    ).json()
    robust_trend = next(row for row in robust["forecasts"]
                        if row["method"] == "trend" and row["horizon_days"] == 1)
    assert robust_trend["allowed_load_t"] == 33
    assert robust_trend["robust_capacity"]["lower_depth_cm"] == 150
    assert robust_trend["robust_capacity"]["allowed_load_t"] == 26
    assert robust["forecasts"] != replay["forecasts"]

    hindsight = client.get(endpoint + "&show_after=true", headers=auth("analyst")).json()
    assert hindsight["forecasts"] == replay["forecasts"]
    assert all(row["date"] > replay["decision_date"] for row in hindsight["future_facts"])

    completed = client.get(endpoint.replace("2026-09-22", "2026-09-30"),
                           headers=auth("analyst")).json()
    assert all(row["delivery_risk"]["status"] == "estimated" for row in completed["forecasts"])
    assert all(row["delivery_risk"]["n"] >= 10 for row in completed["forecasts"])
    tz = client.get(endpoint.replace("demo-main", "tz-empty"),
                    headers=auth("analyst")).json()
    assert all(row["delivery_risk"]["status"] == "threshold_unknown"
               and row["delivery_risk"]["probability"] is None for row in tz["forecasts"])


def test_stage91_calendar_and_legacy_static_modes_change_demo_milp(client):
    base = client.get("/api/v1/corridor/early", headers=auth("analyst")).json()["snapshot_id"]
    body = {
        "base_snapshot_id": base,
        "network": "multimodal",
        "cut": "2026-09-22",
        "horizon_days": 1,
        "model": "local_drift",
        "ice": "open_water",
        "clearance_cm": 10,
        "readings": [
            {"station": station, "date": f"2026-09-{day}", "depth_cm": depth}
            for station in ("severny", "ust-kuiga")
            for day, depth in ((20, 170), (21, 160), (22, 150))
        ],
    }

    def run_mode(static_scenario):
        prepared = client.post(
            "/api/v1/stage91/prepare",
            headers=auth("dispatcher"),
            json=body | {"static_scenario": static_scenario},
        )
        assert prepared.status_code == 201, prepared.text
        prepared = prepared.json()
        run = run_job(client, prepared["snapshot_id"], budget=12)
        assert wait_for(client, run)["status"] == "verified"
        kpis = client.get(run + "/kpis", headers=auth("analyst")).json()["items"]["milp"]["expected"]
        report = client.get(run + "/result", headers=auth("analyst")).json()["report"]
        return (
            prepared,
            {key: kpis[key]["value"] for key in ("delivered_t", "shortage_t", "transport_cost_rub")},
            report["changes"],
        )

    dated, dated_kpis, dated_changes = run_mode(False)
    static, static_kpis, static_changes = run_mode(True)
    assert dated["constraint_mode"] == "dated_slots"
    assert static["constraint_mode"] == "static_minimum"
    assert dated["restrictions"] != static["restrictions"]
    assert dated_kpis != static_kpis
    for changes in (dated_changes, static_changes):
        assert changes
        explanations = [change["stage91_explanation"] for change in changes]
        assert all(item["status"] == "available" for item in explanations)
        counterfactual = explanations[0]["rejected_alternative"]["counterfactual"]
        assert counterfactual["type"].startswith("модель; повторный MILP")
        assert counterfactual["shortage_t"] is not None


def test_stage91_uncertainty_margin_is_opt_in_and_reaches_milp_constraints(client):
    base = client.get("/api/v1/corridor/early", headers=auth("analyst")).json()["snapshot_id"]
    body = {
        "base_snapshot_id": base,
        "network": "multimodal",
        "cut": "2026-09-22",
        "horizon_days": 3,
        "model": "local_drift",
        "ice": "open_water",
        "clearance_cm": 10,
        "readings": [
            {"station": station, "date": f"2026-09-{day}", "depth_cm": depth}
            for station in ("severny", "ust-kuiga")
            for day, depth in ((20, 170), (21, 160), (22, 150))
        ],
    }

    def prepare(extra):
        response = client.post(
            "/api/v1/stage91/prepare",
            headers=auth("dispatcher"),
            json=body | extra,
        )
        assert response.status_code == 201, response.text
        return response.json()

    standard = prepare({})
    robust = prepare({"uncertainty_margin_cm": 10})
    standard_river = next(row for row in standard["restrictions"] if row["leg"] == "river")
    robust_river = next(row for row in robust["restrictions"] if row["leg"] == "river")

    assert standard["uncertainty_margin_cm"] == 0
    assert robust["uncertainty_margin_cm"] == 10
    assert robust["uncertainty_margin_source"].startswith("request scenario value")
    assert standard_river["capacity_t"] > robust_river["capacity_t"]
    assert robust_river["capacity_t"] == 0

    robust_run = run_job(client, robust["snapshot_id"], budget=12)
    assert wait_for(client, robust_run)["status"] == "verified"

    invalid = client.post(
        "/api/v1/stage91/prepare",
        headers=auth("dispatcher"),
        json=body | {"uncertainty_margin_cm": -1},
    )
    assert invalid.status_code == 422
