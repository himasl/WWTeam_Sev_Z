"""Reproduce the local HTTP workflow with fresh credentials, SQLite and real solver child."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import httpx

API = "/api/v1"


def check_http(base, tokens, began, openapi_path=None, *, check_stage5=False, check_stage51=False):
    with httpx.Client(base_url=base,trust_env=False,timeout=10) as client:
        deadline = monotonic()+10
        while monotonic() < deadline:
            try:
                if client.get("/health").status_code == 200:
                    break
            except httpx.ConnectError:
                pass
            sleep(.025)
        else:
            raise RuntimeError("local API did not start")
        startup = monotonic()-began

        def request(method, path, *, role="analyst", expected=200, headers=None, **kwargs):
            headers = {"Authorization": "Bearer "+tokens[role]} | (headers or {})
            result = client.request(method, API+path, headers=headers, **kwargs)
            assert result.status_code == expected,(path,result.status_code,result.text[:300])
            return result.json()

        def wait_for_terminal(path):
            until = monotonic() + 12
            while monotonic() < until:
                status = request("GET", path)["status"]
                if status not in {"queued", "running"}:
                    return status
                sleep(.01)
            raise AssertionError(f"{path} did not reach a terminal state")

        summary = request("GET","/corridor/early")
        assert any(item["probability_deficit"] > 0
                   for item in summary["preflight"]["reference_supply"].values())
        assert request("GET", "/corridor/early/map")["geojson"]["type"] == "FeatureCollection"
        assert request("GET", "/corridor/early/sources")["items"]
        assert request("GET", "/snapshots/"+summary["snapshot_id"]+"/facts/slots")["items"]
        vehicle = summary["fleet"][0]["id"]
        assert request("GET", "/snapshots/"+summary["snapshot_id"]+"/fleet/"+vehicle)["actual_position"] is None
        bound_forecast = request("GET", "/forecasts/"+summary["forecast_id"])
        assert bound_forecast["forecast"]["authorizes_navigation"] is False
        for path in ("/snapshots", "/retrospective"):
            request("GET", path)
        raw = request("GET","/snapshots/"+summary["snapshot_id"])["payload"]
        key = request("POST","/snapshots",role="dispatcher",expected=201,json=raw)["snapshot_id"]
        forecast = request("GET","/forecasts")["forecast"]
        elapsed = []
        for iteration in range(5):
            sent = monotonic()
            run = request("POST","/runs",role="dispatcher",expected=202,
                          json={"snapshot_id":key,"budget_seconds":10.0})
            accepted = monotonic()-sent
            path = "/runs/"+run["id"]
            status = wait_for_terminal(path)
            assert status=="verified",status
            ready = monotonic()-sent
            result = request("GET",path+"/result")
            kpis = request("GET",path+"/kpis")["items"]["milp"]["expected"]
            assert kpis["shortage_t"]["value"]==0 and kpis["delivered_t"]["value"]==40
            elapsed.append({
                "submit_http_seconds":round(accepted,4),"until_terminal_http_seconds":round(ready,4),
                "child_seconds":round(result["child_pipeline_seconds"],4),
                "queue_and_child_seconds":round(result["queue_and_child_seconds"],4),
                "solver_seconds":round(result["report"]["solution"]["solve_seconds"],4),
                "submit_through_kpis_seconds":round(monotonic()-sent,4),
            })
        alternatives = request("GET", path+"/alternatives")["items"]
        assert any(row["id"] == "milp" and row["status"] == "verified" for row in alternatives)
        assert request("GET", path+"/alternatives/milp/verification")["independent"]["physically_feasible"]
        assert request("GET", path+"/original")["original"] == raw["problem"]["reference"]
        assert request("GET", path+"/diagnosis")["recommended_risk"]
        draft = request("POST","/drafts",role="dispatcher",expected=201,
                        json={"run_id":run["id"],"alternative_id":"milp"})
        draft_path = "/drafts/"+draft["id"]
        request("POST",draft_path+"/submit",role="dispatcher")
        decision = request("POST",draft_path+"/decisions",role="approver",json={"decision":"approve"})
        assert decision["status"]=="prototype_approved" and decision["operationally_authorized"] is False
        retro = request("GET","/retrospective/2026")
        sample = request("GET", "/economics/scenarios")
        economics = request("POST", "/economics/calculate", json=sample["inputs"])
        assert economics == sample["effect"]
        assert retro["effect"]["additional_cost_rub"] == 124000

        negative = {}
        assert client.get(API+"/snapshots").status_code == 401
        negative["anonymous"] = 401
        request("POST", "/runs", expected=403, json={"snapshot_id": key})
        negative["analyst_cannot_enqueue"] = 403
        request("POST", draft_path+"/decisions", role="approver", expected=409,
                json={"decision": "approve"})
        negative["repeat_approval"] = 409
        request("POST", "/runs", role="dispatcher", expected=422,
                content='{"snapshot_id":"'+key+'","budget_seconds":1e999}',
                headers={"Content-Type": "application/json"})
        negative["invalid_budget"] = 422
        invalid = deepcopy(raw)
        invalid["problem"]["routes"][0]["legs"] = ["missing-slot"]
        request("POST", "/snapshots", role="dispatcher", expected=422, json=invalid)
        negative["invalid_route"] = 422
        stale = request("GET", "/forecasts?as_of=2026-12-04")["forecast"]
        assert stale["status"] == "stale_latest_observation"
        assert all(not point["forecasts"] for station in stale["stations"].values()
                   for point in station["point_forecasts"].values())
        negative["stale_forecast"] = stale["status"]

        pending = request("POST", "/drafts", role="dispatcher", expected=201,
                          json={"run_id": run["id"], "alternative_id": "milp"})
        pending_path = "/drafts/"+pending["id"]
        request("POST", pending_path+"/submit", role="dispatcher")
        newer = raw | {"problem": raw["problem"] | {"version": "verification-revision"}}
        assert request("POST", "/snapshots", role="dispatcher", expected=201,
                       json=newer)["snapshot_id"] != key
        assert request("POST", "/snapshots", role="dispatcher", expected=201,
                       json=raw)["snapshot_id"] == key
        assert request("GET", pending_path)["status"] == "stale"
        request("POST", pending_path+"/decisions", role="approver", expected=409,
                json={"decision": "approve"})
        assert request("GET", path+"/result") == result
        negative["approval_after_snapshot_change"] = 409
        negative["historical_result_preserved"] = True

        for expected_status, budget in (("cancelled", 10.0), ("timed_out", .05)):
            operation = request("POST", "/runs", role="dispatcher", expected=202,
                                json={"snapshot_id": key, "budget_seconds": budget})
            operation_path = "/runs/"+operation["id"]
            if expected_status == "cancelled":
                request("POST", operation_path+"/cancel", role="dispatcher")
            assert wait_for_terminal(operation_path) == expected_status
            request("GET", operation_path+"/result", expected=409)
            request("GET", operation_path+"/alternatives/milp/verification", expected=409)
            negative[expected_status] = {"status": expected_status, "result_http_status": 409}

        no_transport = {
            "schema": "zavoz.snapshot.v1",
            "problem": {
                "version": "verification-no-transport", "days": 1,
                "sites": [{"id": "receiver", "stock": 0, "demand": [1], "capacity": 10, "mandatory": 1}],
                "lots": [], "legs": [], "routes": [],
                "scenarios": [{"id": "s", "probability": 1, "signal": "s"}],
            },
        }
        missing_key = request("POST", "/snapshots", expected=201, role="dispatcher",
                              json=no_transport)["snapshot_id"]
        blocked = request("POST", "/runs", expected=202, role="dispatcher",
                          json={"snapshot_id": missing_key})
        blocked_path = "/runs/"+blocked["id"]
        assert wait_for_terminal(blocked_path) == "infeasible"
        rejected = request("GET", blocked_path+"/alternatives")["items"]
        assert rejected and all(row["status"] == "rejected" and row["plan"] is None for row in rejected)
        request("POST", "/drafts", expected=409, role="dispatcher",
                json={"run_id": blocked["id"], "alternative_id": rejected[0]["id"]})
        negative["no_transport"] = "infeasible"
        negative["rejected_alternative_cannot_be_drafted"] = 409

        stage5 = None
        if check_stage5:
            product = request("GET", "/forecast-products?as_of=2026-09-21")
            assert product["model_status"] == "artifact_verified"
            assert product["authorizes_navigation"] is False
            stale_product = request("GET", "/forecast-products?as_of=2026-12-04")
            assert stale_product["status"] == "stale"
            report = request("GET", "/retrospective/2026/forecast-policies")
            stage5 = {"artifact": product["artifact_sha256"], "stale_status": stale_product["status"],
                      "rolling_cases": len(report["rolling_bookings"]), "cases": {}}
            for policy, expected in (("persistence", 204000), ("trend-candidate", 316000)):
                case = f"stage5-2026-09-21-{policy}"
                snapshot = report["snapshot_cases"][case]
                corridor = request("GET", "/corridor/"+case)
                slots = {entry["id"] for entry in corridor["confirmed_slots"]}
                assert ("regular-upper" in slots) == (policy == "persistence")
                assert corridor["forecast_scenario"]["signal"]["affected_slot"] == "regular-upper"
                operation = request("POST", "/runs", role="dispatcher", expected=202,
                                    json={"snapshot_id": snapshot})
                location = "/runs/"+operation["id"]
                assert wait_for_terminal(location) == "verified"
                result5 = request("GET", location+"/result")
                verification = request("GET", location+"/alternatives/milp/verification")
                forecast5 = request("GET", "/forecasts/"+result5["forecast_id"])
                assert forecast5["forecast"] == product
                assert verification["independent"]["physically_feasible"]
                assert result5["report"]["solution"]["evaluation"]["cost"] == expected
                stage5["cases"][policy] = {"model_cost_rub": expected,
                    "forecast_id": result5["forecast_id"],
                    "signal": result5["report"]["forecast_scenario"]["signal"]["state"]}

        stage51 = None
        if check_stage51:
            products = request("GET", "/forecast-products/hardened?as_of=2026-09-21")
            assert products["bundle"]["model_status"] == "artifact_verified"
            assert products["navigation"]["status"] == "unknown"
            assert products["navigation"]["published_evidence"]
            assert all(row["published_date"] <= "2026-09-21"
                       for row in products["navigation"]["published_evidence"])
            assert request("GET", "/forecast-products/hardened?as_of=2026-12-04")["bundle"]["status"] == "stale"
            comparisons = request("GET", "/retrospective/2026/hardening")
            assert comparisons["outcomes_are_synthetic"]
            assert request("GET", "/fleet/hardening")["provenance"] == "SYNTHETIC"
            measured = {}
            for case, snapshot in comparisons["snapshot_cases"].items():
                begin = monotonic()
                created = request("POST", "/runs", role="dispatcher", expected=202,
                                  json={"snapshot_id": snapshot})
                route = "/runs/"+created["id"]
                assert wait_for_terminal(route) == "verified"
                outcome = request("GET", route+"/result")
                independent = request("GET", route+"/alternatives/milp/verification")
                impact = request("GET", route+"/forecast-impact")
                kpi = request("GET", route+"/kpis")
                assert kpi["items"]["milp"]
                elapsed_s = monotonic()-begin
                assert impact["forecast_id"] == outcome["forecast_id"] == created["forecast_id"]
                assert request("GET", "/forecasts/"+impact["forecast_id"])["forecast"] == products["bundle"]
                assert independent["independent"]["physically_feasible"]
                assert not impact["consequences"]["calibrated"]
                measured[case] = {"elapsed_submit_to_verified_kpi_s": round(elapsed_s, 4),
                                  "signaled": impact["scenario"]["signal"]["state"],
                                  "solver_status": outcome["report"]["solution"]["status"]}
            assert len(measured) == 6
            assert comparisons["joint_scenarios"]["status"] in {"optimal", "limit"}
            stage51 = {"forecast_artifact": products["bundle"]["artifact_sha256"],
                       "measurements": measured, "roles_and_prior_results_verified": True}

        audit = request("GET", "/audit", role="admin")["items"]
        actions = {event["action"] for event in audit}
        assert {"snapshot_head_changed", "run_verified", "draft_prototype_approved",
                "run_cancelled", "run_timed_out", "run_infeasible"} <= actions
        schema = client.get("/openapi.json")
        schema.raise_for_status()
        assert schema.json()["openapi"].startswith("3.1")
        if openapi_path is not None:
            openapi_path.write_text(json.dumps(schema.json(), ensure_ascii=False, indent=2)+"\n",
                                    encoding="utf-8")
        return {"startup_seconds":round(startup,4),"measurements":elapsed,
                "approved":decision["status"],"audit_events":len(audit),"forecast_posts":len(forecast["stations"]),
                "negative_checks": negative, "audit_actions": sorted(actions),
                "openapi_paths": len(schema.json()["paths"]),
                "stage5": stage5,
                "stage51": stage51,
                "sensitivity_effect_rub":{key:row["scale"]["net_effect_rub"]
                                          for key,row in economics["scenarios"].items()}}


def database_checks(database):
    with sqlite3.connect(database) as connection:
        migration = connection.execute("PRAGMA user_version").fetchone()[0]
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        violations = connection.execute("PRAGMA foreign_key_check").fetchall()
    assert migration >= 3 and integrity == "ok" and not violations
    return {"migration": migration, "integrity_check": integrity, "foreign_key_violations": len(violations)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openapi", type=Path, help="save the schema served by the verified instance")
    parser.add_argument("--stage5", action="store_true", help="verify forecast-driven plans")
    parser.add_argument("--stage51", action="store_true", help="verify six hardening policies")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="zavoz-http-") as directory:
        path = Path(directory)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port = sock.getsockname()[1]
        credentials = path/"roles.json"
        common = ["--db",str(path/"test.sqlite"),"--tokens",str(credentials),"--port",str(port)]
        command = [sys.executable,"-m","zavoz.service"]
        subprocess.run(command+["init"]+common,check=True,stdout=subprocess.DEVNULL)
        tokens = {details[1]:token for token,details in json.loads(credentials.read_text()).items()}
        began = monotonic()
        server = subprocess.Popen(command+["serve"]+common)
        try:
            result = check_http(f"http://127.0.0.1:{port}", tokens, began, args.openapi,
                                check_stage5=args.stage5, check_stage51=args.stage51)
            result["database"] = database_checks(path/"test.sqlite")
            print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


if __name__=="__main__":
    main()
