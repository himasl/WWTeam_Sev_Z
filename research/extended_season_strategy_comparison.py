#!/usr/bin/env python3
"""Compare transport strategies over exact, non-overlapping RECH-22 season windows."""

from __future__ import annotations

import argparse
import csv
import hashlib
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from statistics import quantiles

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.extended_depth_backtest import evaluate as evaluate_forecasts
from research.extended_depth_backtest import load_depths, predict_depth
from zavoz.domain import InfeasiblePlan, Leg, Lot, Problem, Route, Scenario, Site, tick
from zavoz.heuristics import heuristic
from zavoz.optimization import solve
from zavoz.simulation import evaluate
from zavoz.stage93_corridor import DEMO_CLEARANCE_CM, DEMO_D0, DEMO_DMAX, DEMO_QMAX, demo_max_load
from zavoz.stage9_transport import conservative_forecast_depth

DEFAULT_DEPTHS = ROOT / "research/results_extended_season/rech22_depth_width_2026_all.csv"
OUTPUT_DIR = ROOT / "research/results_extended_season"
HORIZONS = (1, 2, 3)
MIN_ROLLING_ERRORS = 10
UNCALIBRATED_MARGIN_CM = 10.0
SCENARIO_ID = "synthetic"
RIVER_RATE_RUB_T = 2_000
ROAD_RATE_RUB_T = 3_000
SITES = (
    {"id": "receiver-critical", "stock": 0, "demand": (20, 15, 5), "priority": 1, "due_day": 1},
    {"id": "receiver-standard", "stock": 10, "demand": (10, 15, 15), "priority": 1, "due_day": 2},
    {"id": "receiver-low", "stock": 15, "demand": (5, 10, 25), "priority": 0, "due_day": 3},
)
TOTAL_DEMAND_T = sum(sum(row["demand"]) for row in SITES)
TOTAL_SUPPLY_T = sum(max(0, sum(row["demand"]) - row["stock"]) for row in SITES)
BASE_TRIPS = 3
RESOURCE_PROFILES = {
    "base": {"river_t_per_day": 55, "road_t_per_day": 20, "budget_rub": 600_000},
    "road_limited": {"river_t_per_day": 55, "road_t_per_day": 10, "budget_rub": 600_000},
    "budget_limited": {"river_t_per_day": 55, "road_t_per_day": 20, "budget_rub": 190_000},
}
STRATEGIES = (
    ("unchanged", None, "fixed_reference"),
    ("persistence_strong", "persistence", "heuristic"),
    ("trend_strong", "trend", "heuristic"),
    ("persistence_milp", "persistence", "milp"),
    ("trend_milp", "trend", "milp"),
    ("trend_robust_milp", "trend", "robust_milp"),
)
SUMMARY_FIELDS = (
    "record_type", "episode_id", "reach_id", "reach", "decision_date", "departure_dates",
    "profile", "strategy", "forecast_method", "planner", "solver_status", "n_episodes",
    "delivered_t", "shortage_t", "ending_stock_t", "initial_stock_t",
    "cost_rub", "nominal_plan_cost_rub", "cost_per_delivered_t_rub",
    "river_t", "road_t", "river_capacity_t", "road_capacity_t",
    "river_utilization_pct", "road_utilization_pct",
    "planned_trip_count", "accepted_trip_count", "inadmissible_trip_count",
    "additional_planned_trips_vs_reference", "additional_accepted_trips_vs_reference",
    "budget_rub", "budget_respected", "site_shortages", "depth_csv_sha256",
)
TRIP_FIELDS = (
    "episode_id", "reach_id", "reach", "decision_date", "departure_date", "horizon_days",
    "profile", "strategy", "route_id", "site_id", "mode", "boat_slot",
    "planned_t", "accepted_t", "forecast_depth_cm", "known_through",
    "uncertainty_margin_cm", "margin_source", "margin_sample_count", "planning_lower_depth_cm",
    "actual_depth_cm", "actual_depth_relation", "actual_depth_source_pdf_url",
    "actual_depth_source_pdf_sha256", "departure_depth_check", "simulator_check",
    "reason", "transit_wide_safety", "provenance", "depth_csv_sha256",
)


