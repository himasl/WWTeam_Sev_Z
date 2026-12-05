"""Run the frozen synthetic Stage 2 protocol from the workspace root."""

import argparse
import csv
from dataclasses import replace
import itertools
import json
from fractions import Fraction
import math
from pathlib import Path
import platform
import random
import resource
import sys
from time import perf_counter

import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt
import scipy

from .control_case import metrics as control_metrics
from .control_case import simulate as control_simulate
from zavoz.domain import (
    Condition, InvalidInput, Leg, Lot, Network, Problem, Route, Scenario, Site,
    demand, tick, validate,
)
from zavoz.examples import control, onward
from zavoz.heuristics import fixed, heuristic
from zavoz.optimization import solve
from zavoz.planning import checkpoint, decision_window
from zavoz.simulation import evaluate, score

SEED = 20261204
DRAWS = 10_000
L_SIZES = (2, 5, 10, 25, 50)
L_LIMIT = 3
A_PROB = (0, .1, Fraction(1, 6), .3, 1)
A_CAP = (0, 10, 15, 20, 30)
K_PROBS = {"mild": .1, "forecast": .3, "severe": .6, "all_closed": 1}


def kpi(p, plan, value):
    """Identical denominator and deadline definitions for all simulated policies."""
    net = Network(p)
    site_detail = {s.id: {} for s in p.sites}
    transport = {}
    for scenario in p.active:
        br = value.branches[scenario.id]
        orders = plan.get(scenario.id, {})
        assert sum(br.cost_by_mode.values()) == br.cost
        normal = p.reference.get("normal", p.reference.get(scenario.id, {}))
        undone = {key for key, q in normal.items() if q > 0
                  and net.journey(net.routes[key], scenario) is None}
        base = p.reference.get(scenario.id, {})
        transport[scenario.id] = {
            "probability": scenario.probability,
            "delivered_t": br.tonnes,
            "cost_rub": br.cost,
            "sunk_rub": br.sunk,
            "cost_by_mode_rub": br.cost_by_mode,
            "cost_per_delivered_t_rub": br.cost / br.tonnes if br.tonnes else None,
            "positive_load_legs": len(br.activated_legs),
            "slot_load_t": br.leg_load,
            "slot_utilization": {key: q / br.leg_capacity[key]
                                 for key, q in br.leg_load.items()},
            "aggregate_resource_peak_t": br.resource_peak,
            "aggregate_resource_peak_fraction": {
                key: q / p.resources[key] if p.resources[key] else None
                for key, q in br.resource_peak.items()
            },
            "unavailable_reference_routes": len(undone),
            "changes_to_reference": sum(orders.get(k, 0) != base.get(k, 0)
                                        for k in orders.keys() | base.keys()),
        }
        for s in p.sites:
            obs = br.sites[s.id]
            total = sum(demand(scenario, s)[p.first_day-1:])
            site_detail[s.id][scenario.id] = {
                "shortage_t": obs.shortage,
                "relative_shortage": obs.shortage / total if total else 0,
                "days_short": sum(q > 0 for q in obs.missed[p.first_day:]),
                "min_stock_t": min((s.stock, *obs.stock[p.first_day:])),
                "end_stock_t": obs.stock[-1],
                "reserve_gap_t_days": obs.reserve_gap,
                "reserve_violation_days": sum(q < s.reserve for q in obs.stock[p.first_day:]),
                "terminal_gap_t": obs.terminal_gap,
                "contract_gap_t": obs.contract_gap,
                "mandatory_gap_t": max(0, s.mandatory - obs.delivered),
                "commitment_t": s.commitment,
                "on_time_t": obs.on_time,
                "commitment_on_time_t": min(s.commitment, obs.on_time),
                "delivered_by_horizon_t": obs.delivered,
                "commitment_t_by_horizon": min(s.commitment, obs.delivered),
            }

    def expected(site, fn):
        return sum(s.probability * fn(site[s.id]) for s in p.active)

    totals = {
        "expected_sites_short": sum(expected(site, lambda x: x["shortage_t"] > 0)
                                    for site in site_detail.values()),
        "expected_site_days_short": sum(expected(site, lambda x: x["days_short"])
                                        for site in site_detail.values()),
        "max_relative_shortage": max(v["relative_shortage"]
                                     for site in site_detail.values() for v in site.values()),
        "min_stock_t": min(v["min_stock_t"] for site in site_detail.values()
                           for v in site.values()),
    }
    for key in ("end_stock_t", "reserve_gap_t_days", "reserve_violation_days", "contract_gap_t",
                "commitment_t_by_horizon", "delivered_by_horizon_t", "mandatory_gap_t",
                "on_time_t", "commitment_on_time_t"):
        totals[f"expected_{key}"] = sum(expected(site, lambda x: x[key])
                                       for site in site_detail.values())
    committed = sum(s.commitment for s in p.sites)
    totals["commitment_share_by_horizon"] = (
        totals["expected_commitment_t_by_horizon"] / committed if committed else None)
    totals["commitment_share_on_time"] = (
        totals["expected_commitment_on_time_t"] / committed if committed else None)
    totals["expected_sunk_rub"] = expected(transport, lambda x: x["sunk_rub"])
    totals["cost_per_delivered_t_rub"] = (
        value.cost / totals["expected_delivered_by_horizon_t"]
        if totals["expected_delivered_by_horizon_t"] else None)
    return {
        **totals,
        "per_site": {
            key: {"probability_deficit": expected(vals, lambda x: x["shortage_t"] > 0),
                  "expected_shortage_t": expected(vals, lambda x: x["shortage_t"]),
                  "scenarios": vals}
            for key, vals in site_detail.items()
        },
        "transport": transport,
    }


