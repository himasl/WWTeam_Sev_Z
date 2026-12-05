"""Operational outputs, decision cutoffs and explicit observed checkpoints."""

from collections import Counter
from dataclasses import asdict, dataclass, replace

from .criticality import POLICY, policy_score
from .domain import Condition, InfeasiblePlan, InvalidInput, Lot, Problem, indexed, nonnegative, tick, validate
from .heuristics import fixed, heuristic
from .optimization import solve
from .simulation import evaluate, snapshot_hash


def compare(p, *, time_limit=30, rounds=24):
    candidates = {
        "fixed": fixed(p),
        "reactive": heuristic(p, mode="reactive", rounds=rounds),
        "stock": heuristic(p, mode="stock", rounds=rounds),
        "strong": heuristic(p, mode="strong", rounds=rounds),
    }
    result = solve(p, time_limit=time_limit, fallback=candidates["strong"])
    candidates["milp"] = result.plan
    evaluations = {}
    for key, candidate in candidates.items():
        if candidate is None:
            continue
        try:
            evaluations[key] = evaluate(p, candidate, enforce_contract=False)
        except InfeasiblePlan:
            continue
    return result, candidates, evaluations


def decision_window(p: Problem, result=None, *, time_limit=10,
                    all_clear=True):
    """Latest listed booking tick preserving target service if no new action precedes it."""
    result = result or solve(p, time_limit=time_limit)
    if result.evaluation is None:
        return {"status": "unknown", "latest": None, "remaining": None}
    count = 4 if p.operational_policy == POLICY else 2
    service = policy_score(p, result.evaluation)[:count]
    if all_clear and result.evaluation.shortage != 0:
        return {"status": "no_zero_shortage_plan" if result.status == "optimal"
                else "unknown", "latest": None, "remaining": None}
    significant = next((s for s in p.sites if s.priority), None)
    if significant is None or not p.routes:
        return {"status": "not_applicable", "latest": None, "remaining": None}
    dates = sorted({r.book for r in p.routes
                    if r.book >= p.as_of and r.id not in p.locks})
    if not dates:
        return {"status": "no_unlocked_slots", "latest": None, "remaining": None}
    beyond = solve(p, time_limit=time_limit, earliest=dates[-1]+1, service_limit=service)
    if beyond.evaluation is not None:
        return {"status": "no_action_required", "latest": None, "remaining": None}
    uncertain_later = beyond.status not in ("optimal", "infeasible")
    for date in reversed(dates):
        trial = solve(p, time_limit=time_limit, earliest=date, service_limit=service)
        if trial.evaluation is not None:
            return {"status": "feasible_lower_bound" if uncertain_later else "verified",
                    "latest": date, "remaining": date-p.as_of,
                    "service_limit": service}
        uncertain_later |= trial.status not in ("optimal", "infeasible")
    return {"status": "unknown" if uncertain_later else "window_closed",
            "latest": None, "remaining": None}


def risk(p, evaluation):
    if evaluation is None:
        return {}
    output = {}
    for site in p.sites:
        def first(seq, condition):
            return next((d for d in range(p.first_day, p.days+1)
                         if condition(seq[d])), None)
        values = [(s.probability, evaluation.branches[s.id].sites[site.id])
                  for s in p.active]
        dates = [(w, first(x.missed, lambda v: v > 0)) for w, x in values]
        prob = sum(w for w, d in dates if d is not None)
        output[site.id] = {
            "probability_deficit": prob,
            "expected_shortage_t": sum(w*x.shortage for w, x in values),
            "expected_duration_days": sum(w*sum(v > 0 for v in x.missed) for w, x in values),
            "expected_start_day_given_deficit": (
                sum(w*d for w, d in dates if d is not None)/prob if prob else None
            ),
            "first_zero_stock_day": {s.id: first(evaluation.branches[s.id].sites[
                site.id].stock, lambda v: v == 0) for s in p.active},
            "expected_tonnes_on_time": sum(w*x.on_time for w, x in values),
            "on_time_share_of_commitment": (
                sum(w*min(site.commitment, x.on_time) for w, x in values)
                / site.commitment if site.commitment else None
            ),
            "minimum_stock": min(min(x.stock[p.first_day:]) for _, x in values),
            "expected_terminal_stock_t": sum(w*x.stock[-1] for w, x in values),
            "expected_contract_gap_t": sum(w*x.contract_gap for w, x in values),
            "expected_reserve_gap_tonne_days": sum(w*x.reserve_gap for w, x in values),
            "expected_terminal_gap_t": sum(w*x.terminal_gap for w, x in values),
        }
    return output


