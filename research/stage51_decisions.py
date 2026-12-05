"""Point-in-time policies on the existing Yana MILP and independent simulator."""

from dataclasses import asdict, replace
from datetime import date, datetime, timedelta, timezone
from time import perf_counter
from pathlib import Path

from research.forecast_stage5 import write
from research.stage5_replay import (
    CUTS, TIME_LIMIT, STATION, SLOT, THRESHOLD_CM, create_case, gauge_warning_counts,
)
from zavoz.corridor import load
from zavoz.domain import Condition, InfeasiblePlan, indexed
from zavoz.forecast_products import ForecastProducts
from zavoz.forecast_stage5 import fingerprint
from zavoz.heuristics import fixed
from zavoz.navigation_forecast import published_forecast
from zavoz.navigation_stage51 import ChannelDepth, Direction, Notice, VesselProfile, Window, check_passage
from zavoz.pilot import event_date
from zavoz.planning import compare, decision_window
from zavoz.risk_stage51 import conditional_outcomes, warning_economics
from zavoz.simulation import evaluate

POLICIES = ("reactive", "persistence", "external", "trend", "ridge", "interval-stress")
ROOT = Path("data/yana")
RESULT = Path("research/results_stage5_1/decisions.json")
STRESS = {"regular-upper": Condition("closed")}
WORLDS = {"clear": {}, "stress": STRESS, "correlated": STRESS | {
    "early-upper": Condition("closed"), "late-upper": Condition("closed"),
}}


def scope(cut, policy):
    return f"stage51-{cut.isoformat()}-{policy}"


def transform(bundle, policy):
    if policy not in {"ridge", "interval-stress"}:
        mapping = {"reactive": "persistence", "trend": "trend_candidate"}
        return bundle, mapping.get(policy, policy), None
    points = []
    mode = "ridge_point" if policy == "ridge" else "interval_lower_bound"
    for row in bundle["products"]:
        if row["model_id"] != "ridge_ar":
            continue
        if policy == "interval-stress":
            interval = row["interval"]
            if not interval or row["point"] is None:
                continue
            row = row | {"point": interval["lower"], "original_model_point": row["point"],
                         "projection": "interval_lower_bound"}
        points.append(row | {"selected": True})
    return bundle | {"products": points}, "selected", mode


def physical_stress(fixture, problem, context):
    upper = indexed(fixture.slots)[SLOT]
    reach = Direction(upper.edge, "upstream")
    entry = datetime.fromisoformat(event_date(fixture.anchor, upper.depart))
    exit_time = datetime.fromisoformat(event_date(fixture.anchor, upper.arrive))
    as_of = datetime.fromisoformat(context["as_of"])
    trip = Window(entry, exit_time)
    # This profile is a fixed conservative synthetic draft, not a vessel loading curve from LORP.
    vessel = VesselProfile(upper.vehicle, ((0, upper.draft_cm), (upper.capacity, upper.draft_cm)),
                           15, "synthetic")
    nominal = Notice(reach, trip, as_of, "open", "synthetic-fixture-slot", upper.limit_cm)
    design_stress = ChannelDepth(reach, trip, as_of, 150, "synthetic-stress-envelope")
    assessment = check_passage(reach=reach, trip=trip, as_of=as_of, vessel=vessel,
                               load_t=upper.capacity, notices=(nominal,), depths=(design_stress,),
                               forecast_alert=True)
    branches = tuple(replace(branch, conditions=branch.conditions | {SLOT: Condition("forecast")})
                     if SLOT in indexed(problem.legs) and assessment["status"] != "scenario_available"
                     else branch for branch in problem.scenarios)
    return replace(problem, scenarios=branches), assessment


def policy_case(dataset, bundle, policy, *, threshold=THRESHOLD_CM, **stress):
    adjusted, model, method = transform(bundle, policy)
    fixture, problem, context = create_case(dataset, adjusted, model, threshold=threshold, **stress)
    cut = date.fromisoformat(bundle["as_of"])
    context = context.copy()
    link = context["forecast_scenario"].copy()
    signal = link["signal"].copy()
    if policy == "reactive" and signal["state"] != "confirmed_restriction":
        problem = replace(problem, scenarios=(replace(problem.active[0], conditions={}),))
        signal = {"state": "no_early_information", "available_at": bundle["as_of"],
                  "selected_products": [], "affected_slot": SLOT}
    if signal["state"] == "predicted_restriction":
        problem, assessment = physical_stress(fixture, problem, context)
        link["scenario_passage"] = assessment
    link |= {"policy": policy, "case_scope": scope(cut,policy), "signal": signal,
             "scenario_method": method, "purpose": "historical synthetic comparison; no clearance"}
    context["forecast_scenario"] = link
    return fixture, replace(problem, version=f"{scope(cut, policy)}:{fingerprint(link)[:12]}"), context