class Experiment:
    def __init__(self):
        self.rows = []
        self.notes = {}

    def record(self, code, case, p, name, plan, elapsed, result=None):
        value = evaluate(p, plan, enforce_contract=False) if plan is not None else None
        row = {"experiment": code, "case": case, "strategy": name, "seconds": elapsed}
        if result is not None:
            row.update(status=result.status, solver_status=result.solver_status,
                       gap=result.gap, build_seconds=result.build_seconds,
                       solve_seconds=result.solve_seconds, variables=result.variables,
                       constraints=result.constraints, completed_levels=result.completed_levels)
        if value is not None:
            row.update(expected_cost_rub=value.cost, expected_shortage_t=value.shortage,
                       probability_deficit=value.probability, worst_critical_share=value.worst,
                       targets=value.targets, changes_t=value.changes,
                       **kpi(p, plan, value), plan=plan)
        self.rows.append(row)
        return value

    def compare(self, code, case, p, *, extra=None, limit=10, heuristics=True):
        start = perf_counter()
        candidates = {"fixed": fixed(p)}
        self.record(code, case, p, "fixed", candidates["fixed"], perf_counter()-start)
        if heuristics:
            for mode in ("reactive", "stock", "strong"):
                start = perf_counter()
                candidates[mode] = heuristic(p, mode=mode)
                self.record(code, case, p, mode, candidates[mode], perf_counter()-start)
        for name, plan in (extra or {}).items():
            self.record(code, case, p, name, plan, None)
        start = perf_counter()
        result = solve(p, time_limit=limit, fallback=candidates.get("strong", candidates["fixed"]))
        self.record(code, case, p, "milp", result.plan, perf_counter()-start, result)
        return result, candidates


