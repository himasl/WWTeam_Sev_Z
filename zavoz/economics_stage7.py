"""Additive carrier economics and transportation trade-offs on checked plans."""

from collections.abc import Mapping
from copy import deepcopy
from datetime import date
from math import ceil, fsum, isclose, isfinite

from .business import calculate_economics, compare_kpis
from .domain import InvalidInput, indexed
from .simulation import snapshot_hash


VERSION = "zavoz.economics.v2"
RUN_VERSION = "zavoz.run-economics.v2"
SCENARIOS = ("cautious", "base")
PHASES = ("before", "pilot", "scale")
CATEGORIES = {"incidental", "contract", "transport", "implementation", "recurring", "other"}
EVIDENCE_STATES = {"ASSUMPTION", "MODEL_CALCULATED", "OBSERVED", "UNAVAILABLE"}
MODEL_DATE = "2026-12-04"
MODEL_SOURCE = "docs/STAGE7_ECONOMICS.md#сценарии-на-90-дней"
_EVIDENCE_FIELDS = {
    "source", "status", "as_of", "unit", "period_days", "scope", "rationale", "uncertainty",
}
_LINE_FIELDS = {
    "id", "label", "category", "before_quantity", "after_quantity", "rate_rub",
    "applicability", "cap_rub", "cost_basis", "eligible_avoidable_pool", "evidence",
}
_MARGIN_FIELDS = {
    "status", "capacity_t", "paying_demand_t", "unit_margin_rub",
    "schedule_reference", "demand_reference", "evidence",
}
_PHASE_FIELDS = {"period_days", "line_items", "contribution_margin", "event_sensitivity"}


def _mapping(value, fields, label):
    if not isinstance(value, Mapping) or set(value) != fields:
        raise InvalidInput(f"{label} requires exactly {', '.join(sorted(fields))}")
    return value


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise InvalidInput(f"{label} requires non-empty text")
    return value


def _number(value, label, *, floor=0, ceiling=None):
    if type(value) not in (int, float):
        raise InvalidInput(f"invalid numeric value for {label}")
    try:
        valid = isfinite(value)
    except OverflowError:
        valid = False
    if not valid or (floor is not None and value < floor) or (ceiling is not None and value > ceiling):
        raise InvalidInput(f"invalid numeric value for {label}")
    return value


def _integer(value, label, *, floor=0):
    if type(value) is not int:
        raise InvalidInput(f"{label} requires an integer")
    return _number(value, label, floor=floor)


def _sum(values, label, *, floor=0):
    try:
        result = fsum(values)
    except (ValueError, OverflowError) as exc:
        raise InvalidInput(f"invalid total for {label}") from exc
    return _number(result, label, floor=floor)


def _evidence(raw, period_days, *, allow_unknown=False):
    row = _mapping(raw, _EVIDENCE_FIELDS, "evidence")
    for field in ("status", "source", "as_of", "unit", "scope", "rationale", "uncertainty"):
        _text(row[field], f"evidence.{field}")
    if row["status"] not in EVIDENCE_STATES or (row["status"] == "UNAVAILABLE" and not allow_unknown):
        raise InvalidInput("monetary values require identifiable evidence status and source")
    try:
        if date.fromisoformat(row["as_of"]).isoformat() != row["as_of"]:
            raise ValueError
    except ValueError as exc:
        raise InvalidInput("evidence.as_of requires an ISO calendar date") from exc
    if _integer(row["period_days"], "evidence.period_days", floor=1) != period_days:
        raise InvalidInput("evidence period is not comparable to the economic phase")
    return dict(row)


def _money_line(raw, period_days):
    row = _mapping(raw, _LINE_FIELDS, "economic line")
    for key in ("id", "label", "category"):
        _text(row[key], key)
    category = row["category"]
    if category not in CATEGORIES:
        raise InvalidInput("unsupported economic line category")
    before = _number(row["before_quantity"], "before_quantity")
    after = _number(row["after_quantity"], "after_quantity")
    rate = _number(row["rate_rub"], "rate_rub")
    applicability = _number(row["applicability"], "applicability", ceiling=1)
    cap = row["cap_rub"]
    if cap is not None:
        _number(cap, "cap_rub")
    if category == "contract" and cap is None:
        raise InvalidInput("a contract loss line requires an explicit contractual cap")
    if type(row["eligible_avoidable_pool"]) is not bool or (
        row["eligible_avoidable_pool"] != (category == "incidental")
    ):
        raise InvalidInput("only incidental carrier cost lines form the avoidable cost pool")
    basis = row["cost_basis"]
    if not isinstance(basis, (tuple, list)) or not basis:
        raise InvalidInput("a line requires identifiable cost basis entries")
    basis = [_text(value, "cost basis") for value in basis]
    if len(set(basis)) != len(basis):
        raise InvalidInput("duplicate cost basis")
    evidence = _evidence(row["evidence"], period_days)

    def cost(quantity):
        gross = _number(quantity * rate, "gross cost")
        return _number((gross if cap is None else min(gross, cap)) * applicability, "conditional cost")

    baseline, alternative = cost(before), cost(after)
    return dict(row) | {
        "cost_basis": basis, "evidence": evidence, "baseline_rub": baseline,
        "alternative_rub": alternative, "net_effect_rub": baseline - alternative,
    }


