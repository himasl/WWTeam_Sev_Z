"""Separate the value of a model replay from the cash impact on one corridor."""

from .economics_stage9 import pilot_economics


def _replay(evidence):
    before = evidence["strategies"]["original"]
    strong = evidence["strategies"]["strong"]
    after = evidence["strategies"]["multimodal_milp"]
    additional = after["transport_spend_rub"] - before["transport_spend_rub"]
    avoided = before["shortage_t"] - after["shortage_t"]
    threshold = additional / avoided if avoided > 0 else None
    service = ("delivered_t", "on_time_t", "shortage_t", "contract_gap_t")
    matched_service = all(strong[key] == after[key] for key in service)
    return {
        "status": "MODEL_CALCULATED",
        "snapshot_sha256": evidence["snapshot_sha256"],
        "reference": "original after safety projection",
        "reference_action": before["action"],
        "strategy": "multimodal_milp",
        "spend_before_rub": before["transport_spend_rub"],
        "spend_after_rub": after["transport_spend_rub"],
        "spend_after_by_mode_rub": after["cost_by_mode"],
        "additional_spend_rub": additional,
        "shortage_before_t": before["shortage_t"],
        "shortage_after_t": after["shortage_t"],
        "shortage_avoided_t": avoided,
        "break_even_disruption_rub_per_t": threshold,
        "realized_net_effect_rub": None,
        "sensitivity_status": "ASSUMPTION",
        "sensitivity": [
            {"disruption_value_rub_per_t": rate, "conditional_value_rub": avoided * rate,
             "conditional_net_before_program_rub": avoided * rate - additional}
            for rate in sorted({0, 12_000, 18_000} | ({threshold} if threshold is not None else set()))
        ],
        "same_service_control": {
            "strategies": ["strong", "multimodal_milp"],
            "matched_service": matched_service,
            "service_each": {key: after[key] for key in service} if matched_service else None,
            "cost_delta_rub": strong["transport_spend_rub"] - after["transport_spend_rub"]
            if matched_service else None,
        },
        "interpretation": "Synthetic operational inputs. Per-tonne values are sensitivity assumptions.",
    }


def corridor_economics(comparison):
    """Model a shadow study, a 90-day deployment and the same corridor at seasonal exposure."""
    model = pilot_economics()
    shadow_reference = model["scenarios"]["base"]["pilot_90d"]
    shadow_lines = [line for line in shadow_reference["line_items"]
                    if line["category"] in {"implementation", "recurring"}]
    for phases in model["scenarios"].values():
        for phase in phases.values():
            assumed_penalties = sum(line["net_effect_rub"] for line in phase["line_items"]
                                    if line["category"] == "contract")
            phase["expected_net_effect_without_penalties_rub"] = phase["expected_net_effect_rub"] - assumed_penalties

    return {
        "schema": "zavoz.stage9.1.corridor-economics.v1",
        "status": "assumption_based",
        "currency": model["currency"],
        "scope": model["scope"],
        "operationally_authorized": False,
        "replay": _replay(comparison["cases"]["yana_2026_09_22"]),
        "shadow": {
            "status": "ASSUMPTION",
            "period_days": shadow_reference["period_days"],
            "implementation_cost_rub": shadow_reference["implementation_cost_rub"],
            "operating_cost_rub": shadow_reference["operating_cost_rub"],
            "program_cost_rub": shadow_reference["shadow_program_budget_rub"],
            "executed_recommendation_effect_rub": 0,
            "projected_program_cash_flow_rub": -shadow_reference["shadow_program_budget_rub"],
            "observed_net_effect_rub": None,
            "line_items": shadow_lines,
        },
        "deployment": {
            "status": "ASSUMPTION",
            "methodology": "STAGE9_ECONOMICS_REPORT.md",
            "basis": "Standalone budgets for the same corridor. The annual case includes year-one setup.",
            "scenarios": model["scenarios"],
            "scenario_labels": model["scenario_labels"],
            "sensitivity": model["sensitivity"],
        },
        "observed_effect": model["observed_effect"],
    }
