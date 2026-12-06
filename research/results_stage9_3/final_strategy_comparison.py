#!/usr/bin/env python3
"""Reproduce the three-policy synthetic September 2026 comparison.

Real input: dated RECH-22 corridor depths. All cargo, fleet, slots, prices,
budget and alternative availability are synthetic. Writes only the two
FINAL_STRATEGY_COMPARISON outputs in this directory.
"""

import argparse
import csv
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.rolling_replay_stage93 import forecast, load_corridor
from zavoz.domain import InfeasiblePlan, Leg, Lot, Problem, Route, Scenario, Site, tick
from zavoz.heuristics import heuristic
from zavoz.optimization import solve
from zavoz.simulation import evaluate

OUT_DIR = Path(__file__).resolve().parent
DEPTH_CSV = ROOT / "data/yana/stage9_1/rech22_depth_width_202609.csv"

DEPARTURES = tuple(date(2026, 9, day) for day in (21, 22, 23))
DECISION_CUTS = tuple(date(2026, 9, day) for day in (20, 21, 22))
DEMAND_T = 40
RIVER_RATE_RUB_T = 2_000
ROAD_RATE_RUB_T = 3_000
BUDGET_RUB = 600_000
CLEARANCE_CM = 10
ZERO_DRAFT_CM = 100
FULL_DRAFT_CM = 160
FULL_CAPACITY_T = 40
ROAD_CAPACITY_T = 40
HORIZON_DAYS = 4
SCENARIO_ID = "normal"