def _contribution_margin(raw, period_days):
    row = _mapping(raw, _MARGIN_FIELDS, "contribution margin")
    state = _text(row["status"], "margin.status")
    if state not in {"UNAVAILABLE", "ASSUMPTION", "VERIFIED"}:
        raise InvalidInput("unsupported extra margin status")
    evidence = _evidence(row["evidence"], period_days, allow_unknown=state == "UNAVAILABLE")
    if state == "UNAVAILABLE":
        if any(row[key] is not None for key in _MARGIN_FIELDS - {"status", "evidence"}):
            raise InvalidInput("unavailable margin inputs must be null")
        return dict(row) | {"evidence": evidence, "additional_paid_t": None,
                            "incremental_contribution_margin_rub": 0, "conditional_margin_rub": None}
    capacity = _number(row["capacity_t"], "margin.capacity_t")
    demand = _number(row["paying_demand_t"], "margin.paying_demand_t")
    unit_margin = _number(row["unit_margin_rub"], "margin.unit_margin_rub", floor=None)
    volume = min(capacity, demand)
    potential = _number(volume * unit_margin, "contribution margin", floor=None)
    if state == "VERIFIED":
        _text(row["schedule_reference"], "margin.schedule_reference")
        _text(row["demand_reference"], "margin.demand_reference")
        if evidence["status"] not in {"OBSERVED", "MODEL_CALCULATED"}:
            raise InvalidInput("counted margin requires verified evidence")
    else:
        if row["schedule_reference"] is not None or row["demand_reference"] is not None:
            raise InvalidInput("conditional margin must not claim verified schedule or paying demand")
        if evidence["status"] != "ASSUMPTION":
            raise InvalidInput("conditional margin must be marked as an assumption")
    return dict(row) | {
        "evidence": evidence, "additional_paid_t": volume if state == "VERIFIED" else None,
        "conditional_paid_t": volume if state == "ASSUMPTION" else None,
        "incremental_contribution_margin_rub": potential if state == "VERIFIED" else 0,
        "conditional_margin_rub": potential if state == "ASSUMPTION" else None,
    }


def _event_threshold(raw, fixed_program_cost, period_days):
    if raw is None:
        return None
    row = _mapping(raw, {"net_per_qualifying_event_rub", "evidence"}, "per-event sensitivity")
    amount = _number(row["net_per_qualifying_event_rub"], "net contribution per event", floor=None)
    ratio = _number(fixed_program_cost / amount, "event break-even ratio") if amount > 0 else None
    return {
        "net_per_qualifying_event_rub": amount, "fixed_program_cost_rub": fixed_program_cost,
        "minimum_qualifying_events": ceil(ratio) if ratio is not None else None,
        "status": "counterfactual_threshold" if ratio is not None else "not_achievable",
        "evidence": _evidence(row["evidence"], period_days),
    }


