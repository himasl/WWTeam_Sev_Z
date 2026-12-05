"""Verify Stage 7 prepared snapshots, checked budgets and economics over TCP."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import httpx

from research.verify_multicarrier import API, ORGS, TERMINAL, free_port, wait_for_server


def check(client, tokens, openapi=None):
    observed = {}
    demo = {"lorp":(72000,70500,8,32,-166000), "demo_river_b":(4720,4720,4,13,-1500)}

    def call(org, path, *, status=200, role="analyst", method="GET", namespace=None, **options):
        token = tokens[org, role]
        headers = {"Authorization":"Bearer "+token} | options.pop("headers", {})
        response = client.request(method,f"/organizations/{namespace or org}{API}{path}",headers=headers,**options)
        assert response.status_code == status, (org, path, response.status_code, response.text[:150])
        assert response.headers["Cache-Control"] == "private, no-store"
        return response.json()

    def post(org,path,status=201,role="dispatcher",**options):
        return call(org,path,status=status,role=role,method="POST",**options)

    def verify_profile(org):
        budget, cost, volume, shortage, net = demo[org]
        grid = call(org,"/priority/cases")
        assert grid["demo_budget_rub"] == budget and grid["operationally_authorized"] is False
        prepare = "/priority/cases/"+str(budget)
        post(org,prepare,status=403,role="analyst")
        post(org,"/priority/cases/-1",status=422)
        prepared = post(org,prepare)
        assert post(org,prepare) == prepared
        snapshot_id = prepared["snapshot_id"]
        snapshot = call(org,"/snapshots/"+snapshot_id)
        assert snapshot["payload"]["problem"]["operational_policy"] == "criticality_v1"
        enqueue_at = monotonic()
        accepted = post(org,"/runs",status=202,json={"snapshot_id":snapshot_id})
        run_id = accepted["id"]
        path = "/runs/"+run_id
        for _ in range(250):
            task = call(org,path)
            if task["status"] in TERMINAL:
                break
            sleep(.025)
        else:
            raise AssertionError("priority case did not finish")
        assert task["status"] == "verified"
        result = call(org,path+"/priority")
        variant = next(record for record in result["alternatives"] if record["id"]=="milp")
        branch = next(iter(variant["branches"].values()))
        assert branch["controllable_rub"] == cost and branch["unused_rub"] == budget-cost
        assert branch["total_shortage_t"] == shortage
        assert result["solver"]["status"] == "optimal"
        kpis = call(org,path+"/kpis")["items"]["milp"]["expected"]
        assert kpis["on_time_t"]["value"] == volume
        economic = call(org,path+"/economics/v2")
        assert (economic["snapshot_id"],economic["run_id"]) == (snapshot_id,run_id)
        assert economic["alternative"]["controllable_transport_cost_rub"] == cost
        assert economic["operationally_authorized"] is False
        finance = call(org,"/economics/v2")
        assert finance["scenarios"]["base"]["pilot"]["net_effect_rub"] == net
        assert finance["sensitivity"]
        call(org,path+"/economics/v2?baseline=milp&alternative=milp",status=422)
        draft = post(org,"/drafts",json={"run_id":run_id,"alternative_id":"milp"})
        draft_id = draft["id"]
        draft_path = "/drafts/"+draft_id
        post(org,draft_path+"/submit",status=200)
        post(org,draft_path+"/decisions",status=403,json={"decision":"approve"})
        approved = post(org,draft_path+"/decisions",status=200,role="approver",json={"decision":"approve"})
        assert approved["status"] == "prototype_approved" and approved["operationally_authorized"] is False
        post(org,draft_path+"/decisions",status=409,role="approver",json={"decision":"approve"})
        assert any(row["id"] == draft_id for row in call(org,"/drafts?status=prototype_approved")["items"])
        assert [row["id"] for row in call(org,"/runs?limit=1&snapshot_id="+snapshot_id)["items"]] == [run_id]
        assert any(row["ref"] == draft_id for row in call(org,"/audit",role="admin")["items"])
        assert call(org,"/corridor/early")["snapshot_id"] != snapshot_id
        return {"run_id":run_id,"snapshot_id":snapshot_id,"draft_id":draft_id,"priority":prepared["priority"],
                "case":prepared["case"],"branch":branch,"solver":result["solver"],
                "financial_base_pilot_rub":net,"economic_comparison":economic["comparison_mode"],
                "elapsed_verify_and_approve_s":round(monotonic()-enqueue_at,4)}

    assert client.get("/organizations/lorp/api/v1/priority/cases").status_code == 401
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {org:pool.submit(verify_profile,org) for org in ORGS}
        for org,future in futures.items():
            observed[org] = future.result()
    for org,foreign in (("lorp","demo_river_b"),("demo_river_b","lorp")):
        other = observed[foreign]
        for path in ("/runs/"+other["run_id"]+"/priority", "/runs/"+other["run_id"]+"/economics/v2",
                     "/drafts/"+other["draft_id"],"/snapshots/"+other["snapshot_id"],
                     "/runs?before_id="+other["run_id"]):
            call(org,path,status=404)
        assert not call(org,"/runs?snapshot_id="+other["snapshot_id"])["items"]
        call(org,"/economics/v2",namespace=foreign,status=404,headers={"X-Organization-Id":foreign})
    schema = client.get("/openapi.json",headers={"Authorization":"Bearer "+tokens["lorp","analyst"]})
    schema.raise_for_status()
    current = schema.json()
    legacy = json.loads(Path("research/results_stage5_2/openapi.json").read_bytes())
    for path, methods in legacy["paths"].items():
        for method, operation in methods.items():
            if method in {"get","post","delete","patch","put"}:
                assert current["paths"][path][method] == operation, (path, method)
    for name, contract in legacy["components"]["schemas"].items():
        assert current["components"]["schemas"][name] == contract, name
    if openapi:
        openapi.write_text(json.dumps(current,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    return {"schema":"zavoz.stage7-verification.v1","profiles":observed,"isolation":"passed",
            "legacy_openapi_unchanged":True,
            "operations":sum(len({method for method in methods if method in {"get","post","delete","patch","put"}})
                             for methods in current["paths"].values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openapi",type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="zavoz-stage7-http-") as directory:
        root = Path(directory)
        token_file = root/"tokens.json"
        state = root/"db"
        cli = [sys.executable,"-m","zavoz.service"]
        subprocess.run(cli+["init-tenants","--organization","lorp","--organization","demo_river_b",
                            "--tenant-tokens",str(token_file)],check=True,stdout=subprocess.DEVNULL)
        tokens = {(org,role):secret for secret,(org,_,role) in json.loads(token_file.read_bytes()).items()}
        port = free_port()
        with subprocess.Popen(cli+["serve-tenants","--port", port,"--tenant-tokens",str(token_file),
                                   "--state-dir",str(state)]) as process:
            try:
                with httpx.Client(base_url="http://127.0.0.1:"+port,trust_env=False,timeout=10) as client:
                    wait_for_server(client,process)
                    data=check(client,tokens,args.openapi)
            finally:
                process.terminate()
                process.wait(timeout=10)
        for owner in ORGS:
            with sqlite3.connect(state/(owner+".sqlite")) as db:
                assert db.execute("PRAGMA integrity_check").fetchone()==("ok",)
                assert db.execute("PRAGMA foreign_key_check").fetchall()==[]
                assert db.execute("SELECT organization_id FROM organization_owner").fetchone()==(owner,)
        data["sqlite_integrity"]="ok"
    print(json.dumps(data,ensure_ascii=False,indent=2))


if __name__ == "__main__":
    main()