def load_source_rows(path: Path) -> tuple[dict, dict, str]:
    series = load_depths(path)
    source_rows = {}
    with path.open(newline="", encoding="utf-8-sig") as file:
        for row in csv.DictReader(file):
            if row["extraction_status"] != "parsed":
                continue
            day = date.fromisoformat(row["bulletin_date"])
            key = row["reach_id"], day
            if key in source_rows:
                raise ValueError(f"duplicate source row for {key}")
            source_rows[key] = row
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return series, source_rows, digest


def select_episodes(series: dict) -> list[dict]:
    episodes = []
    for reach_id, observations in sorted(series.items()):
        exact_dates = {
            day for day, row in observations.items() if row["relation"] == "="
        }
        candidates = [
            cut for cut in sorted(exact_dates)
            if any(day < cut for day in exact_dates)
            and all(cut + timedelta(days=horizon) in exact_dates for horizon in HORIZONS)
        ]
        next_allowed_cut = None
        for cut in candidates:
            if next_allowed_cut is not None and cut < next_allowed_cut:
                continue
            departures = tuple(cut + timedelta(days=horizon) for horizon in HORIZONS)
            episodes.append({
                "episode_id": f"{reach_id}_{cut.isoformat()}",
                "reach_id": reach_id,
                "reach": observations[departures[0]]["reach"],
                "decision_date": cut,
                "departures": departures,
            })
            next_allowed_cut = cut + timedelta(days=max(HORIZONS))
    return sorted(episodes, key=lambda row: (row["decision_date"], row["reach_id"]))


def forecast_episode(
    series: dict,
    historical_forecasts: list[dict],
    reach_id: str,
    cut: date,
) -> tuple[dict, dict]:
    observations = list(series[reach_id].values())
    points = {}
    margins = {}
    for horizon in HORIZONS:
        target = cut + timedelta(days=horizon)
        for method in ("persistence", "trend"):
            prediction = predict_depth(observations, cut, target, method)
            if prediction is None:
                raise ValueError(f"{reach_id}: no eligible exact history at {cut}")
            depth_cm, fallback, known_through = prediction
            if known_through > cut or target != cut + timedelta(days=horizon):
                raise AssertionError("forecast information set is not point-in-time safe")
            points[method, horizon] = {
                "depth_cm": depth_cm,
                "fallback": fallback,
                "known_through": known_through,
            }
        prior_errors = [
            float(row["error_cm_predicted_minus_actual"])
            for row in historical_forecasts
            if row["reach_id"] == reach_id
            and row["method"] == "trend"
            and int(row["horizon_days"]) == horizon
            and date.fromisoformat(row["target_date"]) < cut
        ]
        if len(prior_errors) >= MIN_ROLLING_ERRORS:
            margin = max(0.0, quantiles(prior_errors, n=10, method="inclusive")[8])
            source = "rolling_q90_prior_matured_errors"
        else:
            margin = UNCALIBRATED_MARGIN_CM
            source = "scenario_fallback_10cm_insufficient_history"
        margins[horizon] = {
            "uncertainty_margin_cm": margin,
            "margin_source": source,
            "margin_sample_count": len(prior_errors),
        }
    return points, margins


def _route_id(mode: str, site_id: str, day_index: int, boat: str | None = None) -> str:
    suffix = f"-{boat}" if boat else ""
    return f"{mode}-{site_id}-d{day_index}{suffix}"