def calculate_phase(raw):
    """Compare direct costs over a shared period. Assumed extra margin stays separate."""
    raw = _mapping(raw, _PHASE_FIELDS, "economic phase")
    period = _integer(raw["period_days"], "period_days", floor=1)
    if not isinstance(raw["line_items"], (list, tuple)):
        raise InvalidInput("line_items requires a list")
    lines = [_money_line(row, period) for row in raw["line_items"]]
    all_basis = [basis for row in lines for basis in row["cost_basis"]]
    if len(set(all_basis)) != len(all_basis) or len({row["id"] for row in lines}) != len(lines):
        raise InvalidInput("overlapping or duplicate cost basis")
    margin = _contribution_margin(raw["contribution_margin"], period)

    incidental = [row for row in lines if row["eligible_avoidable_pool"]]
    avoided = _sum((max(0, row["net_effect_rub"]) for row in incidental), "avoided incidental expenses")
    incidental_added = _sum((max(0, -row["net_effect_rub"]) for row in incidental), "added incidental expenses")
    amounts = {
        category: _sum((row["net_effect_rub"] for row in lines if row["category"] == category),
                       f"{category} net effect", floor=None)
        for category in ("contract", "transport", "implementation", "recurring", "other")
    }
    added_other = _sum((incidental_added, -amounts["other"]), "other incremental costs", floor=None)
    counted_margin = margin["incremental_contribution_margin_rub"]
    breakdown = {
        "avoided_incremental_carrier_cost_rub": avoided,
        "avoided_contract_losses_rub": amounts["contract"] if any(row["category"] == "contract" for row in lines) else None,
        "incremental_contribution_margin_rub": counted_margin,
        "incremental_transport_cost_rub": -amounts["transport"] if any(row["category"] == "transport" for row in lines) else None,
        "implementation_cost_rub": -amounts["implementation"],
        "recurring_cost_rub": -amounts["recurring"],
        "other_incremental_cost_rub": added_other,
    }
    costs_less_other_benefits = _sum((
        -amounts["transport"], -amounts["implementation"], -amounts["recurring"], added_other,
        -amounts["contract"], -counted_margin,
    ), "net costs before avoided incidental expenses", floor=None)
    pool = _sum((row["baseline_rub"] for row in incidental), "avoidable carrier baseline pool")
    net = _sum((avoided, -costs_less_other_benefits), "net effect", floor=None)
    required = max(0, costs_less_other_benefits)
    fixed_cost = max(0, _sum((-amounts["implementation"], -amounts["recurring"]), "fixed programme cost", floor=None))
    conditional = margin["conditional_margin_rub"]
    return {
        "period_days": period,
        "line_items": lines,
        "breakdown": breakdown,
        "contribution_margin": margin,
        "net_effect_rub": net,
        "conditional_net_effect_rub": None if conditional is None else _sum((net, conditional), "conditional net effect", floor=None),
        "break_even": {
            "required_avoided_expenses_rub": required,
            "eligible_expense_pool_rub": pool,
            "required_avoided_fraction": _number(required / pool, "break-even fraction") if pool else None,
            "achievable_from_pool": required <= pool,
            "events": _event_threshold(raw["event_sensitivity"], fixed_cost, period),
        },
        "roi": None, "payback_days": None,
    }


def calculate_economics_v2(scenarios, *, organization_id):
    """Compare cautious/base counterfactual phases with the same period."""
    _text(organization_id, "organization_id")
    _mapping(scenarios, set(SCENARIOS), "economic scenarios")
    output = {
        scenario: {
            phase: calculate_phase(_mapping(scenarios[scenario], set(PHASES), scenario)[phase])
            for phase in PHASES
        }
        for scenario in SCENARIOS
    }
    periods = {item["period_days"] for group in output.values() for item in group.values()}
    if len(periods) != 1:
        raise InvalidInput("economic scenarios require comparable periods")
    for group in output.values():
        reference = group["before"]["net_effect_rub"]
        for item in group.values():
            item["net_effect_delta_from_before_rub"] = _sum((item["net_effect_rub"], -reference),
                                                            "effect against before", floor=None)
    return {
        "schema": VERSION, "organization_id": organization_id,
        "currency": "RUB", "perspective": "carrier", "status": "assumption_based",
        "period_days": periods.pop(), "scenarios": output,
        "scope": "Carrier only, each phase compared at a common accounting horizon.",
        "unknown": {
            "contract_losses": "No tariff, contract trigger or paid decision is confirmed.",
            "social_and_regional_effect": "Physical delivery outcomes may be shown separately.",
            "cash_flow": "No invoicing, due-date or settlement history was supplied.",
            "real_roi_and_payback": "Actual comparable flows and expenditure dates are unavailable.",
            "wintering_and_empty_return": "No supported occurrence and separate rate were supplied.",
        },
        "operationally_authorized": False,
    }


def evidence(period, unit, rationale, *, source=MODEL_SOURCE, status="ASSUMPTION", scope="ЛОРП / 90-дневный пилотный контур"):
    return {
        "source": source, "status": status, "as_of": MODEL_DATE, "unit": unit, "period_days": period,
        "scope": scope, "rationale": rationale,
        "uncertainty": "Ставки и объёмы для чувствительности. Нужна проверка по первичным данным.",
    }


def line_item(key, label, category, before, after, rate, evidence_row, *, applicability=1, cap_rub=None):
    return {
        "id": key, "label": label, "category": category,
        "before_quantity": before, "after_quantity": after, "rate_rub": rate,
        "applicability": applicability, "cap_rub": cap_rub, "cost_basis": [key],
        "eligible_avoidable_pool": category == "incidental", "evidence": evidence_row,
    }


