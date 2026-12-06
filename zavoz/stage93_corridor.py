"""Shared Stage 9.3 corridor-depth and vessel-class restrictions."""

import csv
from datetime import date

from .stage9_transport import conservative_forecast_depth

REACHES = ("Усть-Куйга — Северный", "Северный — Нижнеянск")
SCENARIOS = (
    {"id": "demo-main", "label": "Демо-судно (синтетика), порожнём 100 см",
     "d0": 100.0, "source": "синтетика"},
    {"id": "sweep-120", "label": "Чувствительность: порожнём 120 см",
     "d0": 120.0, "source": "перебор"},
    {"id": "sweep-140", "label": "Чувствительность: порожнём 140 см",
     "d0": 140.0, "source": "перебор"},
    {"id": "sweep-160", "label": "Чувствительность: порожнём 160 см",
     "d0": 160.0, "source": "перебор"},
    {"id": "sweep-180", "label": "Чувствительность: порожнём 180 см",
     "d0": 180.0, "source": "перебор"},
    {"id": "sweep-200", "label": "Чувствительность: порожнём 200 см",
     "d0": 200.0, "source": "перебор"},
    {"id": "tz-empty", "label": "Судно по ТЗ, порожнём около 220 см",
     "d0": 220.0, "source": "ТЗ"},
    {"id": "tz-loaded", "label": "Судно по ТЗ, в полном грузу около 290 см",
     "d0": 290.0, "source": "ТЗ"},
)
DEMO_D0, DEMO_DMAX, DEMO_QMAX = 100.0, 160.0, 40
DEMO_CLEARANCE_CM = 10
SOURCE_CSV = "stage9_1/rech22_depth_width_202609.csv"


def load_series(path):
    series = {reach: {} for reach in REACHES}
    published_mismatches = set()
    row_count = 0
    with open(path, newline="", encoding="utf-8") as file:
        for row in csv.DictReader(file):
            reach = (row.get("reach") or "").strip()
            if reach not in series:
                continue
            try:
                bulletin_date = date.fromisoformat(row["bulletin_date"].strip())
                depth = float(row["depth_cm"])
            except (KeyError, ValueError):
                continue
            row_count += 1
            relation = (row.get("depth_relation") or "").strip()
            current = series[reach].get(bulletin_date)
            if current is None or depth < current[0]:
                series[reach][bulletin_date] = (depth, relation)
            published = (row.get("published_date") or "").strip()
            if published and published != bulletin_date.isoformat():
                published_mismatches.add((bulletin_date.isoformat(), published))
    return series, row_count, sorted(published_mismatches)


def demo_max_load(depth, clearance_cm=DEMO_CLEARANCE_CM):
    """Integer cargo tonnes under the explicitly synthetic demo-main curve."""
    if depth is None:
        return None
    allowed = depth - clearance_cm
    if allowed < DEMO_D0:
        return None
    slope = (DEMO_DMAX - DEMO_D0) / DEMO_QMAX
    quantity = int((allowed - DEMO_D0) // slope)
    return max(0, min(DEMO_QMAX, quantity))


def corridor_rows(series, vessel_class):
    scenario = next((row for row in SCENARIOS if row["id"] == vessel_class), None)
    if scenario is None:
        raise ValueError(f"Unknown vessel class {vessel_class!r}.")
    dates = sorted(set.intersection(*(set(series[reach]) for reach in REACHES)))
    rows = []
    for bulletin_date in dates:
        observations = [
            (series[reach][bulletin_date][0], reach, series[reach][bulletin_date][1])
            for reach in REACHES
        ]
        depth, limiting_reach, relation = min(observations)
        if vessel_class == "demo-main":
            capacity = demo_max_load(depth)
            status = "closed" if capacity is None else "restricted" if capacity < DEMO_QMAX else "full"
            capacity_source = "синтетическая кривая d(q)=100+1.5q, запас 10 см (допущение)"
            draft_cm = DEMO_D0
            clearance_cm = DEMO_CLEARANCE_CM
        elif scenario["source"] == "ТЗ":
            draft_cm = scenario["d0"]
            clearance_cm = None
            capacity = None
            status = "closed" if depth < draft_cm else "capacity_unknown"
            capacity_source = "нет данных о кривой осадки и грузоподъёмности"
        else:
            draft_cm = scenario["d0"]
            clearance_cm = DEMO_CLEARANCE_CM
            capacity = None
            status = "closed" if depth - clearance_cm < draft_cm else "capacity_unknown"
            capacity_source = "нет данных; класс чувствительности не является профилем судна"
        rows.append({
            "bulletin_date": bulletin_date.isoformat(),
            "corridor_depth_cm": depth,
            "limiting_reach": limiting_reach,
            "depth_relation": relation,
            "depth_type": "факт; бюллетень РЕЧ-22",
            "required_draft_cm": draft_cm,
            "draft_type": scenario["source"],
            "under_keel_clearance_cm": clearance_cm,
            "capacity_t": capacity,
            "capacity_type": capacity_source,
            "status": status,
            "status_type": "расчёт по опубликованной глубине",
        })
    return rows


def corridor_closure_report(path, vessel_class):
    scenario = next((row for row in SCENARIOS if row["id"] == vessel_class), None)
    if scenario is None:
        raise ValueError(f"Unknown vessel class {vessel_class!r}.")
    series, row_count, mismatches = load_series(path)
    rows = corridor_rows(series, vessel_class)
    closed = next((row["bulletin_date"] for row in rows if row["status"] == "closed"), None)
    restricted = next(
        (row["bulletin_date"] for row in rows if row["status"] == "restricted"), None,
    )
    return {
        "vessel_class": vessel_class,
        "label": scenario["label"],
        "source": scenario["source"],
        "source_csv": SOURCE_CSV,
        "rows_used": row_count,
        "first_closure_date": closed,
        "first_load_restriction_date": restricted,
        "clearance_note": (
            "Запас под килем 10 см — допущение для синтетического демо-судна."
            if vessel_class == "demo-main"
            else "Запас под килем для класса не задан; у ТЗ-классов осадка — ориентир."
        ),
        "rows": rows,
    }
