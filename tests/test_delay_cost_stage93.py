from copy import deepcopy
from datetime import date

from research.delay_cost_stage93 import DEPTH_CSV, depths_as_of, first_warning, load_corridor


def test_first_demo_main_restriction_uses_rech22_bulletins():
    assert first_warning(load_corridor(DEPTH_CSV)) == date(2026, 9, 20)


def test_delay_forecast_never_uses_bulletins_after_decision_date():
    source = load_corridor(DEPTH_CSV)
    cut = date(2026, 9, 22)
    expected = depths_as_of(source, cut)
    future_changed = deepcopy(source)
    for reach in future_changed:
        for day in future_changed[reach]:
            if day > cut:
                future_changed[reach][day] += 1000

    assert depths_as_of(future_changed, cut) == expected
    assert 4 not in expected["Усть-Куйга — Северный"]