def build_problem(
    episode: dict,
    profile: dict,
    *,
    forecasts: dict,
    margins: dict,
    forecast_method: str | None,
    fixed_reference: bool = False,
    actual_depths: dict[date, float] | None = None,
) -> tuple[Problem, dict[str, dict]]:
    sites = tuple(
        Site(
            id=row["id"], stock=row["stock"], demand=row["demand"], capacity=80,
            observed_at=0, priority=row["priority"], due_day=row["due_day"],
        )
        for row in SITES
    )
    lot = Lot("shared-cargo", "origin", TOTAL_SUPPLY_T, release=0)
    legs, routes, route_meta = [], [], {}
    reference = {SCENARIO_ID: {
        _route_id("river", "receiver-critical", 1, "a"): 40,
        _route_id("river", "receiver-standard", 2, "a"): 30,
        _route_id("river", "receiver-low", 3, "a"): 25,
    }}

    for day_index, departure in enumerate(episode["departures"], start=1):
        forecast_depth = None
        margin = 0.0
        known_through = None
        margin_source = "not_applicable"
        margin_sample_count = 0
        if actual_depths is not None:
            planning_depth = actual_depths[departure]
            capacity = demo_max_load(planning_depth) or 0
            allowed_depth_cm = int(planning_depth - DEMO_CLEARANCE_CM)
        elif fixed_reference:
            capacity = DEMO_QMAX
            allowed_depth_cm = int(DEMO_DMAX + DEMO_CLEARANCE_CM)
        else:
            if forecast_method is None:
                raise ValueError("forecast method is required unless using the fixed plan")
            point = forecasts[forecast_method, day_index]
            forecast_depth = point["depth_cm"]
            known_through = point["known_through"]
            if margins.get(day_index) and margins[day_index].get("uncertainty_margin_cm") is not None:
                margin = margins[day_index]["uncertainty_margin_cm"]
                margin_source = margins[day_index]["margin_source"]
                margin_sample_count = margins[day_index]["margin_sample_count"]
            planning_depth = conservative_forecast_depth(forecast_depth, margin)
            capacity = demo_max_load(planning_depth) or 0
            allowed_depth_cm = max(0, int(planning_depth - DEMO_CLEARANCE_CM))

        for site in sites:
            for boat in ("a", "b"):
                leg_key = _route_id("river-leg", site.id, day_index, boat)
                route_key = _route_id("river", site.id, day_index, boat)
                legs.append(Leg(
                    id=leg_key, origin="origin", target=site.id,
                    depart=tick(day_index), arrive=tick(day_index) + 1,
                    capacity=capacity, cost=RIVER_RATE_RUB_T, resource="river-daily",
                    vehicle=f"barge-{boat}-day-{day_index}", mode="river",
                    draft_cm=int(DEMO_D0), allowed_cm=max(0, allowed_depth_cm),
                ))
                routes.append(Route(route_key, lot.id, (leg_key,), 0))
                route_meta[route_key] = {
                    "departure_date": departure, "site_id": site.id, "mode": "river",
                    "boat": boat, "forecast_depth_cm": forecast_depth, "known_through": known_through,
                    "uncertainty_margin_cm": margin, "margin_source": margin_source,
                    "margin_sample_count": margin_sample_count,
                    "planning_lower_depth_cm": (
                        None if forecast_depth is None else max(0.0, forecast_depth - margin)
                    ),
                    "horizon_days": day_index,
                }

            leg_key = _route_id("road-leg", site.id, day_index)
            route_key = _route_id("road", site.id, day_index)
            legs.append(Leg(
                id=leg_key, origin="origin", target=site.id,
                depart=tick(day_index), arrive=tick(day_index) + 1,
                capacity=profile["road_t_per_day"], cost=ROAD_RATE_RUB_T,
                resource="road-daily", vehicle=f"truck-slot-day-{day_index}", mode="road",
            ))
            routes.append(Route(route_key, lot.id, (leg_key,), 0))
            route_meta[route_key] = {
                "departure_date": departure, "site_id": site.id, "mode": "road",
                "boat": None, "forecast_depth_cm": forecast_depth, "known_through": known_through,
                "uncertainty_margin_cm": margin, "margin_source": margin_source,
                "margin_sample_count": margin_sample_count,
                "planning_lower_depth_cm": (
                    None if forecast_depth is None else max(0.0, forecast_depth - margin)
                ),
                "horizon_days": day_index,
            }

    problem = Problem(
        version=f"season-{episode['episode_id']}-{profile['name']}",
        days=3, sites=sites, lots=(lot,), legs=tuple(legs), routes=tuple(routes),
        scenarios=(Scenario(SCENARIO_ID, 1.0, "single_synthetic_scenario"),),
        budget=profile["budget_rub"],
        resources={
            "river-daily": profile["river_t_per_day"],
            "road-daily": profile["road_t_per_day"],
        },
        reference=reference, operational_policy="criticality_v1", provenance="SYNTHETIC",
    )
    return problem, route_meta


