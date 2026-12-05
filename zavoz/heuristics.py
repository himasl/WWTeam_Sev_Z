"""Policies operating on the same scenario information groups as the MILP."""

from time import perf_counter

from .criticality import POLICY, critical_ids, policy_score
from .domain import InfeasiblePlan, Network, history, tick, validate
from .simulation import evaluate


def fixed(p):
    """Project unlocked reference bookings onto confirmed route-level availability."""
    plan = {s.id: dict(p.reference.get(s.id, {})) for s in p.active}
    network = Network(p)
    for r in p.routes:
        if r.id in p.locks:
            continue
        limits = {}
        for s in p.active:
            journey = network.journey(r, s)
            key = history(p, s, r)
            capacity = 0
            if journey is not None and journey.arrival >= tick(p.first_day):
                capacity = min(m.capacity for m in journey.movements)
            limits[key] = min(capacity, limits.get(key, capacity))
        for s in p.active:
            orders = plan[s.id]
            allowed = min(orders.get(r.id, 0), limits[history(p, s, r)])
            if allowed:
                orders[r.id] = allowed
            else:
                orders.pop(r.id, None)
    return plan


def optional_score(p, evaluation, critical=None):
    hard = sum(s.probability * sum(
        max(0, site.mandatory-evaluation.branches[s.id].sites[site.id].delivered)
        for site in p.sites) for s in p.active)
    return (hard, *policy_score(p, evaluation, critical))


def _reallocate(p, route, group, plan, amount, network):
    draft = {key: orders.copy() for key, orders in plan.items()}
    lot = network.lots[route.lot]
    for scene in group:
        orders = draft[scene.id]
        assigned = sum(vol for key, vol in orders.items()
                       if network.routes[key].lot == lot.id)
        release = max(0, assigned + amount - lot.quantity)
        movable = sorted((key for key in orders if key != route.id
                          and key not in p.locks and network.routes[key].lot == lot.id
                          and network.routes[key].book >= route.book),
                         key=lambda key: (-network.routes[key].book, key))
        for key in movable:
            take = min(release, orders[key])
            orders[key] -= take
            release -= take
        if release:
            return None
        orders[route.id] = orders.get(route.id, 0)+amount
    return draft


def heuristic(p, *, mode="strong", rounds=24, wall_deadline=None):
    validate(p)
    network = Network(p)
    plan = fixed(p)
    groups = []
    for route in p.routes:
        by_history = {}
        for s in p.active:
            by_history.setdefault(history(p, s, route), []).append(s)
        for group in by_history.values():
            journeys = [network.journey(route, s) for s in group]
            enabled = all(journeys)
            if not enabled and route.id not in p.locks:
                for scene in group:
                    plan[scene.id].pop(route.id, None)
            if (not enabled or route.id in p.locks
                or mode == "reactive" and route.book < p.reveal):
                continue
            limits = [m.capacity for j in journeys for m in j.movements]
            limits += [p.resources[m.leg.resource] for j in journeys for m in j.movements
                       if m.leg.resource]
            cap = min(network.lots[route.lot].quantity, *limits)
            groups.append((route, group, journeys[0].site, cap,
                           max(j.arrival for j in journeys)))
    for orders in plan.values():
        orders.update(p.locks)
    critical = critical_ids(p)
    limits = {}
    if p.operational_policy == POLICY:
        from .optimization import baseline_limits

        limits = baseline_limits(p)

    def measure(candidate):
        if candidate is None:
            return None
        try:
            value = evaluate(p, candidate, enforce_contract=False, validate_input=False)
        except InfeasiblePlan:
            return None
        if any(value.branches[scene].sites[site].shortage > bound
               for (scene, site), bound in limits.items()):
            return None
        return optional_score(p, value, critical)
    best = measure(plan)
    if best is None:
        plan = {s.id: dict(p.locks) for s in p.active}
        best = measure(plan)
    if best is None:
        return None
    sites = {x.id: x for x in p.sites}
    flexibility = {site: sum(g[2] == site for g in groups) for site in sites}
    def urgency(group):
        site = sites[group[2]]
        rate = max(site.demand)
        return (site.priority == 0, site.stock/rate if rate else float("inf"),
                group[4], group[0].id)
    groups.sort(key=urgency)
    for _ in range(rounds):
        if wall_deadline is not None and perf_counter() >= wall_deadline:
            break
        pick = None
        for route, group, site, cap, _arrival in groups:
            remaining = cap-max(plan[s.id].get(route.id, 0) for s in group)
            if remaining < 1:
                continue
            need = max(sites[site].demand)
            amounts = sorted({1, remaining, min(remaining, max(1, need))}, reverse=True)
            for amount in amounts:
                if wall_deadline is not None and perf_counter() >= wall_deadline:
                    break
                draft = _reallocate(p, route, group, plan, amount, network)
                rank = measure(draft)
                if rank is None or rank >= best:
                    continue
                ordering = (rank, flexibility[site], route.id)
                if pick is None or ordering < pick[0]:
                    pick = ordering, draft, rank
            if (pick is not None and mode == "stock"
                or wall_deadline is not None and perf_counter() >= wall_deadline):
                break
        if pick is None:
            break
        _, plan, best = pick
    return {s: {key: q for key, q in orders.items() if q}
            for s, orders in plan.items()}