def transport_risk(p):
    """Compare originally intended route traits against the scenario schedules."""
    from .domain import Network
    net = Network(p)
    nominal = p.reference.get("normal", next(iter(p.reference.values()), {}))
    reference_keys = [key for key, q in nominal.items() if q and key in net.routes]
    out = {}
    for key in reference_keys:
        route = net.routes[key]
        out[key] = {"unavailable_probability": 0., "late_probability": 0.,
                    "capacity_loss_probability": 0.}
        for s in p.active:
            j = net.journey(route, s)
            if j is None:
                out[key]["unavailable_probability"] += s.probability
                continue
            if j.arrival > net.legs[route.legs[-1]].arrive:
                out[key]["late_probability"] += s.probability
            capacity = min(m.capacity for m in j.movements)
            if capacity < nominal[key]:
                out[key]["capacity_loss_probability"] += s.probability
                if capacity == 0:
                    out[key]["unavailable_probability"] += s.probability
    return out


def policy_kpis(p, evaluated, reference):
    branches = [(s.probability, evaluated.branches[s.id]) for s in p.active]
    tonnes = sum(w*branch.tonnes for w, branch in branches)
    gaps = [(w, sum(max(0, site.mandatory-branch.sites[site.id].delivered)
                    for site in p.sites)) for w, branch in branches]
    increases = [(s.probability, evaluated.branches[s.id].cost-reference.branches[s.id].cost)
                 for s in p.active] if reference is not None else None
    return {
        "probability_any_deficit": evaluated.probability,
        "expected_sites_with_deficit": sum(
            w*sum(site.shortage > 0 for site in branch.sites.values())
            for w, branch in branches),
        "worst_relative_deficit": evaluated.worst,
        "expected_rubles_per_delivered_tonne": evaluated.cost/tonnes if tonnes else None,
        "expected_extra_rubles_vs_reference": (
            evaluated.cost-reference.cost if reference is not None else None
        ),
        "probability_cost_increase_vs_reference": (
            sum(w for w, delta in increases if delta > 0) if increases is not None else None
        ),
        "expected_positive_cost_overrun": (
            sum(w*max(0, delta) for w, delta in increases) if increases is not None else None
        ),
        "expected_mandatory_gap_t": sum(w*gap for w, gap in gaps),
        "complies_with_mandatory": all(not gap for _, gap in gaps),
    }


