"""Re-run common-information planning cases around the September 2026 Yana event."""

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from time import perf_counter

from research.forecast_stage5 import RESULTS, ROOT, write
from research.yana_retro2026 import (
    END, RESTRICTION, RESTRICTION_NOTICE, THRESHOLD_CM, WARNING_DATE, make_report, replay_data,
)
from zavoz.business import calculate_kpis
from zavoz.corridor import load
from zavoz.domain import Condition, InfeasiblePlan, InvalidInput, indexed
from zavoz.forecast_products import ForecastProducts
from zavoz.forecast_stage5 import fingerprint
from zavoz.heuristics import fixed
from zavoz.navigation_forecast import NavigationArchive
from zavoz.pilot import build_problem
from zavoz.planning import compare, decision_window
from zavoz.simulation import evaluate

POLICIES = ("persistence", "selected", "trend_candidate", "external")
CUTS = tuple(WARNING_DATE + timedelta(days=offset) for offset in range(5))
SLOT = "regular-upper"
STATION = "Усть-Куйга"
TARGET = "water_level"
TIME_LIMIT = 2


def classify(bundle, policy, transit_day, threshold=THRESHOLD_CM):
    cut = date.fromisoformat(bundle["as_of"])
    if RESTRICTION <= cut <= END and RESTRICTION <= transit_day <= END:
        return {"state": "confirmed_restriction", "source": RESTRICTION_NOTICE,
                "available_at": RESTRICTION.isoformat(), "affected_slot": SLOT,
                "selected_products": []}
    available = [row for row in bundle["products"] if row["station_id"] == STATION
                 and row["status"] == "available" and row["point"] is not None
                 and row["available_at"] <= cut.isoformat()]
    if policy == "external":
        selected = [row for row in available if row["origin"] == "published_external"
                    and row["valid_from"] <= transit_day.isoformat() <= row["valid_time"]]
    else:
        model = "local_drift" if policy == "trend_candidate" else policy
        selected = [row for row in available if row["target"] == TARGET
                    and (row["selected"] if policy == "selected" else row["model_id"] == model)
                    and cut.isoformat() < row["valid_time"] <= transit_day.isoformat()]
    state = ("predicted_restriction" if any(row["point"] < threshold for row in selected)
             else "no_gauge_alert" if selected else "unknown")
    signals = [row for row in sorted(selected, key=lambda x: x["valid_time"]) if row["point"] < threshold]
    point_alert = next((row for row in signals if row["target"] == TARGET), None)
    window_alert = next((row for row in signals if row["target"] != TARGET), None)
    return {
        "state": state, "available_at": min((item["available_at"] for item in signals),
                                            default=cut.isoformat()),
        "threshold_cm": threshold, "affected_slot": SLOT,
        "earliest_signal_valid_time": point_alert["valid_time"] if point_alert else None,
        "external_signal_window": [window_alert["valid_from"], window_alert["valid_time"]]
        if window_alert else None,
        "selected_products": selected,
        "basis": "gauge threshold triggers a synthetic stress scenario only",
    }


