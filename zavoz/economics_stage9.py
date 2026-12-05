"""Incremental scenario economics for a single-corridor LORP pilot."""

import json
from math import fsum

from .domain import InvalidInput
from .economics_stage7 import calculate_phase, evidence, line_item

VERSION = "zavoz.stage9.economics.v1"
SOURCE = "PROJECT_REPORT.md#economics"
SCOPE = "ЛОРП / коридор Яны"
PILOT_DAYS = 90
YEAR_DAYS = 365
YEAR_SEASON_START = 61
PILOT_BUDGET_SOURCE = "docs/STAGE7_PILOT_2027.md#условный-бюджет-на-90-дней"

# Quantities per 90 exposed days on the same corridor.
OPPORTUNITIES = (
    ("waiting", "Прямые расходы на простой", "incidental", 2_000, "ч",
     "Отдельно оплачиваемое ожидание сверх тарифа рейса."),
    ("emergency_service", "Аварийные закупки и обслуживание", "incidental", 100_000, "событие",
     "Отдельная аварийная услуга. Транспорт, хранение и штрафы учитываются отдельно."),
    ("storage", "Дополнительное хранение", "incidental", 1_000, "т·сут",
     "Дополнительные тонно-сутки вне оплаченной перевалки и тарифа рейса."),
    ("penalties", "Гипотетические договорные штрафы", "contract", 25_000, "случай",
     "Сценарный предел 50 000 ₽ на 90 дней воздействия. Нужны договор, основание и подтверждение оплаты."),
)
TRANSPORT = (
    ("reserve_trip", "Дополнительный речной рейс", 40_000, "рейс",
     "Предельная стоимость дополнительного речного рейса с топливом."),
    ("transfer", "Перевалка на резервной цепочке", 1_000, "т",
     "Погрузка и выгрузка. Хранение и рейсы оплачиваются отдельно."),
    ("alternative_truck", "Альтернативный автомобильный рейс", 12_000, "рейс",
     "Условная ставка отдельного плеча с топливом. Доступность и ставку требуется подтвердить."),
)
SCENARIOS = {
    "cautious": {
        "label": "Осторожный", "realization": 0.5, "annual_active_days": 120,
        "opportunities": ((30, 15), (1, 1), (10, 10), (0, 0)),
        "transport": (1, 8, 1),
    },
    "base": {
        "label": "Базовый", "realization": 0.75, "annual_active_days": 150,
        "opportunities": ((60, 30), (2, 1), (10, 5), (0, 0)),
        "transport": (1, 10, 1),
    },
    "optimistic": {
        "label": "Оптимистичный", "realization": 0.95, "annual_active_days": 180,
        "opportunities": ((120, 25), (4, 1), (30, 10), (2, 1)),
        "transport": (2, 10, 1),
    },
}


def _evidence(period, unit, rationale, *, source=SOURCE, status="ASSUMPTION"):
    row = evidence(period, unit, rationale, source=source, status=status, scope=SCOPE)
    return row | {"as_of": "2026-12-05"}


def _program_costs(period):
    year = period == YEAR_DAYS
    settings = (
        ("development", "Разработка и проверка", "implementation", 10, 12_000, "чел.-день"),
        ("training", "Обучение персонала", "implementation", 2, 12_000, "чел.-день"),
        ("integration", "Настройка обмена данными", "implementation", 3, 12_000, "чел.-день"),
        ("servers", "Серверы и хранение данных", "recurring", 12 if year else 3, 10_000, "месяц"),
        ("support", "Сопровождение и персонал", "recurring", 7 if year else 4, 10_000, "чел.-день"),
        ("field_visits", "Выезды специалистов", "recurring", 4 if year else 2, 18_000, "выезд"),
    )
    lines = [
        line_item(key, label, category, 0, quantity, rate, _evidence(
            period, unit, "Сценарный объём работ или использования инфраструктуры за период.",
            source=SOURCE if year and category == "recurring" else PILOT_BUDGET_SOURCE,
        )) for key, label, category, quantity, rate, unit in settings
    ]
    if year:
        lines.append(line_item("annual_extension", "Расширение интеграции и контроля", "implementation",
                               0, 6, 12_000, _evidence(period, "чел.-день",
                                                      "Доработка обмена и отчётности для годовой работы на Яне.")))
    return lines


def _payback(period, active, start, setup, operating, gains, transport):
    """Return the time of sustained payback in calendar days from deployment."""
    if gains - transport - setup - operating <= 0:
        return None
    expense_daily = operating / period
    before_open = start - 1
    surplus_daily = (gains - transport) / active - expense_daily
    return before_open + (setup + before_open * expense_daily) / surplus_daily


