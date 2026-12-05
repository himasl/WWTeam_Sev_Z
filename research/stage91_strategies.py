"""Reproduce equal-snapshot strategy comparisons and single-corridor economics."""

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from research.stage9_multimodal import CUT, SEGMENT, STATION, envelopes, schedule
from zavoz.codec import encode
from zavoz.domain import InfeasiblePlan
from zavoz.economics_stage91 import corridor_economics
from zavoz.heuristics import fixed, heuristic
from zavoz.optimization import solve
from zavoz.simulation import evaluate, snapshot_hash
from zavoz.stage9_products import archived_trajectory
from zavoz.stage9_transport import ForecastPoint, tighten


def _execution(problem, plan):
    measured = evaluate(problem, plan)
    row = measured.branches["one"]
    site = row.sites["receiver"]
    legs = {leg.id: leg for leg in problem.legs}
    return {
        "verified": True,
        "snapshot_sha256": measured.snapshot_sha256,
        "plan": plan,
        "delivered_t": site.delivered,
        "on_time_t": site.on_time,
        "shortage_t": site.shortage,
        "contract_gap_t": site.contract_gap,
        "transport_spend_rub": row.cost,
        "sunk_cost_rub": row.sunk,
        "cost_by_mode": row.cost_by_mode,
        "resource_peak": row.resource_peak,
        "in_transit_tonne_ticks": row.tonne_ticks,
        "legs": [
            {"leg": key, "mode": legs[key].mode, "vehicle": legs[key].vehicle,
             "origin": legs[key].origin, "destination": legs[key].target,
             "depart_tick": legs[key].depart, "arrive_tick": legs[key].arrive,
             "load_t": row.leg_load[key], "capacity_t": row.leg_capacity[key],
             "utilization": row.leg_load[key] / row.leg_capacity[key]}
            for key in row.activated_legs
        ],
    }


def _milp(candidate_problem, verification_problem):
    solution = solve(candidate_problem, time_limit=8)
    if solution.plan is None or solution.status != "optimal":
        raise RuntimeError(f"strategy comparison requires a certified optimum: {solution.status}")
    return _execution(verification_problem, solution.plan) | {
        "solver": {"status": solution.status, "solver_status": solution.solver_status,
                   "completed_levels": list(solution.completed_levels)},
    }


def _original(problem):
    try:
        return {"status": "verified", "outcome": _execution(problem, problem.reference)}
    except InfeasiblePlan as exc:
        return {"status": "rejected", "reason": str(exc), "outcome": None}


def _compare(problem, point):
    river, road = envelopes()
    tightened, restrictions = tighten(problem, cut=CUT, anchor=CUT, points=(point,), river=river, road=road)
    projected = fixed(tightened)
    original_execution = _execution(tightened, projected)
    if projected == problem.reference:
        action = "unchanged"
    else:
        action = "reduce" if original_execution["delivered_t"] else "stop"

    # Zero route variables preserve the full snapshot and the same criticality policy.
    nonriver_legs = {leg.id for leg in tightened.legs if leg.mode not in {"river", "transfer"}}
    excluded = sorted(route.id for route in tightened.routes if nonriver_legs.intersection(route.legs))
    river_only = replace(tightened, locks={**tightened.locks, **dict.fromkeys(excluded, 0)})
    strong = heuristic(tightened, mode="strong")
    if strong is None:
        raise RuntimeError("strong heuristic returned no plan")
    return {
        "snapshot_sha256": snapshot_hash(tightened),
        "snapshot": json.loads(encode(tightened)),
        "forecast": point.model_dump(mode="json"),
        "restrictions": restrictions,
        "original_before_tightening": _original(problem),
        "original_unmodified": _original(tightened),
        "strategies": {
            "original": original_execution | {"action": action},
            "strong": _execution(tightened, strong),
            "river_milp": _milp(river_only, tightened) | {"excluded_routes": excluded},
            "multimodal_milp": _milp(tightened, tightened),
        },
    }


def _synthetic_point(depth, ice):
    return ForecastPoint(
        segment_id=SEGMENT, station_id=STATION, issue_date=CUT, available_on=CUT,
        target_date=CUT + timedelta(days=3), horizon_days=3, status="scenario",
        provenance="SYNTHETIC_SCENARIO", fairway_depth_cm=depth, ice_state=ice,
        hazardous_ice_probability=0.0 if ice == "open_water" else 1.0,
        model_version="stage9.synthetic-check.v1", sources=("synthetic demonstration envelope",),
    )


def compare_strategies(data_dir=Path("data/yana")):
    forecast = archived_trajectory(data_dir, STATION, CUT, 3)
    point = next(ForecastPoint.model_validate(row) for row in forecast["points"]
                 if row["model_version"].startswith("local_drift.") and row["horizon_days"] == 3)
    return {
        "schema": "zavoz.stage9.1.strategy-evidence.v1",
        "cut_date": CUT.isoformat(),
        "operationally_authorized": False,
        "operational_provenance": "SYNTHETIC",
        "cases": {
            "yana_2026_09_22": _compare(schedule(winter="closed", road="confirmed"), point),
            "normal_river": _compare(schedule(winter="closed"), _synthetic_point(180, "open_water")),
            "low_depth": _compare(schedule(), _synthetic_point(140, "open_water")),
            "ice_no_alternative": _compare(schedule(winter="closed"), _synthetic_point(170, "freeze_up")),
            "ice_budget_cap": _compare(schedule(budget=20_000), _synthetic_point(170, "freeze_up")),
        },
    }


if __name__ == "__main__":
    comparison = compare_strategies()
    output = Path("research/results_stage9_1")
    output.mkdir(parents=True, exist_ok=True)
    for name, evidence in (("strategies", comparison), ("economics", corridor_economics(comparison))):
        (output / f"{name}.json").write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