def create_case(dataset, bundle, policy, *, threshold=THRESHOLD_CM, booked=None,
                reserve_capacity=None, reserve_price_percent=100):
    cut = date.fromisoformat(bundle["as_of"])
    if cut not in CUTS or policy not in POLICIES:
        raise InvalidInput("unsupported replay cut or forecast policy")
    known_closure = cut >= RESTRICTION
    fixture, mode = replay_data(dataset, fingerprint(bundle), before_action=not known_closure,
                                receipt_delay_days=0 if known_closure else (cut - WARNING_DATE).days)
    if reserve_capacity is not None or reserve_price_percent != 100:
        fixture = replace(fixture, slots=tuple(
            replace(slot, capacity=min(slot.capacity, reserve_capacity)
                    if reserve_capacity is not None else slot.capacity,
                    unit_cost=slot.unit_cost * reserve_price_percent // 100)
            if slot.id.startswith("early-") else slot for slot in fixture.slots
        ))
    upper = indexed(fixture.slots)[SLOT]
    transit_day = fixture.anchor.date() + timedelta(days=upper.depart // 3)
    signal = classify(bundle, policy, transit_day, threshold)
    status = {"predicted_restriction": "forecast", "confirmed_restriction": "closed",
              "unknown": "unknown", "no_gauge_alert": None}[signal["state"]]
    conditions = {SLOT: {"status": status}} if status else {}
    case = fixture.scenarios["cases"][0]
    branch = case["branches"][0] | {"conditions": conditions,
                                    "version": "stage5-gauge-sensitivity-1"}
    locks = case.get("locks", {}) | (booked or {})
    ordered = case | {"branches": [branch], "locks": locks}
    fixture = replace(fixture, scenarios=fixture.scenarios | {"cases": [ordered]},
                      digest=fingerprint([fixture.digest, policy, signal, locks,
                                          reserve_capacity, reserve_price_percent]))
    problem, context = build_problem(fixture, mode)
    link = {"policy": policy, "cut": cut.isoformat(), "transit_date": transit_day.isoformat(),
            "case_scope": scope(cut, policy), "signal": signal, "operationally_authorized": False,
            "weight_basis": "single conditional stress case, not event probability",
            "booking_cut_as_of": context["as_of"], "frozen_bookings": locks}
    return fixture, problem, context | {"forecast_scenario": link}


def scope(cut, policy):
    return f"stage5-{cut.isoformat()}-{policy.replace('_', '-')}"


def kpis(problem, measured, distances):
    if measured is None:
        return None
    metrics = calculate_kpis(problem, measured, leg_distances_km=distances)["expected"]
    return {name: metrics[name]["value"] for name in (
        "delivered_t", "on_time_t", "shortage_t", "transport_cost_rub",
        "fleet_load_factor", "river_movement_ticks", "loaded_transport_legs",
    )}


def score_execution(problem, plan, outcome, distances):
    if plan is None:
        return None
    branch = problem.active[0]
    physical_conditions = ({SLOT: Condition("closed")}
                           if outcome == "stress" and SLOT in indexed(problem.legs) else {})
    if branch.conditions.get(SLOT) == Condition("closed"):
        physical_conditions = branch.conditions
    actual = replace(problem, scenarios=(replace(branch, conditions=physical_conditions),),
                     reference=plan)
    projected = fixed(actual)
    missed = sum(max(0, q - projected[branch.id].get(route, 0))
                 for route, q in plan[branch.id].items())
    try:
        measured = evaluate(actual, projected, enforce_contract=False)
    except InfeasiblePlan as exc:
        return {"status": "execution_infeasible", "reason": str(exc), "unavailable_t": missed}
    return kpis(actual, measured, distances) | {"unavailable_t": missed}


def compare_case(fixture, problem, context):
    solved, candidates, evaluations = compare(problem, time_limit=TIME_LIMIT)
    distances = {leg: fixture.edges[edge].length_km for leg, edge in context["leg_to_display_edge"].items()}
    output = {}
    for method in ("fixed", "reactive", "strong", "milp"):
        plan = candidates[method]
        checked = evaluate(problem, plan, bind_snapshot=True) if method == "milp" and plan is not None else None
        measured = checked or evaluations.get(method)
        output[method] = {"planned": kpis(problem, measured, distances),
                          "stress": score_execution(problem, plan, "stress", distances),
                          "clear_counterfactual": score_execution(problem, plan, "clear", distances)}
    return {"scenario": context["forecast_scenario"], "solver_status": solved.status,
            "decision_window": decision_window(problem, solved, time_limit=TIME_LIMIT),
            "strategies": output}


def rolling_booking(dataset, products, legacy, policy):
    """Commit bookings before the next cut, while modeled cargo is still at the handoff."""
    bookings = {}
    evidence = []
    for cut in CUTS[:3]:
        bundle = products.report(cut, external=legacy.at(cut)["public_forecast"])
        fixture, problem, context = create_case(dataset, bundle, policy, booked=bookings)
        solved, _, _ = compare(problem, time_limit=TIME_LIMIT)
        if solved.plan is None:
            evidence.append({"cut": cut.isoformat(), "status": solved.status, "bookings": dict(bookings)})
            continue
        orders = solved.plan[problem.active[0].id]
        if not all(orders.get(key, 0) == value for key, value in bookings.items()):
            raise AssertionError("planned changes altered a committed booking")
        commit_before = problem.as_of + 3
        just_committed = {route.id: orders[route.id] for route in problem.routes
                          if route.id not in bookings and route.book < commit_before and orders.get(route.id, 0)}
        bookings.update(just_committed)
        distances = {leg: fixture.edges[edge].length_km for leg, edge in context["leg_to_display_edge"].items()}
        evidence.append({
            "cut": cut.isoformat(), "status": solved.status, "model_tick": problem.as_of,
            "state": context["forecast_scenario"]["signal"]["state"],
            "in_force_on_entry": problem.locks, "committed_for_next_cut": just_committed,
            "hypothetical_stress_execution": score_execution(problem, solved.plan, "stress", distances),
        })
    return evidence


def gauge_warning_counts(cut_runs, series):
    counts = {}
    for policy in ("persistence", "selected", "trend_candidate"):
        cm = {"true_positive": 0, "false_positive": 0, "false_negative": 0, "true_negative": 0}
        for cut, runs in cut_runs.items():
            signal = runs[policy]["scenario"]["signal"]
            rows = signal["selected_products"]
            if not rows:
                continue
            days = [date.fromisoformat(row["valid_time"]) for row in rows]
            if not all(day in series.revisions for day in days):
                continue
            actual = any(series.revisions[day][0].value < THRESHOLD_CM for day in days)
            alert = signal["state"] == "predicted_restriction"
            cm[("true" if actual == alert else "false") + ("_positive" if alert else "_negative")] += 1
        counts[policy] = {"n": sum(cm.values()), **cm}
    return counts


def run(root=ROOT):
    began = perf_counter()
    dataset = load(root)
    products = ForecastProducts(root)
    legacy = NavigationArchive(root)
    runs, sensitivity = {}, {}
    early_bundle = products.report(WARNING_DATE, external=legacy.at(WARNING_DATE)["public_forecast"])
    for cut in CUTS:
        bundle = products.report(cut, external=legacy.at(cut)["public_forecast"])
        runs[cut.isoformat()] = {policy: compare_case(*create_case(dataset, bundle, policy))
                                 for policy in POLICIES}
        if cut == WARNING_DATE:
            sensitivity = {str(threshold): compare_case(*create_case(
                dataset, bundle, "trend_candidate", threshold=threshold))
                for threshold in (430, 450, 470)}
    tradeoffs = {name: compare_case(*create_case(
        dataset, early_bundle, "trend_candidate", **settings))
        for name, settings in (
            ("early_reserve_6t", {"reserve_capacity": 6}),
            ("early_reserve_zero", {"reserve_capacity": 0}),
            ("early_reserve_tariff_plus_25_percent", {"reserve_price_percent": 125}),
        )}
    historical = make_report(root)
    return {
        "schema": "zavoz.stage5-forecast-replay.v1", "model_artifact": products.artifact_sha256,
        "input_dataset_sha256": dataset.digest,
        "public_facts": historical["public_facts"], "replays": runs,
        "sensitivity_threshold_cm": sensitivity,
        "reserve_and_tariff_sensitivity": tradeoffs,
        "rolling_bookings": {policy: rolling_booking(dataset, products, legacy, policy) for policy in POLICIES},
        "gauge_warning_counts": gauge_warning_counts(runs, products.series[STATION]),
        "scoring": ("same synthetic clear/stress outcomes at each cut; additional rolling freeze before first "
                    "modeled movement; gauge warning counts are overlapping dates for one episode"),
        "authorizes_navigation": False, "elapsed_s": perf_counter() - began,
    }


if __name__ == "__main__":
    report = run()
    write(Path(RESULTS) / "forecast-replay.json", report)
    print(f"Replay: {len(report['replays'])} cuts × {len(POLICIES)} policies")
