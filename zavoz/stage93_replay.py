"""As-of rolling replay of Stage 9.3 corridor depth and demo-vessel limits."""

from datetime import date, timedelta
from pathlib import Path

from .domain import InvalidInput
from .stage93_corridor import (
    DEMO_CLEARANCE_CM, DEMO_D0, DEMO_QMAX, REACHES, SCENARIOS, corridor_rows,
    conservative_forecast_depth, demo_max_load, load_series,
)

START_DATE = date(2026, 9, 15)
END_DATE = date(2026, 9, 30)
HORIZONS = (1, 2, 3)


def _depth_forecast(known, method, days_forward):
    last_date, last_depth = known[-1]
    if method == "persistence" or len(known) < 3:
        return last_depth, method == "trend" and len(known) < 3
    prior_date, prior_depth = known[-3]
    elapsed = (last_date - prior_date).days
    if elapsed <= 0:
        return last_depth, True
    return last_depth + (last_depth - prior_depth) / elapsed * days_forward, False


def _restriction(depth, vessel_class):
    scenario = next((row for row in SCENARIOS if row["id"] == vessel_class), None)
    if scenario is None:
        raise InvalidInput("unknown Stage 9.3 vessel class")
    if vessel_class == "demo-main":
        capacity = demo_max_load(depth)
        return {
            "allowed_load_t": capacity,
            "allowed_load_type": "модель; синтетическая кривая и запас 10 см",
            "status": "closed" if capacity is None else "limited" if capacity < DEMO_QMAX else "full",
        }
    if scenario["source"] == "ТЗ":
        status = "closed" if depth < scenario["d0"] else "capacity_unknown"
        return {
            "allowed_load_t": None,
            "allowed_load_type": "нет данных о профиле грузоподъёмности",
            "status": status,
        }
    raise InvalidInput("sensitivity-only profiles are not selectable")


def _backtest_errors(corridor, decision_date):
    actual = dict(corridor)
    samples = {(method, horizon): [] for method in ("trend", "persistence") for horizon in HORIZONS}
    for index in range(2, len(corridor)):
        issue_date = corridor[index][0]
        if issue_date > decision_date:
            break
        known = corridor[:index + 1]
        for method in ("trend", "persistence"):
            for horizon in HORIZONS:
                target_date = issue_date + timedelta(days=horizon)
                observation = actual.get(target_date)
                if target_date <= decision_date and observation is not None:
                    prediction, _ = _depth_forecast(known, method, horizon)
                    samples[(method, horizon)].append((target_date, observation - prediction))
    return samples


def _delivery_risk(forecast_depth, method, horizon, vessel_class, errors):
    samples = errors[(method, horizon)]
    through = max((target for target, _ in samples), default=None)
    if vessel_class != "demo-main":
        return {
            "status": "threshold_unknown",
            "probability": None,
            "n": len(samples),
            "threshold_depth_cm": None,
            "threshold_type": "нет данных о запасе под килем для класса ТЗ",
            "sample_through": through.isoformat() if through else None,
            "type": "модель; эмпирические ошибки глубины",
        }
    threshold = DEMO_D0 + DEMO_CLEARANCE_CM
    if len(samples) < 10:
        probability = None
        status = "few_errors"
    else:
        probability = sum(
            forecast_depth + error < threshold for _, error in samples
        ) / len(samples)
        status = "estimated"
    return {
        "status": status,
        "probability": probability,
        "n": len(samples),
        "threshold_depth_cm": threshold,
        "threshold_type": "синтетика; осадка 100 см + запас 10 см",
        "sample_through": through.isoformat() if through else None,
        "type": "модель; эмпирические ошибки глубины (факт минус прогноз)",
    }


def historical_uncertainty_margin(
    corridor,
    decision_date: date,
    method: str,
    horizon: int,
    *,
    fallback_cm: float = 10.0,
):
    """Use only matured as-of forecast errors; fall back to a stated scenario margin."""
    if method not in {"trend", "persistence"} or type(horizon) is not int or horizon not in HORIZONS:
        raise InvalidInput("unsupported forecast method or horizon")
    conservative_forecast_depth(0, fallback_cm)
    samples = _backtest_errors(corridor, decision_date)[method, horizon]
    margin = max((max(0.0, -error) for _, error in samples), default=fallback_cm)
    sample_through = max((target for target, _ in samples), default=None)
    return {
        "uncertainty_margin_cm": margin,
        "sample_count": len(samples),
        "sample_through": sample_through.isoformat() if sample_through else None,
        "basis": "historical maximum forecast overestimate" if samples else "scenario assumption",
    }