def report(p, *, time_limit=30, with_window=True):
    result, candidates, values = compare(p, time_limit=time_limit)
    routes = indexed(p.routes)
    alterations = []
    for scene, orders in (result.plan or {}).items():
        base = p.reference.get(scene, {})
        for key in sorted(orders.keys() | base.keys()):
            before, after = base.get(key, 0), orders.get(key, 0)
            if before != after:
                route = routes[key]
                alterations.append({"scenario": scene, "route": key, "before_t": before,
                                    "after_t": after, "future_legs": route.legs,
                                    "approval": route.approval, "book_tick": route.book,
                                    "site": indexed(p.legs)[route.legs[-1]].target})
    checksum = snapshot_hash(p)
    return {
        "schema": "zavoz.plan.v1", "data_version": p.version, "snapshot_sha256": checksum,
        "units": p.units, "provenance": p.provenance, "as_of": p.as_of,
        "previous_version": p.previous_version, "reconciled": p.reconciled,
        "original": p.reference, "recommended": result.plan, "alternatives": candidates,
        "reference_execution": {
            "policy": "unlocked route groups reduced to confirmed route capacity; no unmodeled cancellation fee",
            "independently_simulated": "fixed" in values,
            "cancelled_t": {
                s.id: {key: q-candidates["fixed"][s.id].get(key, 0)
                       for key, q in p.reference.get(s.id, {}).items()
                       if q > candidates["fixed"][s.id].get(key, 0)}
                for s in p.active
            },
        },
        "locks": p.locks, "budget_rub": p.budget,
        "in_transit": [asdict(x) for x in p.lots if x.performed],
        "metadata": {"information_reveal": p.reveal, "draft_requires_confirmation": True,
                     "scope": "conditional scenario comparison over candidate schedules"},
        "reference_risk": risk(p, values.get("fixed")), "transport_risk": transport_risk(p),
        "recommended_risk": risk(p, result.evaluation), "changes": alterations,
        "reason_evidence": {"reference_shortage_t": (
            values["fixed"].shortage if "fixed" in values else None
        ), "recommended_shortage_t": (
            result.evaluation.shortage if result.evaluation is not None else None
        ), "zero_shortage_proven_impossible_in_candidate_network": (
            result.status == "optimal" and result.evaluation.shortage > 0
        ), "hard_infeasibility": result.status == "infeasible",
            "lower_bound_additional_timely_supply_t_for_selected_plan": {
                key: sum(site.shortage for site in branch.sites.values())
                for key, branch in (result.evaluation.branches.items()
                                    if result.status == "optimal" else ())
            },
        },
        "decision_window": decision_window(p, result, time_limit=time_limit)
                           if with_window else None,
        "solution": asdict(result),
        "comparisons": {key: asdict(value) for key, value in values.items()},
        "strategies_available": {key: key in values for key in candidates},
        "aggregate_risk": {key: policy_kpis(p, value, values.get("fixed"))
                           for key, value in values.items()},
        "validation": "passed" if result.evaluation is not None else "no_checked_plan",
    }


@dataclass(frozen=True)
class Settlement:
    lot: str
    quantity: int
    document: str
    destination: str | None = None


def _observed_arrivals(p, scenario_id, as_of):
    scenes = p.active
    if scenario_id is not None:
        if as_of < p.reveal or scenario_id not in indexed(scenes):
            raise InvalidInput("observed scenario was not available at checkpoint")
        scenes = (indexed(scenes)[scenario_id],)
    arrivals = {}
    for leg in p.legs:
        conditions = [s.conditions.get(leg.id, Condition()) for s in scenes]
        if leg.status == "confirmed" and all(c.status == "confirmed" for c in conditions):
            arrivals[leg.id] = leg.arrive + max(c.delay for c in conditions)
    return arrivals


def _check_cargo_at_cut(p, active, settled, as_of, arrivals):
    old = indexed(p.lots)
    new = indexed(active)
    leg_by_id = indexed(p.legs)
    if len(new) != len(active) or not new.keys() <= old.keys():
        raise InvalidInput("checkpoint lot must uniquely reference an existing lot")
    retired, receipts = Counter(), Counter()
    for row in settled:
        if (row.lot not in old or not row.document or not nonnegative(row.quantity)
            or row.quantity == 0 or row.destination is not None
            and (row.destination not in indexed(p.sites)
                 or old[row.lot].destination not in (None, row.destination))):
            raise InvalidInput("invalid documented cargo settlement")
        retired[row.lot] += row.quantity
        if row.destination is not None:
            receipts[row.lot, row.destination] += row.quantity
    for key, prior in old.items():
        kept = new[key].quantity if key in new else 0
        if kept+retired[key] != prior.quantity:
            raise InvalidInput("checkpoint violates cargo conservation")
        if key not in new:
            continue
        lot = new[key]
        if (lot.destination != prior.destination or lot.sunk < prior.sunk
            or lot.performed[:len(prior.performed)] != prior.performed
            or not nonnegative(lot.release) or lot.release < max(prior.release, as_of)):
            raise InvalidInput("checkpoint rewrites executed transport or release")
        last, ready = prior.node, prior.release
        for leg_id in lot.performed[len(prior.performed):]:
            leg = leg_by_id.get(leg_id)
            if (leg is None or leg.origin != last or leg.depart < ready
                or arrivals.get(leg.id, as_of+1) > as_of):
                raise InvalidInput("checkpoint adds unverified or disconnected executed leg")
            last, ready = leg.target, arrivals[leg.id]
        if lot.node != last:
            raise InvalidInput("checkpoint moves cargo without an executed leg")
    return receipts