def _lorp_scenarios():
    period = 90

    def phase(stage, hours, emergency, reserve):
        if stage == "pilot":
            budget = (10, 2, 3, 10_000, 4, 2)
        elif stage == "scale":
            budget = (14, 4, 6, 14_000, 8, 3)
        else:
            budget = (0, 0, 0, 0, 0, 0)
        development, training, integration, infrastructure, support, visits = budget

        def amount(key, label, category, before, after, rate, unit, rationale):
            return line_item(key, label, category, before, after, rate, evidence(period, unit, rationale))

        lines = [
            amount("waiting", "Отдельно оплачиваемое ожидание", "incidental", *hours, 2000, "ч",
                   "Часы условного ожидания сверх тарифа перевозки."),
            amount("emergency_service", "Внешнее аварийное обслуживание", "incidental", *emergency, 100_000, "событие",
                   "Условные закупки при срыве, отдельные от резервного рейса и обычного тарифа."),
            amount("reserve_trip", "Дополнительный резервный рейс", "transport", 0, reserve, 40_000, "рейс",
                   "Условная ставка нового рейса, входит только в транспортные расходы."),
            amount("development", "Разработка и проверка", "implementation", 0, development, 12_000, "чел.-день",
                   "Оценка настройки, интеграционных проверок и приёмочной подготовки."),
            amount("training", "Обучение", "implementation", 0, training, 12_000, "чел.-день",
                   "Оценка подготовки диспетчера и разбора сценариев."),
            amount("integration", "Интеграция", "implementation", 0, integration, 12_000, "чел.-день",
                   "Оценка разового сопоставления и контроля входных форматов."),
            amount("infrastructure", "Инфраструктура", "recurring", 0, 3 if stage != "before" else 0, infrastructure, "30 дней",
                   "Три периода технической эксплуатации, без оценки закупки оборудования."),
            amount("support", "Сопровождение", "recurring", 0, support, 10_000, "чел.-день",
                   "Оценка обслуживания локального прототипа за весь сравниваемый период."),
            amount("field_visit", "Выезды", "recurring", 0, visits, 18_000, "выезд",
                   "Демонстрационный лимит выездов за период, без подтверждённых поставщиков."),
        ]
        margin_evidence = evidence(period, "RUB/т", "Нет проверенного дополнительного расписания и оплачиваемого спроса.",
                                   status="UNAVAILABLE")
        return {
            "period_days": period, "line_items": lines,
            "contribution_margin": {"status": "UNAVAILABLE", "capacity_t": None, "paying_demand_t": None,
                                    "unit_margin_rub": None, "schedule_reference": None, "demand_reference": None,
                                    "evidence": margin_evidence},
            "event_sensitivity": {
                "net_per_qualifying_event_rub": 90_000,
                "evidence": evidence(period, "RUB/событие", "15 ч × 2 000 + 100 000 аварийных затрат − 40 000 резервного рейса. "
                                     "Отдельная сценарная проверка частоты, без суммирования с экономией в основном сценарии."),
            } if stage != "before" else None,
        }

    return {
        "cautious": {
            "before": phase("before", (30, 30), (1, 1), 0),
            "pilot": phase("pilot", (30, 15), (1, 1), 1),
            "scale": phase("scale", (80, 60), (3, 2), 2),
        },
        "base": {
            "before": phase("before", (60, 60), (2, 2), 0),
            "pilot": phase("pilot", (60, 30), (2, 1), 1),
            "scale": phase("scale", (180, 90), (5, 2), 2),
        },
    }


def _portable_scenarios(legacy, organization_id):
    result = {}
    for branch in SCENARIOS:
        phases = {}
        for phase in PHASES:
            raw = legacy[branch][phase]
            period = raw["period_days"]

            def source(unit, rationale):
                return evidence(period, unit, rationale, source="Профиль перевозчика / economics", scope=organization_id)

            lines = [
                line_item("local_pool", "Модельный пул затрат", "incidental",
                          1, 1 - raw["avoided_fraction"], raw["avoidable_expense_pool_rub"],
                          source("доля пула", "Исходное локальное допущение о предотвращаемой доле.")),
            ]
            for name, category, label in (
                ("additional_opex_rub", "other", "Другие операционные расходы"),
                ("implementation_rub", "implementation", "Внедрение"),
                ("recurring_cost_rub", "recurring", "Эксплуатация"),
            ):
                lines.append(line_item(name, label, category, 0, 1, raw[name],
                                      source("период", "Исходное локальное допущение о расходах.")))
            phases[phase] = {
                "period_days": period, "line_items": lines,
                "contribution_margin": {
                    "status": "ASSUMPTION",
                    "capacity_t": raw["available_extra_capacity_t"], "paying_demand_t": raw["paying_demand_t"],
                    "unit_margin_rub": raw["margin_per_t_rub"], "schedule_reference": None, "demand_reference": None,
                    "evidence": source("RUB/т", "Ёмкость, спрос и маржа в профиле заданы для условной проверки."),
                },
                "event_sensitivity": None,
            }
        result[branch] = phases
    return result


