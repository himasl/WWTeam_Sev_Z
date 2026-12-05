from dataclasses import replace
from itertools import product

from hypothesis import given, settings, strategies as st
import pytest

from zavoz.domain import Condition, InfeasiblePlan, InvalidInput, Leg, Lot, Problem, Route, Scenario, Site, tick
from zavoz.examples import control, onward
from zavoz.heuristics import heuristic
from zavoz.optimization import solve
from zavoz.planning import checkpoint, decision_window, report
from zavoz.simulation import evaluate, score


def small(stock, needs, cap, later):
    sites = tuple(Site(k, x, (d, d), 10) for k, x, d in zip("AB", stock, needs))
    legs = (Leg("a", "base", "A", 0, tick(1), cap, 3, resource="f"),
            Leg("b", "base", "B", 0, tick(1), cap, 2, resource="f"),
            Leg("c", "base", "A", tick(1), tick(2), later, 1))
    routes = tuple(Route(l.id, "stock", (l.id,), l.depart) for l in legs)
    return Problem("small", 2, sites, (Lot("stock", "base", cap+later),),
                   legs, routes, (Scenario("common", 0.6, "open"),
                                  Scenario("disrupted", 0.4, "blocked",
                                           {"c": Condition("closed")})),
                   reveal=tick(1), resources={"f": cap})


@settings(max_examples=36, derandomize=True, deadline=None)
@given(st.tuples(st.integers(0, 4), st.integers(0, 4)),
       st.tuples(st.integers(0, 3), st.integers(0, 3)),
       st.integers(0, 4), st.integers(0, 3))
def test_milp_agrees_with_exhaustive_simulation_and_capacity_expansion(stock, needs, cap, later):
    p = small(stock, needs, cap, later)
    scored = []
    for a, b, c in product(range(cap+1), range(cap+1), range(later+1)):
        if a+b > cap:
            continue
        candidate = evaluate(p, {"common": {"a": a, "b": b, "c": c},
                                 "disrupted": {"a": a, "b": b}})
        scored.append(score(candidate))
        for branch in candidate.branches.values():
            for site in p.sites:
                v = branch.sites[site.id]
                assert min(v.stock) >= 0
                assert site.stock + sum(v.arrivals) == v.billed + v.stock[-1]
                assert all(u <= d for u, d in zip(v.missed[1:], site.demand))
    best = solve(p)
    assert best.status == "optimal"
    assert score(best.evaluation) == pytest.approx(min(scored))
    expanded = solve(replace(p, resources={"f": cap+1}))
    assert expanded.evaluation.worst <= best.evaluation.worst + 1e-9
    assert best.plan["common"].get("a", 0) == best.plan["disrupted"].get("a", 0)


@pytest.mark.parametrize("changes,error", [
    ({"storage": {"Yard": 9}}, "storage"),
    ({"budget": 52499}, "budget"),
    ({"lots": (Lot("cargo", "Hub", 9, tick(3)),)}, "oversold"),
    ({"locks": {"reserve": 9}}, "locked"),
])
def test_simulation_blocks_operational_limit_violations(changes, error):
    p = replace(onward(probability=1), **changes)
    with pytest.raises(InfeasiblePlan, match=error):
        evaluate(p, {"closed": {"reserve": 10}})


@pytest.mark.parametrize("state", ["closed", "unknown", "forecast"])
def test_unconfirmed_leg_not_used(state):
    p = onward(probability=1)
    p = replace(p, legs=tuple(replace(l, status=state) if l.id == "road" else l for l in p.legs))
    r = solve(p)
    assert r.status == "optimal"
    assert r.evaluation.shortage == 6
    assert r.plan == {"closed": {}}


@pytest.mark.parametrize("kwargs", [
    {"allowed_cm": 120, "draft_cm": 130}, {"compatible": False},
])
def test_incompatible_road_not_used(kwargs):
    p = onward(probability=1)
    p = replace(p, legs=tuple(replace(l, **kwargs) if l.id == "road" else l for l in p.legs))
    assert solve(p).evaluation.shortage == 6


