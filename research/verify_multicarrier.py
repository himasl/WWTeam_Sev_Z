"""Exercise both profiles through real local Uvicorn, SQLite and solver processes."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import socket
import sqlite3
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import httpx

API = "/api/v1"
ORGS = ("lorp", "demo_river_b")
TERMINAL = {"verified", "infeasible", "timed_out", "failed", "cancelled"}


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return str(sock.getsockname()[1])


def wait_for_server(client, process):
    deadline = monotonic() + 15
    while monotonic() < deadline and process.poll() is None:
        try:
            if client.get("/health").status_code == 200:
                return
        except httpx.ConnectError:
            pass
        sleep(.025)
    raise RuntimeError("local verification API did not start")


def verify(client, credentials, openapi_path):
    checks = {}

    def send(org, path, *, role="analyst", method="GET", status=200, target=None, **options):
        token = credentials[org, role]
        url = f"/organizations/{target or org}{API}{path}"
        headers = {"Authorization": f"Bearer {token}"} | options.pop("headers", {})
        response = client.request(method, url, headers=headers, **options)
        assert response.status_code == status, (method, path, response.status_code, response.text[:300])
        assert response.headers["Cache-Control"] == "private, no-store"
        return response.json()

    def post(org, path, value=None, *, status=200, role="dispatcher", target=None):
        return send(org, path, method="POST", role=role, status=status, target=target, json=value)

    def await_run(org, run_id):
        until = monotonic() + 12
        while monotonic() < until:
            row = send(org, f"/runs/{run_id}")
            if row["status"] in TERMINAL:
                return row["status"]
            sleep(.01)
        raise AssertionError("calculation did not reach a terminal state")

    contexts = {}
    snapshots = {}
    forecasts = {}
    for org in ORGS:
        headers = {"Authorization": "Bearer " + credentials[org, "analyst"]}
        discovery = client.get(API + "/profiles", headers=headers)
        assert discovery.status_code == 200
        assert [x["organization_id"] for x in discovery.json()["items"]] == [org]
        contexts[org] = send(org, "/context")
        assert contexts[org]["api_base"] == discovery.json()["items"][0]["api_base"]
        index = send(org, "/corridors")
        assert any(row["scope"] == "early" for row in index["cases"])
        case = send(org, "/corridor/early")
        snapshots[org] = case["snapshot_id"]
        forecasts[org] = case["forecast_id"]
        assert any(r["probability_deficit"] > 0 for r in case["preflight"]["reference_supply"].values())
        assert send(org, "/corridor/early/map")["geojson"]["type"] == "FeatureCollection"
        assert send(org, "/corridor/early/sources")["items"]
        assert send(org, "/forecasts/" + forecasts[org])["forecast"]["authorizes_navigation"] is False
        assert send(org, "/forecast-products")["authorizes_navigation"] is False
        assert send(org, "/stations")["items"]
    assert client.get(API + "/profiles").status_code == 401
    assert client.get("/openapi.json").status_code == 401
    if openapi_path is not None:
        headers = {"Authorization": "Bearer " + credentials["demo_river_b", "analyst"]}
        response = client.get("/openapi.json", headers=headers)
        response.raise_for_status()
        openapi_path.write_text(json.dumps(response.json(), ensure_ascii=False, indent=2) + "\n")

    assert send("lorp", "/retrospective/2026")["effect"]["additional_cost_rub"] == 124000
    selection = {
        "station_id": "private-gauge", "source_id": "demo-private", "target": "water_level",
        "vertical_datum": "private-gauge-datum", "horizon_days": 1,
    }
    demo = "demo_river_b"
    point = send(demo, "/forecast-selection", params=selection | {"model_id": "ridge_ar"})
    assert point["status"] == "available" and point["model_status"] == "research"
    assert send(demo, "/forecast-selection", params=selection | {"as_of": "2027-08-01"})["status"] == "stale"
    assert send(demo, "/forecast-selection", params=selection | {"vertical_datum": "other"})["point"] is None
    absent = send(demo, "/forecast-selection", params=selection | {
        "station_id": "no-gauge-data", "source_id": "synthetic-unobserved", "vertical_datum": "no-gauge-data-datum",
    })
    assert absent["status"] == "unavailable" and absent["point"] is None
    no_release = send(demo, "/forecast-selection", params=selection | {
        "as_of": "2027-06-21", "model_id": "ridge_ar",
    })
    assert no_release["model_id"] == "persistence" and no_release["fallback"]["used"]
    send("lorp", "/forecast-selection", params=selection, status=404)
    checks["forecast"] = {"private_research": point, "missing_station_series": absent["reason"],
                          "stale": True, "before_model_release": no_release["fallback"]}

    def calculate(org, snapshot_id):
        began = monotonic()
        run = post(org, "/runs", {"snapshot_id": snapshot_id}, status=202)
        assert run["snapshot_id"] == snapshot_id and await_run(org, run["id"]) == "verified"
        path = "/runs/" + run["id"]
        result = send(org, path + "/result")
        checked = send(org, path + "/alternatives/milp/verification")
        assert checked["independent"]["physically_feasible"]
        assert checked["independent"]["evaluation"]["snapshot_sha256"]
        kpis = send(org, path + "/kpis")["items"]["milp"]["expected"]
        elapsed = round(monotonic() - began, 6)
        assert result["snapshot_id"] == snapshot_id
        return run, {key: kpis[key]["value"] for key in
                     ("delivered_t", "on_time_t", "shortage_t", "transport_cost_rub", "loaded_transport_legs",
                      "fleet_load_factor")}, elapsed

    timings = {name: [] for name in ORGS}
    runs, expected = {}, {"lorp": (40, 316000), demo: (14, 13220)}
    with ThreadPoolExecutor(max_workers=2) as pool:
        parallel = {org: pool.submit(calculate, org, snapshots[org]) for org in ORGS}
        for org, future in parallel.items():
            runs[org], _, elapsed = future.result()
            timings[org].append(elapsed)
    checks["parallel_verified"] = True

    drafts = {}
    for org in ORGS:
        for _ in range(5):
            runs[org], kpis, elapsed = calculate(org, snapshots[org])
            assert (kpis["delivered_t"], kpis["transport_cost_rub"]) == expected[org], kpis
            assert kpis["shortage_t"] == 0
            timings[org].append(elapsed)
        checks[org] = {"early_kpis": kpis, "elapsed_seconds": timings[org][1:],
                       "median_seconds": median(timings[org][1:]), "parallel_seconds": timings[org][0]}
        run = runs[org]["id"]
        draft = post(org, "/drafts", {"run_id": run, "alternative_id": "milp"}, status=201)
        location = "/drafts/" + draft["id"]
        drafts[org] = draft["id"]
        post(org, location + "/submit")
        decision = post(org, location + "/decisions", {"decision": "approve"}, role="approver")
        assert decision["status"] == "prototype_approved" and decision["operationally_authorized"] is False
        post(org, location + "/decisions", {"decision": "approve"}, role="approver", status=409)
        assert any(row["ref"] == draft["id"] for row in send(org, "/audit", role="admin")["items"])

    blocked = send(demo, "/corridor/no_resources")
    assert not blocked["confirmed_slots"]
    assert set(blocked["excluded_slots"].values()) == {"closed_in_all_scenarios"}
    _, shortage, _ = calculate(demo, blocked["snapshot_id"])
    assert shortage["delivered_t"] == 0 and shortage["shortage_t"] == 14
    _, normal, _ = calculate(demo, send(demo, "/corridor/normal")["snapshot_id"])
    assert normal["transport_cost_rub"] == 8 * 850 + 6 * 630 == 10580
    assert normal["delivered_t"] == 14 and normal["shortage_t"] == 0
    checks[demo].update(normal_kpis=normal, no_resources_kpis=shortage)

    economics = send(demo, "/economics/scenarios")
    assert post(demo, "/economics/calculate", economics["inputs"], role="analyst") == economics["effect"]
    base = economics["effect"]["scenarios"]["base"]["pilot"]
    assert base["net_effect_rub"] == 6000 * .2 + 2 * 350 - 400 - 2000 - 300 == -800
    lorp = send("lorp", "/economics/scenarios")["effect"]["scenarios"]["base"]["pilot"]
    assert lorp["net_effect_rub"] == -600000
    checks["economic_base_pilot_rub"] = {demo: base["net_effect_rub"], "lorp": lorp["net_effect_rub"]}

    for org, other in (("lorp", demo), (demo, "lorp")):
        assert snapshots[other] not in {row["id"] for row in send(org, "/snapshots")["items"]}
        assert drafts[other] not in {row["ref"] for row in send(org, "/audit", role="admin")["items"]}
        key, run, draft = snapshots[other], runs[other]["id"], drafts[other]
        for path in (f"/snapshots/{key}", f"/snapshots/{key}/facts/vehicles",
                     f"/snapshots/{key}/fleet/demo-main", f"/forecasts/{forecasts[other]}",
                     f"/runs/{run}", f"/runs/{run}/result", f"/runs/{run}/kpis", f"/runs/{run}/original",
                     f"/runs/{run}/diagnosis", f"/runs/{run}/alternatives",
                     f"/runs/{run}/alternatives/milp/verification", f"/runs/{run}/forecast-impact",
                     f"/drafts/{draft}"):
            assert send(org, path, status=404) == {"detail": "record not found"}
        post(org, "/runs", {"snapshot_id": key}, role="admin", status=404)
        post(org, "/drafts", {"run_id": run, "alternative_id": "milp"}, role="admin", status=404)
        post(org, f"/runs/{run}/cancel", role="admin", status=404)
        post(org, f"/drafts/{draft}/submit", role="admin", status=404)
        post(org, f"/drafts/{draft}/decisions", {"decision": "approve"}, role="approver", status=404)
        send(org, "/economics/scenarios", target=other, status=404,
             headers={"X-Organization-Id": other})
        send(org, "/audit", role="admin", status=404, target=other)
        post(org, "/runs", {"snapshot_id": snapshots[org], "organization_id": other}, status=422)
    send(demo, "/retrospective/2026", status=404)
    post(demo, "/snapshots", {"organization_id": "lorp"}, status=409)
    checks["isolation"] = "passed across both orgs, direct and nested references, roles and headers"
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openapi", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="zavoz-multicarrier-") as directory:
        root = Path(directory)
        tokens_path = root / "actors.json"
        state = root / "db"
        command = [sys.executable, "-m", "zavoz.service"]
        subprocess.run(command + ["init-tenants", "--organization", "lorp", "--organization", "demo_river_b",
                                  "--tenant-tokens", str(tokens_path)], check=True, stdout=subprocess.DEVNULL)
        tokens = {(org, actor.removeprefix("demo-")): token
                  for token, (org, actor, _) in json.loads(tokens_path.read_bytes()).items()}
        port = free_port()
        began = monotonic()
        with subprocess.Popen(command + ["serve-tenants", "--port", port, "--tenant-tokens", str(tokens_path),
                                         "--state-dir", str(state)]) as process:
            try:
                with httpx.Client(base_url="http://127.0.0.1:" + port, trust_env=False, timeout=10) as client:
                    wait_for_server(client, process)
                    startup = round(monotonic() - began, 6)
                    results = verify(client, tokens, args.openapi)
            finally:
                process.terminate()
                process.wait(timeout=10)
        databases = {}
        for org in ORGS:
            with sqlite3.connect(state / (org + ".sqlite")) as conn:
                owner = conn.execute("SELECT organization_id FROM organization_owner").fetchone()[0]
                assert owner == org and conn.execute("PRAGMA foreign_key_check").fetchall() == []
                assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
                databases[org] = {"schema": conn.execute("PRAGMA user_version").fetchone()[0],
                                  "snapshots": conn.execute("SELECT count(*) FROM snapshots").fetchone()[0],
                                  "runs": conn.execute("SELECT count(*) FROM runs").fetchone()[0],
                                  "integrity": "ok"}
    print(json.dumps(results | {"cold_start_seconds": startup, "databases": databases,
                                 "environment": {"platform": platform.platform(),
                                                 "linux": platform.freedesktop_os_release().get("PRETTY_NAME"),
                                                 "python": platform.python_version(),
                                                 "sqlite": sqlite3.sqlite_version,
                                                 "cpu_available": len(os.sched_getaffinity(0)),
                                                 "dependencies": {p: version(p) for p in
                                                    ("fastapi", "pydantic", "uvicorn", "scipy", "numpy",
                                                     "httpx", "pytest", "hypothesis")}}},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
