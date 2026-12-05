"""Dedicated child process. Outputs a complete report only after independent simulation."""

from dataclasses import asdict, replace
from datetime import datetime
import json
import sys
from time import perf_counter

from ..business import calculate_kpis, compare_kpis
from ..codec import decode
from ..criticality import POLICY, critical_ids
from ..domain import InfeasiblePlan, indexed, validate
from ..optimization import baseline_limits, checked_candidate, solve
from ..pilot import event_date, explain_changes
from ..planning import report
from ..simulation import evaluate
from .store import wire


def _stage91_explanations(p, plan, changes, context, *, time_limit):
    evidence = context.get("stage91_explanation_inputs")
    if not isinstance(evidence, dict) or not evidence:
        return
    routes = indexed(p.routes)
    baseline = evaluate(p, plan)
    counterfactuals = {}
    for change in changes:
        reductions = [
            row for row in changes
            if row["scenario"] == change["scenario"] and row["site"] == change["site"]
            and row["lot"] == change["lot"] and row["before_t"] > row["after_t"]
        ]
        alternatives = reductions or ([change] if change["before_t"] > change["after_t"] else [])
        constrained = next((
            leg_id for alternative in alternatives
            for leg_id in routes[alternative["route"]].legs
            if leg_id in evidence and evidence[leg_id]["original_capacity_t"] > 0
        ), None)
        if constrained is None:
            change["stage91_explanation"] = {
                "status": "not_available",
                "reason": "no depth-restricted rejected route is linked to this change",
            }
            continue
        trigger = evidence[constrained]
        if constrained not in counterfactuals:
            original = trigger
            legs = tuple(
                replace(
                    leg,
                    capacity=original["original_capacity_t"],
                    draft_cm=original["original_draft_cm"],
                    allowed_cm=original["original_allowed_cm"],
                    status=original["original_status"],
                ) if leg.id == constrained else leg
                for leg in p.legs
            )
            relaxed = replace(
                p,
                version=f"{p.version}:counterfactual:{constrained}",
                legs=legs,
            )
            validate(relaxed)
            result = solve(relaxed, time_limit=time_limit)
            counterfactuals[constrained] = {
                "status": result.status,
                "shortage_t": result.evaluation.shortage if result.evaluation else None,
                "type": "модель; повторный MILP со снятием одного ограничения глубины",
            }
        rejected = alternatives[0] if alternatives else None
        change["stage91_explanation"] = {
            "status": "available",
            "trigger": {
                "date": trigger["target_date"],
                "depth_cm": trigger["depth_cm"],
                "depth_source": trigger["depth_source"],
                "threshold_depth_cm": trigger["threshold_depth_cm"],
                "threshold_source": trigger["threshold_source"],
                "depth_sources": trigger["depth_sources"],
            },
            "calculation": {
                "allowed_load_t": trigger["allowed_load_t"],
                "source": trigger["allowed_load_source"],
            },
            "action": {
                "route": change["route"],
                "before_t": change["before_t"],
                "after_t": change["after_t"],
                "source": "модель; рекомендация MILP",
            },
            "rejected_alternative": {
                "route": rejected["route"] if rejected else None,
                "reason": trigger["reason"],
                "counterfactual": counterfactuals[constrained],
                "baseline_shortage_t": baseline.shortage,
            },
        }


