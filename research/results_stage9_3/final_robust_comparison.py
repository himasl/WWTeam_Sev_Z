#!/usr/bin/env python3
"""Reproduce the Stage 9.3 multi-receiver forecast/optimizer comparison."""

import argparse
import csv
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.rolling_replay_stage93 import forecast
from zavoz.domain import InfeasiblePlan, Leg, Lot, Problem, Route, Scenario, Site, tick
from zavoz.heuristics import heuristic
from zavoz.optimization import solve
from zavoz.simulation import evaluate
from zavoz.stage93_corridor import (
    DEMO_CLEARANCE_CM, DEMO_D0, DEMO_DMAX, DEMO_QMAX, REACHES,
    conservative_forecast_depth, demo_max_load, load_series,
)
from zavoz.stage93_replay import historical_uncertainty_margin

OUTPUT_DIR = Path(__file__).resolve().parent
DEFAULT_DEPTH_CSV = ROOT / "data/yana/stage9_1/rech22_depth_width_202609.csv"
EPISODE_CUTS = tuple(date(2026, 9, day) for day in (15, 19, 22, 27))
HORIZONS = (1, 2, 3)
UNCALIBRATED_MARGIN_CM = 10.0
SENSITIVITY_MARGINS_CM = (0, 5, 10, 15, 20)
SCENARIO_ID = "synthetic"
RIVER_RATE_RUB_T = 2_000
ROAD_RATE_RUB_T = 3_000
SITES = (
    {
        "id": "receiver-critical",
        "stock": 0,
        "demand": (20, 15, 5),
        "priority": 1,
        "due_day": 1,
    },
    {
        "id": "receiver-standard",
        "stock": 10,
        "demand": (10, 15, 15),
        "priority": 1,
        "due_day": 2,
    },
    {
        "id": "receiver-low",
        "stock": 15,
        "demand": (5, 10, 25),
        "priority": 0,
        "due_day": 3,
    },
)
TOTAL_DEMAND_T = sum(sum(row["demand"]) for row in SITES)
TOTAL_SUPPLY_T = sum(max(0, sum(row["demand"]) - row["stock"]) for row in SITES)
BOAT_SLOTS = ("a", "b")
RESOURCE_PROFILES = {
    "base": {"river_t_per_day": 55, "road_t_per_day": 20, "budget_rub": 600_000},
    "road_limited": {"river_t_per_day": 55, "road_t_per_day": 10, "budget_rub": 600_000},
    "budget_limited": {"river_t_per_day": 55, "road_t_per_day": 20, "budget_rub": 190_000},
}
STRATEGIES = (
    ("unchanged", None, None, "fixed_reference"),
    ("persistence_strong", "persistence", "strong", "heuristic"),
    ("trend_strong", "trend", "strong", "heuristic"),
    ("persistence_milp", "persistence", None, "milp"),
    ("trend_milp", "trend", None, "milp"),
    ("trend_robust_milp", "trend", None, "robust_milp"),
)


def load_corridor(path: Path) -> list[tuple[date, float]]:
    source, _, publication_mismatches = load_series(path)
    if publication_mismatches:
        raise ValueError(f"Bulletin/publication date mismatch requires review: {publication_mismatches}")
    dates = sorted(set.intersection(*(set(source[reach]) for reach in REACHES)))
    corridor = [
        (day, min(source[reach][day][0] for reach in REACHES))
        for day in dates
        if date(2026, 9, 15) <= day <= date(2026, 9, 30)
    ]
    expected = [date(2026, 9, day) for day in range(15, 31)]
    if [day for day, _ in corridor] != expected:
        raise ValueError("Expected paired RECH-22 corridor bulletins for Sep 15-30")
    return corridor


def forecast_rows(corridor: list[tuple[date, float]], cut: date, method: str) -> dict[date, dict]:
    known = [(day, depth) for day, depth in corridor if day <= cut]
    if not known:
        raise ValueError(f"No RECH-22 bulletin available by {cut}")
    if max(day for day, _ in known) > cut:
        raise AssertionError("Future bulletin leaked into forecast inputs")
    result = {}
    for horizon in HORIZONS:
        target = cut + timedelta(days=horizon)
        depth = forecast(known, method, horizon)
        result[target] = {
            "decision_date": cut,
            "target_date": target,
            "horizon_days": horizon,
            "method": method,
            "forecast_depth_cm": depth,
            "known_through": known[-1][0],
        }
    return result


def calibrated_margins(
    corridor: list[tuple[date, float]], cut: date,
) -> dict[int, dict]:
    return {
        horizon: historical_uncertainty_margin(
            corridor, cut, "trend", horizon, fallback_cm=UNCALIBRATED_MARGIN_CM,
        )
        for horizon in HORIZONS
    }


def route_id(mode: str, site_id: str, day_index: int, boat: str | None = None) -> str:
    suffix = f"-{boat}" if boat else ""
    return f"{mode}-{site_id}-d{day_index}{suffix}"


