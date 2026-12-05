#!/usr/bin/env python3
"""Stage 9.3 delay sensitivity using a synthetic schedule and dated RЕЧ-22 depths.

The dispatch schedule is the existing synthetic Yana fixture. Its relative
calendar is rebased to the first demo-main loading restriction on 2026-09-20;
this is a model assumption, not an observed voyage plan.
"""
import argparse
import csv
import os
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

from research.corridor_closure_stage93 import REACHES, demo_max_load, load_series
from research.rolling_replay_stage93 import forecast as trend_forecast
from zavoz.corridor import load
from zavoz.domain import Problem, indexed, tick
from zavoz.navigation_stage51 import VesselProfile
from zavoz.pilot import build_problem
from zavoz.service.stage91 import REGULAR_VESSELS
from zavoz.simulation import evaluate
from zavoz.stage9_transport import _draft_at
from zavoz.optimization import solve

DATA = Path("data/yana")
DEPTH_CSV = Path("data/yana/stage9_1/rech22_depth_width_202609.csv")
OUTPUT = Path("research/results_stage9_3")
WARNING_DATE = date(2026, 9, 20)
DECISION_DELAYS = (0, 1, 2, 3, 4)
CLEARANCE_CM = 10
MODEL_HORIZON_DAYS = 3


def load_corridor(path):
    series, _, _ = load_series(path)
    return {
        reach: {day: values[0] for day, values in rows.items()}
        for reach, rows in series.items()
    }


def depths_as_of(series, cut):
    """Return observed depth at D plus Trend only for horizons 1–3 from data <= D."""
    result = {}
    for reach in REACHES:
        known = sorted((day, value) for day, value in series[reach].items() if day <= cut)
        if not known or known[-1][0] != cut:
            result[reach] = {0: None}
            continue
        result[reach] = {0: known[-1][1]}
        for horizon in range(1, MODEL_HORIZON_DAYS + 1):
            result[reach][horizon] = trend_forecast(known, "trend", horizon)
    return result


def first_warning(series):
    days = sorted(set.intersection(*(set(series[reach]) for reach in REACHES)))
    for day in days:
        depth = min(series[reach][day] for reach in REACHES)
        load = demo_max_load(depth, CLEARANCE_CM)
        if load is None or load < 40:
            return day
    raise ValueError("No demo-main loading restriction exists in the source bulletins.")


def _vessel(vehicle):
    empty, full, capacity = REGULAR_VESSELS[vehicle]
    return VesselProfile(vehicle, ((0, empty), (capacity, full)), CLEARANCE_CM, "synthetic")