def _check_irreversible_bookings(p, routes, locks, lots, receipts, as_of, arrivals):
    earlier, new, positions, legs = (indexed(items) for items in
                                      (p.routes, routes, lots, p.legs))
    remaining_receipts = receipts.copy()
    for key, qty in p.locks.items():
        if qty == 0:
            continue
        route = earlier[key]
        departed = legs[route.legs[0]].depart < as_of
        final = legs[route.legs[-1]]
        if departed and arrivals.get(final.id, as_of+1) <= as_of:
            receipt_key = (route.lot, final.target)
            if remaining_receipts[receipt_key] < qty:
                raise InvalidInput("checkpoint lacks receipt for completed locked booking")
            remaining_receipts[receipt_key] -= qty
            continue
        suffix = route.legs
        if departed:
            lot = positions.get(route.lot)
            if lot is None:
                raise InvalidInput("checkpoint loses locked onward cargo")
            prefix = tuple(leg_id for leg_id in route.legs
                           if arrivals.get(leg_id, as_of+1) <= as_of)
            if not prefix or not all(leg_id in lot.performed for leg_id in prefix):
                raise InvalidInput("locked booking requires a confirmed handoff checkpoint")
            suffix = route.legs[len(prefix):]
            if not suffix or legs[suffix[0]].depart < as_of:
                raise InvalidInput("locked booking is between confirmed handoffs")
        if locks.get(key) != qty or new.get(key) != replace(route, legs=suffix):
            raise InvalidInput("checkpoint changes irreversible locked booking")


def checkpoint(p, *, version, as_of, stocks, lots, locks, scenarios, reveal,
               remaining_mandatory, remaining_commitment, routes=None,
               reference=None, settled=(), observed_scenario=None):
    """Start from partner-confirmed stock and transport progress, never a future trace."""
    if as_of <= p.as_of or set(stocks) != {s.id for s in p.sites}:
        raise InvalidInput("checkpoint needs newer cut and observations for every site")
    if (set(remaining_mandatory) != set(stocks)
        or set(remaining_commitment) != set(stocks)):
        raise InvalidInput("checkpoint requires reconciled remaining commitments")
    lots, settled = tuple(lots), tuple(settled)
    arrivals = _observed_arrivals(p, observed_scenario, as_of)
    receipts = _check_cargo_at_cut(p, lots, settled, as_of, arrivals)
    delivered = Counter()
    for (_, site), quantity in receipts.items():
        delivered[site] += quantity
    if any(remaining_mandatory[s.id] != max(0, s.mandatory-delivered[s.id])
           or remaining_commitment[s.id] != max(0, s.commitment-delivered[s.id])
           for s in p.sites):
        raise InvalidInput("checkpoint changes unreconciled obligations")
    future = tuple(routes if routes is not None else p.routes)
    _check_irreversible_bookings(p, future, locks, lots, receipts, as_of, arrivals)
    new_sites = tuple(replace(s, stock=stocks[s.id], observed_at=as_of,
                              mandatory=remaining_mandatory[s.id],
                              commitment=remaining_commitment[s.id]) for s in p.sites)
    updated = replace(p, version=version, as_of=as_of, sites=new_sites,
                      lots=tuple(lots), locks=dict(locks), scenarios=tuple(scenarios),
                      reveal=reveal, routes=future, reference=reference or {},
                      previous_version=p.version,
                      reconciled=p.reconciled+tuple(
                          (row.lot, row.quantity, row.document, row.destination)
                          for row in settled
                      ))
    validate(updated)
    return updated