def plan_for(strategy: str, problem: Problem) -> tuple[dict, str]:
    planner = next(row[2] for row in STRATEGIES if row[0] == strategy)
    if planner == "fixed_reference":
        return {SCENARIO_ID: dict(problem.reference[SCENARIO_ID])}, planner
    if planner == "heuristic":
        plan = heuristic(problem, mode="strong")
        if plan is None:
            raise RuntimeError(f"strong heuristic returned no plan for {problem.version}")
        return plan, planner
    result = solve(problem, time_limit=10)
    if result.plan is None or result.status not in {"optimal", "feasible", "precision_limited"}:
        raise RuntimeError(f"MILP failed for {problem.version}: {result.status}")
    return result.plan, result.status


def independent_execution(
    problem: Problem,
    plan: dict,
    route_meta: dict[str, dict],
    episode: dict,
    profile_name: str,
    strategy: str,
    actual_rows: dict,
    actual_depths: dict[date, float],
    depth_csv_sha256: str,
) -> tuple[dict, list[dict]]:
    accepted = {SCENARIO_ID: {}}
    trip_rows = []
    for route_key, amount in plan.get(SCENARIO_ID, {}).items():
        if amount <= 0:
            continue
        metadata = route_meta[route_key]
        departure = metadata["departure_date"]
        actual = actual_rows[episode["reach_id"], departure]
        actual_depth = actual_depths[departure]
        passed = True
        depth_check = "not_applicable"
        reason = "independent simulator passed"
        if metadata["mode"] == "river":
            draft_cm = DEMO_D0 + amount * ((DEMO_DMAX - DEMO_D0) / DEMO_QMAX)
            depth_passed = actual_depth - DEMO_CLEARANCE_CM >= draft_cm
            depth_check = "passed" if depth_passed else "rejected"
            if not depth_passed:
                passed = False
                reason = "actual departure depth minus synthetic 10cm UKC is below modeled draft"
        if passed:
            try:
                evaluate(problem, {SCENARIO_ID: {route_key: amount}})
            except InfeasiblePlan as error:
                passed = False
                reason = str(error)
        if passed:
            accepted[SCENARIO_ID][route_key] = amount
        trip_rows.append({
            "episode_id": episode["episode_id"], "reach_id": episode["reach_id"],
            "reach": episode["reach"], "decision_date": episode["decision_date"].isoformat(),
            "departure_date": departure.isoformat(), "horizon_days": metadata["horizon_days"],
            "profile": profile_name, "strategy": strategy,
            "route_id": route_key, "site_id": metadata["site_id"], "mode": metadata["mode"],
            "boat_slot": metadata["boat"] or "", "planned_t": amount,
            "accepted_t": amount if passed else 0,
            "forecast_depth_cm": metadata["forecast_depth_cm"],
            "known_through": (
                None if metadata["known_through"] is None
                else metadata["known_through"].isoformat()
            ),
            "uncertainty_margin_cm": metadata["uncertainty_margin_cm"],
            "margin_source": metadata["margin_source"],
            "margin_sample_count": metadata["margin_sample_count"],
            "planning_lower_depth_cm": metadata["planning_lower_depth_cm"],
            "actual_depth_cm": actual_depth if metadata["mode"] == "river" else None,
            "actual_depth_relation": actual["depth_relation"] if metadata["mode"] == "river" else "",
            "actual_depth_source_pdf_url": actual["source_pdf_url"] if metadata["mode"] == "river" else "",
            "actual_depth_source_pdf_sha256": actual["source_pdf_sha256"] if metadata["mode"] == "river" else "",
            "departure_depth_check": depth_check, "simulator_check": "passed" if passed else "rejected",
            "reason": reason, "transit_wide_safety": "not_assessed",
            "provenance": "MODEL + SYNTHETIC_OPERATIONS; FACTUAL_RECH22_DEPARTURE_DEPTH",
            "depth_csv_sha256": depth_csv_sha256,
        })

    actual_evaluation = evaluate(problem, accepted)
    branch = actual_evaluation.branches[SCENARIO_ID]
    summary = {
        "delivered_t": sum(site.delivered for site in branch.sites.values()),
        "shortage_t": sum(site.shortage for site in branch.sites.values()),
        "ending_stock_t": sum(site.stock[-1] for site in branch.sites.values()),
        "initial_stock_t": sum(site["stock"] for site in SITES),
        "cost_rub": branch.cost, "cost_by_mode": branch.cost_by_mode,
        "river_t": sum(row["accepted_t"] for row in trip_rows if row["mode"] == "river"),
        "road_t": sum(row["accepted_t"] for row in trip_rows if row["mode"] == "road"),
        "planned_trip_count": len(trip_rows),
        "accepted_trip_count": sum(row["simulator_check"] == "passed" for row in trip_rows),
        "inadmissible_trip_count": sum(row["simulator_check"] != "passed" for row in trip_rows),
        "site_shortages": {site_id: result.shortage for site_id, result in branch.sites.items()},
    }
    return summary, trip_rows