def test_disallows_double_booking_single_vehicle():
    p = small((0, 0), (1, 1), 10, 0)
    p = replace(p, legs=tuple(replace(l, vehicle="one") for l in p.legs))
    with pytest.raises(InfeasiblePlan, match="overlapping"):
        evaluate(p, {s.id: {"a": 2, "b": 2} for s in p.active})
    r = solve(p)
    assert r.evaluation.shortage == 2


def test_invalid_contract_and_inherently_infeasible():
    with pytest.raises(InvalidInput, match="probabilities"):
        solve(control(1.2))
    assert solve(control(reserve=False)).status == "infeasible"
    assert solve(replace(control(), budget=0)).status == "infeasible"


def test_deadline_and_fallback():
    p = onward(probability=1)
    r = solve(p)
    assert decision_window(p, r)["latest"] == tick(2)
    fallback = solve(p, time_limit=0, fallback=r.plan)
    assert fallback.status == "fallback"
    assert fallback.completed_levels == ()
    invalid = solve(p, time_limit=0, fallback={"closed": {"river": 10}})
    assert invalid.plan is None


def test_timed_arrival_and_terminal_service():
    p = control(probability=1, early_capacity=0)
    r = solve(p)
    assert r.evaluation.branches["failed"].sites["A"].missed[13:16] == (5, 5, 5)
    assert r.evaluation.branches["failed"].sites["A"].stock[-1] == 15
    richer = replace(p, sites=tuple(replace(s, reserve=1, terminal=1) for s in p.sites))
    assert solve(richer).evaluation.targets > 0


def test_rolling_checkpoint_preserves_executed_legs_and_restricts_future_options():
    p = onward(probability=1)
    new = checkpoint(p, version="cut3", as_of=tick(3), stocks={"A": 6},
                     lots=p.lots, locks={}, scenarios=(p.active[0],), reveal=tick(3),
                     remaining_mandatory={"A": 0}, remaining_commitment={"A": 10})
    assert new.lots[0].performed == ("upstream",)
    assert solve(new).evaluation.shortage == 6
    with pytest.raises(InvalidInput, match="rewrites"):
        checkpoint(p, version="broken", as_of=tick(3), stocks={"A": 6},
                   lots=(replace(p.lots[0], performed=()),), locks={},
                   scenarios=(p.active[0],), reveal=tick(3),
                   remaining_mandatory={"A": 0}, remaining_commitment={"A": 10})


def test_strong_control_and_integration():
    p = control()
    result = evaluate(p, heuristic(p, mode="strong"))
    assert result.cost == 348000
    assert result.shortage == 0
    output = report(onward(), with_window=True)
    assert output["validation"] == "passed"
    assert output["reference_risk"]["A"]["probability_deficit"] > 0
    assert output["in_transit"][0]["performed"] == ("upstream",)
    assert any(x["approval"] == "requires_consent" for x in output["changes"])


def test_snapshot_roundtrip_and_missing_input():
    import json
    from zavoz.codec import encode, decode
    p = onward()
    payload = json.loads(encode(p))
    assert decode(payload) == p
    del payload["problem"]["sites"][0]["stock"]
    with pytest.raises(InvalidInput, match="snapshot"):
        decode(payload)


def test_report_distinguishes_on_time_cost_and_missed_demand():
    output = report(control(), with_window=False)
    assert output["comparisons"]["fixed"]["branches"]["failed"]["cost_by_mode"] == {"reserve": 800000}
    assert output["recommended_risk"]["A"]["expected_tonnes_on_time"] == 40
    assert output["reference_risk"]["A"]["probability_deficit"] == .3


def test_invalid_reference_fields():
    with pytest.raises(InvalidInput, match="reference"):
        solve(replace(onward(), reference={"closed": {"imaginary": 1}}))


def test_invalid_contract_reference_cannot_make_a_feasible_task_infeasible():
    p = small((0, 0), (1, 1), 2, 0)
    p = replace(p, sites=(p.sites[0], replace(p.sites[1], mandatory=2)),
                reference={s.id: {"a": 2} for s in p.active})
    result = solve(p)
    assert result.status == "optimal"
    assert result.plan["common"]["b"] == 2