def run_control(exp):
    pairs = [(a, b) for a in range(41) for b in range(11) if a+b <= 20]

    def analytic(a, b, prob):
        # At the end of failure day 15, cumulative consumption is 75 t.
        missed = max(0, 75-60-a)
        cost = 6000*(a+b) + (4000+12000*prob)*(50-a-b)
        return missed if prob else 0, prob*missed, cost

    assert len(pairs) == 176
    exp.notes["A"] = {"enumerated": len(pairs), "candidate_allocations": pairs,
                      "economic_threshold": "1/6", "runs": []}
    for prob, cap in itertools.product(A_PROB, A_CAP):
        p = control(float(prob), cap)
        case = f"p{float(prob):.6f}_cap{cap}"
        res, comparisons = exp.compare("A", case, p)
        allowed = [(a, b) for a in range(41) for b in range(11) if a+b <= cap]
        decimal = Fraction(str(prob)) if not isinstance(prob, Fraction) else prob
        best = min(control_metrics(pair, decimal) for pair in allowed)
        for a, b in allowed:
            assert control_metrics((a, b), decimal) == analytic(a, b, decimal)
        measured = res.evaluation
        assert measured is not None and res.status == "optimal"
        assert math.isclose(measured.worst*100, float(best[0]), abs_tol=1e-7)
        assert math.isclose(measured.shortage, float(best[1]), abs_tol=1e-7)
        assert math.isclose(measured.cost, float(best[2]), abs_tol=1e-7)
        for s in p.active:
            allocation = tuple(res.plan[s.id].get(f"early-{site}", 0) for site in ("A", "B"))
            for site, independent in zip(("A", "B"), control_simulate(allocation, s.id == "failed")):
                branch = measured.branches[s.id].sites[site]
                assert tuple(r[3] for r in independent) == branch.stock[1:]
                assert tuple(r[2] for r in independent) == branch.missed[1:]
                assert tuple(r[0] for r in independent) == branch.arrivals[1:]
        exp.notes["A"]["runs"].append({
            "case": case, "enumerated": len(allowed), "matched_milp": True,
            "fixed_vs_milp": list(score(evaluate(p, comparisons["fixed"]))) == list(score(measured)),
        })
    p = control(.3, mandatory=False)
    p = replace(p, sites=tuple(replace(s, commitment=q) for s, q in zip(p.sites, (40, 10))))
    adaptive = {"normal": {"normal-A": 40, "normal-B": 10}, "failed": {"reserve-A": 25, "reserve-B": 10}}
    ev = exp.record("A", "reduced_emergency", p, "demand_only_emergency", adaptive, None)
    # Reduce reserve by 15 t at A after cumulative consumption through day 15.
    independent = control_metrics((0, 0), Fraction(3, 10), adaptive=True)
    assert (ev.worst*100, ev.shortage, ev.cost) == tuple(map(float, independent))
    exp.compare("A", "reduced_emergency", p)
    # Explicit cost-first optimum only across allocations achieving minimum physical shortage.
    exp.notes["A"]["interpretation"] = "threshold applies to marginal optional advance tonnes"


def competition():
    sites = tuple(Site(x, 0, (2,)*5, 20, priority=int(x != "C"), reserve=1, commitment=10)
                  for x in "ABC")
    lots = tuple(Lot(x, "O", 10, destination=x) for x in "ABC")
    legs = tuple(Leg(x, "O", x, tick(0), tick(1), 10, rate, resource="pool")
                 for x, rate in zip("ABC", (900, 1200, 700)))
    routes = tuple(Route(x, x, (x,), 0) for x in "ABC")
    return Problem("competition-v2", 5, sites, lots, legs, routes,
                   (Scenario("normal", 1, "normal"),), resources={"pool": 11},
                   reference={"normal": {"A": 10, "B": 1}}, guard_reference=False)


def fleet():
    sites = (Site("A", 3, (3,)*4, 20, commitment=9),
             Site("B", 6, (3,)*4, 20, commitment=6))
    lots = (Lot("A", "O", 9, destination="A"), Lot("B", "O", 6, destination="B"))
    legs = (
        Leg("common-A", "O", "A", 0, tick(1), 9, 100, vehicle="universal",
            draft_cm=80, allowed_cm=100),
        Leg("common-B", "O", "B", 0, tick(1), 6, 100, vehicle="universal",
            draft_cm=80, allowed_cm=100),
        Leg("dedicated-A", "O", "A", tick(1), tick(2), 9, 90, vehicle="special",
            draft_cm=120, allowed_cm=150),
        Leg("dedicated-B", "O", "B", tick(1), tick(2), 9, 90, vehicle="special",
            draft_cm=120, allowed_cm=100),
    )
    routes = tuple(Route(leg.id, leg.target, (leg.id,), leg.depart) for leg in legs)
    return Problem("fleet-v2", 4, sites, lots, legs, routes,
                   (Scenario("normal", 1, "normal"),),
                   reference={"normal": {"common-A": 9}})


def onward_branch(reserve=True):
    p = onward(probability=1)
    later = Leg("road-late", "Hub", "A", tick(4), tick(6), 4, 8000, mode="road")
    river_late = Leg("river-late", "Hub", "A", tick(6), tick(8), 4, 3000, mode="river")
    scenes = (replace(p.active[0], conditions={
        "river": Condition("closed"), "river-late": Condition("closed"),
        **({} if reserve else {"road": Condition("closed"), "road-late": Condition("closed")}),
    }),)
    return replace(p, legs=(*p.legs, later, river_late), scenarios=scenes,
                   sites=tuple(replace(s, due_day=5) for s in p.sites),
                   routes=(*p.routes, Route(later.id, "cargo", (later.id,), tick(3)),
                           Route(river_late.id, "cargo", (river_late.id,), tick(5))),
                   reference={"closed": {}}, guard_reference=False)