def build_problem(
    cut: date,
    profile: dict,
    *,
    corridor: list[tuple[date, float]],
    method: str | None,
    actual_depths: dict[date, float] | None = None,
    uncertainty_by_horizon: dict[int, float] | None = None,
    uncertainty_source: str = "historical_maximum",
    fixed_plan_capacity: bool = False,
) -> tuple[Problem, dict[str, dict]]:
    dates = tuple(cut + timedelta(days=offset) for offset in HORIZONS)
    if dates[-1] > date(2026, 9, 30):
        raise ValueError("Episode departure extends beyond available RECH-22 facts")
    predictions = forecast_rows(corridor, cut, method) if method else {}
    sites = tuple(
        Site(
            id=row["id"],
            stock=row["stock"],
            demand=row["demand"],
            capacity=80,
            observed_at=0,
            priority=row["priority"],
            due_day=row["due_day"],
        )
        for row in SITES
    )
    lot = Lot("shared-cargo", "origin", TOTAL_SUPPLY_T, release=0)
    legs, routes, route_meta = [], [], {}
    reference = {SCENARIO_ID: {}}

    for day_index, departure in enumerate(dates, start=1):
        if actual_depths is not None:
            depth_used = actual_depths[departure]
            margin = 0.0
            source = "FACT_FOR_INDEPENDENT_EXECUTION"
            capacity = demo_max_load(depth_used) or 0
            allowed_depth_cm = int(depth_used - DEMO_CLEARANCE_CM)
        elif fixed_plan_capacity:
            depth_used = None
            margin = 0.0
            source = "UNCHANGED_REFERENCE"
            capacity = DEMO_QMAX
            allowed_depth_cm = int(DEMO_DMAX + DEMO_CLEARANCE_CM)
        else:
            prediction = predictions[departure]
            depth_used = prediction["forecast_depth_cm"]
            margin = (uncertainty_by_horizon or {}).get(day_index, 0.0)
            planning_depth = conservative_forecast_depth(depth_used, margin)
            source = method or "unknown"
            capacity = demo_max_load(planning_depth) or 0
            allowed_depth_cm = int(planning_depth - DEMO_CLEARANCE_CM)
            prediction["uncertainty_margin_cm"] = margin
            prediction["planning_lower_depth_cm"] = planning_depth
            prediction["river_capacity_t"] = capacity
            prediction["margin_source"] = (
                uncertainty_source if uncertainty_by_horizon is not None else "none"
            )

        departure_tick = tick(day_index)
        arrival_tick = departure_tick + 1
        for site in sites:
            for boat in BOAT_SLOTS:
                leg_key = route_id("river-leg", site.id, day_index, boat)
                route_key = route_id("river", site.id, day_index, boat)
                legs.append(Leg(
                    id=leg_key,
                    origin="origin",
                    target=site.id,
                    depart=departure_tick,
                    arrive=arrival_tick,
                    capacity=capacity,
                    cost=RIVER_RATE_RUB_T,
                    resource="river-daily",
                    vehicle=f"barge-{boat}-day-{day_index}",
                    mode="river",
                    draft_cm=int(DEMO_D0),
                    allowed_cm=max(0, allowed_depth_cm),
                ))
                routes.append(Route(route_key, lot.id, (leg_key,), 0))
                route_meta[route_key] = {
                    "departure_date": departure,
                    "site_id": site.id,
                    "mode": "river",
                    "boat": boat,
                    "leg_id": leg_key,
                    "forecast_depth_cm": depth_used,
                    "uncertainty_margin_cm": margin,
                    "planning_lower_depth_cm": (
                        None if depth_used is None else max(0.0, depth_used - margin)
                    ),
                    "horizon_days": day_index,
                }

            leg_key = route_id("road-leg", site.id, day_index)
            route_key = route_id("road", site.id, day_index)
            legs.append(Leg(
                id=leg_key,
                origin="origin",
                target=site.id,
                depart=departure_tick,
                arrive=arrival_tick,
                capacity=profile["road_t_per_day"],
                cost=ROAD_RATE_RUB_T,
                resource="road-daily",
                vehicle=f"truck-slot-day-{day_index}",
                mode="road",
            ))
            routes.append(Route(route_key, lot.id, (leg_key,), 0))
            route_meta[route_key] = {
                "departure_date": departure,
                "site_id": site.id,
                "mode": "road",
                "boat": None,
                "leg_id": leg_key,
                "forecast_depth_cm": depth_used,
                "uncertainty_margin_cm": margin,
                "planning_lower_depth_cm": (
                        None if depth_used is None else max(0.0, depth_used - margin)
                    ),
                "horizon_days": day_index,
            }

    reference[SCENARIO_ID] = {
        route_id("river", "receiver-critical", 1, "a"): 40,
        route_id("river", "receiver-standard", 2, "a"): 30,
        route_id("river", "receiver-low", 3, "a"): 25,
    }
    problem = Problem(
        version=f"robust-{cut.isoformat()}-{method or 'fixed'}",
        days=3,
        sites=sites,
        lots=(lot,),
        legs=tuple(legs),
        routes=tuple(routes),
        scenarios=(Scenario(SCENARIO_ID, 1.0, "single_synthetic_scenario"),),
        budget=profile["budget_rub"],
        resources={
            "river-daily": profile["river_t_per_day"],
            "road-daily": profile["road_t_per_day"],
        },
        reference=reference,
        operational_policy="criticality_v1",
        provenance="SYNTHETIC",
    )
    return problem, route_meta


def choose_plan(
    strategy: str,
    problem: Problem,
) -> tuple[dict, str]:
    if strategy == "unchanged":
        return {SCENARIO_ID: dict(problem.reference[SCENARIO_ID])}, "fixed_reference"
    if strategy.endswith("_strong"):
        plan = heuristic(problem, mode="strong")
        if plan is None:
            raise RuntimeError(f"Strong heuristic returned no plan for {problem.version}")
        return plan, "heuristic_strong"
    result = solve(problem, time_limit=10)
    if result.plan is None:
        raise RuntimeError(f"MILP returned no plan for {problem.version}: {result.status}")
    if result.status not in {"optimal", "feasible", "precision_limited"}:
        raise RuntimeError(f"MILP did not produce an accepted solution: {result.status}")
    return result.plan, result.status


