"""Small exact checks for the separate versioned service objective."""

from dataclasses import replace
from itertools import product

import pytest

from zavoz.codec import decode, encode
from zavoz.criticality import assess, policy_score
from zavoz.domain import Condition, InfeasiblePlan, Leg, Lot, Problem, Route, Scenario, Site
from zavoz.optimization import baseline_limits, checked_candidate, solve
from zavoz.simulation import evaluate


def small(budget=16, *, closed="confirmed", early=0, later=4, mandatory=0, locked=False):
    return Problem(
        "priority-fixture", 2,
        (Site("a", early, (4, 0), 8, priority=1, mandatory=mandatory),
         Site("b", later, (4, 4), 8, priority=1)),
        (Lot("fuel", "pier", 4, sunk=999),),
        (Leg("a", "pier", "a", 1, 3, 4, 3, fixed_cost=4, draft_cm=100, allowed_cm=110),
         Leg("b", "pier", "b", 1, 3, 4, 1, fixed_cost=1, draft_cm=80, allowed_cm=110)),
        (Route("a", "fuel", ("a",), 0), Route("b", "fuel", ("b",), 0)),
        (Scenario("case", 1, "signal", {"a": Condition(closed)}),),
        budget=budget, reference={"case": {"b": 4}} if locked else {},
        locks={"b":4} if locked else {}, operational_policy="criticality_v1",
    )


def exhaustive(problem):
    guard = baseline_limits(problem)
    outcomes = []
    for a,b in product(range(5), repeat=2):
        orders = {"case":{"a":a,"b":b}}
        try:
            outcome = checked_candidate(problem, orders, guard, None)
        except InfeasiblePlan:
            continue
        outcomes.append(policy_score(problem, outcome))
    return min(outcomes, default=None)


@pytest.mark.parametrize("budget", [0, 5, 6, 12, 16, 25])
def test_vector_matches_exhaustive_under_budget(budget):
    problem = small(budget)
    answer = solve(problem)
    assert answer.status == "optimal"
    assert policy_score(problem, answer.evaluation) == exhaustive(problem)
    assert answer.evaluation.branches["case"].cost <= budget
    assert answer.evaluation.branches["case"].sunk == 999


def test_urgent_before_cheaper_equal_category_and_swap():
    problem = small(16)
    assert solve(problem).plan == {"case":{"a":4}}
    assert assess(problem)["sites"]["a"]["class"] == "critical"
    assert assess(problem)["sites"]["b"]["class"] == "standard"
    swapped = small(16, early=4, later=0)
    assert assess(swapped)["sites"]["b"]["class"] == "critical"
    assert solve(swapped).plan == {"case":{"b":4}}
    same = small(16, later=0)
    assert {row["class"] for row in assess(same)["sites"].values()} == {"critical"}
    reversed_rows = replace(same, sites=tuple(reversed(same.sites)), legs=tuple(reversed(same.legs)),
                            routes=tuple(reversed(same.routes)))
    assert policy_score(same, solve(same).evaluation) == policy_score(reversed_rows, solve(reversed_rows).evaluation)


def test_locks_and_hard_infeasibility_with_separate_reasons():
    assert solve(small(16, locked=True)).plan == {"case":{"b":4}}
    assert exhaustive(small(0, mandatory=1)) is None
    assert solve(small(0, mandatory=1)).status == "infeasible"
    assert solve(small(16, closed="closed", mandatory=1)).status == "infeasible"
    assert solve(small(16, closed="unknown")).plan == {"case":{"b":4}}
    for leg in (replace(small().legs[0], draft_cm=150, allowed_cm=0),
                replace(small().legs[0], status="unknown"),
                replace(small().legs[0], draft_cm=0, allowed_cm=0)):
        problem = replace(small(), legs=(leg, small().legs[1]))
        assert not solve(problem).plan["case"].get("a")
        with pytest.raises(InfeasiblePlan):
            evaluate(problem, {"case":{"a":4}})


def test_dated_cover_and_policy_absence_roundtrip():
    problem = small()
    no_demand = replace(problem.sites[0], demand=(0,0))
    p = replace(problem, sites=(no_demand,*problem.sites[1:]))
    row = assess(p)["sites"]["a"]
    assert row["days_of_cover"] is None and row["first_deficit_day"] is None
    assert row["class"] == "standard"
    raw = encode(replace(p, operational_policy=None))
    assert "operational_policy" not in raw
    import json
    assert encode(decode(json.loads(raw))) == raw


def test_branch_limit_is_not_an_expected_budget():
    p = replace(small(12), scenarios=(Scenario("clear",.75,"clear"), Scenario("stressed",.25,"stressed")),
                routes=tuple(replace(route, book=1) for route in small().routes),
                reveal=1)
    averaged = {"clear":{"b":4},"stressed":{"a":4}}
    assert .75*5+.25*16 < p.budget
    with pytest.raises(InfeasiblePlan, match="budget"):
        evaluate(p, averaged)
    result = solve(p)
    assert result.status == "optimal" and all(row.cost <= 12 for row in result.evaluation.branches.values())


def test_no_expired_booking_without_lock():
    base = small()
    p = replace(base, as_of=3, lots=(replace(base.lots[0],release=3),),
            sites=tuple(replace(site,observed_at=3) for site in base.sites),
            legs=tuple(replace(leg,depart=3,arrive=4) for leg in base.legs))
    assert solve(p).plan == {"case":{}}
    with pytest.raises(InfeasiblePlan,match="expired"):
        evaluate(p, {"case":{"a":1}})


def test_depleted_reserve_is_absent_from_candidate_explanation():
    base = small()
    p = replace(base, legs=(replace(base.legs[0],resource="reserve"),base.legs[1]), resources={"reserve":0})
    assessment = assess(p)["sites"]["a"]
    assert assessment["candidate_arrival_tick"] is None
    assert assessment["alternatives"] == []
    assert solve(p).plan == {"case":{"b":4}}


def test_deadline_preserves_critical_service_not_only_total():
    from zavoz.planning import decision_window

    base = small(16, early=2, later=4)
    p = replace(base, lots=(replace(base.lots[0],quantity=2),),
        legs=(base.legs[0],replace(base.legs[1],depart=4,arrive=6)),
        routes=(base.routes[0],replace(base.routes[1],book=3)))
    solution = solve(p)
    assert solution.plan == {"case":{"a":2}}
    levels = policy_score(p, solution.evaluation)[:4]
    assert solve(p, earliest=3, service_limit=levels).status == "infeasible"
    assert decision_window(p, solution, all_clear=False)["latest"] == 0