def test_report_marks_reference_with_hard_contract_gap():
    p = small((0, 0), (1, 1), 2, 0)
    p = replace(p, sites=(p.sites[0], replace(p.sites[1], mandatory=2)),
                reference={s.id: {"a": 2} for s in p.active})
    result = report(p, with_window=False)
    assert result["aggregate_risk"]["fixed"]["expected_mandatory_gap_t"] == 2
    assert not result["aggregate_risk"]["fixed"]["complies_with_mandatory"]


def test_vehicle_cannot_teleport_between_nonoverlapping_slots():
    legs = (Leg("a", "base", "A", 0, tick(1), 1, 1, vehicle="V"),
            Leg("b", "elsewhere", "B", tick(1), tick(2), 1, 1, vehicle="V"))
    p = Problem("relocation", 2, (Site("A", 0, (1, 0), 5), Site("B", 0, (0, 1), 5)),
                (Lot("a", "base", 1), Lot("b", "elsewhere", 1)), legs,
                (Route("a", "a", ("a",), 0), Route("b", "b", ("b",), 0)),
                (Scenario("s", 1, "s"),))
    with pytest.raises(InfeasiblePlan, match="vehicle position"):
        evaluate(p, {"s": {"a": 1, "b": 1}})
    assert solve(p).evaluation.shortage == 1
    connected = replace(p, legs=(legs[0], replace(legs[1], origin="A")),
                        lots=(p.lots[0], replace(p.lots[1], node="A")))
    assert solve(connected).evaluation.shortage == 0


def test_checkpoint_preserves_locked_continuation_at_handoff():
    legs = (Leg("a", "base", "hub", 0, 3, 10, 2),
            Leg("b", "hub", "A", 4, 6, 10, 3))
    route = Route("through", "cargo", ("a", "b"), 0)
    p = Problem("locked-handoff", 2, (Site("A", 0, (0, 10), 20, mandatory=10),),
                (Lot("cargo", "base", 10),), legs, (route,),
                (Scenario("s", 1, "s"),), locks={"through": 10})
    params = dict(version="cut", as_of=3, stocks={"A": 0}, scenarios=p.scenarios,
                  reveal=3, remaining_mandatory={"A": 10},
                  remaining_commitment={"A": 0})
    with pytest.raises(InvalidInput, match="cargo conservation"):
        checkpoint(p, lots=(), routes=(), locks={}, **params)
    at_hub = (replace(p.lots[0], node="hub", release=3, performed=("a",), sunk=20),)
    suffix = (replace(route, legs=("b",)),)
    with pytest.raises(InvalidInput, match="locked"):
        checkpoint(p, lots=at_hub, routes=suffix, locks={}, **params)
    updated = checkpoint(p, lots=at_hub, routes=suffix, locks=p.locks, **params)
    choice = solve(updated)
    assert choice.plan == {"s": {"through": 10}}
    assert (choice.evaluation.cost, choice.evaluation.shortage) == (30, 0)


@pytest.mark.parametrize("probability", (1e-6, 1e-12))
def test_rare_noncritical_branch_never_masquerades_as_proven_insufficient(probability):
    legs = (Leg("expensive", "base", "A", 0, tick(1), 1, 100000),
            Leg("cheap", "base", "A", 0, tick(1), 1, 1))
    p = Problem("rare", 1, (Site("A", 0, (0,), 2, priority=0),),
                (Lot("cargo", "base", 1),), legs,
                tuple(Route(leg.id, "cargo", (leg.id,), 0) for leg in legs),
                (Scenario("normal", 1-probability, "common"),
                 Scenario("rare", probability, "common", demand={"A": (1,)})))
    result = solve(p)
    assert result.plan["rare"] == {"cheap": 1}
    assert result.evaluation.shortage == 0
    assert result.status == ("optimal" if probability == 1e-6 else "feasible")


def test_checkpoint_does_not_accept_unknown_executed_leg():
    p = onward(probability=1)
    with pytest.raises(InvalidInput, match="unverified"):
        checkpoint(p, version="fake", as_of=tick(3), stocks={"A": 6},
                   lots=(replace(p.lots[0], node="A",
                                 performed=("upstream", "unknown")),),
                   routes=(), locks={}, scenarios=p.scenarios, reveal=tick(3),
                   remaining_mandatory={"A": 0}, remaining_commitment={"A": 10})