def compact(measured):
    branch = next(iter(measured.branches.values()))
    reserve = sum(load for leg, load in branch.leg_load.items()
                  if leg in ("early-upper", "late-upper"))
    return {"cost_rub": branch.cost, "sunk_rub": branch.sunk, "delivered_t": branch.tonnes,
            "on_time_t": sum(site.on_time for site in branch.sites.values()),
            "shortage_t": sum(site.shortage for site in branch.sites.values()),
            "reserve_upper_leg_t": reserve}


def execution(problem, plan, outcome):
    if plan is None:
        return None
    branch = problem.active[0]
    conditions = {key: value for key, value in outcome.items() if key in indexed(problem.legs)}
    # A recorded restriction remains binding even in the counterfactual clear world.
    conditions.update({key: value for key, value in branch.conditions.items()
                       if value.status == "closed"})
    actual = replace(problem, scenarios=(replace(branch, conditions=conditions),), reference=plan)
    projected = fixed(actual)
    lost_t = sum(q - projected[branch.id].get(route, 0) for route, q in plan[branch.id].items())
    try:
        verified = evaluate(actual, projected, enforce_contract=False)
    except InfeasiblePlan as exc:
        return {"status": "unavailable", "reason": str(exc), "unavailable_t": lost_t}
    return compact(verified) | {"unavailable_t": lost_t, "status": "simulated"}


def evaluate_policy(fixture, problem, context):
    solved, candidates, _ = compare(problem, time_limit=TIME_LIMIT)
    result = {}
    for name in ("fixed", "reactive", "strong", "milp"):
        plan = candidates[name]
        within_plan = None
        candidate_status = "unavailable"
        if plan is not None:
            try:
                within_plan = evaluate(problem, plan, enforce_contract=name != "fixed")
                candidate_status = "independently_checked"
            except InfeasiblePlan:
                candidate_status = "infeasible"
        result[name] = {
            "planned": compact(within_plan) if within_plan else None,
            "status": candidate_status,
            "outcomes": {label: execution(problem, plan, world) if within_plan else None
                         for label, world in WORLDS.items()},
        }
    link = context["forecast_scenario"]
    signal = link["signal"]
    announced = date.fromisoformat(signal["available_at"])
    restriction = CUTS[-1]
    diagnostic = {
        "lead_days_before_notice": (restriction - announced).days
        if signal["state"] == "predicted_restriction" else None,
        "as_of_tick": problem.as_of,
        "verified_candidate_fraction": sum(row["status"] == "independently_checked" for row in result.values())
        / len(result),
    }
    return {"policy": link, "solver_status": solved.status, "strategies": result,
            "decision_window": decision_window(problem, solved, time_limit=TIME_LIMIT),
            "diagnostics": diagnostic,
            "conditional_outcomes": conditional_outcomes(problem, asdict(solved.evaluation)["branches"])
            if solved.evaluation else None}


def joint_example(dataset, bundle):
    _, original, _ = policy_case(dataset, bundle, "reactive")
    weights = {"clear": .6, "stress": .3, "correlated": .1}
    initial = original.active[0]
    possible = indexed(original.legs)
    scenarios = tuple(replace(initial, id=label, signal=label, probability=weights[label],
                              conditions={k: v for k, v in world.items() if k in possible})
                      for label, world in WORLDS.items())
    initial_orders = original.reference[initial.id]
    problem = replace(original, version="stage51-illustrative-joint-reveal", scenarios=scenarios,
                      reveal=original.as_of + 6,
                      reference={scenario.id: initial_orders.copy() for scenario in scenarios})
    solved, _, _ = compare(problem, time_limit=TIME_LIMIT)
    result = {"status": solved.status, "explicitly_conditional": True,
              "weight_origin": "synthetic illustrative stress weights", "reveal_tick": problem.reveal}
    if solved.plan is None:
        return result
    verified = evaluate(problem, solved.plan)
    early_names = [route.id for route in problem.routes if route.book < problem.reveal]
    common = {key: [solved.plan[branch.id].get(key, 0) for branch in scenarios] for key in early_names}
    assert common and all(len(set(quantities)) <= 1 for quantities in common.values())
    return result | {"expected_cost_rub": verified.cost, "prefix_quantities": common,
                     "conditional_outcomes": conditional_outcomes(problem, asdict(verified)["branches"])}