def max_load(depth_cm: float) -> int:
    """Synthetic vessel envelope matching the existing Stage 9.3 replay."""
    usable_cm = depth_cm - CLEARANCE_CM
    slope = (FULL_DRAFT_CM - ZERO_DRAFT_CM) / FULL_CAPACITY_T
    if usable_cm < ZERO_DRAFT_CM:
        return 0
    return max(0, min(FULL_CAPACITY_T, int((usable_cm - ZERO_DRAFT_CM) // slope)))


def slot_index(departure: date) -> int:
    return (departure - DEPARTURES[0]).days + 1


def read_depths(path: Path) -> list[tuple[date, float]]:
    series = load_corridor(str(path))
    selected = [(day, depth) for day, depth in series
                if DEPARTURES[0] - timedelta(days=1) <= day <= DEPARTURES[-1]]
    expected = [date(2026, 9, day) for day in range(20, 24)]
    if [day for day, _ in selected] != expected:
        raise ValueError(f"Expected corridor bulletins for {expected}, got {selected}")
    return series


def build_problem(
    policy: str,
    cut: date,
    departures: tuple[date, ...],
    budget_rub: int,
    observations: list[tuple[date, float]],
    actual_depths: dict[date, float] | None = None,
) -> tuple[Problem, dict[date, dict[str, float | int | str]]]:
    """Build a relative-calendar Problem using only the supplied information cut."""
    available = [(day, depth) for day, depth in observations if day <= cut]
    if policy != "actual" and (
        not available or max(day for day, _ in available) > cut
    ):
        raise ValueError("Planning inputs contain no observation at or before the cut")
    forecast_rows = []
    sites, lots, legs, routes = [], [], [], []
    reference = {SCENARIO_ID: {}}

    for departure in departures:
        horizon = (departure - cut).days
        if not 1 <= horizon <= 3:
            raise ValueError(f"{departure} is outside D+1...D+3 at cut {cut}")
        idx = slot_index(departure)
        site_id = f"site-{departure.isoformat()}"
        lot_id = f"lot-{departure.isoformat()}"
        river_leg_id = f"river-{departure.isoformat()}"
        road_leg_id = f"road-{departure.isoformat()}"
        river_route_id = f"route-river-{departure.isoformat()}"
        road_route_id = f"route-road-{departure.isoformat()}"

        if policy == "reactive":
            depth_used = available[-1][1]
            capacity = max_load(depth_used)
            source = "latest_observation"
        elif policy == "milp":
            depth_used = forecast(available, "trend", horizon)
            capacity = max_load(depth_used)
            source = f"trend_+{horizon}"
        elif policy == "actual":
            if actual_depths is None:
                raise ValueError("Actual-depth validation requires the separate fact map")
            depth_used = actual_depths[departure]
            capacity = max_load(depth_used)
            source = "fact_for_independent_validation"
        else:
            raise ValueError(f"Unknown planning policy: {policy}")

        demands = [0] * HORIZON_DAYS
        arrival_day = idx + 1
        demands[arrival_day - 1] = DEMAND_T
        departure_tick = tick(idx)
        arrival_tick = tick(arrival_day)
        sites.append(Site(
            id=site_id, stock=0, demand=tuple(demands), capacity=DEMAND_T,
            observed_at=0, priority=1, due_day=arrival_day,
        ))
        lots.append(Lot(
            id=lot_id, node="port", quantity=DEMAND_T, release=departure_tick,
            destination=site_id,
        ))
        legs.extend((
            Leg(
                id=river_leg_id, origin="port", target=site_id,
                depart=departure_tick, arrive=arrival_tick, capacity=capacity,
                cost=RIVER_RATE_RUB_T, vehicle=f"barge-{departure.isoformat()}",
                mode="river",
            ),
            Leg(
                id=road_leg_id, origin="port", target=site_id,
                depart=departure_tick, arrive=arrival_tick, capacity=ROAD_CAPACITY_T,
                cost=ROAD_RATE_RUB_T, vehicle=f"truck-{departure.isoformat()}",
                mode="road",
            ),
        ))
        routes.extend((
            Route(river_route_id, lot_id, (river_leg_id,), 0),
            Route(road_route_id, lot_id, (road_leg_id,), 0),
        ))
        reference[SCENARIO_ID][river_route_id] = DEMAND_T
        forecast_rows.append({
            "departure_date": departure.isoformat(),
            "decision_cut": cut.isoformat(),
            "horizon_days": horizon,
            "depth_used_cm": round(depth_used, 1),
            "river_capacity_t": capacity,
            "capacity_source": source,
        })

    problem = Problem(
        version=f"final-strategy-{policy}-{cut.isoformat()}",
        days=HORIZON_DAYS,
        sites=tuple(sites),
        lots=tuple(lots),
        legs=tuple(legs),
        routes=tuple(routes),
        scenarios=(Scenario(SCENARIO_ID, 1.0, "single_synthetic_scenario"),),
        as_of=0,
        budget=budget_rub,
        reference=reference,
        provenance="SYNTHETIC",
    )
    return problem, {date.fromisoformat(row["departure_date"]): row for row in forecast_rows}


def route_ids(departure: date) -> tuple[str, str]:
    suffix = departure.isoformat()
    return f"route-river-{suffix}", f"route-road-{suffix}"


def planned_loads(plan: dict, departure: date) -> dict[str, int]:
    river_id, road_id = route_ids(departure)
    orders = plan.get(SCENARIO_ID, {})
    return {
        "river": orders.get(river_id, 0),
        "road": orders.get(road_id, 0),
    }


def plan_for(policy: str, problem: Problem) -> tuple[dict, str]:
    if policy == "reactive":
        plan = heuristic(problem, mode="strong")
        if plan is None:
            raise RuntimeError("Strong heuristic returned no feasible plan")
        return plan, "heuristic_strong"
    result = solve(problem, time_limit=10)
    if result.status != "optimal" or result.plan is None:
        raise RuntimeError(f"MILP failed to produce an optimal plan: {result.status}")
    return result.plan, result.status


def actual_problem(
    departure: date,
    depth_cm: float,
    budget_rub: int,
) -> Problem:
    problem, _ = build_problem(
        "actual", departure - timedelta(days=1), (departure,), budget_rub,
        [], {departure: depth_cm},
    )
    return problem


def independently_execute(
    problem: Problem,
    departure: date,
    loads: dict[str, int],
    actual_depth_cm: float,
) -> dict:
    """Check each planned movement, discard failed trips, then simulate survivors."""
    route_ids_by_mode = dict(zip(("river", "road"), route_ids(departure), strict=True))
    accepted = {}
    checks = {}
    for mode, amount in loads.items():
        if amount <= 0:
            continue
        route_id = route_ids_by_mode[mode]
        if mode == "river":
            draft_cm = ZERO_DRAFT_CM + amount * (
                (FULL_DRAFT_CM - ZERO_DRAFT_CM) / FULL_CAPACITY_T
            )
            if actual_depth_cm - CLEARANCE_CM < draft_cm:
                checks[mode] = {
                    "passed": False,
                    "reason": (
                        f"actual depth minus clearance "
                        f"({actual_depth_cm - CLEARANCE_CM:g} cm) "
                        f"is below draft ({draft_cm:g} cm)"
                    ),
                }
                continue
        try:
            evaluate(problem, {SCENARIO_ID: {route_id: amount}})
        except InfeasiblePlan as exc:
            checks[mode] = {"passed": False, "reason": str(exc)}
        else:
            checks[mode] = {"passed": True, "reason": "independent simulation passed"}
            accepted[route_id] = amount
    measured = evaluate(problem, {SCENARIO_ID: accepted})
    branch = measured.branches[SCENARIO_ID]
    site_id = f"site-{departure.isoformat()}"
    return {
        "delivered_t": branch.sites[site_id].delivered,
        "shortage_t": branch.sites[site_id].shortage,
        "cost_rub": branch.cost,
        "accepted_river_t": branch.leg_load.get(f"river-{departure.isoformat()}", 0),
        "accepted_road_t": branch.leg_load.get(f"road-{departure.isoformat()}", 0),
        "checks": checks,
    }


def simulate_strategy(
    policy: str,
    observations: list[tuple[date, float]],
    actual_depths: dict[date, float],
) -> tuple[dict, list[dict]]:
    remaining_budget = BUDGET_RUB
    details = []
    executed: set[date] = set()
    totals = {
        "delivered_t": 0,
        "shortage_t": 0,
        "actual_modeled_cost_rub": 0,
        "nominal_plan_cost_rub": 0,
        "river_delivered_t": 0,
        "road_delivered_t": 0,
        "planned_river_trips": 0,
        "planned_road_trips": 0,
        "passed_trips": 0,
        "failed_trips": 0,
    }

    for cut, departure in zip(DECISION_CUTS, DEPARTURES, strict=True):
        if executed != set(DEPARTURES[:len(executed)]):
            raise AssertionError("Previously executed trips must remain a prefix and be preserved")
        remaining = tuple(day for day in DEPARTURES if day not in executed)
        if policy == "baseline":
            plan = {SCENARIO_ID: {
                route_ids(day)[0]: DEMAND_T for day in remaining
            }}
            plan_status = "fixed_original_plan"
            forecast_info = {}
        else:
            planning_policy = "reactive" if policy == "reactive" else "milp"
            planned_problem, forecast_info = build_problem(
                planning_policy, cut, remaining, remaining_budget, observations,
            )
            plan, plan_status = plan_for(planning_policy, planned_problem)

        loads = planned_loads(plan, departure)
        decision_input = next((day, value) for day, value in reversed(observations)
                              if day <= cut)
        if decision_input[0] > cut:
            raise AssertionError("Future observation leaked into a strategy decision")

        factual_depth = actual_depths[departure]
        physical_problem = actual_problem(departure, factual_depth, remaining_budget)
        execution = independently_execute(
            physical_problem, departure, loads, factual_depth,
        )
        planned_cost = (
            loads["river"] * RIVER_RATE_RUB_T + loads["road"] * ROAD_RATE_RUB_T
        )
        totals["delivered_t"] += execution["delivered_t"]
        totals["shortage_t"] += execution["shortage_t"]
        totals["actual_modeled_cost_rub"] += execution["cost_rub"]
        totals["nominal_plan_cost_rub"] += planned_cost
        totals["river_delivered_t"] += execution["accepted_river_t"]
        totals["road_delivered_t"] += execution["accepted_road_t"]
        totals["planned_river_trips"] += loads["river"] > 0
        totals["planned_road_trips"] += loads["road"] > 0
        totals["passed_trips"] += sum(row["passed"] for row in execution["checks"].values())
        totals["failed_trips"] += sum(not row["passed"] for row in execution["checks"].values())
        remaining_budget -= execution["cost_rub"]
        executed.add(departure)

        forecast_row = forecast_info.get(departure, {})
        details.append({
            "strategy": policy,
            "decision_cut": cut.isoformat(),
            "departure_date": departure.isoformat(),
            "known_depth_date": decision_input[0].isoformat(),
            "known_depth_cm": decision_input[1],
            "forecast_horizon_days": forecast_row.get("horizon_days", ""),
            "forecast_depth_cm": (
                forecast_row.get("depth_used_cm")
                if forecast_row.get("capacity_source", "").startswith("trend_")
                else ""
            ),
            "decision_river_capacity_t": (
                forecast_row.get("river_capacity_t")
                if forecast_row else ""
            ),
            "actual_depth_cm": factual_depth,
            "actual_river_capacity_t": max_load(factual_depth),
            "planned_river_t": loads["river"],
            "planned_road_t": loads["road"],
            "accepted_river_t": execution["accepted_river_t"],
            "accepted_road_t": execution["accepted_road_t"],
            "delivered_t": execution["delivered_t"],
            "shortage_t": execution["shortage_t"],
            "nominal_plan_cost_rub": planned_cost,
            "simulated_cost_rub": execution["cost_rub"],
            "river_check": execution["checks"].get("river", {}).get("passed", ""),
            "road_check": execution["checks"].get("road", {}).get("passed", ""),
            "planner_status": plan_status,
            "already_executed_preserved": ",".join(sorted(day.isoformat() for day in executed if day != departure)),
        })

    totals["additional_trips"] = totals["planned_road_trips"]
    totals["fleet_capacity_t"] = len(DEPARTURES) * (FULL_CAPACITY_T + ROAD_CAPACITY_T)
    totals["fleet_utilization_pct"] = (
        100 * totals["delivered_t"] / totals["fleet_capacity_t"]
    )
    totals["waiting_hours"] = "нет данных"
    return totals, details


def write_csv(path: Path, summaries: dict[str, dict], details: list[dict], initial_plan: dict) -> None:
    fields = [
        "record_type", "strategy", "decision_cut", "departure_date", "metric",
        "value", "unit", "provenance", "details",
    ]
    rows = []
    labels = {
        "baseline": "Исходный план без системы",
        "reactive": "Сильная реактивная эвристика",
        "milp": "Trend + MILP",
    }
    summary_metrics = (
        ("delivered_t", "доставлено", "т", "MODEL_ON_PUBLIC_OBSERVATIONS + SYNTHETIC"),
        ("shortage_t", "недоотпуск", "т", "MODEL + SYNTHETIC_DEMAND"),
        ("actual_modeled_cost_rub", "расход_прошедших_рейсов", "RUB", "MODEL + SYNTHETIC_TARIFFS"),
        ("nominal_plan_cost_rub", "номинальная_стоимость_плана", "RUB", "MODEL + SYNTHETIC_TARIFFS"),
        ("river_delivered_t", "доставка_рекой", "т", "MODEL + SYNTHETIC"),
        ("road_delivered_t", "доставка_авто", "т", "MODEL + SYNTHETIC"),
        ("fleet_utilization_pct", "загрузка_всего_доступного_флота", "%", "MODEL + SYNTHETIC_CAPACITY"),
        ("additional_trips", "дополнительные_авторейсы", "рейс", "MODEL + SYNTHETIC"),
        ("planned_river_trips", "запланированные_речные_рейсы", "рейс", "SYNTHETIC_PLAN"),
        ("planned_road_trips", "запланированные_авторейсы", "рейс", "SYNTHETIC_PLAN"),
        ("passed_trips", "рейсы_прошли_независимую_проверку", "рейс", "MODEL_ON_PUBLIC_OBSERVATIONS"),
        ("failed_trips", "рейсы_отклонены_симулятором", "рейс", "MODEL_ON_PUBLIC_OBSERVATIONS"),
    )
    for strategy, values in summaries.items():
        for key, label, unit, provenance in summary_metrics:
            rows.append({
                "record_type": "summary", "strategy": strategy,
                "metric": label, "value": values[key], "unit": unit,
                "provenance": provenance, "details": labels[strategy],
            })
        rows.append({
            "record_type": "summary", "strategy": strategy,
            "metric": "простой_часы", "value": "нет данных", "unit": "h",
            "provenance": "UNAVAILABLE", "details": "нет календаря/журнала времени",
        })
    for row in details:
        for key, unit, provenance in (
            ("known_depth_cm", "cm", "FACT"),
            ("forecast_depth_cm", "cm", "MODEL_ON_PUBLIC_OBSERVATIONS"),
            ("decision_river_capacity_t", "t", "MODEL + SYNTHETIC_VESSEL"),
            ("actual_depth_cm", "cm", "FACT"),
            ("actual_river_capacity_t", "t", "MODEL_ON_PUBLIC_OBSERVATIONS + SYNTHETIC"),
            ("planned_river_t", "t", "MODEL_PLAN"),
            ("planned_road_t", "t", "MODEL_PLAN"),
            ("accepted_river_t", "t", "INDEPENDENT_SIMULATOR"),
            ("accepted_road_t", "t", "INDEPENDENT_SIMULATOR"),
            ("delivered_t", "t", "INDEPENDENT_SIMULATOR"),
            ("shortage_t", "t", "INDEPENDENT_SIMULATOR"),
            ("simulated_cost_rub", "RUB", "INDEPENDENT_SIMULATOR + SYNTHETIC_TARIFFS"),
        ):
            rows.append({
                "record_type": "voyage", "strategy": row["strategy"],
                "decision_cut": row["decision_cut"], "departure_date": row["departure_date"],
                "metric": key, "value": row[key], "unit": unit,
                "provenance": provenance,
                "details": f"plan_status={row['planner_status']}; river_pass={row['river_check']}; road_pass={row['road_check']}",
            })
    for horizon, row in initial_plan.items():
        rows.append({
            "record_type": "initial_forecast_plan", "strategy": "milp",
            "decision_cut": "2026-09-20", "departure_date": horizon,
            "metric": "initial_forecast_capacity_and_plan",
            "value": f"depth={row['depth_used_cm']}; river_cap={row['river_capacity_t']}",
            "unit": "cm;t", "provenance": "MODEL_ON_PUBLIC_OBSERVATIONS + SYNTHETIC",
            "details": "только сведения до cut, предварительный план пересчитывается перед новым рейсом",
        })
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def write_markdown(
    path: Path,
    summaries: dict[str, dict],
    details: list[dict],
    initial_preview: dict,
) -> None:
    reactive = summaries["reactive"]
    milp = summaries["milp"]
    names = {
        "baseline": "Исходный план без корректировки",
        "reactive": "Сильная реактивная эвристика",
        "milp": "Trend + MILP",
    }
    comparison_metrics = (
        ("Доставлено, т", "delivered_t", "выше"),
        ("Недоотпуск, т", "shortage_t", "ниже"),
        ("Расходы принятых рейсов, ₽", "actual_modeled_cost_rub", "ниже"),
        ("Доп. авто-рейсы", "additional_trips", "ниже"),
        ("Прошли независимую проверку, рейсов", "passed_trips", "выше"),
        ("Загрузка доступного флота, %", "fleet_utilization_pct", "выше"),
    )
    comparison_rows = []
    for label, key, preferred in comparison_metrics:
        difference = milp[key] - reactive[key]
        if difference == 0:
            result = "равно"
        elif (difference > 0) == (preferred == "выше"):
            result = "MILP лучше"
        else:
            result = "MILP хуже"
        delta = f"{difference:+g}" if difference else "0"
        comparison_rows.append(
            f"| {label} | {reactive[key]} | {milp[key]} | {delta} | {result} |"
        )
    last_departure = DEPARTURES[-1].isoformat()
    reactive_last = next(
        row for row in details
        if row["strategy"] == "reactive" and row["departure_date"] == last_departure
    )
    milp_last = next(
        row for row in details
        if row["strategy"] == "milp" and row["departure_date"] == last_departure
    )
    milp_earlier = next(
        (row for row in details
         if row["strategy"] == "milp" and row["departure_date"] == last_departure
         and row["decision_cut"] < milp_last["decision_cut"]),
        None,
    )
    final_slot_note = (
        f"На слоте {last_departure} reactive запланировал {reactive_last['planned_river_t']} т "
        f"по реке и {reactive_last['planned_road_t']} т авто; MILP — "
        f"{milp_last['planned_river_t']} т и {milp_last['planned_road_t']} т. "
        f"Из-за фактической глубины {milp_last['actual_depth_cm']:.0f} см "
        f"(лимит расчётного судна {milp_last['actual_river_capacity_t']} т) "
        f"симулятор принял из речных назначений "
        f"{reactive_last['accepted_river_t']} т и {milp_last['accepted_river_t']} т, "
        f"а авто — {reactive_last['accepted_road_t']} т и {milp_last['accepted_road_t']} т."
    )
    if milp_earlier is not None:
        final_slot_note += (
            f" Ранее, на cut {milp_earlier['decision_cut']}, прогноз MILP для этого слота "
            f"был {milp_earlier['forecast_depth_cm']} см; на следующем cut "
            f"{milp_last['decision_cut']} — {milp_last['forecast_depth_cm']} см. "
            "Это пересмотр прогноза по новому выпуску, а не использование факта заранее."
        )

    lines = [
        "# Финальное сравнение стратегий: РЕЧ-22, 21–23.09.2026",
        "",
        "## Что именно сравнивается",
        "",
        "Многодневный **синтетический** сценарий на датированных фактических глубинах РЕЧ-22. Факты глубины читаются из `data/yana/stage9_1/rech22_depth_width_202609.csv`; параметры груза и логистики ниже не являются данными ЛОРП.",
        "",
        "- Три одинаковые партии по 40 т для трёх модельных получателей; всего 120 т синтетического спроса, каждая партия нужна к следующему календарному дню.",
        "- Те же три суточных речных слота и тот же доступный резерв: один авто-слот на дату; три расчётных судна и три расчётных грузовика, каждый слот до 40 т. Все слоты доступны всем стратегиям.",
        "- Одинаковые тарифы (синтетика): река 2 000 ₽/т, авто 3 000 ₽/т. Общий бюджет: 600 000 ₽ (`SYNTHETIC`). Проверка показала, что расходы принятых перемещений ниже бюджета.",
        "- Расчётное судно: `draft(q)=100+1.5q` см, максимум 40 т; запас 10 см (`SYNTHETIC/ASSUMPTION`). Порог не является официальным навигационным правилом.",
        "- Решение на дату D использует только бюллетени с датой публикации ≤D; отправление моделируется на D+1 до поступления следующего датированного выпуска. Время/часовой пояс бюллетеней не установлен, поэтому это только явная календарная гипотеза, не утверждение о реальном порядке событий внутри дня.",
        "- Сроки одинаковы; путь длится один event-day (`SYNTHETIC`). `event_tick` и ожидание в часах не выводятся.",
        "",
        "Операционная логика: baseline оставляет по 40 т на каждом речном слоте. Reactive использует `heuristic(mode='strong')` проекта, каждый раз обновляя расчётную глубину до последнего доступного наблюдения; он может использовать авто-альтернативу. Trend + MILP использует rolling Trend + `optimization.solve`; после каждого выпуска заново рассчитывает только ещё не исполненные рейсы. Исполненный слот удаляется из дальнейших решений. На первом cut 20.09 доступны горизонты +1/+2/+3; затем горизонт для каждого оставшегося рейса обновляется по новым данным.",
        "",
        "Этап исполнения независимо от планировщиков проверяет каждый рейс по факту: речную часть отклоняет при `факт − 10 см < draft(q)`, где синтетический `draft(q)=100+1.5q`; оставшиеся допустимые части проходят `zavoz.simulation.evaluate` для общей проверки запасов, бюджета и доставки. Факт будущей глубины используется только на этапе проверки, не при выборе стратегии.",
        "",
        "## Результат",
        "",
        "| Стратегия | Доставлено, т (MODEL/SYNTHETIC) | Недоотпуск, т (MODEL/SYNTHETIC) | Расходы принятых рейсов, ₽ (MODEL/SYNTHETIC) | Номинальная стоимость всего плана, ₽ (SYNTHETIC) | Загрузка доступного флота (MODEL/SYNTHETIC) | Доп. авто-рейсы (SYNTHETIC) | Независимая проверка |",
        "|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for key in ("baseline", "reactive", "milp"):
        row = summaries[key]
        lines.append(
            f"| {names[key]} | {row['delivered_t']} | {row['shortage_t']} | "
            f"{row['actual_modeled_cost_rub']:,} | {row['nominal_plan_cost_rub']:,} | "
            f"{row['fleet_utilization_pct']:.2f}% | {row['additional_trips']} | "
            f"{row['passed_trips']}/{row['passed_trips'] + row['failed_trips']} проверок рейсов пройдены |"
        )
    lines += [
        "",
        "«Расходы принятых рейсов» — стоимость только перемещений, допущенных независимым симулятором. Стоимость отмены/ожидания за невыполнимые заявки неизвестна и в калькулятор не включена. «Номинальная стоимость плана» включает все назначенные тоннажи, в том числе не прошедшие фактическую проверку; это не расход по счетам.",
        "",
        "### По слотам и доступной информации",
        "",
        "| Стратегия | Cut → слот | Глубина, известная на cut, см (`FACT`) | Прогноз на слот, см (`MODEL`) | Факт глубины слота, см (`FACT`, только проверка) | Лимит по факту, т (`MODEL/SYNTHETIC`) | План река / авто, т | Принято симулятором река / авто, т | Доставка / недоотпуск, т | Проверка река / авто |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for row in details:
        forecast = "—" if row["forecast_depth_cm"] == "" else str(row["forecast_depth_cm"])
        lines.append(
            f"| {names[row['strategy']]} | {row['decision_cut']} → {row['departure_date']} | "
            f"{row['known_depth_cm']:.0f} | {forecast} | {row['actual_depth_cm']:.0f} | "
            f"{row['actual_river_capacity_t']} | "
            f"{row['planned_river_t']} / {row['planned_road_t']} | "
            f"{row['accepted_river_t']} / {row['accepted_road_t']} | "
            f"{row['delivered_t']} / {row['shortage_t']} | "
            f"{row['river_check']} / {row['road_check']} |"
        )
    lines += [
        "",
        "### Первый прогнозный план на cut 20.09",
        "",
        f"При данных только до 20.09 Trend дал для слотов 21/22/23.09 глубины "
        f"{initial_preview['depths']} см и модельные пределы реки "
        f"{initial_preview['river_capacities']} т. На первом MILP-снимке solver "
        f"предложил {initial_preview['delivered_t']} т модельной доставки и "
        f"{initial_preview['cost_rub']:,} ₽ модельной стоимости. Этот план — прогнозный "
        "проект, а не физически состоявшийся результат; перед следующим слотом решается "
        "новая задача только по неисполненным партиям.",
        "",
        "## Сравнительный вывод — без подгонки под MILP",
        "",
        "| Показатель | Reactive | Trend + MILP | Δ MILP − reactive | Итог |",
        "|---|---:|---:|---:|---|",
        *comparison_rows,
        "",
        "Для доставки и прошедших проверку рейсов лучше — больше; для недоотпуска, расходов и дополнительных авто-рейсов — меньше. Глубины в таблицах помечены как `FACT`; все логистические показатели — результаты модели на синтетических исходных данных.",
        "",
        final_slot_note,
        "",
        "## Три цифры для презентации",
        "",
        f"1. Доставлено из 120 т синтетического спроса: **{summaries['baseline']['delivered_t']} / {reactive['delivered_t']} / {milp['delivered_t']} т** (без системы / reactive / Trend + MILP; модель после проверки фактом).",
        f"2. Недоотпуск: **{summaries['baseline']['shortage_t']} / {reactive['shortage_t']} / {milp['shortage_t']} т**.",
        f"3. Модельная стоимость принятых рейсов без тарифа за отмены: **{summaries['baseline']['actual_modeled_cost_rub']:,} / {reactive['actual_modeled_cost_rub']:,} / {milp['actual_modeled_cost_rub']:,} ₽** (исходный план / reactive / Trend + MILP; `MODEL + SYNTHETIC`). Между адаптивными стратегиями Δ {milp['actual_modeled_cost_rub'] - reactive['actual_modeled_cost_rub']:+,} ₽. Ноль для исходного плана — нет прошедших рейсов, а не экономия; затраты отмены, фактические расходы и простой — **нет данных**.",
        "",
        "В baseline номинальная стоимость исходного расписания — 240 000 ₽ (120×2 000, синтетика), но физически ни один речной рейс не проходит. Симулятор не начисляет стоимость отмены; фактическая стоимость перевозчика не известна. Поэтому 0 ₽ расходов прошедших рейсов нельзя интерпретировать как реальную экономию.",
        "",
        "## Воспроизведение",
        "",
        "Из корня репозитория в установленном `.venv`:",
        "",
        "```bash",
        ".venv/bin/python research/results_stage9_3/final_strategy_comparison.py",
        "```",
        "",
        "Скрипт читает только локальный CSV РЕЧ-22 и код `zavoz.heuristics`, `zavoz.optimization`, `zavoz.simulation`; записывает только этот MD и соседний CSV. Предыдущие результаты не перезаписываются. Для другой копии входа:",
        "",
        "```bash",
        ".venv/bin/python research/results_stage9_3/final_strategy_comparison.py --depth-csv /path/to/rech22_depth_width_202609.csv --out-md /path/to/FINAL_STRATEGY_COMPARISON.md --out-csv /path/to/FINAL_STRATEGY_COMPARISON.csv",
        "```",
        "",
        "Метки: глубины и даты публикаций — `FACT`; Trend — `MODEL_ON_PUBLIC_OBSERVATIONS`; партии, флот, календарные слоты, тарифы, бюджет, 10 см запаса и спрос — `SYNTHETIC/ASSUMPTION`; доставки/затраты — результаты модели и независимой симуляции. Это не фактические рейсы ЛОРП.",
        "",
        "Ожидание в часах: **нет данных**. Реестр судов не содержит совместных фактических осадок/грузоподъёмности для выбранных судов; все суда в сценарии расчётные.",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--depth-csv", type=Path, default=DEPTH_CSV)
    parser.add_argument("--out-md", type=Path, default=OUT_DIR / "FINAL_STRATEGY_COMPARISON.md")
    parser.add_argument("--out-csv", type=Path, default=OUT_DIR / "FINAL_STRATEGY_COMPARISON.csv")
    args = parser.parse_args()

    observations = read_depths(args.depth_csv)
    actual_depths = dict(observations)
    initial_problem, initial_inputs = build_problem(
        "milp", DECISION_CUTS[0], DEPARTURES, BUDGET_RUB, observations,
    )
    initial_result = solve(initial_problem, time_limit=10)
    if initial_result.status != "optimal" or initial_result.plan is None:
        raise RuntimeError(f"Initial forecast MILP failed: {initial_result.status}")
    initial_evaluation = evaluate(initial_problem, initial_result.plan)
    initial_preview = {
        "depths": [initial_inputs[day]["depth_used_cm"] for day in DEPARTURES],
        "river_capacities": [initial_inputs[day]["river_capacity_t"] for day in DEPARTURES],
        "delivered_t": sum(
            result.delivered
            for branch in initial_evaluation.branches.values()
            for result in branch.sites.values()
        ),
        "cost_rub": round(initial_evaluation.cost),
    }

    summaries = {}
    details = []
    for policy in ("baseline", "reactive", "milp"):
        summary, rows = simulate_strategy(policy, observations, actual_depths)
        summaries[policy] = summary
        details.extend(rows)

    total_demand = DEMAND_T * len(DEPARTURES)
    for policy, summary in summaries.items():
        if summary["delivered_t"] + summary["shortage_t"] != total_demand:
            raise AssertionError(f"Delivery/shortage balance failed for {policy}")
        if summary["actual_modeled_cost_rub"] > BUDGET_RUB:
            raise AssertionError(f"Budget exceeded for {policy}")
    if summaries["baseline"]["failed_trips"] != len(DEPARTURES):
        raise AssertionError("Original 40 t river plan should fail each factual depth check")
    write_csv(args.out_csv, summaries, details, initial_inputs)
    write_markdown(args.out_md, summaries, details, initial_preview)
    print(f"wrote {args.out_md}")
    print(f"wrote {args.out_csv}")
    for policy, summary in summaries.items():
        print(
            f"{policy}: delivered={summary['delivered_t']}t, "
            f"shortage={summary['shortage_t']}t, "
            f"simulated_cost={summary['actual_modeled_cost_rub']}RUB, "
            f"passed/failed={summary['passed_trips']}/{summary['failed_trips']}"
        )


if __name__ == "__main__":
    main()
