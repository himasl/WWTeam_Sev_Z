"""Conservative, uncalibrated ice sensitivity from the observed state at the cut."""
from datetime import timedelta
from math import isfinite

DAY = timedelta(days=1)
STATES = {"open_water", "drifting_ice", "freeze_up", "ice_cover", "breakup"}
FREEZE_C_DAYS = 15.0
THAW_C_DAYS = 24.0


def temperature_scenario(rows, cut, horizon):
    """Rows keyed by observation date; caller has already checked availability and duplicates.

    Never infer a state from snow. Persist the last measured air temperature for
    future days. The degree-day thresholds are sensitivity assumptions, not a
    physical navigation rule or a fitted classifier. Ice observed at the cut
    is never turned into permission to sail within this scenario.
    """
    today = rows.get(cut)
    state = today.ice_state if today else None
    days = [cut - i * DAY for i in range(13, -1, -1)]
    values = [rows[d].air_temperature_c if d in rows else None for d in days]
    if (state not in STATES or any(v is None or not isfinite(v) for v in values)):
        return {"status": "unavailable", "reason": "need_14_temperatures_and_observed_ice_at_cut", "points": []}
    # Accumulate contiguous cold/warm days, starting from the observed current state.
    cold = warm = 0.0
    for value in values:
        cold = cold - value if value < 0 else 0.0
        warm = warm + value if value > 0 else 0.0
    points = []
    for lead in range(1, horizon + 1):
        value = values[-1]
        cold = cold - value if value < 0 else 0.0
        warm = warm + value if value > 0 else 0.0
        if state == "open_water" and cold >= FREEZE_C_DAYS:
            state = "freeze_up"
        elif state == "ice_cover" and warm >= THAW_C_DAYS:
            state = "breakup"
        # Transition states are deliberately held; no reopening from temperatures.
        points.append({"horizon_days": lead, "target_date": str(cut + lead * DAY),
                       "scenario_state": state, "air_temperature_assumption_c": value,
                       "hazardous_ice_probability": None})
    return {"status": "scenario", "reason": "uncalibrated_degree_days", "observed_state_at_cut": today.ice_state,
            "freeze_threshold_c_days": FREEZE_C_DAYS, "thaw_threshold_c_days": THAW_C_DAYS,
            "points": points, "authorizes_navigation": False}