def demo_inputs(v1_scenarios, *, organization_id):
    """Return inspectable assumptions for one scoped carrier."""
    calculate_economics(v1_scenarios)
    return _lorp_scenarios() if organization_id == "lorp" else _portable_scenarios(v1_scenarios, organization_id)


def demo_report(v1_scenarios, *, organization_id):
    """Produce the additive calculator without changing or annualizing the legacy report."""
    legacy = calculate_economics(v1_scenarios)
    raw = _lorp_scenarios() if organization_id == "lorp" else _portable_scenarios(v1_scenarios, organization_id)
    return calculate_economics_v2(raw, organization_id=organization_id) | {
        "legacy_reference": legacy,
        "sensitivity": _pilot_sensitivity(raw["base"]["pilot"], organization_id=organization_id),
    }


def effect_region(value):
    """Classify a result while keeping a null unavailable result distinct from zero."""
    if value is None:
        return "unavailable"
    if abs(value) <= 1e-8:
        return "zero"
    return "positive" if value > 0 else "negative"


def sensitivity_row(dimension, value, unit, effect, trace, *, status="computed", detail=None):
    """Provide one experimental point with its scope and evidence."""
    return {
        "dimension": dimension, "parameter_value": value, "parameter_unit": unit,
        "effect_rub": effect, "region": effect_region(effect), "status": status, "evidence": trace,
        **({"detail": detail} if detail is not None else {}),
    }


def demo_sensitivity(v1_scenarios, *, organization_id):
    """Return one carrier's base-pilot financial sensitivity without I/O."""
    pilot = demo_inputs(v1_scenarios, organization_id=organization_id)["base"]["pilot"]
    return _pilot_sensitivity(pilot, organization_id=organization_id)


