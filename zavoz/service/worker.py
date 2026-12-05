"""Dedicated child process. Outputs a complete report only after independent simulation."""

from dataclasses import asdict
from datetime import datetime
import json
import sys
from time import perf_counter

from ..business import calculate_kpis, compare_kpis
from ..codec import decode
from ..criticality import POLICY, critical_ids
from ..domain import InfeasiblePlan, indexed
from ..optimization import baseline_limits, checked_candidate
from ..pilot import event_date, explain_changes
from ..planning import report
from ..simulation import evaluate
from .store import wire


def explain_plan(p, plan, context, window):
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
                model["decision_window"] if key == "milp" else None)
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
