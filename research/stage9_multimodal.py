"""Repeat the public Yana warning and independently verify synthetic dispatch alternatives."""
from datetime import date
import json
from pathlib import Path

from zavoz.domain import InfeasiblePlan
from zavoz.optimization import solve
from zavoz.simulation import evaluate
from zavoz.stage9_demo import SEGMENT, STATION, envelopes, schedule
from zavoz.stage9_products import archived_trajectory, checked_dataset
from zavoz.stage9_transport import ForecastPoint, tighten

CUT = date(2026, 9, 22)


def report_plan(problem, plan, levels=None):
    measured = evaluate(problem, plan)
    branch = measured.branches["one"]
    routes = {route.id: route for route in problem.routes}
    legs = {leg.id: leg for leg in problem.legs}
    return {
        "verified": True, "objective_levels": levels, "tonnes_received": branch.tonnes,
        "shortage_t": measured.shortage, "transport_spend_rub": branch.cost,
        "cost_by_mode": branch.cost_by_mode, "tonne_ticks": branch.tonne_ticks, "resource_peak": branch.resource_peak,
        "assignments": [{"route": name, "cargo_t": qty, "legs": [
            {"leg": key, "mode": legs[key].mode, "vehicle": legs[key].vehicle,
             "origin": legs[key].origin, "destination": legs[key].target,
             "depart_tick": legs[key].depart, "arrive_tick": legs[key].arrive,
             "utilization": branch.leg_load[key] / branch.leg_capacity[key]}
            for key in routes[name].legs]} for name, qty in plan["one"].items() if qty]}


def calculate(problem, point):
    river, road = envelopes()
    revised, gates = tighten(problem, cut=CUT, anchor=CUT, points=(point,), river=river, road=road)
    optimum = solve(revised, time_limit=8)
    if optimum.plan is None:
        raise RuntimeError(optimum.status)
    return revised, {"restrictions": gates, "solution": report_plan(revised, optimum.plan, optimum.completed_levels)}


def example(data_dir=Path("data/yana")):
    data, _ = checked_dataset(data_dir)
    forecast = archived_trajectory(data_dir, STATION, CUT, 3)
    trend = [ForecastPoint.model_validate(row) for row in forecast["points"]
             if row["model_version"].startswith("local_drift.") and row["horizon_days"] == 3][0]
    if trend.water_level_cm is None:
        raise RuntimeError("replay requires published Yana inputs")
    problem = schedule(winter="closed", road="confirmed")
    original = report_plan(problem, problem.reference)
    real_adapted, counterfactual = calculate(problem, trend)
    try:
        evaluate(real_adapted, problem.reference)
    except InfeasiblePlan as exc:
        baseline_gate = str(exc)
    else:
        raise RuntimeError("expected an unsafe original allocation")

    def synthetic_case(depth, ice, **settings):
        point = ForecastPoint(
            station_id=STATION, segment_id=SEGMENT, issue_date=CUT, available_on=CUT,
            target_date=trend.target_date, horizon_days=3, status="scenario", provenance="SYNTHETIC_SCENARIO",
            fairway_depth_cm=depth, ice_state=ice, hazardous_ice_probability=0.0 if ice == "open_water" else 1.0,
            model_version="stage9.synthetic-check.v1", sources=("synthetic demonstration envelope",),
        )
        return calculate(schedule(**settings), point)[1]

    observations = [row for row in data["levels"] if row["station_id"] == STATION
                    and "2026-09-20" <= row["observation_date"] <= str(CUT)]
    true_outcome = next(row for row in data["levels"] if row["station_id"] == STATION
                        and row["observation_date"] == str(trend.target_date))
    # Comparison with a stopped baseline under the same revised model. Loss rate is a scenario assumption.
    cancelled = report_plan(real_adapted, {"one": {}})
    repair = counterfactual["solution"]
    assumed_disruption_rub_per_t = 12_000
    avoided = (cancelled["shortage_t"] - repair["shortage_t"]) * assumed_disruption_rub_per_t
    additional = repair["transport_spend_rub"] - cancelled["transport_spend_rub"]
    return {
        "schema": "zavoz.stage9.multimodal-evidence.v1", "operationally_authorized": False,
        "source_cut": str(CUT), "calendar_days_from_cut_to_notice": 3,
        "operational_provenance": "SYNTHETIC",
        "observations": observations, "forecast": trend.model_dump(mode="json"), "outcome_level": true_outcome,
        "official_outcome": {"date": "2026-09-25", "state": "draft_restriction",
                             "source": "https://www.albvvp.ru/activity/sudovoditelyam/download.php?element_id=2001&file_id=1745"},
        "original_as_planned": original, "original_after_gate": cancelled,
        "original_rejection_reason": baseline_gate, "corrected_replay": counterfactual,
        "modeled_economics": {"avoided_disruption_rub": avoided, "incremental_transport_rub": additional,
                              "net_rub": avoided - additional, "assumed_rate_rub_per_t": assumed_disruption_rub_per_t,
                              "confirmed_actual_rub": None},
        "scenario_checks": {
            "normal": synthetic_case(180.0, "open_water", winter="closed"),
            "low_depth": synthetic_case(140.0, "open_water"),
            "ice_winter": synthetic_case(170.0, "freeze_up"),
            "ice_no_alternative": synthetic_case(170.0, "freeze_up", winter="closed"),
            "budget_limited": synthetic_case(170.0, "freeze_up", budget=20_000),
        },
    }


if __name__ == "__main__":
    print(json.dumps(example(), ensure_ascii=False, indent=2, allow_nan=False))