def _pilot_sensitivity(pilot, *, organization_id):
    rows = []
    baseline = calculate_phase(pilot)
    period = pilot["period_days"]
    funding_need = _sum((max(0, -line["net_effect_rub"]) for line in baseline["line_items"]),
                        "gross new programme costs")

    def add(dimension, value, unit, effect, rationale, *, status="computed", detail=None):
        trace = (evidence(period, unit, rationale) if organization_id == "lorp"
                 else evidence(period, unit, rationale, source="Профиль перевозчика / economics", scope=organization_id))
        rows.append(sensitivity_row(dimension, value, unit, effect, trace, status=status, detail=detail))

    if organization_id != "lorp":
        pool = baseline["break_even"]["eligible_expense_pool_rub"]
        fractions = {0, .1, .2, .5, .75, 1}
        if pool and 0 <= funding_need / pool <= 1:
            fractions.add(funding_need / pool)
        for fraction in sorted(fractions):
            raw = deepcopy(pilot)
            raw["line_items"][0]["after_quantity"] = 1 - fraction
            add("avoided_pool_fraction", fraction, "доля пула", calculate_phase(raw)["net_effect_rub"],
                "Доля местного синтетического пула. Условная дополнительная маржа остаётся отдельно.")
        margin = pilot["contribution_margin"]["unit_margin_rub"]
        for rate in sorted({-abs(margin), 0, margin, 2 * abs(margin), 4 * abs(margin)}):
            raw = deepcopy(pilot)
            raw["contribution_margin"]["unit_margin_rub"] = rate
            result = calculate_phase(raw)
            add("paid_margin_per_t", rate, "RUB/т", result["conditional_net_effect_rub"],
                "Условная ставка сверх расходов на оплачиваемый объём местного профиля.",
                detail={"primary_net_effect_rub": result["net_effect_rub"]})
        for budget in sorted({0, funding_need * .5, funding_need, funding_need * 1.5}):
            executable = budget >= funding_need
            add("available_programme_budget", budget, "RUB", baseline["net_effect_rub"] if executable else None,
                "Финансирование новых локальных расходов за период.",
                status="funded" if executable else "insufficient_budget",
                detail={"required_rub": funding_need, "funding_gap_rub": max(0, funding_need - budget)})
        return rows

    fixed = baseline["break_even"]["events"]["fixed_program_cost_rub"]
    def vary_rate(dimension, key, values, unit, rationale):
        for value in values:
            raw = deepcopy(pilot)
            row = next(item for item in raw["line_items"] if item["id"] == key)
            row["rate_rub"] = value
            n = calculate_phase(raw)["net_effect_rub"]
            add(dimension, value, unit, n, rationale)

    vary_rate("waiting_rate", "waiting", (0, 1000, 2000, 5000, 226000 / 30, 10_000), "RUB/ч",
              "Другие параметры равны базовому пилоту. Ожидание оплачивается отдельно от ставки рейса.")
    vary_rate("emergency_rate", "emergency_service", (0, 50_000, 100_000, 200_000, 266_000, 300_000), "RUB/событие",
              "Базовый пилот предотвращает одно условное аварийное обслуживание. Мера не является тарифом перевозчика.")
    vary_rate("reserve_rate", "reserve_trip", (0, 20_000, 40_000, 75_000, 120_000), "RUB/рейс",
              "Один дополнительный резервный рейс. Резервный тариф не дублирует условный аварийный внешний расход.")
    for events in range(8):
        add("qualifying_event_count", events, "событие", events * 90_000 - fixed,
            "Отдельный результат при однородных, независимых, физически доступных эпизодах. "
            "Избежание затрат из основной модели одновременно не применяется.")
    for multiplier in (0, .05, 14 / 180, .25, .5, 1, 1.5):
        raw = deepcopy(pilot)
        for row in raw["line_items"]:
            if row["category"] == "implementation":
                row["rate_rub"] *= multiplier
        add("implementation_multiplier", multiplier, "доля базовой ставки", calculate_phase(raw)["net_effect_rub"],
            "Единовременные ставки разработки, обучения и интеграции меняются совместно.")
    for multiplier in (0, .25, .5, 1, 1.5, 2):
        raw = deepcopy(pilot)
        for row in raw["line_items"]:
            if row["category"] == "recurring":
                row["rate_rub"] *= multiplier
        add("recurring_multiplier", multiplier, "доля базовой ставки", calculate_phase(raw)["net_effect_rub"],
            "Сопровождение, инфраструктура и выезды за 90 дней меняются совместно.")
    for margin in (-3000, 0, 7500, 12_000, 16_600, 22_000):
        raw = deepcopy(pilot)
        raw["contribution_margin"].update(
            status="ASSUMPTION", capacity_t=15, paying_demand_t=10, unit_margin_rub=margin,
            evidence=evidence(period, "RUB/т", "Условные 15 т дополнительной мощности и 10 т платёжеспособного спроса."),
        )
        result = calculate_phase(raw)
        add("paid_margin_per_t", margin, "RUB/т", result["conditional_net_effect_rub"],
            "Только условный результат, при 10 оплачиваемых тоннах и ставке маржи после переменных затрат.",
            detail={"primary_net_effect_rub": result["net_effect_rub"], "assumed_paid_t": 10})
    required = funding_need
    for budget in (0, 150_000, 250_000, 286_000, 325_000, 326_000, 400_000):
        executable = budget >= required
        add("available_programme_budget", budget, "RUB", baseline["net_effect_rub"] if executable else None,
            "Детерминированная проверка финансирования новых расходов пилота. "
            "Не кассовый прогноз и не перераспределение лимитов между ветвями оптимизатора.",
            status="funded" if executable else "insufficient_budget",
            detail={"required_rub": required, "funding_gap_rub": max(0, required - budget)})
    return rows


def _verified_record(problem, record, fingerprint):
    if not isinstance(record, Mapping) or record.get("status") != "verified":
        raise InvalidInput("economics requires an independently verified plan")
    _text(record.get("id"), "alternative id")
    independent = record.get("independent")
    kpis = record.get("kpis")
    if not isinstance(independent, Mapping) or not isinstance(kpis, Mapping):
        raise InvalidInput("verified economic inputs are missing")
    if independent.get("physically_feasible") is not True or independent.get("deployment_contract_checked") is not True:
        raise InvalidInput("economics requires physical and deployment contract verification")
    measured = independent.get("evaluation")
    if (not isinstance(measured, Mapping) or measured.get("snapshot_sha256") != fingerprint
        or kpis.get("snapshot_sha256") != fingerprint or kpis.get("problem_version") != problem.version
        or kpis.get("schema") != "zavoz.business-kpis.v1"):
        raise InvalidInput("economics requires evidence bound to the same immutable problem")
    branches = measured.get("branches")
    scenario_kpis = kpis.get("scenarios")
    ids = {scenario.id for scenario in problem.active}
    if not isinstance(branches, Mapping) or not isinstance(scenario_kpis, Mapping) or set(branches) != ids or set(scenario_kpis) != ids:
        raise InvalidInput("verification and KPIs need identical active scenario sets")
    return measured, kpis


