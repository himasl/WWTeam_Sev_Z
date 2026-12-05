"""Measure the effect of more equally weighted branches on a prepared Stage 7 case."""

from dataclasses import replace
import json
from statistics import median

from zavoz.corridor import load
from zavoz.optimization import baseline_limits, checked_candidate, solve
from zavoz.pilot import build_problem
from zavoz.service.profiles import load_profile
from zavoz.stage7_cases import build_priority_case, fixture

from .stage7_priority import ROOT


def main():
    profile = load_profile(ROOT / 'data', 'lorp')
    base, _ = build_problem(load(profile.root), 'early')
    original = build_priority_case(base, fixture('lorp', profile.corridor_id), 72_000)
    branch, = original.active
    measurements = []
    for count in (2, 5, 10):
        scenarios = tuple(replace(branch, id=f'replicate-{i}', probability=1/count) for i in range(count))
        reference = {scenario.id: original.reference[branch.id] for scenario in scenarios}
        problem = replace(original, version=f'{original.version}:size-check:{count}',
                          scenarios=scenarios, reference=reference)
        limits = baseline_limits(problem)
        builds, solves = [], []
        for _ in range(5):
            result = solve(problem, time_limit=4)
            if result.status != 'optimal' or result.plan is None:
                raise RuntimeError(f'{count} branches: {result.status}')
            evaluation = checked_candidate(problem, result.plan, limits, None, bind_snapshot=True)
            assert all(branch.cost == 70_500 for branch in evaluation.branches.values())
            builds.append(result.build_seconds)
            solves.append(result.solve_seconds)
        measurements.append({'branches':count, 'build_seconds':builds, 'solve_seconds':solves,
                             'median_build_seconds':median(builds), 'median_solve_seconds':median(solves),
                             'verified_branch_cost_rub':70_500})
    print(json.dumps({'scope':'replicated equally weighted branches with the same signal and conditions',
                      'profile':'lorp', 'receivers':len(original.sites), 'legs':len(original.legs),
                      'routes':len(original.routes), 'repetitions_per_size':5,
                      'time_limit_seconds':4, 'results':measurements}, indent=2))


if __name__ == '__main__':
    main()
