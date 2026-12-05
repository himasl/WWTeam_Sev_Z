"""Reproduce budget experiments from the same fixtures exposed by the REST service."""

import argparse
from dataclasses import asdict, replace
import csv
import json
from pathlib import Path

from zavoz.criticality import policy_score
from zavoz.corridor import load
from zavoz.domain import InfeasiblePlan
from zavoz.optimization import baseline_limits, checked_candidate, solve
from zavoz.pilot import build_problem
from zavoz.planning import compare
from zavoz.service.profiles import compile_cases, load_profile
from zavoz.stage7_cases import build_priority_case, dated_assessment, fixture, verified_budget

ROOT = Path(__file__).resolve().parents[1]


def experiment():
    rows = []
    profiles = {}
    for organization in ("lorp", "demo_river_b"):
        profile = load_profile(ROOT / "data", organization)
        spec = fixture(organization, profile.corridor_id)
        if profile.legacy_yana:
            base, context = build_problem(load(profile.root), "early")
        else:
            _, cases = compile_cases(profile)
            base, context = cases["early"]
        grid = []
        previous = None
        for budget in spec["budget_rub"]:
            problem = build_priority_case(base, spec, budget)
            result, candidates, _ = compare(problem, time_limit=4)
            outcomes = {}
            limits = baseline_limits(problem)
            for name, plan in candidates.items():
                if plan is None:
                    outcomes[name] = {"status":"unavailable"}
                    continue
                try:
                    measured = checked_candidate(problem, plan, limits, None, bind_snapshot=True)
                except InfeasiblePlan as error:
                    outcomes[name] = {"status":"rejected","reason":str(error)}
                    continue
                outcomes[name] = {
                    "status":"verified", "plan":plan, "objective_vector":policy_score(problem, measured),
                    "branches":verified_budget(problem, asdict(measured)),
                    "expected_cost_rub":measured.cost, "expected_shortage_t":measured.shortage,
                    "worst_branch_shortage_t":max(sum(site.shortage for site in row.sites.values())
                                                 for row in measured.branches.values()),
                }
                for scene, branch in outcomes[name]["branches"].items():
                    for recipient, receiver in branch["receivers"].items():
                        rows.append({"organization_id":organization, "budget_rub":budget,
                                     "candidate":name, "branch":scene, "recipient":recipient,
                                     "solver_status":result.status if name=="milp" else None,
                                     "branch_cost_rub":branch["controllable_rub"],"unused_rub":branch["unused_rub"],
                                     "critical_shortage_t":branch["critical_shortage_t"], **receiver})
            vector = outcomes["milp"].get("objective_vector")
            if vector and result.status == "optimal":
                if previous is not None:
                    assert vector <= previous
                previous = vector
            grid.append({"budget_rub":budget,"solver_status":result.status,"gap":result.gap,
                         "build_seconds":result.build_seconds,"solve_seconds":result.solve_seconds,
                         "completed_levels":result.completed_levels,"alternatives":outcomes})
        assessed = build_priority_case(base, spec, spec["recommended_demo_budget_rub"])
        hard = replace(assessed, budget=0, sites=(replace(assessed.sites[0], mandatory=1),*assessed.sites[1:]))
        control = solve(hard)
        assert control.status == "infeasible"
        profiles[organization] = {
            "assumptions":dated_assessment(assessed, context["as_of"]), "budget_grid":grid,
            "mandatory_at_zero_budget":control.status, "demo_budget_rub":spec["recommended_demo_budget_rub"],
        }
    return {"schema":"zavoz.priority-budget-experiment.v1","provenance":"SYNTHETIC",
            "calibrated":False,"profiles":profiles,"scope":"same immutable data per budget and its comparators"}, rows


def plot(result, output):
    import matplotlib.pyplot as plt

    fig, panels = plt.subplots(1, 2, figsize=(10, 4), layout="constrained")
    fig.suptitle("Prepared scenarios · synthetic data")
    for (name, profile), panel in zip(result["profiles"].items(), panels, strict=True):
        points = profile["budget_grid"]
        budgets = [row["budget_rub"] for row in points]
        optimal = [row["solver_status"] == "optimal" for row in points]
        critical = [entry["alternatives"]["milp"].get("objective_vector", (None,None))[1]
                    if proven else None for entry,proven in zip(points,optimal,strict=True)]
        total = [entry["alternatives"]["milp"].get("expected_shortage_t")
                 if proven else None for entry,proven in zip(points,optimal,strict=True)]
        panel.plot(budgets, total, "o-", color="#356493", label="Total shortage")
        panel.plot(budgets, critical, "s-", color="#a44943", label="Critical shortage")
        for value, entry, proven in zip(budgets, points, optimal, strict=True):
            if not proven:
                panel.text(value, .04, entry["solver_status"], transform=panel.get_xaxis_transform(),
                           rotation=90, color="#8c322a")
        panel.set_title(name)
        panel.set_xlabel("Branch budget, RUB")
        panel.set_ylabel("Expected supply shortfall, t")
        panel.grid(alpha=.22)
        panel.legend(frameon=False)
    fig.savefig(output, dpi=148)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "research/results_stage7")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    results, rows = experiment()
    (args.output/"priority-budget.json").write_text(json.dumps(results, ensure_ascii=False, indent=2)+"\n",
                                                     encoding="utf-8")
    with (args.output/"priority-budget.csv").open("w", encoding="utf-8", newline="") as file:
        writer=csv.DictWriter(file, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    plot(results, args.output/"priority-budget.png")


if __name__ == "__main__":
    main()