def _run_plan(problem, measured, kpis):
    legs = indexed(problem.legs)
    values = {}
    for scenario in problem.active:
        row = measured["branches"][scenario.id]
        basis = row.get("leg_load")
        active = row.get("activated_legs")
        if (not isinstance(basis, Mapping) or not isinstance(active, (tuple, list))
            or len(active) != len(basis) or set(active) != set(basis) or not set(basis) <= legs.keys()):
            raise InvalidInput("verified branch is missing mutually consistent cost basis")
        variable = sum(legs[key].cost * _integer(tonnes, "verified leg tonnes", floor=1) for key, tonnes in basis.items())
        fixed = sum(legs[key].fixed_cost for key in basis)
        total = _integer(row.get("cost"), "verified controllable cost")
        sunk = _integer(row.get("sunk"), "verified sunk cost")
        scenario_summary = kpis["scenarios"][scenario.id]
        observed_kpi_cost = scenario_summary["metrics"]["transport_cost_rub"]["value"]
        if variable + fixed != total or total != observed_kpi_cost or scenario_summary["probability"] != scenario.probability:
            raise InvalidInput("verified controllable costs fail reconciliation with rates and KPIs")
        metrics = scenario_summary["metrics"]
        values[scenario.id] = {
            "weight": scenario.probability, "variable_transport_cost_rub": variable,
            "activated_leg_fixed_cost_rub": fixed, "controllable_transport_cost_rub": total,
            "sunk_cost_rub": sunk, "controllable_budget_rub": problem.budget,
            "unused_controllable_budget_rub": None if problem.budget is None else problem.budget - total,
            "delivered_t": metrics["delivered_t"]["value"], "on_time_t": metrics["on_time_t"]["value"],
            "shortage_t": metrics["shortage_t"]["value"], "receivers": scenario_summary["receivers"],
        }
        if problem.budget is not None and total > problem.budget:
            raise InvalidInput("verified controllable costs exceed the branch limit")
    expected = {
        field: _sum((item["weight"] * item[field] for item in values.values()), field)
        for field in ("variable_transport_cost_rub", "activated_leg_fixed_cost_rub", "controllable_transport_cost_rub",
                      "sunk_cost_rub", "delivered_t", "on_time_t", "shortage_t")
    }
    expected_cost = expected["controllable_transport_cost_rub"]
    if not isclose(expected_cost, _number(measured.get("cost"), "verified weighted cost"), rel_tol=1e-12, abs_tol=1e-9):
        raise InvalidInput("weighted cost differs from the checked total")
    return expected, values