def rolling_depth_replay(
    path: Path,
    decision_date: date,
    vessel_class: str,
    *,
    show_after=False,
    uncertainty_margin_cm: float | None = None,
):
    if not START_DATE <= decision_date <= END_DATE:
        raise InvalidInput("decision date must be between 2026-09-15 and 2026-09-30")
    if uncertainty_margin_cm is not None:
        conservative_forecast_depth(0, uncertainty_margin_cm)
        if vessel_class != "demo-main":
            raise InvalidInput("forecast uncertainty mode requires the synthetic demo-main profile")
    series, _, _ = load_series(path)
    dates = sorted(set.intersection(*(set(series[reach]) for reach in REACHES)))
    corridor = [
        (day, min(series[reach][day][0] for reach in REACHES))
        for day in dates
    ]
    known = [(day, depth) for day, depth in corridor if day <= decision_date]
    if not known:
        raise InvalidInput("no RECH-22 corridor bulletin available by decision date")
    known_series = {
        reach: {day: values for day, values in series[reach].items() if day <= decision_date}
        for reach in REACHES
    }
    rows = corridor_rows(known_series, vessel_class)
    closed_date = next((row["bulletin_date"] for row in rows if row["status"] == "closed"), None)
    restricted_date = next(
        (row["bulletin_date"] for row in rows if row["status"] == "restricted"), None,
    )
    errors = _backtest_errors(corridor, decision_date)
    current_date, current_depth = known[-1]
    current = {
        "date": current_date.isoformat(),
        "depth_cm": current_depth,
        "depth_type": "факт; бюллетень РЕЧ-22",
        **_restriction(current_depth, vessel_class),
    }
    forecasts = []
    for method in ("trend", "persistence"):
        for horizon in HORIZONS:
            target_date = decision_date + timedelta(days=horizon)
            depth, fallback = _depth_forecast(
                known, method, (target_date - known[-1][0]).days,
            )
            row = {
                "method": method,
                "horizon_days": horizon,
                "target_date": target_date.isoformat(),
                "depth_cm": depth,
                "depth_type": f"модель; {method}",
                "fallback_to_persistence": fallback,
                **_restriction(depth, vessel_class),
                "delivery_risk": _delivery_risk(
                    depth, method, horizon, vessel_class, errors,
                ),
            }
            if uncertainty_margin_cm is not None:
                lower_depth = conservative_forecast_depth(depth, uncertainty_margin_cm)
                row["robust_capacity"] = {
                    "uncertainty_margin_cm": uncertainty_margin_cm,
                    "lower_depth_cm": lower_depth,
                    "allowed_load_t": demo_max_load(lower_depth),
                    "under_keel_clearance_cm": DEMO_CLEARANCE_CM,
                    "type": "сценарное снижение прогноза; запас под килем учитывается отдельно",
                }
            forecasts.append(row)
    future_facts = [
        {
            "date": day.isoformat(),
            "depth_cm": depth,
            "depth_type": "факт после D; только для сравнения",
            **_restriction(depth, vessel_class),
        }
        for day, depth in corridor if day > decision_date
    ] if show_after else []
    return {
        "decision_date": decision_date.isoformat(),
        "vessel_class": vessel_class,
        "current": current,
        "forecasts": forecasts,
        "rows": rows,
        "first_closure_date": closed_date,
        "first_load_restriction_date": restricted_date,
        "bulletins_used": [day.isoformat() for day, _ in known],
        "training_through": known[-1][0].isoformat(),
        "future_facts": future_facts,
        "timezone_note": "Часовой пояс публикации в источнике не указан; доступность приравнена к дате бюллетеня.",
        "provenance": "РЕЧ-22 глубины — факт; Trend/Persistence — модель; классы судна помечены по источнику.",
    }