def navigation_demo():
    base = datetime(2026, 9, 21, tzinfo=timezone.utc)
    trip = Window(base + timedelta(hours=12), base + timedelta(hours=14))
    reach = Direction("synthetic-upper-yana", "upstream")
    profile = VesselProfile("synthetic-vessel", ((0, 90), (25, 115), (60, 160)), 15, "synthetic")
    notice = Notice(reach, trip, base, "open", "synthetic-authority-window", 145)
    closure = Notice(reach, trip, base + timedelta(hours=1), "closed", "synthetic-closure")
    depth = ChannelDepth(reach, trip, base, 150, "synthetic-sounding-lower-bound")
    case = {"reach": reach, "trip": trip, "as_of": base, "vessel": profile, "load_t": 40,
            "notices": (notice,), "depths": (depth,), "forecast_alert": True}
    return {
        "profile_and_measurements_are_synthetic": True,
        "known_depth": check_passage(**case),
        "unknown_depth": check_passage(**(case | {"depths": ()})),
        "published_closure": check_passage(**(case | {"notices": (notice, closure),
                                                     "as_of": base + timedelta(hours=2)})),
        "real_corridor": {"status": "unknown", "authorizes_navigation": False,
                          "missing": "verified depth by transit, under-keel allowance and vessel profile"},
    }


def run(root=ROOT):
    began = perf_counter()
    dataset = load(root)
    provider = ForecastProducts(root, hardened=True)
    by_cut = {}
    for cut in CUTS:
        bundle = provider.report(cut, external=published_forecast(cut))
        by_cut[cut.isoformat()] = {policy: evaluate_policy(*policy_case(dataset, bundle, policy))
                                 for policy in POLICIES}
    early = CUTS[0]
    first = by_cut[early.isoformat()]
    bundle = provider.report(early, external=published_forecast(early))
    control = {kind: evaluate_policy(*policy_case(dataset, bundle, "trend", **kwargs))
               for kind, kwargs in (
                   ("zero_reserve", {"reserve_capacity": 0}),
                   ("expensive_reserve", {"reserve_price_percent": 125}),
                   ("threshold_down_25_cm", {"threshold": THRESHOLD_CM - 25}),
               )}
    # Source availability is changed as a step experiment, without altering the observed value.
    delayed = bundle | {"products": [row for row in bundle["products"] if row["origin"] != "published_external"]}
    control["external_not_yet_published"] = evaluate_policy(*policy_case(dataset, delayed, "external"))
    comparable = {key: {world: first[key]["strategies"]["milp"]["outcomes"][world]
                       for world in ("clear", "stress")} for key in ("reactive", "external")}
    economics = {str(loss): warning_economics(comparable["reactive"], comparable["external"], loss,
                                             (0, .1, .25, .5, .75, .9, 1))
                 for loss in (0, 15000, 30000, 60000)}
    economics["reserve_unavailable"] = warning_economics(
        comparable["reactive"], comparable["external"], 30000, (.25, .75), reserve_available=False)
    economics["booking_deadline_passed"] = warning_economics(
        comparable["reactive"], comparable["external"], 30000, (.25, .75), booking_window_open=False)
    changed = {"persistence": "persistence", "selected": "ridge", "trend_candidate": "trend"}
    signals = {cut: {key: {"scenario": block[value]["policy"]} for key,value in changed.items()}
               for cut,block in by_cut.items()}
    return {"schema": "zavoz.stage51-decisions.v1", "fixture_sha256": dataset.digest,
            "forecast_artifact": provider.artifact_sha256, "generated_policy_count": len(POLICIES),
            "status": "synthetic_retrospective", "outcomes_are_synthetic": True,
            "by_cut": by_cut, "controls": control, "economics": economics,
            "gauge_counts": gauge_warning_counts(signals, provider.series[STATION]),
            "navigation": navigation_demo(), "joint_scenarios": joint_example(dataset, bundle), "elapsed_s": perf_counter()-began}


if __name__ == "__main__":
    result = run()
    write(RESULT, result)
    print(f"{len(result['by_cut'])} cuts × {len(POLICIES)} policies")
