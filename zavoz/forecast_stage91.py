"""A frozen in-season comparison and a temperature-sum ice sensitivity baseline."""
from datetime import date, timedelta
from math import isfinite

from .domain import InvalidInput
from .forecast_stage9 import END, HORIZONS, _historical_pairs, _phase_backtest, _water_models

VALIDATE_FROM = date(2026, 8, 1)
TEST_FROM = date(2026, 9, 1)
DAY = timedelta(days=1)


def river_season_comparison(gauge):
    """Same-gauge/source split with frozen parameters. 2026 is an inspected archive."""
    result = {}
    for horizon in HORIZONS:
        models = _water_models(gauge, horizon, None, train_before=VALIDATE_FROM)
        result[str(horizon)] = {
            "training_pairs": len(_historical_pairs(gauge, horizon, None, train_before=VALIDATE_FROM)),
            "validation": _phase_backtest(gauge, horizon, models, VALIDATE_FROM, TEST_FROM - DAY,
                                          depth=False, weather=None),
            "archive_replay": _phase_backtest(gauge, horizon, models, TEST_FROM, END, depth=False, weather=None),
        }
    return result


def ice_degree_days(history, cut, horizon, *, initial_state, freeze_c_days=15, thaw_c_days=24):
    """Prescribed degree-day sensitivity with persistence air forecast, not an ice classifier."""
    if type(horizon) is not int or horizon not in HORIZONS or initial_state not in {"open_water", "ice_cover"}:
        raise InvalidInput("ice scenario requires a known initial state and horizon 1–3")
    if not all(isfinite(value) and value > 0 for value in (freeze_c_days, thaw_c_days)):
        raise InvalidInput("degree-day thresholds must be positive")
    days = [cut - offset * DAY for offset in range(13, -1, -1)]
    rows = [history.rows.get(day) for day in days]
    if any(row is None or row.published > cut for row in rows):
        return {"status": "unavailable", "reason": "14 dated air temperatures unavailable at cut", "points": []}
    state = initial_state
    freeze = thaw = 0.0
    points = []
    # For future dates, repeat the last observed temperature as an explicit weather assumption.
    for day, value in enumerate([row.air_c for row in rows] + [rows[-1].air_c] * horizon):
        freeze = max(0.0, freeze - value) if state == "open_water" else 0.0
        thaw = max(0.0, thaw + value) if state == "ice_cover" else 0.0
        event = None
        if state == "open_water" and freeze >= freeze_c_days:
            state, event, freeze = "ice_cover", "freeze_up", 0.0
        elif state == "ice_cover" and thaw >= thaw_c_days:
            state, event, thaw = "open_water", "breakup", 0.0
        lead = day - len(rows) + 1
        if lead > 0:
            points.append({"horizon_days": lead, "target_date": str(cut + lead * DAY),
                           "scenario_state": event or state, "air_temperature_assumption_c": value,
                           "hazardous_ice_probability": None})
    return {"status": "scenario", "provenance": "UNCALIBRATED_DEGREE_DAY_SENSITIVITY",
            "freeze_threshold_c_days": freeze_c_days, "thaw_threshold_c_days": thaw_c_days, "points": points}