def independent_execution(
    problem: Problem,
    plan: dict,
    route_meta: dict[str, dict],
    actual_depths: dict[date, float],
) -> tuple[dict, list[dict]]:
    accepted = {SCENARIO_ID: {}}
    trip_rows = []
    for route_key, amount in plan.get(SCENARIO_ID, {}).items():
        if amount <= 0:
            continue
        metadata = route_meta[route_key]
        actual_depth = actual_depths[metadata["departure_date"]]
        passed = True
        reason = "independent simulation passed"
        if metadata["mode"] == "river":
            draft_cm = DEMO_D0 + amount * ((DEMO_DMAX - DEMO_D0) / DEMO_QMAX)
            if actual_depth - DEMO_CLEARANCE_CM < draft_cm:
                passed = False
                reason = "departure-date depth minus physical clearance is below modeled draft"
        if passed:
            try:
                evaluate(problem, {SCENARIO_ID: {route_key: amount}})
            except InfeasiblePlan as error:
                passed = False
                reason = str(error)
        if passed:
            accepted[SCENARIO_ID][route_key] = amount
        trip_rows.append({
            "route_id": route_key,
            "departure_date": metadata["departure_date"],
            "site_id": metadata["site_id"],
            "mode": metadata["mode"],
            "boat_slot": metadata["boat"] or "",
            "planned_t": amount,
            "accepted_t": amount if passed else 0,
            "actual_depth_cm": actual_depth,
            "forecast_depth_cm": metadata["forecast_depth_cm"],
            "uncertainty_margin_cm": metadata["uncertainty_margin_cm"],
            "planning_lower_depth_cm": metadata["planning_lower_depth_cm"],
            "horizon_days": metadata["horizon_days"],
            "passed": passed,
            "reason": reason,
        })

    measured = evaluate(problem, accepted)
    branch = measured.branches[SCENARIO_ID]
    summary = {
        "delivered_t": sum(site.delivered for site in branch.sites.values()),
        "shortage_t": sum(site.shortage for site in branch.sites.values()),
        "cost_rub": branch.cost,
        "cost_by_mode": branch.cost_by_mode,
        "river_t": sum(
            amount for row in trip_rows if row["mode"] == "river"
            for amount in (row["accepted_t"],)
        ),
        "road_t": sum(
            amount for row in trip_rows if row["mode"] == "road"
            for amount in (row["accepted_t"],)
        ),
        "planned_trips": len(trip_rows),
        "passed_trips": sum(row["passed"] for row in trip_rows),
        "inadmissible_trips": sum(not row["passed"] for row in trip_rows),
        "ending_stock_t": sum(site.stock[-1] for site in branch.sites.values()),
        "initial_stock_t": sum(site["stock"] for site in SITES),
        "site_shortages": {
            site_id: result.shortage for site_id, result in branch.sites.items()
        },
    }
    return summary, trip_rows


def available_mode_capacity(
    actual_depths: dict[date, float],
    dates: tuple[date, ...],
    profile: dict,
) -> tuple[int, int]:
    river = sum(
        min(2 * (demo_max_load(actual_depths[day]) or 0), profile["river_t_per_day"])
        for day in dates
    )
    road = len(dates) * profile["road_t_per_day"]
    return river, road


def run_episode(
    corridor: list[tuple[date, float]],
    cut: date,
    profile_name: str,
    profile: dict,
    strategy: str,
    *,
    fixed_margin_cm: float | None = None,
) -> tuple[dict, list[dict]]:
    actual_depths = dict(corridor)
    method = next(item[1] for item in STRATEGIES if item[0] == strategy)
    robust = strategy == "trend_robust_milp"
    if strategy == "trend_robust_milp":
        margins = {
            horizon: calibrated_margins(corridor, cut)[horizon]["uncertainty_margin_cm"]
            for horizon in HORIZONS
        }
    elif fixed_margin_cm is not None:
        margins = {horizon: fixed_margin_cm for horizon in HORIZONS}
    else:
        margins = None
    planning_problem, planning_meta = build_problem(
        cut,
        profile,
        corridor=corridor,
        method=method,
        uncertainty_by_horizon=margins,
        uncertainty_source=(
            "historical_maximum" if robust
            else "fixed_scenario" if fixed_margin_cm is not None
            else "none"
        ),
        fixed_plan_capacity=strategy == "unchanged",
    )
    plan, solver_status = choose_plan(strategy, planning_problem)
    evaluate(planning_problem, plan)

    actual_problem, _ = build_problem(
        cut,
        profile,
        corridor=corridor,
        method=None,
        actual_depths=actual_depths,
    )
    result, trips = independent_execution(actual_problem, plan, planning_meta, actual_depths)
    departure_dates = tuple(cut + timedelta(days=horizon) for horizon in HORIZONS)
    river_available, road_available = available_mode_capacity(
        actual_depths, departure_dates, profile,
    )
    result.update({
        "episode_id": f"{cut.isoformat()}_{departure_dates[-1].isoformat()}",
        "profile": profile_name,
        "strategy": strategy,
        "decision_date": cut.isoformat(),
        "departures": [day.isoformat() for day in departure_dates],
        "solver_status": solver_status,
        "additional_trips": result["planned_trips"] - 3,
        "nominal_plan_cost_rub": sum(
            amount * next(leg.cost for leg in planning_problem.legs
                          if leg.id == next(route for route in planning_problem.routes
                                            if route.id == route_key).legs[0])
            for route_key, amount in plan.get(SCENARIO_ID, {}).items()
        ),
        "budget_rub": profile["budget_rub"],
        "river_quota_t_per_day": profile["river_t_per_day"],
        "road_quota_t_per_day": profile["road_t_per_day"],
        "river_capacity_t": river_available,
        "road_capacity_t": road_available,
        "river_utilization_pct": 100 * result["river_t"] / river_available if river_available else 0.0,
        "road_utilization_pct": 100 * result["road_t"] / road_available if road_available else 0.0,
        "cost_per_delivered_t_rub": (
            result["cost_rub"] / result["delivered_t"] if result["delivered_t"] else None
        ),
        "robust_margin_by_horizon": (
            calibrated_margins(corridor, cut) if robust else {}
        ),
    })
    for row in trips:
        row.update({
            "episode_id": result["episode_id"],
            "profile": profile_name,
            "strategy": strategy,
            "decision_date": cut.isoformat(),
            "planner_status": solver_status,
            "budget_rub": profile["budget_rub"],
            "river_quota_t_per_day": profile["river_t_per_day"],
            "road_quota_t_per_day": profile["road_t_per_day"],
        })
    return result, trips


