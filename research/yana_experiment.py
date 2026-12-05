"""Publish stage-3 evidence from fresh deterministic runs, without a server."""

from dataclasses import replace
from pathlib import Path
from statistics import median
from time import perf_counter

from zavoz.corridor import load
from zavoz.domain import InfeasiblePlan, InvalidInput, indexed, tick
from zavoz.optimization import solve
from zavoz.pilot import bounded_comparison, build_problem, dumps, run
from zavoz.planning import Settlement, checkpoint
from zavoz.simulation import evaluate


def rolling(data):
    base, _ = build_problem(data, "early")
    full = solve(base)
    route = next(r for r in base.routes if r.legs == ("early-lower", "early-upper"))
    quantity = full.plan["closed"][route.id]
    # Isolate the booked sublot from the other tonnes of the original split.
    lot = replace(base.lots[0], quantity=quantity, destination="ust-kuiga")
    sites = tuple(replace(s, mandatory=quantity, commitment=quantity)
                  if s.id == "ust-kuiga" else replace(s, commitment=0) for s in base.sites)
    initial = replace(base, lots=(lot,), sites=sites, routes=(route,), reference={},
                      locks={route.id: quantity})
    transferred = replace(lot, node="severny", release=tick(5),
                          performed=lot.performed+("early-lower",),
                          sunk=lot.sunk+quantity*indexed(base.legs)["early-lower"].cost)
    next_route = replace(route, legs=("early-upper",))
    accounts = {"severny": 0, "ust-kuiga": quantity}
    at_handoff = checkpoint(
        initial, version="yana-rolling:handoff", as_of=tick(5),
        stocks={"severny": 5, "ust-kuiga": 11},
        lots=(transferred,), locks={route.id: quantity}, scenarios=base.scenarios,
        reveal=tick(5), remaining_mandatory=accounts, remaining_commitment=accounts,
        routes=(next_route,), observed_scenario="closed")
    continuation = solve(at_handoff)
    assert continuation.plan["closed"][route.id] == quantity
    delivered = checkpoint(
        at_handoff, version="yana-rolling:receipt", as_of=tick(6),
        stocks={"severny": 1, "ust-kuiga": 6+quantity},
        lots=(), locks={}, scenarios=base.scenarios, reveal=tick(6),
        remaining_mandatory={"severny": 0, "ust-kuiga": 0},
        remaining_commitment={"severny": 0, "ust-kuiga": 0}, routes=(),
        settled=(Settlement(lot.id, quantity, "demo-receipt-at-upper-point", "ust-kuiga"),),
        observed_scenario="closed")
    final = solve(delivered)
    return {"provenance": "SYNTHETIC sublot replay", "tonnes": quantity,
            "initial_performed": lot.performed, "handoff_performed": transferred.performed,
            "locked_onward_plan": continuation.plan, "settlements": delivered.reconciled,
            "receipt_snapshot_status": final.status, "previous_version": delivered.previous_version}


def main():
    root = Path("data/yana")
    data = load(root)
    suite_start = perf_counter()
    rows = {}
    sample = {}
    for case in (c["id"] for c in data.scenarios["cases"]):
        try:
            result = run(root, case)
        except InvalidInput as exc:
            rows[case] = {"status": "rejected", "reason": str(exc)}
            continue
        rows[case] = {
            "status": result["solution"]["status"], "verified": result["validation"],
            "slot_exclusions": result["corridor"]["excluded_slots"],
            "candidate_count": result["corridor"]["candidate_count"],
            "window": result["decision_window"], "changes": result["changes"],
            "timing_seconds": result["timing_seconds"],
            "policies": {name: {k: values[k] for k in ("shortage", "cost", "probability", "worst")}
                         for name, values in result["comparisons"].items()},
        }
        if case == "early":
            sample = result
    benchmark = {}
    for case in ("early", "probabilistic"):
        problem, _ = build_problem(data, case)
        for budget in (.005, .03):
            measurements = [bounded_comparison(problem, budget) for _ in range(20)]
            benchmark[f"{case}:{budget}"] = {
                policy: {
                    "p50_s": median(x[policy]["elapsed_s"] for x in measurements),
                    "p95_s": sorted(x[policy]["elapsed_s"] for x in measurements)[18],
                    "score_examples": sorted({str(x[policy]["score"]) for x in measurements}),
                    "success_count": sum(x[policy]["score"] is not None for x in measurements),
                    "on_time_verified_count": sum(x[policy]["score_by_deadline"] is not None
                                                   for x in measurements),
                    "on_time_scores": sorted({str(x[policy]["score_by_deadline"])
                        for x in measurements if x[policy]["score_by_deadline"] is not None}),
                    "statuses": sorted({x[policy]["status"] for x in measurements}),
                    "max_overrun_s": max(x[policy]["cooperative_overrun_s"] for x in measurements),
                }
                for policy in ("strong", "milp", "hybrid")
            }
    forecast, _ = build_problem(data, "early")
    realized, _ = build_problem(data, "forecast_error")
    frozen = next(iter(solve(forecast).plan.values()))
    try:
        stress = {"shortage_t": evaluate(realized, {"cold_closed": frozen}).shortage}
    except InfeasiblePlan as exc:
        stress = {"frozen_status": "infeasible", "reason": str(exc)}
    scenarios, _ = build_problem(data, "probabilistic")
    initial_plan = solve(scenarios).plan
    sensitivity = {}
    for idx, weights in enumerate(((.85, .10, .05), (.7, .2, .1), (.45, .25, .30))):
        case = replace(scenarios, scenarios=tuple(replace(s, probability=weight)
                                                  for s, weight in zip(scenarios.scenarios, weights)))
        value = evaluate(case, initial_plan)
        sensitivity[str(idx)] = {"weights": weights, "shortage_t": value.shortage,
                                  "probability_deficit": value.probability, "cost_rub": value.cost}
    result = {"schema": "zavoz.yana-experiment.v1", "source_digest": data.digest,
              "cases": rows, "budget_trials_per_case": 20, "shared_budget": benchmark,
              "frozen_forecast_stress": stress, "frozen_probability_sensitivity": sensitivity,
              "rolling": rolling(data), "whole_experiment_s": perf_counter()-suite_start}
    out = Path("research/results_stage3")
    out.mkdir(parents=True, exist_ok=True)
    (out/"evidence.json").write_text(dumps(result)+"\n")
    (out/"early-report.json").write_text(dumps(sample)+"\n")
    print(json_summary(result))


def json_summary(result):
    return dumps({"case_count": len(result["cases"]),
                  "early": result["cases"]["early"]["policies"]["milp"],
                  "late": result["cases"]["late"]["policies"]["milp"],
                  "rolling": result["rolling"],
                  "whole_experiment_s": result["whole_experiment_s"]})


if __name__ == "__main__":
    main()