def run_onward(exp):
    p = onward_branch()
    res, _ = exp.compare("D", "early_signal", p)
    reactive = solve(p, earliest=tick(3))
    exp.record("D", "late_signal", p, "reactive_milp", reactive.plan,
               reactive.build_seconds + reactive.solve_seconds, reactive)
    # A partial early reserve plus later road movement shares one physical lot.
    split = {"closed": {"reserve": 6, "road-late": 4}}
    exp.record("D", "partial_transfer", p, "split", split, None)
    nominal = onward(probability=0)
    exp.record("D", "no_disruption_reference", nominal, "fixed", fixed(nominal), None)
    p_no = onward_branch(False)
    exp.notes["D"] = {"executed_prefix": list(p.lots[0].performed), "lot_ready_tick": p.lots[0].release,
                      "lot_origin": p.lots[0].node, "sunk_rub": p.lots[0].sunk,
                      "early_plan": res.plan, "reactive_plan": reactive.plan,
                      "transfer_consent": "requires_consent"}
    assert res.evaluation.shortage == 0 and reactive.evaluation.shortage > 0
    for label, model in (("available", p), ("unavailable", p_no)):
        window = decision_window(model)
        exp.notes[f"E_{label}"] = {"latest_zero_shortage_window": window, "signal_sweep": []}
        for day in (1, 2, 3, 4, 6):
            result = solve(model, earliest=tick(day))
            exp.record("E", f"{label}_day{day}", model, "milp",
                       result.plan, result.build_seconds + result.solve_seconds, result)
            net = Network(model)
            usable = [r.id for r in model.routes if r.book >= tick(day)
                      and net.journey(r, model.active[0])]
            exp.notes[f"E_{label}"]["signal_sweep"].append({
                "day": day, "shock_day": 5, "usable_routes": usable,
                "lost_routes": [r.id for r in model.routes if r.book < tick(day)
                                and net.journey(r, model.active[0])],
                "expected_shortage_t": result.evaluation.shortage,
                "incremental_transport_rub_vs_disrupted_fixed": result.evaluation.cost,
            })
    cap_runs = []
    for cap in (0, 2, 4, 6, 8, 10):
        reduced = replace(p, legs=tuple(replace(l, capacity=cap) if l.id == "road" else l
                                       for l in p.legs))
        result, _ = exp.compare("H", f"early_reserve_cap{cap}", reduced, heuristics=False)
        cap_runs.append((cap, result.evaluation.shortage))
    exp.notes["H"] = {"cap_vs_shortage": cap_runs,
                      "minimum_tested_cap_for_zero_t": next(cap for cap, miss in cap_runs
                                                            if miss == 0)}
    exp.compare("H", "no_available_route", p_no, heuristics=False)
    hard = replace(p_no, sites=tuple(replace(s, mandatory=10) for s in p_no.sites))
    rr, _ = exp.compare("H", "mandatory_without_route", hard, heuristics=False)
    assert rr.status == "infeasible" and rr.plan is None

    # Observation is an explicit input. At the start of day 3 it covers days 1–2 only.
    before = replace(p, locks={"reserve": 4}, reference={"closed": {"reserve": 4}})
    now = checkpoint(
        before, version="onward-observed-day3", as_of=tick(3), stocks={"A": 6},
        lots=before.lots, locks=before.locks, scenarios=before.scenarios, reveal=tick(3),
        remaining_mandatory={"A": 0}, remaining_commitment={"A": 10},
        reference=before.reference,
    )
    result, _ = exp.compare("I", "known_closure_day3", now)
    assert result.plan["closed"]["reserve"] == 4
    assert before.lots == now.lots
    future = replace(now, scenarios=(
        replace(now.active[0], id="closed", signal="same", probability=.5),
        Scenario("normal", .5, "same"),
    ), reveal=tick(4), reference={})
    joint = solve(future)
    exp.record("I", "indistinguishable_until_day4", future, "milp", joint.plan,
               joint.build_seconds+joint.solve_seconds, joint)
    assert joint.plan["normal"].get("road-late", 0) == joint.plan["closed"].get("road-late", 0)
    assert all(orders["reserve"] == 4 for orders in joint.plan.values())
    exp.notes["I"] = {"observed_stock_t": now.sites[0].stock, "as_of_tick": now.as_of,
                      "prefix": now.lots[0].performed, "locked_t": now.locks,
                      "common_pre_reveal_road_t": joint.plan["closed"].get("road-late", 0)}