def forecast_error_rows(corridor: list[tuple[date, float]]) -> list[dict]:
    actual = dict(corridor)
    rows = []
    for method in ("persistence", "trend"):
        for horizon in HORIZONS:
            errors = []
            for index, (issue_date, _) in enumerate(corridor):
                if not date(2026, 9, 15) <= issue_date <= date(2026, 9, 30):
                    continue
                target = issue_date + timedelta(days=horizon)
                if target not in actual:
                    continue
                known = corridor[:index + 1]
                prediction = forecast(known, method, horizon)
                error = actual[target] - prediction
                errors.append((error, prediction, actual[target]))
            rows.append({
                "method": method,
                "horizon_days": horizon,
                "n": len(errors),
                "mae_cm": sum(abs(error) for error, _, _ in errors) / len(errors) if errors else None,
                "bias_actual_minus_forecast_cm": (
                    sum(error for error, _, _ in errors) / len(errors) if errors else None
                ),
                "max_overestimate_cm": max(
                    (max(0.0, -error) for error, _, _ in errors), default=None,
                ),
                "errors": errors,
            })
    return rows


def aggregate(rows: list[dict], profile_name: str | None = None) -> dict:
    selected = [row for row in rows if profile_name is None or row["profile"] == profile_name]
    delivered = sum(row["delivered_t"] for row in selected)
    cost = sum(row["cost_rub"] for row in selected)
    river_t = sum(row["river_t"] for row in selected)
    road_t = sum(row["road_t"] for row in selected)
    river_capacity = sum(row["river_capacity_t"] for row in selected)
    road_capacity = sum(row["road_capacity_t"] for row in selected)
    return {
        "delivered_t": delivered,
        "shortage_t": sum(row["shortage_t"] for row in selected),
        "cost_rub": cost,
        "nominal_plan_cost_rub": sum(row["nominal_plan_cost_rub"] for row in selected),
        "additional_trips": sum(row["planned_trips"] - 3 for row in selected),
        "cost_per_delivered_t_rub": cost / delivered if delivered else None,
        "river_t": river_t,
        "road_t": road_t,
        "river_utilization_pct": 100 * river_t / river_capacity if river_capacity else 0.0,
        "road_utilization_pct": 100 * road_t / road_capacity if road_capacity else 0.0,
        "inadmissible_trips": sum(row["inadmissible_trips"] for row in selected),
        "planned_trips": sum(row["planned_trips"] for row in selected),
        "passed_trips": sum(row["passed_trips"] for row in selected),
        "episode_count": len(selected),
    }


