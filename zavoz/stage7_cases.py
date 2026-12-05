"""Small prepared scenario grid. Only reviewed local assumptions can change the input."""

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
import json

from .criticality import POLICY, assess
from .domain import InvalidInput, indexed, validate
from .simulation import snapshot_hash

PREFIX = "stage7-criticality-v1-"
FIXTURE_PATH = Path(__file__).resolve().parents[1] / "data/stage7/criticality-v1.json"


def fixture(organization_id, corridor_id):
    raw = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    row = raw["profiles"].get(organization_id)
    if row is None or row["corridor_id"] != corridor_id:
        return None
    return row


def build_priority_case(base, spec, budget):
    if (type(budget) is not int or budget not in spec["budget_rub"]):
        raise InvalidInput("budget is not on the prepared scenario grid")
    if len(base.lots) != 1 or spec["critical_receiver"] not in indexed(base.sites):
        raise InvalidInput("prepared case does not match the base corridor")
    sites = tuple(replace(site, stock=spec["critical_stock_t"])
                  if site.id == spec["critical_receiver"] else site for site in base.sites)
    problem = replace(
        base, version=f"{base.version}:{POLICY}:{budget}", sites=sites,
        lots=(replace(base.lots[0], quantity=spec["lot_t"]),),
        budget=budget, operational_policy=POLICY,
        # No additional release in this new scenario. Preserve the guards and any locks.
        reference={branch.id: dict(base.locks) for branch in base.active},
    )
    validate(problem)
    return problem


def dated_assessment(problem, case_as_of=None):
    output = assess(problem)
    output["as_of"] = case_as_of
    if case_as_of is None:
        return output
    begin = datetime.fromisoformat(case_as_of)
    for row in output["sites"].values():
        day = row["first_deficit_day"]
        row["first_deficit_date"] = ((begin.date() + timedelta(days=day-problem.first_day)).isoformat()
                                     if day is not None else None)
    return output


def verified_budget(problem, evaluation):
    """Expand checked costs by branch from saved independent execution, not solver variables."""
    if evaluation.get("snapshot_sha256") != snapshot_hash(problem):
        raise InvalidInput("independent result is not bound to the priority snapshot")
    model = indexed(problem.legs)
    critical = {site for site, row in assess(problem)["sites"].items() if row["class"] == "critical"}
    output = {}
    for branch in problem.active:
        result = evaluation["branches"][branch.id]
        cost = result["cost"]
        variable = sum(model[leg].cost * amount for leg, amount in result["leg_load"].items())
        fixed = sum(model[leg].fixed_cost for leg in result["activated_legs"])
        if variable + fixed != cost:
            raise InvalidInput("checked branch transport components do not reconcile")
        receivers = {}
        for site, recorded in result["sites"].items():
            receivers[site] = {"on_time_t":recorded["on_time"],"delivered_t":recorded["delivered"],
                               "shortage_t":sum(recorded["missed"]),
                               "reserve_gap_t_days":recorded["reserve_gap"],
                               "contract_gap_t":recorded["contract_gap"],
                               "minimum_stock_t":min(recorded["stock"])}
        output[branch.id] = {
            "weight":branch.probability, "controllable_rub":cost, "activation_rub":fixed,
            "variable_rub":variable, "sunk_rub":result["sunk"], "budget_rub":problem.budget,
            "unused_rub":problem.budget - cost if problem.budget is not None else None,
            "critical_shortage_t":sum(row["shortage_t"] for site, row in receivers.items() if site in critical),
            "total_shortage_t":sum(row["shortage_t"] for row in receivers.values()),
            "receivers":receivers,
        }
    return output
