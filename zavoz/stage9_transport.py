"""Time- and segment-bound forecast restrictions for the existing scenario MILP."""
from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction
from math import ceil, floor, isfinite
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .domain import InfeasiblePlan, InvalidInput, Problem, validate
from .forecast import DAY
from .forecast_stage5 import fingerprint
from .navigation_stage51 import VesselProfile
from .simulation import execute

Centimetres = Annotated[float, Field(strict=True, ge=-100000, le=100000, allow_inf_nan=False)]
SegmentId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}$")]
Evidence = Annotated[str, Field(min_length=1, max_length=2048)]


class ForecastPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["zavoz.stage9.forecast-point.v1"] = "zavoz.stage9.forecast-point.v1"
    station_id: SegmentId
    segment_id: SegmentId
    issue_date: date
    available_on: date
    target_date: date
    horizon_days: Annotated[int, Field(strict=True, ge=1, le=3)]
    water_level_cm: Centimetres | None = None
    fairway_depth_cm: Annotated[Centimetres, Field(ge=0)] | None = None
    ice_state: Literal["open_water", "drifting_ice", "freeze_up", "ice_cover", "breakup"] | None = None
    hazardous_ice_probability: Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)] | None = None
    status: Literal["available", "unavailable", "scenario"]
    provenance: Literal["MODEL_ON_PUBLIC_OBSERVATIONS", "SYNTHETIC_SCENARIO"]
    model_version: Evidence
    sources: tuple[Evidence, ...]

    @model_validator(mode="after")
    def validate_temporal_and_provenance(self):
        if self.issue_date + self.horizon_days * DAY != self.target_date or not (
                self.issue_date <= self.available_on < self.target_date):
            raise ValueError("inconsistent issue, availability, or target date")
        values = (self.water_level_cm, self.fairway_depth_cm, self.ice_state, self.hazardous_ice_probability)
        if self.status == "unavailable" and any(value is not None for value in values):
            raise ValueError("unavailable points cannot carry a usable value")
        if self.status != "unavailable" and (not self.sources or not any(value is not None for value in values)):
            raise ValueError("usable points require values and sources")
        if (self.status == "scenario" and self.provenance != "SYNTHETIC_SCENARIO"
                or self.status == "available" and self.provenance != "MODEL_ON_PUBLIC_OBSERVATIONS"):
            raise ValueError("inconsistent scenario and provenance")
        return self


@dataclass(frozen=True)
class RiverEnvelope:
    segment_id: str
    station_id: str
    vessel: VesselProfile
    allowed_ice_states: frozenset[str]
    ice_risk_limit: float


@dataclass(frozen=True)
class RoadWindow:
    origin: str
    destination: str
    first_day: date
    last_day: date
    published_on: date
    source: str


@dataclass(frozen=True)
class RoadEnvelope:
    tare_t: int
    gross_limit_t: int
    approval: RoadWindow | None = None


def _draft_at(vessel, cargo):
    for (q, depth), (next_q, next_depth) in zip(vessel.draft_points, vessel.draft_points[1:]):
        if cargo <= next_q:
            return ceil(depth + Fraction((cargo-q) * (next_depth-depth), next_q-q))
    raise InvalidInput("cargo exceeds vessel envelope")


def conservative_forecast_depth(forecast_depth_cm, uncertainty_margin_cm):
    """Lower forecast depth for planning without changing physical UKC."""
    values = (forecast_depth_cm, uncertainty_margin_cm)
    if any(type(value) not in (int, float) or not isfinite(value) or value < 0
           for value in values):
        raise InvalidInput("forecast depth and uncertainty margin must be finite and nonnegative")
    return max(0.0, forecast_depth_cm - uncertainty_margin_cm)


