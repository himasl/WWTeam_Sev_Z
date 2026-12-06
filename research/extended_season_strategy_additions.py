#!/usr/bin/env python3
"""Run additional robust strategies without rewriting the existing season results."""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import date
from pathlib import Path
from statistics import quantiles

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.extended_depth_backtest import evaluate as evaluate_forecasts
from research.extended_season_strategy_comparison import (
    DEFAULT_DEPTHS,
    RESOURCE_PROFILES,
    SCENARIO_ID,
    SUMMARY_FIELDS,
    TRIP_FIELDS,
    _write_csv,
    build_problem,
    independent_execution,
    load_source_rows,
)
from zavoz.heuristics import heuristic
from zavoz.optimization import solve
from zavoz.stage93_corridor import demo_max_load

OLD_SUMMARY = ROOT / "research/results_extended_season/season_strategy_comparison.csv"
OUTPUT_DIR = ROOT / "research/results_extended_season"
ROBUST_STRATEGIES = (
    ("trend_robust_strong", "trend", "heuristic"),
    ("persistence_robust_milp", "persistence", "robust_milp"),
)
MIN_ROLLING_ERRORS = 10
SCENARIO_FALLBACK_CM = 10.0
BASE_TRIPS = 3


def _read_episodes(path: Path) -> list[dict]:
    episodes = {}
    with path.open(newline="", encoding="utf-8") as file:
        for row in csv.DictReader(file):
            if row["record_type"] != "episode_summary" or row["profile"] != "base" or row["strategy"] != "unchanged":
                continue
            episodes[row["episode_id"]] = {
                "episode_id": row["episode_id"],
                "reach_id": row["reach_id"],
                "reach": row["reach"],
                "decision_date": date.fromisoformat(row["decision_date"]),
                "departures": tuple(date.fromisoformat(day) for day in row["departure_dates"].split("|")),
            }
    if not episodes:
        raise ValueError(f"no base unchanged episodes in {path}")
    return sorted(episodes.values(), key=lambda row: (row["decision_date"], row["reach_id"]))


def _margins(forecast_rows: list[dict], reach_id: str, cut: date, method: str) -> dict:
    margins = {}
    for horizon in (1, 2, 3):
        errors = [
            float(row["error_cm_predicted_minus_actual"])
            for row in forecast_rows
            if row["reach_id"] == reach_id
            and row["method"] == method
            and int(row["horizon_days"]) == horizon
            and date.fromisoformat(row["target_date"]) < cut
        ]
        if len(errors) >= MIN_ROLLING_ERRORS:
            margin = max(0.0, quantiles(errors, n=10, method="inclusive")[8])
            source = "rolling_q90_prior_matured_errors"
        else:
            margin = SCENARIO_FALLBACK_CM
            source = "scenario_fallback_10cm_insufficient_history"
        margins[horizon] = {
            "uncertainty_margin_cm": margin,
            "margin_source": source,
            "margin_sample_count": len(errors),
        }
    return margins


def _forecast_points(series: dict, episode: dict, method: str) -> dict:
    observations = list(series[episode["reach_id"]].values())
    points = {}
    for horizon, target in enumerate(episode["departures"], start=1):
        visible = [
            row for row in observations
            if row["date"] <= episode["decision_date"] and row["published"] <= episode["decision_date"]
            and row["relation"] == "="
        ]
        if not visible:
            raise ValueError(f"no point-in-time depth history for {episode['episode_id']}")
        from research.extended_depth_backtest import predict_depth

        point = predict_depth(observations, episode["decision_date"], target, method)
        if point is None or point[2] > episode["decision_date"]:
            raise AssertionError("forecast has no valid as-of observation")
        points[method, horizon] = {
            "depth_cm": point[0],
            "fallback": point[1],
            "known_through": point[2],
        }
    return points


def _nominal_cost(problem, plan) -> int:
    route_by_id = {route.id: route for route in problem.routes}
    leg_by_id = {leg.id: leg for leg in problem.legs}
    return sum(
        amount * leg_by_id[route_by_id[route_id].legs[0]].cost
        for route_id, amount in plan.get(SCENARIO_ID, {}).items()
    )


