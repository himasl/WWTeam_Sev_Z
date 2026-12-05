from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from research.stage51_decisions import navigation_demo, run
from zavoz.domain import InvalidInput
from zavoz.navigation_stage51 import (
    ChannelDepth, Direction, Notice, VesselProfile, Window, check_passage, ice_error_bounds, ice_status,
)
from zavoz.risk_stage51 import warning_economics

NOW = datetime(2026, 9, 21, tzinfo=timezone.utc)
TRANSIT = Window(NOW + timedelta(hours=12), NOW + timedelta(hours=18))
REACH = Direction("reach", "upstream")
PROFILE = VesselProfile("vessel-1", ((0, 90), (25, 115), (60, 160)), 15, "synthetic")


def example(**changes):
    defaults = {"as_of": NOW, "trip": TRANSIT, "reach": REACH, "vessel": PROFILE, "load_t": 40,
                "notices": (Notice(REACH, TRANSIT, NOW, "open", "authority"),),
                "depths": (ChannelDepth(REACH, TRANSIT, NOW, 150, "survey"),)}
    return check_passage(**(defaults | changes))


def test_physical_load_limit_and_later_finitedepth():
    measured = example()
    assert measured["status"] == "scenario_available"
    assert measured["maximum_load_t"] == 40
    assert not measured["authorizes_navigation"]
    assert example(load_t=41)["status"] == "restricted"
    lower_window = Window(TRANSIT.starts + timedelta(hours=1), TRANSIT.ends)
    depth = ChannelDepth(REACH, lower_window, NOW, 125, "local shoal")
    assert example(depths=(depth,))["status"] == "unknown"
    assert example(depths=(ChannelDepth(REACH, TRANSIT, NOW, 150, "survey"), depth))["status"] == "restricted"
    with pytest.raises(InvalidInput, match="physical depth"):
        ChannelDepth(REACH, TRANSIT, NOW, 150, "survey", unit="m")


def test_official_closure_wins_after_publication_and_missing_inputs_block():
    opened = Notice(REACH, TRANSIT, NOW, "open", "authority")
    closed = Notice(REACH, TRANSIT, NOW + timedelta(hours=1), "closed", "decision")
    assert example(notices=(opened, closed), forecast_alert=True)["status"] == "scenario_available"
    assert example(notices=(opened, closed), as_of=closed.available_at)["status"] == "closed"
    assert example(depths=())["status"] == "unknown"
    assert example(notices=())["status"] == "unknown"
    assert example(notices=(replace(opened, state="restricted"),))["status"] == "unknown"
    assert example(notices=(replace(opened, max_draft_cm=120),))["status"] == "restricted"


def test_ice_interval_is_not_point_or_missing_event():
    first = date(2026, 10, 12)
    last = date(2026, 10, 8)
    assert ice_error_bounds(first, first, last)["absolute_error_days"] == [0, 3]
    assert ice_error_bounds(date(2026, 10, 7), first, last)["signed_error_days"] == [-5, -2]
    assert ice_error_bounds(first, first_with_event=first) is None
    with pytest.raises(InvalidInput, match="inconsistent"):
        ice_error_bounds(first, first, first)
    late = {"available_at": "2026-10-10", "status": "published_external_forecast",
            "valid_time": "2026-10-14"}
    assert ice_status([late], date(2026, 10, 9))["status"] == "unverified"
    assert ice_status([late], date(2026, 10, 10))["status"] == "external_forecast_available"


def test_warning_threshold_uses_matched_outcomes_and_reservation():
    baseline = {"clear": {"cost_rub": 204000, "shortage_t": 0},
                "stress": {"cost_rub": 72000, "shortage_t": 14}}
    early = {"clear": {"cost_rub": 316000, "shortage_t": 0},
             "stress": {"cost_rub": 316000, "shortage_t": 0}}
    result = warning_economics(baseline, early, 30000, (0, .5, 1))
    assert result["indifference_stress_weight"] == pytest.approx(112 / 288)
    assert result["delta_clear_rub"] == 112000
    assert [row["delta_rub"] for row in result["sensitivity"]] == [112000, -32000, -176000]
    assert warning_economics(baseline, early, 0, (.5,))["indifference_stress_weight"] is None
    for restriction in ({"reserve_available": False}, {"booking_window_open": False}):
        closed = warning_economics(baseline, early, 30000, (.5,), **restriction)
        assert not closed["sensitivity"][0]["action_allowed"] and closed["indifference_stress_weight"] is None
    with pytest.raises(InvalidInput, match="stress weights"):
        warning_economics(baseline, early, 30000, (-.01,))


def test_real_kernel_replay_retains_official_cut_and_risk_separation():
    artifact = run()
    case = artifact["by_cut"]["2026-09-21"]["external"]
    early = case["strategies"]["milp"]["outcomes"]
    assert early["stress"]["delivered_t"] == 40 and early["stress"]["shortage_t"] == 0
    assert early["correlated"]["shortage_t"] > 0
    stats = case["conditional_outcomes"]
    assert stats["natural_restriction"]["probability"] is None and not stats["calibrated"]
    assert all(r["delivery_eta"]["status"] == "conditional_simulated_day_bounds"
               for r in stats["recipients"].values())
    assert all(row["policy"]["signal"]["state"] == "confirmed_restriction"
               for row in artifact["by_cut"]["2026-09-25"].values())
    assert navigation_demo()["published_closure"]["status"] == "closed"