def correlated(independent=False):
    p = control(.3)
    if not independent:
        return p
    cases = []
    for a, b in itertools.product((False, True), repeat=2):
        ref, cond = {}, {}
        for site, closed, q in (("A", a, 40), ("B", b, 10)):
            available, unavailable = ("reserve", "normal") if closed else ("normal", "reserve")
            ref[f"{available}-{site}"] = q
            cond[f"{unavailable}-{site}"] = Condition("closed")
        key = f"a{int(a)}b{int(b)}"
        cases.append((Scenario(key, (.3 if a else .7)*(.3 if b else .7), key, cond), ref))
    return replace(p, scenarios=tuple(s for s, _ in cases),
                   reference={s.id: r for s, r in cases})


def run_data_quality(exp):
    p = onward_branch()
    stale = replace(p, as_of=tick(4), lots=(replace(p.lots[0], release=tick(4)),))
    bad = {
        "stale_stock": stale,
        "missing_demand": replace(p, sites=(replace(p.sites[0], demand=()),)),
        "missing_stock": replace(p, sites=(replace(p.sites[0], stock=None),)),
        "bad_vehicle_capacity": replace(p, legs=(replace(p.legs[0], capacity=-1), *p.legs[1:])),
        "units": replace(p, units="kg,RUB,day"),
        "probability_sum": replace(p, scenarios=(replace(p.active[0], probability=.9),)),
        "negative_probability": replace(p, scenarios=(p.active[0], Scenario("bad", -1, "bad"))),
    }
    exp.notes["J"] = {}
    for label, invalid in bad.items():
        try:
            validate(invalid)
        except InvalidInput as error:
            exp.notes["J"][label] = str(error)
        else:
            raise AssertionError(f"invalid input accepted: {label}")
    unknown = replace(p, scenarios=(replace(p.active[0],
                      conditions={**p.active[0].conditions, "road": Condition("unknown")}),))
    result, _ = exp.compare("J", "unknown_road", unknown)
    assert result.evaluation.shortage > 0
    assert not result.plan["closed"].get("reserve")
    exp.notes["J"]["unknown_road"] = "excluded from recommendations; no probability imputed"


def cold_case(p):
    failed = p.scenarios[1]
    cold = {s.id: (5,)*11 + (7,)*9 for s in p.sites}
    return replace(p, scenarios=(p.scenarios[0], replace(failed, demand=cold)))


def forecast_case(prob):
    p = control(prob)
    legs = tuple(replace(leg, mode={"early": "advance", "normal": "regular",
                                    "reserve": "emergency"}[leg.id.split("-")[0]])
                 for leg in p.legs)
    return replace(p, legs=legs)


def paired_monte_carlo(p, base, proposal, *, seed):
    rng = random.Random(seed)
    active = p.active
    ids = [s.id for s in active]
    sampled = rng.choices(ids, weights=[s.probability for s in active], k=DRAWS)
    deltas = {}
    for field, measure in (
        ("shortage_t", lambda b: sum(v.shortage for v in b.sites.values())),
        ("cost_rub", lambda b: b.cost),
        ("deficit_indicator", lambda b: int(any(v.shortage for v in b.sites.values()))),
    ):
        by_scene = {name: measure(proposal.branches[name])-measure(base.branches[name])
                    for name in ids}
        mean = sum(by_scene[name] for name in sampled) / DRAWS
        exact = sum(s.probability*by_scene[s.id] for s in active)
        se = math.sqrt(sum((by_scene[name]-mean)**2 for name in sampled)/(DRAWS-1)/DRAWS)
        deltas[field] = {"paired_difference": mean, "exact": exact, "se": se,
                         "normal_ci_95": [mean-1.96*se, mean+1.96*se] if se else None}
    return {"draws": DRAWS, "seed": seed,
            "counts": {name: sampled.count(name) for name in ids}, "delta_milp_minus_fixed": deltas}