def _restrict_legs(problem, as_of_date, model_anchor, predicted, cutoff):
    legs = []
    fixed_plan = problem.reference[problem.active[0].id]
    locked_route_ids = {
        route.id for route in problem.routes
        if route.book < cutoff or any(
            leg.depart < cutoff for leg in (indexed(problem.legs)[key] for key in route.legs)
        )
    }
    locks = {route_id: fixed_plan.get(route_id, 0) for route_id in locked_route_ids}
    locked_legs = {
        leg_id for route in problem.routes
        if route.id in locked_route_ids and fixed_plan.get(route.id, 0) > 0
        and any(indexed(problem.legs)[key].depart < cutoff for key in route.legs)
        for leg_id in route.legs
    }
    for leg in problem.legs:
        if leg.mode != "river" or leg.id in locked_legs:
            legs.append(leg)
            continue
        reach = REACHES[0] if leg.target == "ust-kuiga" else REACHES[1]
        depths = []
        missing = False
        for day in range(leg.depart // 3, leg.arrive // 3 + 1):
            target = model_anchor + timedelta(days=day)
            horizon = (target - as_of_date).days
            if horizon < 0:
                continue
            value = predicted[reach].get(horizon) if horizon <= MODEL_HORIZON_DAYS else None
            if value is None:
                missing = True
                break
            depths.append(value)
        if missing or not depths:
            legs.append(replace(leg, capacity=0, status="closed"))
            continue
        limit = max(0, int(min(depths) - CLEARANCE_CM))
        profile = _vessel(leg.vehicle)
        available = profile.tonnes_at(limit)
        capacity = min(leg.capacity, available or 0)
        draft = _draft_at(profile, capacity)
        legs.append(replace(
            leg, capacity=capacity, draft_cm=draft, allowed_cm=limit,
            status="confirmed" if capacity and leg.status == "confirmed" else "closed",
        ))
    return replace(problem, legs=tuple(legs), locks=locks), locks, locked_legs


def _one_run(base, bulletin_series, delay):
    decision_date = WARNING_DATE + timedelta(days=delay)
    predicted = depths_as_of(bulletin_series, decision_date)
    model_anchor = WARNING_DATE - timedelta(days=base.as_of // 3)
    cutoff = tick(base.as_of // 3 + delay)
    problem, locks, locked_legs = _restrict_legs(
        base, decision_date, model_anchor, predicted, cutoff,
    )
    result = solve(problem, time_limit=20, earliest=cutoff)
    if result.plan is None:
        return {
            "delay_days": delay, "decision_date": decision_date.isoformat(),
            "status": result.status, "shortage_t": None, "transport_cost_rub": None,
            "locked_routes": len(locks), "locked_legs": len(locked_legs),
            "solver_status": result.solver_status,
        }
    measured = evaluate(problem, result.plan)
    branch = measured.branches[problem.active[0].id]
    return {
        "delay_days": delay, "decision_date": decision_date.isoformat(),
        "status": result.status, "shortage_t": measured.shortage,
        "transport_cost_rub": branch.cost, "locked_routes": len(locks),
        "locked_legs": len(locked_legs), "solver_status": result.solver_status,
    }


def _svg(rows):
    width, height = 900, 500
    left, right, top, bottom = 78, 78, 70, 90
    plot_w, plot_h = width - left - right, height - top - bottom
    numeric = [row for row in rows if row["shortage_t"] is not None]
    max_shortage = max(1, max((row["shortage_t"] for row in numeric), default=1))
    max_cost = max(1, max((row["transport_cost_rub"] for row in numeric), default=1))

    def x(delay):
        return left + delay * plot_w / max(1, max(DECISION_DELAYS))

    def y_shortage(value):
        return top + plot_h * (1 - value / max_shortage)

    def y_cost(value):
        return top + plot_h * (1 - value / max_cost)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" font-family="Arial, sans-serif">',
        '<rect width="100%" height="100%" fill="white"/>',
        f'<text x="{left}" y="30" font-size="18" font-weight="bold">Цена промедления: модельные результаты MILP</text>',
        f'<text x="{left}" y="50" font-size="11" fill="#555">Синтетический график рейсов; ограничения глубины — Trend по бюллетеням ≤ D</text>',
    ]
    for tick_no in range(6):
        fraction = tick_no / 5
        yy = top + fraction * plot_h
        shortage_label = round(max_shortage * (1 - fraction))
        cost_label = round(max_cost * (1 - fraction))
        parts += [
            f'<line x1="{left}" y1="{yy:.1f}" x2="{left + plot_w}" y2="{yy:.1f}" stroke="#e5e7eb"/>',
            f'<text x="{left - 8}" y="{yy + 4:.1f}" text-anchor="end" font-size="10">{shortage_label}</text>',
            f'<text x="{left + plot_w + 8}" y="{yy + 4:.1f}" font-size="10">{cost_label}</text>',
        ]
    parts += [
        f'<text x="16" y="{top + plot_h / 2:.1f}" transform="rotate(-90 16 {top + plot_h / 2:.1f})" text-anchor="middle" font-size="11">Дефицит, т (модель)</text>',
        f'<text x="{width - 13}" y="{top + plot_h / 2:.1f}" transform="rotate(90 {width - 13} {top + plot_h / 2:.1f})" text-anchor="middle" font-size="11">Стоимость, ₽ (модель)</text>',
    ]
    for delay in DECISION_DELAYS:
        xx = x(delay)
        parts.append(f'<text x="{xx:.1f}" y="{top + plot_h + 20}" text-anchor="middle" font-size="11">{delay}</text>')
    parts.append(f'<text x="{left + plot_w / 2}" y="{height - 50}" text-anchor="middle" font-size="11">Задержка от первого ограничения (дни, модельный сценарий)</text>')
    if numeric:
        shortage_points = " ".join(
            f'{x(row["delay_days"]):.1f},{y_shortage(row["shortage_t"]):.1f}' for row in numeric
        )
        cost_points = " ".join(
            f'{x(row["delay_days"]):.1f},{y_cost(row["transport_cost_rub"]):.1f}' for row in numeric
        )
        parts += [
            f'<polyline points="{shortage_points}" fill="none" stroke="#b42318" stroke-width="2.5"/>',
            f'<polyline points="{cost_points}" fill="none" stroke="#1d4ed8" stroke-width="2.5"/>',
        ]
        for row in numeric:
            parts += [
                f'<circle cx="{x(row["delay_days"]):.1f}" cy="{y_shortage(row["shortage_t"]):.1f}" r="4" fill="#b42318"/>',
                f'<circle cx="{x(row["delay_days"]):.1f}" cy="{y_cost(row["transport_cost_rub"]):.1f}" r="4" fill="#1d4ed8"/>',
            ]
    parts += [
        f'<line x1="{left}" y1="{height - 24}" x2="{left + 20}" y2="{height - 24}" stroke="#b42318" stroke-width="2.5"/>',
        f'<text x="{left + 26}" y="{height - 20}" font-size="10">дефицит, т — модель</text>',
        f'<line x1="{left + 210}" y1="{height - 24}" x2="{left + 230}" y2="{height - 24}" stroke="#1d4ed8" stroke-width="2.5"/>',
        f'<text x="{left + 236}" y="{height - 20}" font-size="10">стоимость, ₽ — модель по синтетическим тарифам</text>',
        '<text x="78" y="488" font-size="9" fill="#666">Факт глубин: бюллетени РЕЧ-22; календарное выравнивание и демо-флот/тарифы — синтетика/допущение.</text>',
        '</svg>',
    ]
    return "\n".join(parts)


def run(data_dir=DATA, csv_path=DEPTH_CSV, out_dir=OUTPUT):
    bulletins = load_corridor(csv_path)
    warning = first_warning(bulletins)
    if warning != WARNING_DATE:
        raise ValueError(f"Expected first demo-main restriction on {WARNING_DATE}, got {warning}.")
    base, _ = build_problem(load(data_dir), "normal")
    results = [_one_run(base, bulletins, delay) for delay in DECISION_DELAYS]
    return results


def write_outputs(rows, out_dir=OUTPUT):
    os.makedirs(out_dir, exist_ok=True)
    csv_path = Path(out_dir) / "delay_cost.csv"
    fields = [
        "delay_days", "delay_days_type", "decision_date", "decision_date_type", "status",
        "shortage_t", "shortage_type", "transport_cost_rub", "transport_cost_type",
        "locked_routes", "locked_routes_type", "locked_legs", "locked_legs_type",
        "solver_status", "aviation",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow(row | {
                "delay_days_type": "модельный сценарий",
                "decision_date_type": "допущение; календарное выравнивание",
                "shortage_type": "модель; синтетический спрос и расписание",
                "transport_cost_type": "модель; синтетические тарифы",
                "locked_routes_type": "модель",
                "locked_legs_type": "модель",
                "aviation": "нет в модели",
            })
    md = [
        "# Цена промедления на MILP — Stage 9.3",
        "",
        "Все значения дефицита и стоимости ниже — **модель**, полученная из синтетических входов сценария `data/yana`.",
        "Глубины — **факт** из бюллетеней РЕЧ-22; прогноз — **модель Trend**, обученная только на бюллетенях с датой ≤ D.",
        "Календарное выравнивание расписания на 20.09.2026 — **допущение**; это не фактический план рейсов и не оценка 90-дневной экономики.",
        "Потребность, флот и тарифы во всех пяти запусках одинаковы. До даты решения начатые рейсы и предыдущий план фиксируются; последующие изменения рассчитывает MILP.",
        "Прогноз ограничен горизонтом 1–3 суток; дальше слот консервативно закрыт как «нет данных». Для слотов в день D используется опубликованная глубина D.",
        "Часовой пояс публикации бюллетеней в источнике не указан; применение данных к слотам внутри той же даты — **допущение**.",
        "Авиация: **нет в модели**.",
        "",
        "| Задержка, дни (модель) | Дата решения (календарное допущение) | Дефицит, т (модель) | Стоимость, ₽ (модель, синтетические тарифы) | Статус MILP |",
        "|---:|---|---:|---:|---|",
    ]
    for row in rows:
        shortage = "нет данных" if row["shortage_t"] is None else str(row["shortage_t"])
        cost = "нет данных" if row["transport_cost_rub"] is None else str(row["transport_cost_rub"])
        md.append(
            f'| {row["delay_days"]} | {row["decision_date"]} | {shortage} | {cost} | {row["status"]} |'
        )
    md += [
        "",
        "Для строки без допустимого плана численные стоимость и дефицит не подменяются нулями: указано «нет данных».",
        "Источники фактической глубины: `data/yana/stage9_1/rech22_depth_width_202609.csv` (РЕЧ-22).",
        "Модельный спрос, флот, тарифы и расписание: сценарий `normal` из `data/yana` (синтетика).",
    ]
    (Path(out_dir) / "delay_cost.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    (Path(out_dir) / "delay_cost.svg").write_text(_svg(rows), encoding="utf-8")
    return csv_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--csv", type=Path, default=DEPTH_CSV)
    parser.add_argument("--out", type=Path, default=OUTPUT)
    args = parser.parse_args()
    rows = run(args.data, args.csv, args.out)
    write_outputs(rows, args.out)
    print(f"Созданы новые файлы: {args.out}/delay_cost.csv, .md, .svg")


if __name__ == "__main__":
    main()
