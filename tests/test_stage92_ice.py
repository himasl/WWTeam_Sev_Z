"""Temperature scenario -> immutable snapshot -> verified MILP; not ice calibration."""
from datetime import date, timedelta
from time import monotonic, sleep
import pytest
from fastapi.testclient import TestClient
from zavoz.service.api import create_app
from zavoz.service.stage91 import IceReading
from zavoz.ice_stage92 import temperature_scenario
from zavoz.stage9_transport import tighten
from zavoz.stage9_demo import schedule, envelopes
from zavoz.domain import InvalidInput

CUT = date(2026, 9, 22)
DAY = timedelta(days=1)


def readings(station="severny", state="open_water"):
    return [IceReading(station=station, date=CUT-i*DAY,
                       air_temperature_c=-4 if i < 2 else 2,
                       ice_state=state if i == 0 else None) for i in range(13, -1, -1)]


def test_ice_sensitivity_and_no_false_probability():
    rows = {r.date:r for r in readings()}
    result = temperature_scenario(rows,CUT,3)
    assert [r["scenario_state"] for r in result["points"]] == ["open_water","freeze_up","freeze_up"]
    assert result["status"] == "scenario" and not result["authorizes_navigation"]
    assert all(r["hazardous_ice_probability"] is None for r in result["points"])
    assert temperature_scenario({k:v for k,v in rows.items() if k != CUT-7*DAY},CUT,3)["status"] == "unavailable"
    rows[CUT] = rows[CUT].model_copy(update={"ice_state":None})
    assert temperature_scenario(rows,CUT,3)["status"] == "unavailable"
    warm = {r.date:r.model_copy(update={"air_temperature_c":5}) for r in readings(state="ice_cover")}
    assert all(p["scenario_state"] != "open_water" for p in temperature_scenario(warm,CUT,3)["points"])
    river, road = envelopes()
    with pytest.raises(InvalidInput, match="explicit synthetic"):
        tighten(schedule(),cut=CUT,anchor=CUT,points=(),river=river,road=road,allow_uncalibrated_ice_scenario=True)


@pytest.fixture
def api(tmp_path):
    tokens = {r:(r,r) for r in ("analyst","dispatcher","approver","admin")}
    with TestClient(create_app(db_path=tmp_path/"ice.sqlite", tokens=tokens)) as c:
        yield c


def auth(role="dispatcher"):
    return {"Authorization":f"Bearer {role}"}


def test_pipeline(api):
    key=api.get("/api/v1/corridor/early",headers=auth()).json()["snapshot_id"]
    body={"base_snapshot_id":key,"network":"multimodal","cut":str(CUT),"horizon_days":3,
          "model":"persistence","ice":"temperature_scenario","clearance_cm":10,
          "readings":[{"station":station,"date":str(CUT-i*DAY),"depth_cm":180}
                      for station in ("severny","ust-kuiga") for i in range(3)],
          "ice_readings":[r.model_dump(mode="json") for s in ("severny","ust-kuiga") for r in readings(s)]}
    route="/api/v1/stage91/prepare"
    assert api.post(route,headers=auth("analyst"),json=body).status_code==403
    def prepare(**kwargs):
        res=api.post(route,headers=auth(),json=body|kwargs)
        assert res.status_code==201,res.text
        return res.json()
    def gate(item,leg):
        return next(x for x in item["restrictions"] if x["leg"]==leg)
    def run(item,amount,cost):
        job=api.post("/api/v1/runs",headers=auth(),json={"snapshot_id":item["snapshot_id"],"budget_seconds":12})
        assert job.status_code==202,job.text
        path="/api/v1/runs/"+job.json()["id"]
        deadline=monotonic()+15
        while monotonic()<deadline:
            status=api.get(path,headers=auth()).json()["status"]
            if status not in ("queued","running"): break
            sleep(.025)
        assert status=="verified",api.get(path,headers=auth()).text
        kpis=api.get(path+"/kpis",headers=auth()).json()["items"]["milp"]["expected"]
        assert (kpis["delivered_t"]["value"],kpis["transport_cost_rub"]["value"])==(amount,cost)
        assert api.get(path+"/alternatives/milp/verification",headers=auth()).json()["independent"]["physically_feasible"]
    one=prepare(horizon_days=1,static_scenario=True)
    assert gate(one,"river")["capacity_t"]==10
    run(one,10,24000)
    three=prepare()
    assert gate(three,"river")["reason"]=="ice_outside_vessel_envelope"
    assert not three["operationally_authorized"]
    assert prepare()["snapshot_id"]==three["snapshot_id"]
    assert three["ice_trajectories"]["severny"]["points"][1]["scenario_state"]=="freeze_up"
    run(three,8,55200)
    winter=prepare(road_availability="winter")
    assert gate(winter,"winter")["capacity_t"]==10 and gate(winter,"road")["capacity_t"]==0
    run(winter,8,43200)
    closed=prepare(road_availability="closed")
    assert gate(closed,"road")["capacity_t"]==gate(closed,"winter")["capacity_t"]==0
    run(closed,0,0)
    missing=prepare(ice_readings=body["ice_readings"][:-1])
    assert gate(missing,"river")["reason"]=="unknown_depth_or_ice_for_transit"
    assert api.post(route,headers=auth(),json=body|{"ice_readings":body["ice_readings"]+[
        {"station":"nizhneyansk","date":str(CUT+DAY),"air_temperature_c":0}]}).status_code==422
    assert api.post(route,headers=auth(),json=body|{"ice_readings":[body["ice_readings"][0]]*2}).status_code==422
    assert api.get("/api/v1/corridor/early",headers=auth()).json()["snapshot_id"]==key


def test_calendar_mode_closes_ice_scenario_slot_beyond_forecast_horizon(api):
    key=api.get("/api/v1/corridor/early",headers=auth()).json()["snapshot_id"]
    body={"base_snapshot_id":key,"network":"multimodal","cut":str(CUT),"horizon_days":1,
          "model":"persistence","ice":"temperature_scenario","clearance_cm":10,
          "readings":[{"station":station,"date":str(CUT-i*DAY),"depth_cm":180}
                      for station in ("severny","ust-kuiga") for i in range(3)],
          "ice_readings":[r.model_dump(mode="json") for s in ("severny","ust-kuiga") for r in readings(s)]}
    response=api.post("/api/v1/stage91/prepare",headers=auth(),json=body)
    assert response.status_code==201,response.text
    river=next(row for row in response.json()["restrictions"] if row["leg"]=="river")
    assert river["capacity_t"]==0
    assert river["reason"]=="no_data_beyond_forecast_horizon"
