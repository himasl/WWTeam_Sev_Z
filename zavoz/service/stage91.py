"""Prepare an immutable, forecast-driven scenario for the ordinary run queue."""
from collections import defaultdict
from datetime import date
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..business import calculate_kpis
from ..codec import decode, encode
from ..domain import InfeasiblePlan, InvalidInput
from ..forecast import DAY, Level
from ..forecast_stage5 import GaugeSeries, fingerprint, fit_ridge, predict
from ..navigation_stage51 import VesselProfile
from ..ice_stage92 import temperature_scenario
from ..simulation import evaluate
from ..stage9_demo import envelopes, schedule
from ..stage9_transport import ForecastPoint, RiverEnvelope, tighten
from .work import preflight, snapshot_records

NODES = {"nizhneyansk", "severny", "ust-kuiga"}
REGULAR_VESSELS = {
    "demo-main": (100, 160, 40), "demo-reserve": (80, 100, 18), "demo-late": (80, 100, 8),
}


class DepthReading(BaseModel):
    model_config = ConfigDict(extra="forbid")
    station: Literal["nizhneyansk", "severny", "ust-kuiga"]
    date: date
    depth_cm: Annotated[float, Field(strict=True, ge=0, le=100000, allow_inf_nan=False)]


class IceReading(BaseModel):
    model_config = ConfigDict(extra="forbid")
    station: Literal["nizhneyansk", "severny", "ust-kuiga"]
    date: date
    air_temperature_c: Annotated[float, Field(strict=True, ge=-100, le=70, allow_inf_nan=False)] | None = None
    ice_state: Literal["open_water", "drifting_ice", "freeze_up", "ice_cover", "breakup"] | None = None