def run_forecast(exp):
    train = forecast_case(K_PROBS["forecast"])
    train_solution = solve(train)
    nominal = fixed(train)
    exp.notes["K"] = {}
    for index, (label, prob) in enumerate(K_PROBS.items()):
        p = forecast_case(prob)
        base = exp.record("K", label, p, "fixed_frozen", nominal, None)
        old = exp.record("K", label, p, "milp_frozen", train_solution.plan, None)
        res, _ = exp.compare("K", label, p)
        exp.notes["K"][label] = {
            "paired_mc": paired_monte_carlo(p, base, old, seed=SEED+index),
            "frozen_cost_regret_rub": old.cost-res.evaluation.cost,
            "frozen_shortage_regret_t": old.shortage-res.evaluation.shortage,
        }


def scale_problem(size):
    rng = random.Random(SEED+size)
    days = {2: 6, 5: 8, 10: 10, 25: 13, 50: 16}[size]
    scene_count = {2: 2, 5: 3, 10: 3, 25: 4, 50: 5}[size]
    n_resources = max(1, size//5)
    resources = {f"pool{j}": max(12, math.ceil(size/n_resources)*4)
                 for j in range(n_resources)}
    sites, lots, legs, routes = [], [], [], []
    reference, closures = {}, []
    for i in range(size):
        name = f"s{i:02}"
        q = rng.randint(12, 22)
        daily = rng.randint(2, 5)
        sites.append(Site(name, rng.randint(4, 14), (daily,)*days, 55,
                          reserve=rng.randint(0, 2), commitment=q))
        lots.append(Lot(name, "O", q, destination=name))
        pool = f"pool{i % n_resources}"
        for mode, book_day, departure, arrival, rate in (
            ("advance", 0, 0, 2, rng.randint(4500, 7000)),
            ("regular", 1, 2, days//2, rng.randint(2700, 4200)),
            ("emergency", 1, 3, days-1, rng.randint(8500, 14000)),
        ):
            cid = f"{mode}-{name}"
            legs.append(Leg(cid, "O", name, tick(departure), tick(arrival), q, rate,
                            resource=pool if mode == "advance" else None, mode=mode))
            routes.append(Route(cid, name, (cid,), tick(book_day)))
        reference[name] = q
        closures.append(rng.randrange(1, scene_count))
    scenarios, orders = [], {}
    for j in range(scene_count):
        key = f"case{j}"
        cond = {}
        for i, (site, q) in enumerate(reference.items()):
            if j == closures[i]:
                cond[f"regular-{site}"] = Condition("closed")
        heat = {s.id: (*s.demand[:days//2], *(d+1 for d in s.demand[days//2:]))
                for s in sites} if j == scene_count-1 else {}
        scenarios.append(Scenario(key, 1/scene_count, key, cond, heat))
        orders[key] = {f"{'emergency' if f'regular-{site}' in cond else 'regular'}-{site}": q
                       for site, q in reference.items()}
    return Problem(f"scale-{size}", days, tuple(sites), tuple(lots), tuple(legs), tuple(routes),
                   tuple(scenarios), reveal=tick(1), resources=resources, reference=orders)


def scale_worker(size):
    exp = Experiment()
    p = scale_problem(size)
    exp.compare("L", str(size), p, limit=L_LIMIT, heuristics=False)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    rss_mib = peak / (1024**2 if platform.system() == "Darwin" else 1024)
    for row in exp.rows:
        row.update(sites=size, routes=len(p.routes), resources=len(p.resources),
                   days=p.days, scenarios=len(p.scenarios), process_peak_mib=rss_mib)
    return exp.rows


def write_outputs(out, exp):
    out.mkdir(parents=True, exist_ok=True)
    protocol = {
        "source": "SYNTHETIC", "seed": SEED, "mc_draws_per_distribution": DRAWS,
        "scale_solve_limit_seconds": L_LIMIT, "scale_sizes": L_SIZES,
        "python": platform.python_version(), "scipy": scipy.__version__,
        "matplotlib": matplotlib.__version__, "platform": platform.platform(),
    }
    data = {"protocol": protocol, "notes": exp.notes, "runs": exp.rows}
    (out/"results.json").write_text(json.dumps(data, ensure_ascii=False, indent=2,
                                               sort_keys=True, allow_nan=False)+"\n")
    columns = sorted(set().union(*(row.keys() for row in exp.rows))
                     - {"per_site", "transport", "plan", "completed_levels"})
    columns = ["experiment", "case", "strategy", *(k for k in columns
                                                 if k not in ("experiment", "case", "strategy"))]
    with (out/"metrics.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(exp.rows)

    fig, axes = plt.subplots(1, 2, figsize=(10, 3.8), layout="constrained")
    for policy, label in (("fixed", "Исходный"), ("strong", "Сильная эвристика"),
                          ("milp", "MILP")):
        rows = [r for r in exp.rows if r["experiment"] == "A" and r["case"].endswith("_cap20")
                and r["strategy"] == policy]
        axes[0].plot([float(r["case"].split("_")[0][1:]) for r in rows],
                     [r["expected_cost_rub"]/1000 for r in rows], marker="o", label=label)
    axes[0].set(xlabel="Вероятность сбоя", ylabel="Средние расходы, тыс. ₽", title="A. Контрольный сценарий")
    for status, label in (("available", "Резерв доступен"), ("unavailable", "Резерв закрыт")):
        rows = exp.notes[f"E_{status}"]["signal_sweep"]
        axes[1].plot([r["day"] for r in rows], [r["expected_shortage_t"] for r in rows],
                     marker="o", label=label)
    axes[1].axvline(5, color=".5", linestyle=":", label="Закрытие")
    axes[1].set(xlabel="День получения сигнала", ylabel="Недоотпуск, т", title="E. Ценность времени")
    for axis in axes:
        axis.legend(fontsize=8)
        axis.grid(alpha=.2)
    fig.savefig(out/"control_warning.png", dpi=150)
    plt.close(fig)

    rows = [r for r in exp.rows if r["experiment"] == "L" and r["strategy"] == "milp"]
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.6), layout="constrained")
    x = [r["sites"] for r in rows]
    for field, label in (("build_seconds", "Построение"), ("solve_seconds", "Решение")):
        axes[0].plot(x, [r[field] for r in rows], marker="o", label=label)
    axes[0].legend()
    axes[1].plot(x, [r["process_peak_mib"] for r in rows], marker="o")
    axes[0].set(ylabel="Время, с", title="Модель и решатель", yscale="log")
    axes[1].set(ylabel="Пиковая RSS процесса, МиБ", title="Память процесса")
    for axis in axes:
        axis.set_xlabel("Получатели")
        axis.set_xticks(x)
        axis.grid(alpha=.2)
    fig.savefig(out/"scale.png", dpi=150)
    plt.close(fig)


def run_all(out):
    import subprocess

    exp = Experiment()
    run_control(exp)
    print("A complete", flush=True)
    for cap in (0, 11, 16, 30):
        p = competition()
        p = replace(p, resources={"pool": cap},
                    reference={"normal": {"A": min(10, cap), "B": min(10, max(0, cap-10))}})
        exp.compare("B", f"shared_cap{cap}", p)
    p = fleet()
    alternative = heuristic(replace(p, reference={}), mode="strong")
    exp.compare("C", "vehicle_exclusivity", p, extra={"strong_from_empty": alternative})
    run_onward(exp)
    print("B–E and H–I complete", flush=True)
    for name, independent in (("joint", False), ("independent_counterfactual", True)):
        p = correlated(independent)
        exp.compare("F", name, p)
        exp.notes[f"F_{name}"] = {
            "joint_closure_probability": sum(s.probability for s in p.active
                if all(key in s.conditions for key in ("normal-A", "normal-B"))),
            "any_closure_probability": sum(s.probability for s in p.active
                if any(key in s.conditions for key in ("normal-A", "normal-B"))),
        }
    p = control(.3)
    trained, _ = exp.compare("G", "nominal", p)
    cold = cold_case(p)
    exp.record("G", "cold", cold, "milp_frozen_nominal", trained.plan, None)
    exp.compare("G", "cold", cold)
    run_data_quality(exp)
    run_forecast(exp)
    print("F–G and J–K complete", flush=True)
    for size in L_SIZES:
        proc = subprocess.run([sys.executable, "-m", "research.experiments_stage2",
                               "--scale-worker", str(size)], check=True, capture_output=True,
                              text=True)
        exp.rows.extend(json.loads(proc.stdout))
        print(f"L {size} complete", flush=True)
    write_outputs(out, exp)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path,
                        default=Path(__file__).with_name("results_stage2"))
    parser.add_argument("--scale-worker", type=int, choices=L_SIZES, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.scale_worker:
        print(json.dumps(scale_worker(args.scale_worker), allow_nan=False))
    else:
        run_all(args.out)


if __name__ == "__main__":
    main()