def available_mode_capacity(actual_depths: dict[date, float], episode: dict, profile: dict) -> tuple[int, int]:
    river = sum(
        min(2 * (demo_max_load(actual_depths[day]) or 0), profile["river_t_per_day"])
        for day in episode["departures"]
    )
    return river, len(episode["departures"]) * profile["road_t_per_day"]


def run_episode(
    episode: dict,
    profile_name: str,
    profile: dict,
    strategy: str,
    series: dict,
    historical_forecasts: list[dict],
    actual_rows: dict,
    depth_csv_sha256: str,
) -> tuple[dict, list[dict]]:
    profile = {**profile, "name": profile_name}
    points, robust_margins = forecast_episode(
        series, historical_forecasts, episode["reach_id"], episode["decision_date"],
    )
    method = next(row[1] for row in STRATEGIES if row[0] == strategy)
    robust = strategy == "trend_robust_milp"
    selected_forecasts = {
        (method, horizon): points[method, horizon]
        for horizon in HORIZONS if method is not None
    }
    selected_margins = robust_margins if robust else {}
    planning_problem, planning_meta = build_problem(
        episode, profile, forecasts=selected_forecasts, margins=selected_margins,
        forecast_method=method,
        fixed_reference=strategy == "unchanged",
    )
    plan, solver_status = plan_for(strategy, planning_problem)
    evaluate(planning_problem, plan)

    actual_depths = {
        day: series[episode["reach_id"]][day]["depth_cm"] for day in episode["departures"]
    }
    actual_problem, _ = build_problem(
        episode, profile, forecasts={}, margins={}, forecast_method=None,
        actual_depths=actual_depths,
    )
    result, trips = independent_execution(
        actual_problem, plan, planning_meta, episode, profile_name, strategy,
        actual_rows, actual_depths, depth_csv_sha256,
    )
    river_capacity, road_capacity = available_mode_capacity(actual_depths, episode, profile)
    planned_cost = sum(
        amount * next(
            leg.cost for leg in planning_problem.legs
            if leg.id == next(route for route in planning_problem.routes if route.id == route_id).legs[0]
        )
        for route_id, amount in plan.get(SCENARIO_ID, {}).items()
    )
    if planned_cost > profile["budget_rub"] or result["cost_rub"] > profile["budget_rub"]:
        raise AssertionError(f"budget exceeded in {episode['episode_id']} / {strategy}")
    if result["delivered_t"] + result["shortage_t"] - result["ending_stock_t"] != (
        TOTAL_DEMAND_T - result["initial_stock_t"]
    ):
        raise AssertionError(f"inventory balance failed in {episode['episode_id']} / {strategy}")
    if any(row["simulator_check"] != "passed" and row["accepted_t"] for row in trips):
        raise AssertionError("independent simulator accepted an inadmissible trip")
    if any(
        row["known_through"] and row["known_through"] > episode["decision_date"].isoformat()
        for row in trips
    ):
        raise AssertionError("future bulletin leaked into plan")

    result.update({
        "record_type": "episode_summary", "episode_id": episode["episode_id"],
        "reach_id": episode["reach_id"], "reach": episode["reach"],
        "decision_date": episode["decision_date"].isoformat(),
        "departure_dates": "|".join(day.isoformat() for day in episode["departures"]),
        "profile": profile_name, "strategy": strategy,
        "forecast_method": method or "none", "planner": next(row[2] for row in STRATEGIES if row[0] == strategy),
        "solver_status": solver_status, "n_episodes": 1,
        "nominal_plan_cost_rub": planned_cost,
        "cost_per_delivered_t_rub": result["cost_rub"] / result["delivered_t"] if result["delivered_t"] else None,
        "river_capacity_t": river_capacity, "road_capacity_t": road_capacity,
        "river_utilization_pct": 100 * result["river_t"] / river_capacity if river_capacity else 0.0,
        "road_utilization_pct": 100 * result["road_t"] / road_capacity if road_capacity else 0.0,
        "additional_planned_trips_vs_reference": result["planned_trip_count"] - BASE_TRIPS,
        "additional_accepted_trips_vs_reference": result["accepted_trip_count"] - BASE_TRIPS,
        "budget_rub": profile["budget_rub"],
        "budget_respected": True,
        "site_shortages": "|".join(f"{key}:{value}" for key, value in sorted(result["site_shortages"].items())),
        "depth_csv_sha256": depth_csv_sha256,
    })
    for row in trips:
        row["profile"] = profile_name
        row["depth_csv_sha256"] = depth_csv_sha256
    return result, trips


