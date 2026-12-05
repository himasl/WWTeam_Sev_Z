"""Operational criticality at a dated cut, separate from the legal cargo category."""

from .domain import Network, demand, tick

POLICY = "criticality_v1"


def assess(problem):
    """Classify receivers using opening stock and published demand at the cut.

    A route is an opportunity if it is physically open and has positive candidate
    capacity in every active branch. Competition and the budget are solved later.
    """
    next_arrivals = {}
    alternatives = {}
    network = Network(problem)
    for route in sorted(problem.routes, key=lambda route: route.id):
        journeys = [network.journey(route, scene) for scene in problem.active]
        if not all(journeys):
            continue
        if any(journey.arrival < tick(problem.first_day) or journey.lot.quantity == 0
               or any(move.capacity == 0 or move.leg.resource is not None
                      and problem.resources[move.leg.resource] == 0 for move in journey.movements)
               for journey in journeys):
            continue
        site = journeys[0].site
        latest = max(journey.arrival for journey in journeys)
        next_arrivals[site] = min(next_arrivals.get(site, latest), latest)
        legs = {move.leg.id:move.leg for move in journeys[0].movements}
        alternatives.setdefault(site, []).append({
            "route_id":route.id, "arrival_tick_latest":latest,
            "variable_rub_per_t":sum(leg.cost for leg in legs.values()),
            "activation_rub":sum(leg.fixed_cost for leg in legs.values()),
            "approval":route.approval,
        })
    rows = {}
    for site in sorted(problem.sites, key=lambda site: site.id):
        days = range(problem.first_day, problem.days + 1)
        used = 0
        first = None
        before = None
        arrival = next_arrivals.get(site.id)
        for day in days:
            used += site.demand[day - 1]
            if used > site.stock and first is None:
                first = day
            if arrival is not None and tick(day) + 1 < arrival:
                before = max(0, used - site.stock)
        due = site.due_day
        urgent = first == problem.first_day
        delayed = first is not None and arrival is not None and tick(first) + 1 < arrival
        late_due = (due is not None and site.commitment > 0 and arrival is not None
                    and arrival > tick(due, after=True))
        reasons = []
        if urgent:
            reasons.append("first_day_shortage")
        if delayed:
            reasons.append("shortage_before_candidate")
        if late_due:
            reasons.append("candidate_after_due_day")
        no_candidate_shortage = first is not None and arrival is None
        if no_candidate_shortage:
            reasons.append("shortage_without_candidate")
        elif arrival is None:
            reasons.append("no_confirmed_candidate")
        rows[site.id] = {
            "class":"critical" if urgent or delayed or late_due or no_candidate_shortage else "standard",
            "reasons":reasons, "stock_t":site.stock, "demand_t_by_day":site.demand[problem.first_day - 1:],
            "days_of_cover":first - problem.first_day if first is not None else
                            len(days) if used else None,
            "cover_reaches_horizon":bool(used and first is None),
            "first_deficit_day":first, "candidate_arrival_tick":arrival,
            "deficit_before_candidate_t":(before or 0) if arrival is not None else None,
            "capacity_t":site.capacity, "reserve_t":site.reserve,
            "mandatory_t":site.mandatory, "commitment_t":site.commitment, "due_day":due,
            "alternatives":alternatives.get(site.id, []),
        }
    return {"schema":"zavoz.criticality.v1", "policy":POLICY, "status":"ASSUMPTION",
            "source":"published-in-snapshot stock, base demand and confirmed candidate schedule",
            "as_of_tick":problem.as_of, "budget_rub":problem.budget,
            "sunk_rub":sum(lot.sunk for lot in problem.lots), "guard_reference":problem.guard_reference,
            "legal_cargo_category":None, "cargo_category_status":"unconfirmed",
            "operationally_authorized":False, "sites":rows}


def critical_ids(problem):
    if problem.operational_policy != POLICY:
        return frozenset()
    return frozenset(key for key, row in assess(problem)["sites"].items()
                     if row["class"] == "critical")


def critical_service(problem, evaluation, sites):
    """Reconstruct service levels from independently executed site shortfalls."""
    worst = expected = 0.0
    for scene in problem.active:
        branch = evaluation.branches[scene.id]
        for site in problem.sites:
            if site.id not in sites:
                continue
            row = branch.sites[site.id]
            total = sum(demand(scene, site)[problem.first_day - 1:])
            if total:
                worst = max(worst, row.shortage / total)
            expected += scene.probability * row.shortage
    return worst, expected


def policy_score(problem, evaluation, sites=None):
    levels = (evaluation.worst, evaluation.shortage, evaluation.targets,
              evaluation.cost, evaluation.changes)
    if problem.operational_policy == POLICY:
        levels = (*critical_service(problem, evaluation, critical_ids(problem) if sites is None else sites), *levels)
    return levels