def tighten(problem: Problem, *, cut: date, anchor: date, points: tuple[ForecastPoint, ...],
            river: dict[str, RiverEnvelope], road: dict[str, RoadEnvelope], static_scenario=False,
            allow_uncalibrated_ice_scenario=False, uncertainty_margin_cm=0.0):
    """Apply forecast restrictions; zero margin preserves prior behavior and UKC stays separate."""
    validate(problem)
    conservative_forecast_depth(0, uncertainty_margin_cm)
    if allow_uncalibrated_ice_scenario and not static_scenario and not points:
        raise InvalidInput("uncalibrated ice states require explicit synthetic forecast points")
    if static_scenario and (problem.provenance != "SYNTHETIC" or any(
            point.issue_date != cut or point.provenance != "SYNTHETIC_SCENARIO" for point in points)):
        raise InvalidInput("static sensitivity is limited to synthetic scenarios issued at the cut")
    if anchor + (problem.as_of // 3) * DAY != cut:
        raise InvalidInput("schedule and forecast use different decision dates")
    legs = {leg.id: leg for leg in problem.legs}
    if set(river) & set(road) or (set(river) | set(road)) - legs.keys():
        raise InvalidInput("transport mapping refers to unknown or duplicate legs")
    road_modes = {"road", "winter-road", "winter_road", "winter"}
    if any(leg.depart >= problem.as_of and (
            leg.mode == "river" and leg.id not in river or leg.mode in road_modes and leg.id not in road)
           for leg in problem.legs):
        raise InvalidInput("an active road or river leg has no explicit transport envelope")
    if problem.provenance != "SYNTHETIC" and (
            any(point.provenance == "SYNTHETIC_SCENARIO" for point in points)
            or any(item.vessel.origin != "verified_profile" for item in river.values())):
        raise InvalidInput("synthetic transport inputs require a synthetic snapshot")
    ledger = {}
    by_segment = {}
    for point in points:
        key = (point.segment_id, point.station_id, point.target_date)
        if key in ledger:
            raise InvalidInput("ambiguous forecast for a segment, station and day")
        ledger[key] = point
        by_segment.setdefault(key[:2], []).append(point)
    changes, restrictions = [], []
    for leg in problem.legs:
        source = river.get(leg.id)
        truck = road.get(leg.id)
        if leg.depart < problem.as_of or (source is None and truck is None):
            changes.append(leg)
            continue
        reason, cap, draft, limit = "confirmed_limit_preserved", leg.capacity, leg.draft_cm, leg.allowed_cm
        evidence = set()
        if leg.status != "confirmed" or not leg.compatible:
            changes.append(leg)
            restrictions.append({"leg": leg.id, "status": "closed" if not leg.compatible else leg.status, "capacity_t": 0,
                                 "reason": "prior_closure_or_incompatibility", "sources": []})
            continue
        delays = [condition.delay for branch in problem.active
                  if (condition := branch.conditions.get(leg.id)) is not None
                  and condition.status == "confirmed"]
        final_tick = leg.arrive + max(delays, default=0)
        if source is not None:
            if leg.mode != "river" or source.vessel.vessel != leg.vehicle or not (
                    0 <= source.ice_risk_limit <= 1) or not source.allowed_ice_states:
                raise InvalidInput("river envelope does not describe this leg")
            days = range(leg.depart // 3, final_tick // 3 + 1)
            pair = (source.segment_id, source.station_id)
            rows = by_segment.get(pair, []) if static_scenario else [
                ledger.get((*pair, anchor + day * DAY)) for day in days]
            forecast_end = max(
                (point.target_date for point in by_segment.get(pair, [])),
                default=None,
            )
            beyond_horizon = not static_scenario and any(
                row is None and forecast_end is not None
                and anchor + day * DAY > forecast_end
                for day, row in zip(days, rows)
            )
            if not rows or any(row is None or row.available_on > cut or row.status == "unavailable"
                   or row.fairway_depth_cm is None or row.ice_state is None
                   or (row.hazardous_ice_probability is None and not (
                       allow_uncalibrated_ice_scenario and row.status == "scenario"
                       and row.provenance == "SYNTHETIC_SCENARIO")) for row in rows):
                reason, cap = (
                    "no_data_beyond_forecast_horizon" if beyond_horizon
                    else "unknown_depth_or_ice_for_transit"
                ), 0
            else:
                evidence.update(ref for row in rows for ref in row.sources)
                if any(row.ice_state not in source.allowed_ice_states
                       or (row.hazardous_ice_probability is not None
                           and row.hazardous_ice_probability > source.ice_risk_limit) for row in rows):
                    reason, cap = "ice_outside_vessel_envelope", 0
                elif not leg.allowed_cm or not leg.draft_cm or leg.draft_cm > leg.allowed_cm:
                    reason, cap = "prior_draft_gate", 0
                else:
                    planning_depth = min(
                        conservative_forecast_depth(row.fairway_depth_cm, uncertainty_margin_cm)
                        for row in rows
                    )
                    limit = max(0, min(leg.allowed_cm, floor(planning_depth)
                                       - source.vessel.under_keel_cm))
                    cap = min(leg.capacity, source.vessel.tonnes_at(limit) or 0)
                    draft = _draft_at(source.vessel, cap)
                    reason = "depth_envelope" if cap else "insufficient_depth"
        else:
            if (leg.mode not in road_modes
                    or type(truck.tare_t) is not int or type(truck.gross_limit_t) is not int
                    or min(truck.tare_t, truck.gross_limit_t) <= 0):
                raise InvalidInput("road envelope does not describe this leg")
            approval = truck.approval
            if approval is None:
                allowed = problem.provenance == "SYNTHETIC"
            else:
                allowed = (bool(approval.source.strip()) and approval.published_on <= cut
                           and (approval.origin, approval.destination) == (leg.origin, leg.target)
                           and approval.first_day <= anchor + leg.depart // 3 * DAY
                           and anchor + final_tick // 3 * DAY <= approval.last_day)
                if allowed:
                    evidence.add(approval.source)
            cap = max(0, min(leg.capacity, truck.gross_limit_t - truck.tare_t)) if allowed else 0
            reason = "road_gross_weight" if allowed else "road_approval_unconfirmed"
        status = "confirmed" if cap else "closed"
        restrictions.append({"leg": leg.id, "status": status, "capacity_t": cap,
                             "reason": reason, "sources": sorted(evidence),
                             "draft_at_capacity_cm": draft if source and cap else None,
                             "draft_limit_cm": limit if source and cap else None})
        changes.append(replace(leg, capacity=cap, draft_cm=draft, allowed_cm=limit, status=status))
    identity = fingerprint([str(cut), restrictions, [row.model_dump(mode="json") for row in points]])[:20]
    revised = replace(problem, version=f"stage9:{identity}:{problem.version}", legs=tuple(changes))
    validate(revised)
    if any(problem.locks.values()):
        try:
            for branch in revised.active:
                execute(revised, branch, problem.locks, enforce_contract=False)
        except InfeasiblePlan as error:
            raise InvalidInput(f"locked cargo conflicts with transport safety: {error}") from error
    return revised, restrictions