def _write_csv(path: Path, fields: tuple[str, ...], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def _aggregate(rows: list[dict]) -> dict:
    totals = {
        key: sum(row[key] for row in rows)
        for key in (
            "delivered_t", "shortage_t", "ending_stock_t", "cost_rub",
            "nominal_plan_cost_rub", "river_t", "road_t",
            "river_capacity_t", "road_capacity_t", "planned_trip_count",
            "accepted_trip_count", "inadmissible_trip_count",
            "additional_planned_trips_vs_reference", "additional_accepted_trips_vs_reference",
        )
    }
    totals.update({
        "episodes": len(rows),
        "cost_per_delivered_t_rub": totals["cost_rub"] / totals["delivered_t"] if totals["delivered_t"] else None,
        "river_utilization_pct": 100 * totals["river_t"] / totals["river_capacity_t"] if totals["river_capacity_t"] else 0.0,
        "road_utilization_pct": 100 * totals["road_t"] / totals["road_capacity_t"] if totals["road_capacity_t"] else 0.0,
    })
    return totals


def _strategy_tables(summaries: list[dict]) -> tuple[dict, dict]:
    aggregate_rows = defaultdict(list)
    episode_rows = defaultdict(dict)
    for row in summaries:
        aggregate_rows[row["profile"], row["strategy"]].append(row)
        episode_rows[row["profile"], row["strategy"]][row["episode_id"]] = row
    return aggregate_rows, episode_rows


def write_report(
    path: Path,
    episodes: list[dict],
    summaries: list[dict],
    trips: list[dict],
    depth_csv_sha256: str,
) -> None:
    aggregate_rows, episode_rows = _strategy_tables(summaries)
    lines = [
        "# Сезонное сравнение стратегий перевозок на глубинах РЕЧ-22",
        "",
        "## Границы и воспроизводимость",
        "",
        "Использованы фактические точные промеры РЕЧ-22 (строки `=`) по шести плечам. Для каждого окна есть три последовательных фактических дня D+1…D+3; окна внутри одного плеча не перекрываются. Прогнозные решения используют только точные бюллетени, опубликованные не позже D; фактические глубины D+1…D+3 доступны только независимому этапу проверки.",
        "",
        f"- Окна: **{len(episodes)}**, распределение по плечам: " +
        ", ".join(f"{key} — {value}" for key, value in sorted(Counter(row['reach_id'] for row in episodes).items())) + ".",
        f"- Даты cut: {min(row['decision_date'] for row in episodes)}–{max(row['decision_date'] for row in episodes)}.",
        f"- SHA-256 исходного CSV: `{depth_csv_sha256}`.",
        "- Выборка — одна сезонная pseudo-walk-forward ретроспектива, не независимая эксплуатационная валидация.",
        "- Пользовательский помесячный CSV со статусами/ледовыми категориями не использовался.",
        "",
        "Все грузы, спрос, получатели, запасы, приоритеты, флот, альтернативы, тарифы, лимиты и бюджет синтетические и одинаковы для всех стратегий внутри каждого окна. Реальными являются только опубликованные точные глубины РЕЧ-22. Плечи тестируются независимо; состояние сценария сбрасывается в каждом окне, поэтому агрегаты — сумма независимых повторов, не единый накопительный сезонный план.",
        "",
        "| Профиль ресурсов | Речной лимит, т/день | Авто, т/день | Бюджет на окно, ₽ |",
        "|---|---:|---:|---:|",
    ]
    for name, profile in RESOURCE_PROFILES.items():
        lines.append(f"| {name} | {profile['river_t_per_day']} | {profile['road_t_per_day']} | {profile['budget_rub']:,} |")
    lines += [
        "",
        "Синтетический спрос — 120 т у трёх конкурирующих получателей; стартовый запас — 25 т, партия — 95 т. Два речных слот-судна делят коридорный лимит 55 т/день; одна автомобильная слот-вместимость конкурирует за общий дневной лимит 10/20 т. Фиксированные тарифы: река 2 000 ₽/т, авто 3 000 ₽/т. Физический UKC 10 см — синтетическое допущение; калибровочная uncertainty margin применяется отдельно.",
        "",
        "Стратегии: неизменённый план 40/30/25 т рекой в D+1/D+2/D+3; Persistence + сильная эвристика; Trend + сильная эвристика; Persistence + MILP; Trend + MILP; Trend + robust MILP. Robust применяет rolling q90 положительного запаздывания тренда по уже созревшим точным ошибкам (цель строго раньше cut); при менее чем 10 ошибках — заранее заданный сценарный fallback 10 см. Это не гарантия покрытия.",
        "",
        "## Итог по всем независимым окнам",
        "",
        "| Профиль | Стратегия | Окон | Доставлено, т | Дефицит, т | Модельные расходы, ₽ | ₽/доставленную т | Река т / загрузка | Авто т / загрузка | Доп. запланировано / принято рейсов | Недопустимых рейсов |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for profile_name in RESOURCE_PROFILES:
        for strategy, _, _ in STRATEGIES:
            stats = _aggregate(aggregate_rows[profile_name, strategy])
            lines.append(
                f"| {profile_name} | {strategy} | {stats['episodes']} | {stats['delivered_t']} | "
                f"{stats['shortage_t']} | {stats['cost_rub']:,} | "
                f"{stats['cost_per_delivered_t_rub']:.1f} | "
                f"{stats['river_t']} / {stats['river_utilization_pct']:.1f}% | "
                f"{stats['road_t']} / {stats['road_utilization_pct']:.1f}% | "
                f"{stats['additional_planned_trips_vs_reference']:+} / "
                f"{stats['additional_accepted_trips_vs_reference']:+} | "
                f"{stats['inadmissible_trip_count']} |"
            )
    lines += [
        "",
        "Суммы относятся к независимым повторам одинакового синтетического кейса на разных окнах. Расходы — модельные по синтетическим тарифам, не счета перевозчика. Загрузка — принятые тонны / суммарная доступная тоннажная квота в эпизодах, не загрузка реального ЛОРП-флота.",
        "",
        "## Где MILP отличается от сильной эвристики",
        "",
        "| Прогноз | Профиль | Δ доставка MILP−эвристика, т | Δ дефицит, т | Δ расходов, ₽ | MILP больше доставки / одинаково / меньше, окон | Полностью одинаковые KPI, окон |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for profile_name in RESOURCE_PROFILES:
        for prefix, heuristic_key, milp_key in (
            ("Persistence", "persistence_strong", "persistence_milp"),
            ("Trend", "trend_strong", "trend_milp"),
        ):
            hrows = episode_rows[profile_name, heuristic_key]
            mrows = episode_rows[profile_name, milp_key]
            common = sorted(hrows.keys() & mrows.keys())
            greater = sum(mrows[key]["delivered_t"] > hrows[key]["delivered_t"] for key in common)
            same = sum(mrows[key]["delivered_t"] == hrows[key]["delivered_t"] for key in common)
            lower = sum(mrows[key]["delivered_t"] < hrows[key]["delivered_t"] for key in common)
            identical = sum(all(
                mrows[key][field] == hrows[key][field]
                for field in ("delivered_t", "shortage_t", "cost_rub", "inadmissible_trip_count")
            ) for key in common)
            htotal, mtotal = _aggregate(list(hrows.values())), _aggregate(list(mrows.values()))
            lines.append(
                f"| {prefix} | {profile_name} | {mtotal['delivered_t']-htotal['delivered_t']:+} | "
                f"{mtotal['shortage_t']-htotal['shortage_t']:+} | "
                f"{mtotal['cost_rub']-htotal['cost_rub']:+,} | "
                f"{greater} / {same} / {lower} | {identical} |"
            )
    lines += [
        "",
        "Сравнение прогнозов отдельно: в каждой паре strong heuristic и MILP получают один и тот же прогноз, календарное окно и синтетические ограничения. Сравнение оптимизатора отдельно: Persistence↔Trend внутри одного planner показывает влияние точки прогноза при неизменном алгоритме распределения. Если дельта отрицательна, MILP не превосходит эвристику по этому показателю; отчёт не предполагает обязательную победу MILP.",
        "",
        "## Проверка рейсов и ограничения интерпретации",
        "",
        f"Независимо проверено положительных назначений: **{len(trips)}**; отклонено по ограничениям/физической проверке: **{sum(row['simulator_check'] != 'passed' for row in trips)}**. Для каждого речного назначения используется фактическая глубина соответствующего плеча на дату отправления и правило `глубина − 10 см < осадка` → рейс не принимается. Принятые рейсы дополнительно проходят независимое исполнение расписания/ресурсов в симуляторе.",
        "",
        "Эта проверка подтверждает только depth gate на дату отправления и допустимость назначения в синтетическом расписании. Не моделируются полный профиль глубин на транзите, фактическое время в пути, скорость изменения перекатов, промерный интервал, реальные осадки судов и реальные слоты/тарифы; безопасность транзита целиком — **нет данных**. Часы простоя/ожидания не рассчитывались, поскольку операционных временных журналов нет.",
        "",
        "Планировочная uncertainty margin — отдельный сценарный/статистический запас; она не подменяет UKC. Проверка не доказывает применение модели на реальных рейсах или экономию ЛОРП.",
        "",
        "Построчная трассировка forecast, фактической глубины, исходного PDF, решения и результата симулятора: [season_strategy_trips.csv](./season_strategy_trips.csv). Сводные окна и KPI: [season_strategy_comparison.csv](./season_strategy_comparison.csv).",
        "",
        "## Воспроизведение",
        "",
        "```bash",
        ".venv/bin/python -m research.extended_depth_backtest",
        ".venv/bin/python -m research.extended_season_strategy_comparison",
        "```",
        "",
        "Скрипт: [extended_season_strategy_comparison.py](../extended_season_strategy_comparison.py).",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--depth-csv", type=Path, default=DEFAULT_DEPTHS)
    parser.add_argument("--out-dir", type=Path, default=OUTPUT_DIR)
    args = parser.parse_args()
    series, source_rows, depth_csv_sha256 = load_source_rows(args.depth_csv)
    episodes = select_episodes(series)
    if not episodes:
        raise ValueError("no non-overlapping episodes with three exact future depths")
    historical_forecasts, _, _ = evaluate_forecasts(series)

    summaries, trips = [], []
    for episode in episodes:
        for profile_name, profile in RESOURCE_PROFILES.items():
            for strategy, _, _ in STRATEGIES:
                summary, trip_rows = run_episode(
                    episode, profile_name, profile, strategy, series,
                    historical_forecasts, source_rows, depth_csv_sha256,
                )
                summaries.append(summary)
                trips.extend(trip_rows)
    expected_rows = len(episodes) * len(RESOURCE_PROFILES) * len(STRATEGIES)
    if len(summaries) != expected_rows:
        raise AssertionError("not all strategies ran on the same episode/profile set")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    summary_path = args.out_dir / "season_strategy_comparison.csv"
    trip_path = args.out_dir / "season_strategy_trips.csv"
    report_path = args.out_dir / "season_strategy_comparison.md"
    _write_csv(summary_path, SUMMARY_FIELDS, summaries)
    _write_csv(trip_path, TRIP_FIELDS, trips)
    write_report(report_path, episodes, summaries, trips, depth_csv_sha256)
    print(f"episodes={len(episodes)} strategies={len(summaries)} checked_routes={len(trips)}")
    print(f"wrote {report_path}")
    print(f"wrote {summary_path}")
    print(f"wrote {trip_path}")


if __name__ == "__main__":
    main()