def compare_verified_plans(problem, before, after, *, snapshot_id, run_id, alternative_id=None, as_of=None):
    """Describe a common-snapshot cost change, without monetizing physical shortage."""
    _text(snapshot_id, "snapshot_id")
    _text(run_id, "run_id")
    fingerprint = snapshot_hash(problem)
    before_evaluation, before_kpis = _verified_record(problem, before, fingerprint)
    after_evaluation, after_kpis = _verified_record(problem, after, fingerprint)
    if before["id"] == after["id"] or (alternative_id is not None and alternative_id != after["id"]):
        raise InvalidInput("comparison requires two different and correctly identified plans")
    baseline, before_rows = _run_plan(problem, before_evaluation, before_kpis)
    alternative, after_rows = _run_plan(problem, after_evaluation, after_kpis)
    delta = {key: alternative[key] - baseline[key] for key in baseline}
    physically_matched = compare_kpis(before_kpis, after_kpis)["matched_recipient_service"]
    prevent = -delta["shortage_t"]
    additional_cost = delta["controllable_transport_cost_rub"]
    unchanged_sunk = all(row["sunk_cost_rub"] == after_rows[key]["sunk_cost_rub"] for key, row in before_rows.items())
    if not unchanged_sunk:
        raise InvalidInput("sunk costs cannot change between verified plans at one snapshot")
    # Lower aggregate shortage cannot mask a worsening for individual received sites.
    protected_shortage = all(
        sum(after_rows[key]["receivers"][site]["shortage_by_day_t"]) <= sum(values["shortage_by_day_t"])
        for key, row in before_rows.items() for site, values in row["receivers"].items()
    )
    if physically_matched:
        mode = "matched_service_cost_comparison"
    elif prevent > 0 and protected_shortage and additional_cost > 0:
        mode = "planned_reliability_tradeoff"
    else:
        mode = "service_changed_no_savings_claim"
    return {
        "schema": RUN_VERSION, "snapshot_id": snapshot_id, "run_id": run_id,
        "baseline_id": before["id"], "alternative_id": after["id"], "status": "verified_simulation",
        "currency": "RUB", "perspective": "carrier", "comparison_mode": mode,
        "problem_sha256": fingerprint, "problem_version": problem.version, "as_of": as_of,
        "period_days": max(1, problem.days - problem.first_day + 1), "provenance": problem.provenance,
        "baseline": baseline, "alternative": alternative, "delta": delta,
        "matched_recipient_service": physically_matched, "shortage_not_worse_by_recipient": protected_shortage,
        "scenarios": {key: {"baseline": row, "alternative": after_rows[key]} for key, row in before_rows.items()},
        "break_even": {
            "modeled_transport_cost_reduction_rub": max(0, -additional_cost) if physically_matched else None,
            "additional_planned_cost_rub": max(0, additional_cost),
            "prevented_shortage_t": prevent if prevent > 0 else None,
            "cost_per_prevented_shortage_t_rub": additional_cost / prevent if mode == "planned_reliability_tradeoff" else None,
            "required_avoided_losses_rub": max(0, additional_cost) if mode != "service_changed_no_savings_claim" else None,
        },
        "evidence": {
            "source": "immutable snapshot leg rates plus the independent simulator's checked branch loads",
            "status": "MODEL_CALCULATED", "as_of": as_of, "unit": "RUB/model horizon",
            "period_days": max(1, problem.days - problem.first_day + 1), "scope": "carrier controllable model costs",
            "rationale": "Variable load times rate plus one fixed rate for each activated leg.",
            "uncertainty": "Scenario weights are conditional. Unpriced contractual, emergency and social effects are excluded.",
        },
        "calibrated": False, "operationally_authorized": False,
    }


def warning_policy_economics(*, stressed_weight, detection, false_alarm, wait_clear, wait_stress,
                             early_clear, early_stress, can_act=True):
    """Conditional expected costs of acting on an alert versus waiting on a shared event tree."""
    q = _number(stressed_weight, "stressed_weight", ceiling=1)
    tpr = _number(detection, "detection", ceiling=1)
    fpr = _number(false_alarm, "false_alarm", ceiling=1)
    if type(can_act) is not bool:
        raise InvalidInput("can_act requires a boolean")
    for key, value in (("wait_clear", wait_clear), ("wait_stress", wait_stress),
                       ("early_clear", early_clear), ("early_stress", early_stress)):
        _number(value, key)
    alert_clear, alert_stress = (1 - q) * fpr, q * tpr
    miss = q * (1 - tpr)
    expected_wait = _sum(((1 - q) * wait_clear, q * wait_stress), "always wait cost")
    clear_part = _number(fpr * (early_clear - wait_clear), "clear-state incremental cost", floor=None)
    stress_part = _number(tpr * (early_stress - wait_stress), "stress-state incremental cost", floor=None)
    difference = _sum(((1 - q) * clear_part, q * stress_part), "incremental warning cost", floor=None)
    if not can_act:
        threshold, rule = None, "infeasible"
    elif clear_part <= 0 and stress_part <= 0:
        threshold, rule = 0, "all_weights"
    elif clear_part > 0 and stress_part > 0:
        threshold, rule = None, "no_weight"
    else:
        scale = max(abs(clear_part), abs(stress_part))
        left, right = clear_part / scale, stress_part / scale
        threshold = left / (left - right)
        rule = "at_or_above" if stress_part < clear_part else "at_or_below"
    expected_alert_policy = _sum((
        alert_clear * early_clear, alert_stress * early_stress,
        (1 - q) * (1 - fpr) * wait_clear, miss * wait_stress,
    ), "alert policy expected cost") if can_act else None
    return {
        "status": "conditional_assumption" if can_act else "infeasible_action",
        "stressed_weight": q, "p_alert_given_stress": tpr, "p_alert_given_clear": fpr,
        "false_alert_joint_weight": alert_clear, "missed_alert_joint_weight": miss,
        "alert_joint_weight": alert_clear + alert_stress,
        "stress_given_alert": alert_stress / (alert_clear + alert_stress) if alert_clear + alert_stress else None,
        "wait_expected_cost_rub": expected_wait,
        "alert_policy_expected_cost_rub": expected_alert_policy,
        "alert_policy_delta_rub": difference if can_act else None,
        "break_even_stressed_weight": threshold, "break_even_rule": rule,
        "calibrated": False, "operationally_authorized": False,
    }