class Stage91Input(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_snapshot_id: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    network: Literal["selected", "multimodal"]
    cut: date
    horizon_days: Annotated[int, Field(strict=True, ge=1, le=3)]
    model: Literal["persistence", "local_drift", "ridge_ar"]
    static_scenario: bool = False
    ice: Literal["unknown", "open_water", "freeze_up", "temperature_scenario"]
    road_availability: Literal["road", "winter", "closed"] = "road"
    uncertainty_margin_cm: Annotated[
        float, Field(
            strict=True, ge=0, le=100000, allow_inf_nan=False,
            description="Forecast-depth planning margin; physical under-keel clearance is applied separately. 0 preserves prior behavior.",
        )
    ] = 0.0
    ice_readings: Annotated[list[IceReading], Field(max_length=42)] = Field(default_factory=list)
    clearance_cm: Annotated[int, Field(strict=True, ge=1, le=1000)]
    readings: Annotated[list[DepthReading], Field(min_length=1, max_length=2400)]


def _series(body):
    rows = defaultdict(list)
    seen = set()
    if not date(1900, 1, 1) <= body.cut <= date(2200, 12, 31):
        raise InvalidInput("Дата среза должна быть в пределах 1900–2200 годов.")
    for row in body.readings:
        if row.date > body.cut or row.date < date(1900, 1, 1):
            raise InvalidInput("Передавайте только наблюдения на дату среза и раньше.")
        key = (row.station, row.date)
        if key in seen:
            raise InvalidInput("В наборе повторяется пост и дата.")
        seen.add(key)
        # File-format assumption. Local user uploads contain no publisher timestamps.
        rows[row.station].append(Level(row.station, row.date, row.date, row.depth_cm, "cm", "user dataset"))
    return {key: GaugeSeries(readings) for key, readings in rows.items()}


def _ice_trajectories(body):
    rows = defaultdict(dict)
    for row in body.ice_readings:
        if not body.cut - 13 * DAY <= row.date <= body.cut:
            raise InvalidInput("Температура и лёд: передавайте только последние 14 дней до даты среза включительно.")
        if row.date in rows[row.station] or (row.air_temperature_c is None and row.ice_state is None):
            raise InvalidInput("Повтор или пустая запись температуры/льда.")
        rows[row.station][row.date] = row
    if body.ice != "temperature_scenario":
        if body.ice_readings:
            raise InvalidInput("Температурные данные передаются только в температурном сценарии.")
        return {}
    return {station: temperature_scenario(rows[station], body.cut, body.horizon_days) for station in sorted(NODES)}


def _segment_ice(trajectories, origin, target, lead):
    states = []
    for station in (origin, target):
        result = trajectories[station]
        if result["status"] != "scenario":
            return None
        states.append(result["points"][lead - 1]["scenario_state"])
    # Any ice or transitional state is a restriction for the demo fleet.
    return next((state for state in states if state != "open_water"), "open_water")


def _trajectory(series, body):
    if series is None:
        return {}
    depth, features = series.features(body.cut)
    result = {}
    for h in range(1, body.horizon_days + 1):
        ridge = fit_ridge(sorted(series.training_pairs(h))) if body.model == "ridge_ar" else None
        point = predict(depth, features, h, ridge).get(body.model)
        if point is not None and 0 <= point <= 100000:
            result[h] = {"forecast_cm": point, "current_cm": depth}
    return result


def _fixtures(base, body):
    if body.network == "multimodal":
        problem = schedule(winter="confirmed" if body.road_availability == "winter" else "closed",
                           road="confirmed" if body.road_availability == "road" else "closed", budget=base.budget)
        river, road = envelopes()
        river = {key: RiverEnvelope(
            row.segment_id, row.station_id,
            VesselProfile(row.vessel.vessel, row.vessel.draft_points, body.clearance_cm, "synthetic"),
            row.allowed_ice_states, row.ice_risk_limit,
        ) for key, row in river.items()}
        return problem, river, road, {"river": ("severny", "ust-kuiga")}
    if base.provenance != "SYNTHETIC" or base.version.startswith(("stage9:", "depth-stress-v1:")):
        raise InvalidInput("Выберите исходный синтетический сценарий Яны.")
    river, stations = {}, {}
    for leg in base.legs:
        if leg.mode != "river":
            continue
        if not {leg.origin, leg.target} <= NODES:
            raise InvalidInput("В выбранном сценарии нет подтверждённой связи плеча с постами файла.")
        vessel_id = leg.vehicle
        if leg.status == "confirmed" and vessel_id not in REGULAR_VESSELS:
            raise InvalidInput("Для судна нет модельной кривой осадки.")
        if leg.status == "confirmed" and leg.capacity > REGULAR_VESSELS[vessel_id][2]:
            raise InvalidInput("Грузоподъёмность судна отличается от модельной.")
        empty, full, capacity = REGULAR_VESSELS.get(vessel_id, (100, 100, 1))
        vessel = VesselProfile(vessel_id, ((0, empty), (capacity, full)), body.clearance_cm, "synthetic")
        river[leg.id] = RiverEnvelope(leg.id, "yana-" + leg.origin, vessel, frozenset({"open_water"}), .25)
        stations[leg.id] = (leg.origin, leg.target)
    if not river:
        raise InvalidInput("В выбранном сценарии нет речных плеч.")
    return base, river, {}, stations


def _metrics(problem):
    try:
        result = calculate_kpis(problem, evaluate(problem, problem.reference))["expected"]
    except InfeasiblePlan:
        return None
    return {key: result[key]["value"] for key in ("delivered_t", "shortage_t", "transport_cost_rub")}


def _explanation_inputs(problem, body, river, points, gates, anchor):
    original_legs = {leg.id: leg for leg in problem.legs}
    output = {}
    for gate in gates:
        leg = original_legs[gate["leg"]]
        profile = river.get(leg.id)
        if profile is None or gate["capacity_t"] >= leg.capacity:
            continue
        delays = [condition.delay for branch in problem.active
                  if (condition := branch.conditions.get(leg.id)) is not None
                  and condition.status == "confirmed"]
        final_tick = leg.arrive + max(delays, default=0)
        target_dates = {
            anchor + day * DAY
            for day in range(leg.depart // 3, final_tick // 3 + 1)
        }
        candidates = [
            point for point in points
            if point.segment_id == profile.segment_id and point.station_id == profile.station_id
            and (body.static_scenario or point.target_date in target_dates)
            and point.fairway_depth_cm is not None and point.available_on <= body.cut
        ]
        trigger = min(candidates, key=lambda point: point.fairway_depth_cm) if candidates else None
        threshold = max(depth for _, depth in profile.vessel.draft_points) + profile.vessel.under_keel_cm
        output[leg.id] = {
            "reason": gate["reason"],
            "target_date": trigger.target_date.isoformat() if trigger else None,
            "depth_cm": trigger.fairway_depth_cm if trigger else None,
            "depth_source": (
                f"модель; {body.model}; глубины из файла пользователя"
                if trigger else "нет данных по глубине для транзитного слота"
            ),
            "depth_sources": list(trigger.sources) if trigger else [],
            "threshold_depth_cm": threshold,
            "threshold_source": "модель; синтетическая кривая осадки и запас под килём",
            "allowed_load_t": gate["capacity_t"],
            "uncertainty_margin_cm": body.uncertainty_margin_cm,
            "uncertainty_margin_source": "request scenario value (0 disables adjustment); calibration is not verified",
            "planning_depth_cm": (
                None if trigger is None else
                max(0.0, trigger.fairway_depth_cm - body.uncertainty_margin_cm)
            ),
            "allowed_load_source": "модель; Stage 9.1 адаптер ограничений; опциональный запас неопределённости прогноза",
            "original_capacity_t": leg.capacity,
            "original_draft_cm": leg.draft_cm,
            "original_allowed_cm": leg.allowed_cm,
            "original_status": leg.status,
        }
    return output


def prepare_depth_run(store, body, actor):
    base = store.snapshot(body.base_snapshot_id)
    series = _series(body)
    trajectories = {key: _trajectory(series.get(key), body) for key in sorted(NODES)}
    ice_trajectories = _ice_trajectories(body)
    selection = body.model_dump(mode="json", exclude={"readings", "ice_readings"})
    observations = sorted((row.model_dump(mode="json") for row in body.readings),
                          key=lambda row: (row["station"], row["date"]))
    ice_observations = sorted((row.model_dump(mode="json") for row in body.ice_readings),
                              key=lambda row: (row["station"], row["date"]))
    data_id = fingerprint(observations) if not ice_observations else fingerprint([observations, ice_observations])
    problem, river, road, stations = _fixtures(decode(base["payload"]), body)
    if not any(trajectories[a].keys() & trajectories[b].keys() for a, b in stations.values()):
        raise InvalidInput("Для выбранной модели нужны ряды глубины на обоих концах хотя бы одного плеча.")
    points = []
    for leg, (origin, target) in stations.items():
        profile = river[leg]
        for day in range(1, body.horizon_days+1):
            samples = [trajectories[key].get(day) for key in (origin, target)]
            depth = min(min(row.values()) for row in samples) if all(samples) else None
            auto = body.ice == "temperature_scenario"
            ice = (_segment_ice(ice_trajectories, origin, target, day) if auto else
                   None if body.ice == "unknown" else body.ice)
            points.append(ForecastPoint(
                station_id=profile.station_id, segment_id=profile.segment_id, issue_date=body.cut,
                available_on=body.cut, target_date=body.cut + day * DAY, horizon_days=day,
                fairway_depth_cm=depth, ice_state=ice,
                hazardous_ice_probability=None if auto or ice is None else float(ice != "open_water"),
                status="scenario" if depth is not None or ice is not None else "unavailable",
                provenance="SYNTHETIC_SCENARIO", model_version=f"{body.model}.user-depth-v1:{data_id[:16]}",
                sources=("user depth file; availability assumed on observation day",
                         "uncalibrated temperature scenario; user observations" if auto else "modelled ice assumption")))
    forecast = {
        "schema": "zavoz.stage91.depth-stress.v1", "status": "scenario", "selection": selection,
        "observations": observations, "data_sha256": data_id, "trajectories": trajectories,
        "ice_observations": ice_observations, "ice_trajectories": ice_trajectories,
        "points": [row.model_dump(mode="json") for row in points], "authorizes_navigation": False,
    }
    anchor = body.cut - (problem.as_of // 3) * DAY
    revised, gates = tighten(problem, cut=body.cut, anchor=anchor, points=tuple(points),
                             river=river, road=road, static_scenario=body.static_scenario,
                             allow_uncalibrated_ice_scenario=body.ice == "temperature_scenario",
                             uncertainty_margin_cm=body.uncertainty_margin_cm)
    # The separate run scope must not implicitly move the selected planning scenario or stale its drafts.
    context = {"map": None, "preflight": preflight(revised), "base_snapshot_id": base["id"],
               "forecast_id": store.put_forecast(forecast), "provenance": "SYNTHETIC",
               "forecast_binding": (
                   "explicit static worst-depth sensitivity"
                   if body.static_scenario else "dated slot-specific depth forecast"
               ),
               "uncertainty_margin_cm": body.uncertainty_margin_cm,
               "uncertainty_margin_source": "request scenario value (0 disables adjustment); calibration is not verified",
               "stage91_restrictions": gates,
               "stage91_explanation_inputs": _explanation_inputs(
                   problem, body, river, points, gates, anchor,
               ),
               "recommendations_operationally_authorized": False}
    payload = json.loads(encode(revised))
    key = store.put_snapshot("hydrology-stress", payload, context, snapshot_records(revised),
                             actor=actor, history_only=True)
    return {"snapshot_id": key, "forecast_id": context["forecast_id"], "restrictions": gates,
            "constraint_mode": "static_minimum" if body.static_scenario else "dated_slots",
            "original_plan": _metrics(problem), "data_sha256": data_id, "trajectories": trajectories,
            "ice_trajectories": ice_trajectories, "snapshot": payload,
            "uncertainty_margin_cm": body.uncertainty_margin_cm,
            "uncertainty_margin_source": "request scenario value (0 disables adjustment); calibration is not verified",
            "operationally_authorized": False}