def explain_plan(p, plan, context, window, *, time_limit=1.0):
    routes, legs, sites = indexed(p.routes), indexed(p.legs), indexed(p.sites)
    baseline = p.reference
    changes = []
    critical = critical_ids(p)
    for scenario, orders in plan.items():
        previous = baseline.get(scenario,{})
        for key in sorted(orders.keys() | previous.keys()):
            before, after = previous.get(key,0), orders.get(key,0)
            if before == after:
                continue
            route = routes[key]
            site = legs[route.legs[-1]].target
            priority = ({"priority_category": None,
                         "operational_class": "critical" if site in critical else "standard"}
                        if p.operational_policy == POLICY else {"priority_category": sites[site].priority})
            changes.append({
                "scenario":scenario,"route":key,"lot":route.lot,"site":site,
                **priority,"future_legs":route.legs,
                "before_t":before,"after_t":after,"approval":route.approval,"book_tick":route.book,
                "required_consents":[
                    "prototype_approver", *([route.approval] if route.approval != "internal" else [])
                ],
                "slot_constraints":[
                    {"id":n,"capacity_t":legs[n].capacity,"status":legs[n].status,
                     "draft_cm":legs[n].draft_cm,"allowed_draft_cm":legs[n].allowed_cm,
                     "origin":legs[n].origin,"target":legs[n].target,"depart_tick":legs[n].depart,
                     "arrive_tick":legs[n].arrive} for n in route.legs
                ],
            })
    result = {"recommended":plan,"changes":changes}
    explain_changes(p,result)
    _stage91_explanations(p, plan, changes, context, time_limit=time_limit)
    anchor = context.get("anchor")
    if anchor:
        anchor = datetime.fromisoformat(anchor)
        for change in changes:
            change["book_calendar"] = event_date(anchor,change["book_tick"])
        if window and window["latest"] is not None:
            window["latest_calendar"] = event_date(anchor,window["latest"])
    return changes



def calculate(payload, context, seconds):
    began = perf_counter()
    p = decode(payload)
    model = report(p, time_limit=seconds/3)
    guard = baseline_limits(p) if p.guard_reference else {}
    records = []
    compared = {}
    for key, plan in model["alternatives"].items():
        if plan is None:
            continue
        kpis = None
        try:
            measured = checked_candidate(p, plan, guard, None, bind_snapshot=True)
            independent = {"evaluation": asdict(measured), "physically_feasible": True,
                           "deployment_contract_checked": True}
            status = "verified"
            independent["changes"] = explain_plan(p,plan,context,
                model["decision_window"] if key == "milp" else None,
                time_limit=min(1.0, max(0.1, seconds/5)))
        except InfeasiblePlan as exc:
            status = "rejected"
            independent = {"reason": str(exc), "deployment_contract_checked": True}
            try:
                measured = evaluate(p, plan, enforce_contract=False)
                independent |= {"evaluation": asdict(measured), "physically_feasible": True}
            except InfeasiblePlan:
                independent["physically_feasible"] = False
                measured = None
        if measured is not None:
            kpis = calculate_kpis(p, measured, leg_distances_km=context.get("leg_distances_km"))
            compared[key] = kpis
        records.append({"id": key, "plan": plan if status == "verified" else None, "independent": independent,
                        "status": status, "kpis": kpis})
    changes = {key: compare_kpis(compared["fixed"], item) for key, item in compared.items()
               if "fixed" in compared and key != "fixed"}
    model["alternatives"] = {r["id"]:r["plan"] for r in records}
    model["strategies_available"] = {r["id"]:r["status"] == "verified" for r in records}
    model["operationally_authorized"] = False
    model["options"] = context.get("unavailable_alternatives", {})
    if "forecast_scenario" in context:
        model["forecast_scenario"] = context["forecast_scenario"]
    recommended = next((r["status"] for r in records if r["id"] == "milp"), None)
    if recommended == "verified":
        model["changes"] = next(r["independent"]["changes"] for r in records if r["id"] == "milp")
    else:
        model["recommended"] = None
        model["changes"] = []
        model["solution"]["plan"] = None
        model["solution"]["evaluation"] = None
        model["recommended_risk"] = {}
        model["decision_window"] = None
        model["validation"] = "no_checked_plan"
    return {"report": model, "alternatives": records, "comparisons_kpi": changes,
            "child_pipeline_seconds": perf_counter()-began}, recommended == "verified"


if __name__ == "__main__":
    data = json.load(sys.stdin)
    sys.stdout.write(wire(calculate(data["payload"], data["context"], data["seconds"])))