def write_csv(
    path: Path,
    results: list[dict],
    trips: list[dict],
    errors: list[dict],
    margin_rows: list[dict],
    sensitivity: list[dict],
) -> None:
    fields = [
        "record_type", "episode_id", "profile", "strategy", "decision_date",
        "budget_rub", "river_quota_t_per_day", "road_quota_t_per_day",
        "departure_date", "horizon_days", "forecast_method", "forecast_depth_cm",
        "uncertainty_margin_cm", "margin_source", "planning_lower_depth_cm",
        "actual_depth_cm", "site_id", "metric", "value", "planned_t", "accepted_t",
        "passed", "unit", "provenance", "delivered_t", "shortage_t",
        "cost_rub", "nominal_plan_cost_rub", "cost_per_delivered_t_rub",
        "river_t", "road_t", "river_utilization_pct", "road_utilization_pct",
        "inadmissible_trips", "passed_trips", "planned_trips", "solver_status",
        "source_notes",
    ]
    rows = []
    summary_keys = (
        ("delivered_t", "доставлено", "t", "MODEL + SYNTHETIC_DEMAND"),
        ("shortage_t", "дефицит", "t", "MODEL + SYNTHETIC_DEMAND"),
        ("cost_rub", "стоимость_принятых_рейсов", "RUB", "MODEL + SYNTHETIC_TARIFFS"),
        ("nominal_plan_cost_rub", "стоимость_плана_до_проверки", "RUB", "MODEL + SYNTHETIC_TARIFFS"),
        ("additional_trips", "дополнительные_рейсы_к_исходному", "trip", "MODEL + SYNTHETIC_PLAN"),
        ("cost_per_delivered_t_rub", "стоимость_на_доставленную_тонну", "RUB/t", "MODEL + SYNTHETIC_TARIFFS"),
        ("river_t", "доставлено_рекой", "t", "INDEPENDENT_SIMULATOR + SYNTHETIC"),
        ("road_t", "доставлено_авто", "t", "INDEPENDENT_SIMULATOR + SYNTHETIC"),
        ("river_utilization_pct", "загрузка_речного_ресурса", "%", "MODEL + SYNTHETIC_CAPACITY"),
        ("road_utilization_pct", "загрузка_авторесурса", "%", "MODEL + SYNTHETIC_CAPACITY"),
        ("inadmissible_trips", "недопустимые_рейсы", "trip", "FACTUAL_DEPARTURE_DEPTH_CHECK"),
    )
    for result in results:
        for key, label, unit, provenance in summary_keys:
            rows.append({
                "record_type": "episode_metric",
                "episode_id": result["episode_id"],
                "profile": result["profile"],
                "strategy": result["strategy"],
                "decision_date": result["decision_date"],
                "budget_rub": result["budget_rub"],
                "river_quota_t_per_day": result["river_quota_t_per_day"],
                "road_quota_t_per_day": result["road_quota_t_per_day"],
                "metric": label,
                "value": result[key],
                "unit": unit,
                "provenance": provenance,
                "solver_status": result["solver_status"],
                "source_notes": (
                    "synthetic operating data; real dated RECH-22 depths"
                ),
            })
        for horizon, margin in result["robust_margin_by_horizon"].items():
            rows.append({
                "record_type": "robust_margin",
                "episode_id": result["episode_id"],
                "profile": result["profile"],
                "strategy": result["strategy"],
                "decision_date": result["decision_date"],
                "horizon_days": horizon,
                "uncertainty_margin_cm": margin["uncertainty_margin_cm"],
                "margin_source": margin["basis"],
                "metric": "historical_error_sample_count",
                "value": margin["sample_count"],
                "unit": "samples",
                "provenance": "AS_OF_HISTORICAL_BACKTEST_OR_SCENARIO_ASSUMPTION",
                "source_notes": margin["sample_through"] or "no matured residuals; scenario fallback",
            })
    for trip in trips:
        rows.append({
            "record_type": "trip",
            "episode_id": trip["episode_id"],
            "profile": trip["profile"],
            "strategy": trip["strategy"],
            "decision_date": trip["decision_date"],
            "budget_rub": trip["budget_rub"],
            "river_quota_t_per_day": trip["river_quota_t_per_day"],
            "road_quota_t_per_day": trip["road_quota_t_per_day"],
            "departure_date": trip["departure_date"].isoformat(),
            "horizon_days": trip["horizon_days"],
            "forecast_depth_cm": trip["forecast_depth_cm"],
            "uncertainty_margin_cm": trip["uncertainty_margin_cm"],
            "planning_lower_depth_cm": trip["planning_lower_depth_cm"],
            "actual_depth_cm": trip["actual_depth_cm"],
            "site_id": trip["site_id"],
            "metric": trip["mode"],
            "value": trip["planned_t"],
            "planned_t": trip["planned_t"],
            "accepted_t": trip["accepted_t"],
            "passed": trip["passed"],
            "unit": "planned_t",
            "provenance": "SYNTHETIC_PLAN + FACTUAL_DEPARTURE_DEPTH",
            "river_t": trip["accepted_t"] if trip["mode"] == "river" else 0,
            "road_t": trip["accepted_t"] if trip["mode"] == "road" else 0,
            "inadmissible_trips": int(not trip["passed"]),
            "passed_trips": int(trip["passed"]),
            "planned_trips": 1,
            "solver_status": trip["planner_status"],
            "source_notes": trip["reason"],
        })
    for error in errors:
        rows.append({
            "record_type": "forecast_error",
            "strategy": error["method"],
            "horizon_days": error["horizon_days"],
            "metric": "MAE_cm",
            "value": error["mae_cm"],
            "unit": "cm",
            "provenance": "PSEUDO_OUT_OF_SAMPLE_RECH22_2026-09-15_TO_30",
            "source_notes": f"n={error['n']}; bias={error['bias_actual_minus_forecast_cm']}; max_overestimate={error['max_overestimate_cm']}",
        })
    for row in margin_rows:
        rows.append({
            "record_type": "margin_calibration",
            "decision_date": row["decision_date"],
            "horizon_days": row["horizon_days"],
            "uncertainty_margin_cm": row["uncertainty_margin_cm"],
            "margin_source": row["basis"],
            "metric": "sample_count",
            "value": row["sample_count"],
            "unit": "samples",
            "provenance": "ONLY_RESIDUALS_TARGETED_ON_OR_BEFORE_CUT",
            "source_notes": row["sample_through"] or "no matured residuals",
        })
    for row in sensitivity:
        rows.append({
            "record_type": "margin_sensitivity",
            "episode_id": row["episode_id"],
            "profile": row["profile"],
            "strategy": row["strategy"],
            "decision_date": row["decision_date"],
            "budget_rub": row["budget_rub"],
            "river_quota_t_per_day": row["river_quota_t_per_day"],
            "road_quota_t_per_day": row["road_quota_t_per_day"],
            "uncertainty_margin_cm": row["fixed_margin_cm"],
            "delivered_t": row["delivered_t"],
            "shortage_t": row["shortage_t"],
            "cost_rub": row["cost_rub"],
            "nominal_plan_cost_rub": row["nominal_plan_cost_rub"],
            "cost_per_delivered_t_rub": row["cost_per_delivered_t_rub"],
            "river_t": row["river_t"],
            "road_t": row["road_t"],
            "inadmissible_trips": row["inadmissible_trips"],
            "provenance": "FIXED_SCENARIO_MARGIN_SENSITIVITY; SYNTHETIC",
            "source_notes": f"Trend + MILP; {row['solver_status']}",
        })
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def write_report(
    md_path: Path,
    slide_path: Path,
    corridor: list[tuple[date, float]],
    results: list[dict],
    trips: list[dict],
    errors: list[dict],
    margin_rows: list[dict],
    sensitivity: list[dict],
) -> None:
    base_rows = [row for row in results if row["profile"] == "base"]
    profile_summaries = {
        (profile, strategy): aggregate(
            [row for row in results if row["strategy"] == strategy], profile,
        )
        for profile in RESOURCE_PROFILES for strategy, *_ in STRATEGIES
    }
    strategies = [row[0] for row in STRATEGIES]
    labels = {
        "unchanged": "Неизменённый план",
        "persistence_strong": "Persistence + сильная эвристика",
        "trend_strong": "Trend + сильная эвристика",
        "persistence_milp": "Persistence + MILP",
        "trend_milp": "Trend + MILP",
        "trend_robust_milp": "Trend + robust MILP",
    }
    lines = [
        "# Финальное сравнение устойчивых прогнозно-оптимизационных режимов",
        "",
        "## Границы и воспроизводимость",
        "",
        "Глубины — фактические датированные бюллетени РЕЧ-22, минимум двух плеч; в архиве 16 согласованных дат 15–30.09.2026, `published_date` совпадает с `bulletin_date`. Время/часовой пояс публикации не определён, поэтому расчёт трактует доступность в пределах календарной даты как допущение. Нет независимого сезона/года для эксплуатационной валидации: метрики ниже — короткий rolling pseudo-backtest, не подтверждение качества модели.",
        "",
        "Все грузы, получатели, запасы, приоритеты, сроки, тарифы, ресурсные слоты и бюджет — синтетические. На каждом cut все стратегии получают один и тот же префикс наблюдений; прогнозы используют только бюллетени `≤ cut`. Робастная калибровка использует только остатки, целевая дата которых уже наступила к cut. Будущая глубина применяется только независимым проверяющим этапом.",
        "",
        "Три receiver-а имеют суммарный спрос 120 т; стартовый запас — 25 т, общий лот — 95 т. У получателей разные профили спроса, приоритеты и due day (1/2/3). `criticality_v1` помечает не покрытый запасом спрос первого дня как критичный; третий receiver исключён из общей worst-shortage оценки (`priority=0`). Два речных слот-судна на день делят лимит коридора 55 т/день; один truck-equivalent слот на день имеет квоту 10 или 20 т. Отправки моделируются в общий слот следующего календарного дня, прибытие — через один синтетический event tick. Один бюджет на эпизод; тарифы одинаковы во всех стратегиях: река 2 000, авто 3 000 RUB/t.",
        "",
        "| Профиль ресурсов | Коридор, т/день | Авто, т/день | Бюджет на эпизод, ₽ |",
        "|---|---:|---:|---:|",
        *[
            f"| {name} | {profile['river_t_per_day']} | {profile['road_t_per_day']} | {profile['budget_rub']:,} |"
            for name, profile in RESOURCE_PROFILES.items()
        ],
        "",
        "",
        "Базовый неизменённый план: 40 т рекой receiver-critical в D+1, 30 т receiver-standard в D+2, 25 т receiver-low в D+3. Он не использует forecast; остальные 5 стратегий рассчитываются при одном и том же расписании/ресурсах и используют подтверждённые в синтетической модели альтернативы.",
        "",
        "Четыре неперекрывающихся трёхдневных planning episodes: cut 15→16–18.09, 19→20–22.09, 22→23–25.09, 27→28–30.09. План строится один раз на cut на горизонт до 3 дней и затем исполняется по фактам без внутрипериодного пересчёта; это изолирует влияние прогноза и solver-а. Это не rolling-операционный график и не подтверждение транзитной безопасности.",
        "",
        "В каждом эпизоде сценарий спроса/запасов/лота сбрасывается к одинаковому началу; сводные суммы по четырём эпизодам — сумма независимых повторов, а не один сезонный накопительный план.",
        "",
        "Физический запас под килем — отдельные 10 см (`SYNTHETIC`). Неопределённость прогноза снижает планировочную глубину `max(0, forecast − uncertainty_margin)`; затем применяется прежняя кривая `draft(q)=100+1.5q` и физические 10 см. Проверяется только depth bulletin на дату отправления. Нет профиля глубин и подтверждения прохода на всех участках/днях транзита, поэтому рейс с прошедшей проверкой отправления не объявляется безопасным по всему маршруту.",
        "",
        "## Ошибки прогноза на горизонтах 1–3 суток",
        "",
        "| Метод | Горизонт | n | MAE, см | Смещение факт−прогноз, см | Макс. переоценка глубины, см |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for row in errors:
        lines.append(
            f"| {row['method']} | {row['horizon_days']} | {row['n']} | "
            f"{row['mae_cm']:.2f} | {row['bias_actual_minus_forecast_cm']:+.2f} | "
            f"{row['max_overestimate_cm']:.1f} |"
        )
    lines += [
        "",
        "Смещение факт−прогноз < 0 означает оптимистичную переоценку глубины. Первые даты Trend fallback-ятся к Persistence при недостатке истории. Все n малы, ошибки серийно зависимы, и этот же сезон не является независимой валидационной выборкой.",
        "",
        "## Сравнение стратегий по ресурсному профилю",
        "",
        "| Ресурсный профиль | Стратегия | Доставка, т | Дефицит, т | Принятые рейсы, ₽ | План до проверки, ₽ | ₽/доставленную т | Доп. рейсы к исходному | Недопустимые рейсы | Река, т / загрузка | Авто, т / загрузка |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for profile in RESOURCE_PROFILES:
        for strategy in strategies:
            row = profile_summaries[profile, strategy]
            cost_per_t = "нет данных" if row["cost_per_delivered_t_rub"] is None else f"{row['cost_per_delivered_t_rub']:.0f}"
            lines.append(
                f"| {profile} | {labels[strategy]} | {row['delivered_t']} | "
                f"{row['shortage_t']} | {row['cost_rub']:,} | "
                f"{row['nominal_plan_cost_rub']:,} | {cost_per_t} | "
                f"{row['additional_trips']:+} | "
                f"{row['inadmissible_trips']} / {row['planned_trips']} | "
                f"{row['river_t']} / {row['river_utilization_pct']:.1f}% | "
                f"{row['road_t']} / {row['road_utilization_pct']:.1f}% |"
            )
    lines += [
        "",
        "Расходы — синтетическая модельная стоимость только принятых рейсов, не счета перевозчика. Загрузка каждого вида транспорта = принятые тонны / суммарная доступная тоннажная квота данного профиля по фактическим датам эпизодов; это не загрузка реального флота.",
        "",
        (
            "В этом прогоне budget_limited (190 000 ₽ на эпизод) не изменил агрегированные показатели относительно base; "
            "это отрицательный результат, а не доказательство эффекта бюджета."
            if all(
                profile_summaries["base", strategy] == profile_summaries["budget_limited", strategy]
                for strategy in strategies
            )
            else "Профиль budget_limited отличается от base; ограничения бюджета применяются на каждый эпизод отдельно."
        ),
        "",
        "## Разделение эффекта прогноза и оптимизатора (base)",
        "",
        "| Фиксированный прогноз | Эвристика vs MILP | Δ доставка (MILP−эвристика), т | Δ дефицит, т | Δ расходов, ₽ | Δ недопустимых рейсов |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for model, heuristic_key, milp_key in (
        ("Persistence", "persistence_strong", "persistence_milp"),
        ("Trend", "trend_strong", "trend_milp"),
    ):
        heuristic_row = profile_summaries["base", heuristic_key]
        milp_row = profile_summaries["base", milp_key]
        lines.append(
            f"| {model} | сильная эвристика vs MILP | "
            f"{milp_row['delivered_t']-heuristic_row['delivered_t']:+} | "
            f"{milp_row['shortage_t']-heuristic_row['shortage_t']:+} | "
            f"{milp_row['cost_rub']-heuristic_row['cost_rub']:+,} | "
            f"{milp_row['inadmissible_trips']-heuristic_row['inadmissible_trips']:+} |"
        )
    for algorithm, persistence_key, trend_key in (
        ("Сильная эвристика", "persistence_strong", "trend_strong"),
        ("MILP", "persistence_milp", "trend_milp"),
    ):
        persistence_row = profile_summaries["base", persistence_key]
        trend_row = profile_summaries["base", trend_key]
        lines.append(
            f"| Persistence vs Trend | {algorithm} | "
            f"{trend_row['delivered_t']-persistence_row['delivered_t']:+} | "
            f"{trend_row['shortage_t']-persistence_row['shortage_t']:+} | "
            f"{trend_row['cost_rub']-persistence_row['cost_rub']:+,} | "
            f"{trend_row['inadmissible_trips']-persistence_row['inadmissible_trips']:+} |"
        )
    lines += [
        "",
        "## Результаты по календарным эпизодам (base)",
        "",
        "| Cut → отправления | Стратегия | Доставка, т | Дефицит, т | Принятые рейсы, ₽ | План до проверки, ₽ | Δ рейсов к исходному | Недопустимые / всего рейсов |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for row in base_rows:
        lines.append(
            f"| {row['decision_date']} → {', '.join(row['departures'])} | "
            f"{labels[row['strategy']]} | {row['delivered_t']} | {row['shortage_t']} | "
            f"{row['cost_rub']:,} | {row['nominal_plan_cost_rub']:,} | "
            f"{row['planned_trips']-3:+} | "
            f"{row['inadmissible_trips']} / {row['planned_trips']} |"
        )
    trend_sep23 = next(
        row for row in trips
        if row["episode_id"] == "2026-09-22_2026-09-25"
        and row["profile"] == "base"
        and row["strategy"] == "trend_milp"
        and row["departure_date"] == date(2026, 9, 23)
        and row["site_id"] == "receiver-critical"
        and row["mode"] == "river"
    )
    robust_sep23 = next(
        row for row in trips
        if row["episode_id"] == "2026-09-22_2026-09-25"
        and row["profile"] == "base"
        and row["strategy"] == "trend_robust_milp"
        and row["departure_date"] == date(2026, 9, 23)
        and row["site_id"] == "receiver-critical"
        and row["mode"] == "river"
    )
    lines += [
        "",
        "### Эпизод с фактом 155 см на 23.09",
        "",
        f"При одном синтетическом критическом речном слоте Trend + MILP планировал {trend_sep23['planned_t']} т при прогнозе "
        f"{trend_sep23['forecast_depth_cm']:.0f} см; независимая проверка по факту 155 см отклонила его. "
        f"Trend + robust MILP применил margin {robust_sep23['uncertainty_margin_cm']:.1f} см, ограничил план до "
        f"{robust_sep23['planned_t']} т при нижней планировочной глубине "
        f"{robust_sep23['planning_lower_depth_cm']:.1f} см; этот объём прошёл только проверку глубины на дату отправления. "
        "Обе строки — синтетические модельные назначения, не реальные рейсы.",
        "",
        "## Устойчивость robust MILP и анализ чувствительности",
        "",
        "| Фиксированный margin (см) | Доставка, т | Дефицит, т | Расходы, ₽ | Недопустимые / всего рейсов | Река, т / загрузка | Авто, т / загрузка |",
        "|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for margin in SENSITIVITY_MARGINS_CM:
        grouped = [row for row in sensitivity if row["fixed_margin_cm"] == margin]
        summary = aggregate(grouped)
        lines.append(
            f"| {margin} | {summary['delivered_t']} | {summary['shortage_t']} | "
            f"{summary['cost_rub']:,} | {summary['inadmissible_trips']} / "
            f"{summary['planned_trips']} | {summary['river_t']} / "
            f"{summary['river_utilization_pct']:.1f}% | {summary['road_t']} / "
            f"{summary['road_utilization_pct']:.1f}% |"
        )
    lines += [
        "",
        "Robust MILP в основном сравнении берёт для каждого горизонта максимум положительной ошибки `forecast − actual` по уже созревшим историческим прогнозам; если к cut нет ни одного такого остатка — использует явно сценарные 10 см. Это не доверительный интервал и не гарантия покрытия. Чувствительность 0/5/10/15/20 см — заранее заданный sweep, не подбор под отдельный рейс. Опциональный `uncertainty_margin_cm` проходит через Stage 9.1 адаптер ограничений в MILP и Stage 9.3 replay/API; значение по умолчанию 0 сохраняет старое поведение. Значение для Stage 9.1 передаётся запросом и не калибруется автоматически. Margin снижает прогнозную planning depth, а физический UKC продолжает применяться отдельно.",
        "",
        "### Калибровка только по данным, созревшим к cut",
        "",
        "| Cut | Горизонт | n прошлых ошибок | Margin, см | Основание |",
        "|---|---:|---:|---:|---|",
    ]
    for row in margin_rows:
        lines.append(
            f"| {row['decision_date']} | {row['horizon_days']} | "
            f"{row['sample_count']} | {row['uncertainty_margin_cm']:.1f} | "
            f"{row['basis']} |"
        )
    lines += [
        "",
        "## Независимая проверка и ограничения вывода",
        "",
        "Каждую выбранную route-load проверяют отдельно на фактической глубине отправления: `actual_depth − 10 cm >= 100 + 1.5 × load_t`; провалившаяся речная часть удаляется, затем оставшийся полный план повторно исполняется `zavoz.simulation.evaluate`, проверяющим лоты, общий ресурс, бюджет, склад и сроки. Авто-рейсы проходят симулятор без речного условия.",
        "",
        "Реальные глубины — факты bulletin; профиль осадки и clearance — синтетика. Ни этот тест, ни Stage 9.3 replay не подтверждают безопасность полного транзита: нет фактического маршрута/осадки выбранного судна/всех дат и точек пути. Нет данных ЛОРП о рейсах, тарифах, простоях, запасах и потребностях получателей.",
        "",
        "Часы простоя и ожидания судов: нет данных; показатель не рассчитывался.",
        "",
        "Итог нужно читать по таблицам, а не как заранее заданную победу MILP: различие качества прогноза видно между Persistence и Trend при фиксированном решателе; различие алгоритма — между эвристикой и MILP при одном прогнозе. Более высокий robustness margin может уменьшать число физически непроходящих речных назначений ценой повышения автодоставки, расхода или дефицита.",
        "",
        "## Запуск",
        "",
        "```bash",
        ".venv/bin/python research/results_stage9_3/final_robust_comparison.py",
        "```",
        "",
        "Скрипт пишет `FINAL_ROBUST_COMPARISON.md/.csv` и `FINAL_ROBUST_SLIDE_FACTS.md` в эту папку. Все эксплуатационные параметры в нём помечены синтетическими.",
    ]
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    base_summary = {
        strategy: profile_summaries["base", strategy] for strategy in strategies
    }
    robust = base_summary["trend_robust_milp"]
    trend = base_summary["trend_milp"]
    slide = [
        "# Обновлённые факты для презентации",
        "",
        "## Сравнение по 4 синтетическим трёхдневным окнам на фактических глубинах РЕЧ-22",
        "",
        f"- В base-профиле Trend + robust MILP: доставлено {robust['delivered_t']} т, дефицит {robust['shortage_t']} т; недопустимых речных рейсов {robust['inadmissible_trips']} из {robust['planned_trips']}; дополнительных рейсов к исходному плану {robust['additional_trips']:+}. Это `MODEL + SYNTHETIC_OPERATIONS`, проверка факта — только глубина на дату отправления.",
        f"- Trend + MILP без uncertainty margin: доставлено {trend['delivered_t']} т, дефицит {trend['shortage_t']} т; недопустимых рейсов {trend['inadmissible_trips']} из {trend['planned_trips']}. Δ расходов robust−обычный MILP: {robust['cost_rub']-trend['cost_rub']:+,} ₽ модельных синтетических тарифов.",
        f"- На эпизоде 23.09 при факте 155 см обычный Trend + MILP назначил {trend_sep23['planned_t']} т и был отклонён; robust MILP назначил {robust_sep23['planned_t']} т, прошедшие только проверку глубины на дату отправления.",
        "- На РЕЧ-22 сентябре только 16 дат; rolling ошибки на горизонтах 1–3 суток — короткая псевдоретроспектива, не независимая эксплуатационная валидация. Фактических операций ЛОРП и полной транзитной проверки нет.",
        "- Четыре окна — независимые повторы одного синтетического сценария со сбросом спроса/запасов; суммарные тонны не являются одним непрерывным сезонным рейсом. Часы ожидания — нет данных.",
        "",
        "Доставлено/дефицит/стоимость округлены до тонн и целых рублей, синтетика. Не использовать как фактический KPI или доказательство безопасности рейса.",
    ]
    slide_path.write_text("\n".join(slide) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--depth-csv", type=Path, default=DEFAULT_DEPTH_CSV)
    parser.add_argument("--out-dir", type=Path, default=OUTPUT_DIR)
    args = parser.parse_args()
    corridor = load_corridor(args.depth_csv)
    actual_depths = dict(corridor)
    results, trips = [], []
    sensitivity = []
    margin_rows = []
    for cut in EPISODE_CUTS:
        margins = calibrated_margins(corridor, cut)
        for horizon, margin in margins.items():
            margin_rows.append({
                "decision_date": cut.isoformat(),
                "horizon_days": horizon,
                **margin,
            })
        for profile_name, profile in RESOURCE_PROFILES.items():
            for strategy, _, _, _ in STRATEGIES:
                result, trip_rows = run_episode(
                    corridor, cut, profile_name, profile, strategy,
                )
                results.append(result)
                trips.extend(trip_rows)
        base_profile = RESOURCE_PROFILES["base"]
        for fixed_margin in SENSITIVITY_MARGINS_CM:
            result, _ = run_episode(
                corridor, cut, "base", base_profile, "trend_milp",
                fixed_margin_cm=fixed_margin,
            )
            result["strategy"] = f"trend_milp_margin_{fixed_margin:g}cm"
            result["fixed_margin_cm"] = fixed_margin
            sensitivity.append(result)

    initial_stock = sum(site["stock"] for site in SITES)
    for row in results + sensitivity:
        if (
            row["delivered_t"] + row["shortage_t"] - row["ending_stock_t"]
            != TOTAL_DEMAND_T - initial_stock
        ):
            raise AssertionError(
                f"inventory balance failed for {row['episode_id']} {row['strategy']}"
            )
        if row["nominal_plan_cost_rub"] > RESOURCE_PROFILES[row["profile"]]["budget_rub"]:
            raise AssertionError(f"planned budget exceeded in {row['episode_id']} {row['strategy']}")
        if row["cost_rub"] > RESOURCE_PROFILES[row["profile"]]["budget_rub"]:
            raise AssertionError(f"accepted cost exceeded in {row['episode_id']} {row['strategy']}")

    errors = forecast_error_rows(corridor)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    output_md = args.out_dir / "FINAL_ROBUST_COMPARISON.md"
    output_csv = args.out_dir / "FINAL_ROBUST_COMPARISON.csv"
    slide_md = args.out_dir / "FINAL_ROBUST_SLIDE_FACTS.md"
    write_csv(output_csv, results, trips, errors, margin_rows, sensitivity)
    write_report(output_md, slide_md, corridor, results, trips, errors, margin_rows, sensitivity)
    print(f"wrote {output_md}")
    print(f"wrote {output_csv}")
    print(f"wrote {slide_md}")
    for profile_name in RESOURCE_PROFILES:
        print(f"[{profile_name}]")
        for strategy, *_ in STRATEGIES:
            row = aggregate(
                [item for item in results if item["strategy"] == strategy],
                profile_name,
            )
            print(
                f"{strategy}: delivered={row['delivered_t']}t, "
                f"shortage={row['shortage_t']}t, cost={row['cost_rub']}RUB, "
                f"invalid={row['inadmissible_trips']}/{row['planned_trips']}"
            )
    print("robust forecast modes tested; no transit-wide safety authorization")


if __name__ == "__main__":
    main()