def _read_csv(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def run(
    depth_path: Path,
    summary_path: Path,
) -> tuple[list[dict], list[dict]]:
    series, source_rows, depth_hash = load_source_rows(depth_path)
    forecast_rows, _, _ = evaluate_forecasts(series)
    episodes = _read_episodes(summary_path)
    summaries, trips = [], []
    for episode in episodes:
        for profile_name, raw_profile in RESOURCE_PROFILES.items():
            profile = {**raw_profile, "name": profile_name}
            for strategy, method, planner in ROBUST_STRATEGIES:
                margins = _margins(forecast_rows, episode["reach_id"], episode["decision_date"], method)
                points = _forecast_points(series, episode, method)
                problem, planning_meta = build_problem(
                    episode, profile, forecasts=points, margins=margins,
                    forecast_method=method,
                )
                if planner == "heuristic":
                    plan = heuristic(problem, mode="strong")
                    status = "heuristic_strong"
                    if plan is None:
                        raise RuntimeError(f"strong heuristic returned no plan for {problem.version}")
                else:
                    solved = solve(problem, time_limit=10)
                    if solved.plan is None or solved.status not in {"optimal", "feasible", "precision_limited"}:
                        raise RuntimeError(f"robust MILP failed for {problem.version}: {solved.status}")
                    plan, status = solved.plan, solved.status

                actual_depths = {
                    day: series[episode["reach_id"]][day]["depth_cm"]
                    for day in episode["departures"]
                }
                actual_problem, _ = build_problem(
                    episode, profile, forecasts={}, margins={}, forecast_method=None,
                    actual_depths=actual_depths,
                )
                result, episode_trips = independent_execution(
                    actual_problem, plan, planning_meta, episode, profile_name, strategy,
                    source_rows, actual_depths, depth_hash,
                )
                nominal_cost = _nominal_cost(problem, plan)
                if nominal_cost > profile["budget_rub"] or result["cost_rub"] > profile["budget_rub"]:
                    raise AssertionError(f"budget exceeded in {episode['episode_id']} / {strategy}")
                if result["delivered_t"] + result["shortage_t"] - result["ending_stock_t"] != (
                    120 - result["initial_stock_t"]
                ):
                    raise AssertionError(f"inventory balance failed in {episode['episode_id']} / {strategy}")
                summary = {
                    "record_type": "episode_summary",
                    "episode_id": episode["episode_id"],
                    "reach_id": episode["reach_id"],
                    "reach": episode["reach"],
                    "decision_date": episode["decision_date"].isoformat(),
                    "departure_dates": "|".join(day.isoformat() for day in episode["departures"]),
                    "profile": profile_name,
                    "strategy": strategy,
                    "forecast_method": method,
                    "planner": planner,
                    "solver_status": status,
                    "n_episodes": 1,
                    "delivered_t": result["delivered_t"],
                    "shortage_t": result["shortage_t"],
                    "ending_stock_t": result["ending_stock_t"],
                    "initial_stock_t": result["initial_stock_t"],
                    "cost_rub": result["cost_rub"],
                    "nominal_plan_cost_rub": nominal_cost,
                    "cost_per_delivered_t_rub": result["cost_rub"] / result["delivered_t"] if result["delivered_t"] else None,
                    "river_t": result["river_t"],
                    "road_t": result["road_t"],
                    "river_capacity_t": sum(
                        min(2 * (demo_max_load(actual_depths[day]) or 0), profile["river_t_per_day"])
                        for day in episode["departures"]
                    ),
                    "road_capacity_t": len(episode["departures"]) * profile["road_t_per_day"],
                    "river_utilization_pct": None,
                    "road_utilization_pct": None,
                    "planned_trip_count": result["planned_trip_count"],
                    "accepted_trip_count": result["accepted_trip_count"],
                    "inadmissible_trip_count": result["inadmissible_trip_count"],
                    "additional_planned_trips_vs_reference": result["planned_trip_count"] - BASE_TRIPS,
                    "additional_accepted_trips_vs_reference": result["accepted_trip_count"] - BASE_TRIPS,
                    "budget_rub": profile["budget_rub"],
                    "budget_respected": True,
                    "site_shortages": "|".join(
                        f"{key}:{value}" for key, value in sorted(result["site_shortages"].items())
                    ),
                    "depth_csv_sha256": depth_hash,
                }
                summary["river_utilization_pct"] = (
                    100 * result["river_t"] / summary["river_capacity_t"]
                    if summary["river_capacity_t"] else 0
                )
                summary["road_utilization_pct"] = (
                    100 * result["road_t"] / summary["road_capacity_t"]
                    if summary["road_capacity_t"] else 0
                )
                summaries.append(summary)
                trips.extend(episode_trips)
    expected = len(episodes) * len(RESOURCE_PROFILES) * len(ROBUST_STRATEGIES)
    if len(summaries) != expected:
        raise AssertionError("incomplete additional strategy replay")
    return summaries, trips


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--depth-csv", type=Path, default=DEFAULT_DEPTHS)
    parser.add_argument("--summary-csv", type=Path, default=OLD_SUMMARY)
    parser.add_argument("--out-dir", type=Path, default=OUTPUT_DIR)
    args = parser.parse_args()
    summaries, trips = run(args.depth_csv, args.summary_csv)
    _write_csv(args.out_dir / "season_strategy_additional.csv", SUMMARY_FIELDS, summaries)
    _write_csv(args.out_dir / "season_strategy_additional_trips.csv", TRIP_FIELDS, trips)
    _write_csv(
        args.out_dir / "season_strategy_complete_comparison.csv",
        SUMMARY_FIELDS,
        _read_csv(args.summary_csv) + summaries,
    )
    existing_trips = args.summary_csv.with_name("season_strategy_trips.csv")
    if existing_trips.is_file():
        _write_csv(
            args.out_dir / "season_strategy_complete_trips.csv",
            TRIP_FIELDS,
            _read_csv(existing_trips) + trips,
        )
    print(f"additional strategy summaries={len(summaries)} routes={len(trips)}")


if __name__ == "__main__":
    main()
