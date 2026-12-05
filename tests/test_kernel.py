from dataclasses import replace

import pytest

from zavoz.domain import InvalidInput
from zavoz.examples import control, onward
from zavoz.optimization import solve
from zavoz.simulation import evaluate


@pytest.mark.parametrize("p,base,optimal,missed", [
    (0, 200000, 200000, 0), (0.1, 260000, 272000, 1.5),
    (0.3, 380000, 348000, 4.5), (1, 800000, 600000, 15),
])
def test_control(p, base, optimal, missed):
    problem = control(probability=p)
    reference = evaluate(problem, problem.reference)
    result = solve(problem)
    assert (reference.cost, reference.shortage) == (base, missed)
    assert reference.probability == p
    assert (result.evaluation.cost, result.evaluation.shortage) == (optimal, 0)
    assert result.status == "optimal"


def test_in_transit_cannot_use_past_slot_or_teleport():
    problem = onward()
    result = solve(problem)
    assert result.evaluation.shortage == 0
    branch = next(s for s in problem.scenarios if s.id == "closed")
    assert result.plan[branch.id]["reserve"] == 10
    assert result.plan[branch.id].get("river", 0) == 0
    assert result.evaluation.branches[branch.id].sites["A"].arrivals[4] == 10


def test_stale_observation_is_rejected():
    problem = onward()
    broken = replace(problem, sites=(replace(problem.sites[0], observed_at=-20),))
    with pytest.raises(InvalidInput, match="stale"):
        solve(broken)