def _phase(case, *, realization, period, active, season_start):
    exposure = active / PILOT_DAYS
    lines = _program_costs(period)
    raw_opportunities = {}
    for (key, label, category, rate, unit, rationale), (before, technical) in zip(
        OPPORTUNITIES, case["opportunities"], strict=True
    ):
        before *= exposure
        technical *= exposure
        raw_opportunities[key] = (before - technical) * rate
        expected_after = before - (before - technical) * realization
        cap = 50_000 * exposure if category == "contract" else None
        lines.append(line_item(key, label, category, before, expected_after, rate,
                               _evidence(period, unit, rationale), cap_rub=cap))
    for (key, label, rate, unit, rationale), quantity in zip(TRANSPORT, case["transport"], strict=True):
        lines.append(line_item(key, label, "transport", 0, quantity * exposure, rate,
                               _evidence(period, unit, rationale)))
    missing = _evidence(period, "RUB/т", "Нет подтверждённых оплачиваемого спроса и свободной мощности.",
                        status="UNAVAILABLE")
    evaluated = calculate_phase({
        "period_days": period, "line_items": lines, "event_sensitivity": None,
        "contribution_margin": {
            "status": "UNAVAILABLE", "capacity_t": None, "paying_demand_t": None,
            "unit_margin_rub": None, "schedule_reference": None, "demand_reference": None,
            "evidence": missing,
        },
    })
    breakdown = evaluated["breakdown"]
    modeled = fsum(raw_opportunities.values())
    expected = fsum((breakdown["avoided_incremental_carrier_cost_rub"],
                     breakdown["avoided_contract_losses_rub"]))
    setup = breakdown["implementation_cost_rub"]
    operating = breakdown["recurring_cost_rub"]
    transport = breakdown["incremental_transport_cost_rub"]
    cost = fsum((setup, operating, transport))
    net = evaluated["net_effect_rub"]
    return {
        "period_days": period, "active_days": active, "season_start_day": season_start,
        "realization": realization,
        "modeled_avoided_cost_rub": modeled, "expected_avoided_cost_rub": expected,
        "implementation_cost_rub": setup, "operating_cost_rub": operating,
        "shadow_program_budget_rub": setup + operating if period == PILOT_DAYS else None,
        "alternative_transport_cost_rub": transport, "incremental_cost_rub": cost,
        "expected_net_effect_rub": net, "roi": net / cost,
        "payback_days": _payback(period, active, season_start, setup, operating, expected, transport),
        "break_even": {
            "required_avoided_cost_rub": cost, "required_realization": cost / modeled if modeled else None,
            "achievable_at_full_realization": modeled >= cost,
        },
        "line_items": [
            row | {"modeled_avoided_cost_rub": raw_opportunities.get(row["id"])}
            for row in evaluated["line_items"]
        ],
    }


def pilot_economics(*, realization=None, annual_active_days=None):
    """Evaluate the three Stage 9 scenarios and sensitivity on the base case."""
    if realization is not None and (type(realization) not in (int, float) or not 0 <= realization <= 1):
        raise InvalidInput("realization must be a finite number from 0 to 1")
    if annual_active_days is not None and (type(annual_active_days) is not int
            or not 1 <= annual_active_days <= YEAR_DAYS-YEAR_SEASON_START+1):
        raise InvalidInput("annual_active_days must be an integer from 1 to 305")

    def assess(case, factor, year_days):
        return {
            "pilot_90d": _phase(case, realization=factor, period=PILOT_DAYS, active=PILOT_DAYS, season_start=1),
            "year_12m": _phase(case, realization=factor, period=YEAR_DAYS,
                              active=year_days, season_start=YEAR_SEASON_START),
        }

    def settings(case):
        return (case["realization"] if realization is None else realization,
                case["annual_active_days"] if annual_active_days is None else annual_active_days)

    results = {key: assess(case, *settings(case)) for key, case in SCENARIOS.items()}
    base = SCENARIOS["base"]
    base_factor, base_days = settings(base)
    adoption_rows = []
    for factor in sorted({0, 0.25, 0.5, 0.75, 1, base_factor}):
        phases = assess(base, factor, base_days)
        adoption_rows.append({
            "value": factor, "pilot_90d_net_rub": phases["pilot_90d"]["expected_net_effect_rub"],
            "year_12m_net_rub": phases["year_12m"]["expected_net_effect_rub"],
        })
    season_rows = []
    for days in sorted({60, 90, 120, 150, 180, base_days}):
        year = assess(base, base_factor, days)["year_12m"]
        season_rows.append({"value": days, "year_12m_net_rub": year["expected_net_effect_rub"]})
    return {
        "schema": VERSION, "currency": "RUB", "status": "assumption_based",
        "scope": SCOPE, "operationally_authorized": False,
        "scenario_labels": {key: case["label"] for key, case in SCENARIOS.items()},
        "scenarios": results,
        "sensitivity": {"reference_scenario": "base", "realization": adoption_rows,
                        "annual_active_days": season_rows},
        "transport_model_comparison": {
            "status": "MODEL_CALCULATED", "scope": "Яна / один модельный снимок",
            "original_cost_rub": 326_000, "alternative_cost_rub": 316_000,
            "avoided_cost_rub": 10_000, "delivered_t": 40,
            "source": "docs/STAGE7_ECONOMICS.md#проверенные-транспортные-сравнения",
        },
        "observed_effect": {
            "status": "UNAVAILABLE", "net_effect_rub": None, "roi": None, "payback_days": None,
            "reason": "Нет сопоставимых фактических рейсов, счетов, платежей и затрат внедрения ЛОРП.",
            "source": "docs/STAGE7_PILOT_2027.md#данные-и-обработка-пропусков",
        },
    }


if __name__ == "__main__":
    print(json.dumps(pilot_economics(), ensure_ascii=False, allow_nan=False, indent=2))