def test_report_preserves_base_risk_when_reference_route_closes():
    p = onward()
    p = replace(p, reference={s.id: {"river": 10} for s in p.active})
    result = report(p, with_window=False)
    assert result["original"]["closed"]["river"] == 10
    assert result["reference_execution"]["cancelled_t"]["closed"]["river"] == 10
    assert result["reference_risk"]["A"]["probability_deficit"] == .4
    assert result["comparisons"]["fixed"]["branches"]["closed"]["sites"]["A"]["delivered"] == 0


def test_checkpoint_cannot_close_a_known_delayed_locked_leg_before_arrival():
    from zavoz.planning import Settlement
    leg = Leg("late", "base", "A", 0, 3, 10, 1)
    p = Problem("delay", 2, (Site("A", 0, (0, 0), 20, mandatory=10),),
                (Lot("lot", "base", 10),), (leg,), (Route("booked", "lot", ("late",), 0),),
                (Scenario("observed", 1, "observed", {"late": Condition(delay=1)}),),
                locks={"booked": 10})
    with pytest.raises(InvalidInput, match="locked"):
        checkpoint(p, version="too-early", as_of=3, stocks={"A": 10},
                   lots=(), routes=(), locks={}, scenarios=p.scenarios, reveal=3,
                   remaining_mandatory={"A": 0}, remaining_commitment={"A": 0},
                   settled=(Settlement("lot", 10, "synthetic-early-receipt", "A"),))


def test_exact_incumbent_tie_uses_cost_after_equal_expected_shortage():
    legs = (Leg("a", "base", "A", 0, 3, 10, 0, vehicle="V", fixed_cost=100),
            Leg("b", "base", "B", 0, 3, 10, 0, vehicle="V", fixed_cost=1))
    p = Problem("exact-tie", 1,
                (Site("A", 0, (0,), 10, priority=0), Site("B", 0, (0,), 10, priority=0)),
                (Lot("lot", "base", 10),), legs,
                tuple(Route(l.id, "lot", (l.id,), 0) for l in legs),
                (Scenario("x", .1, "common", demand={"A": (1,), "B": (10,)}),
                 Scenario("y", .9, "common", demand={"A": (2,), "B": (1,)})))
    result = solve(p)
    assert result.status == "optimal"
    assert result.evaluation.shortage == pytest.approx(1.9)
    assert result.evaluation.cost == 1


@pytest.mark.parametrize("capacity", [0, 4])
def test_reference_projects_reduced_capacity_without_hiding_metrics(capacity):
    p = onward()
    p = replace(p, reference={s.id: {"river": 10} for s in p.active},
                scenarios=(p.scenarios[0], replace(p.scenarios[1],
                           conditions={"river": Condition(capacity=capacity)})))
    output = report(p, with_window=False)
    assert output["reference_execution"]["cancelled_t"]["closed"]["river"] == 10-capacity
    assert output["comparisons"]["fixed"]["branches"]["closed"]["sites"]["A"]["delivered"] == capacity


def test_protect_reference_after_cancelling_an_unavailable_independent_route():
    p = small((0, 0), (1, 1), 2, 0)
    c = Leg("z", "remote", "C", 0, tick(1), 1, 1)
    p = replace(p, sites=p.sites+(Site("C", 0, (0, 0), 2, priority=0),),
                legs=p.legs+(c,), lots=p.lots+(Lot("z", "remote", 1),),
                routes=p.routes+(Route("z", "z", ("z",), 0),),
                scenarios=(p.scenarios[0], replace(p.scenarios[1],
                           conditions=p.scenarios[1].conditions | {"z": Condition("closed")})),
                reference={s.id: {"a": 2, "z": 1} for s in p.active})
    output = report(p, with_window=False)
    assert output["reference_risk"]["A"]["expected_shortage_t"] == 0
    assert output["recommended_risk"]["A"]["expected_shortage_t"] == 0
