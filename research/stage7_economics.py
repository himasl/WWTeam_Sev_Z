"""Reproduce the Stage 7 financial scenarios, independently checked plan controls and sensitivities."""

import argparse
import csv
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from research.stage51_decisions import evaluate_policy, policy_case
from research.yana_retro2026 import make_report
from zavoz.business import demo_economic_inputs, reliability_tradeoff, run_experiments
from zavoz.codec import encode
from zavoz.corridor import load
from zavoz.economics_stage7 import (
    compare_verified_plans, demo_report, evidence, sensitivity_row, warning_policy_economics,
)
from zavoz.forecast_products import ForecastProducts
from zavoz.navigation_forecast import published_forecast
from zavoz.pilot import build_problem
from zavoz.service.profiles import load_profile
from zavoz.service.worker import calculate


def _control_cases(data_root):
    dataset = load(data_root / "yana")
    summaries = {}
    controls = {}
    for case in ("early", "late"):
        problem, context = build_problem(dataset, case)
        worker, ready = calculate(json.loads(encode(problem)), context, 10)
        if not ready:
            raise RuntimeError(f"expected a verified legacy {case} control")
        plans = {entry["id"]: entry for entry in worker["alternatives"] if entry["status"] == "verified"}
        summaries[case] = {
            name: {key: item["kpis"]["expected"][key]["value"]
                   for key in ("transport_cost_rub", "shortage_t", "delivered_t", "on_time_t")}
            for name, item in plans.items()
        }
        if case == "early":
            controls["yana_strong_vs_milp"] = compare_verified_plans(
                problem, plans["strong"], plans["milp"], snapshot_id=plans["milp"]["kpis"]["snapshot_sha256"],
                run_id="offline-stage7-early", alternative_id="milp", as_of=context["as_of"],
            )
            controls["yana_strong_vs_milp"]["identifier_scope"] = "offline control, not a stored service run"
    chosen = [summaries[key]["milp"] for key in ("early", "late")]
    tradeoff = reliability_tradeoff(chosen[0]["transport_cost_rub"], chosen[1]["transport_cost_rub"],
                                    chosen[0]["shortage_t"], chosen[1]["shortage_t"])
    controls["yana_early_late"] = {
        "status": "separate_synthetic_reaction_time_controls", "early": chosen[0], "late": chosen[1],
        "tradeoff": tradeoff, "source": "data/yana and the original stage-4 worker path",
    }
    legacy_replay = make_report(data_root / "yana")
    reconstructed = legacy_replay["modelled_replay"]
    early_replay = reconstructed["after_public_forecast"]["counterfactual"]
    late_replay = reconstructed["after_published_restriction"]["counterfactual"]
    controls["replay_2026_legacy"] = {
        "status": "reexecuted_synthetic_replay_with_historical_signal", "source": "research/yana_retro2026.py",
        "hydro_archive_sha256": legacy_replay["hydro_archive_sha256"],
        "early": early_replay, "late": late_replay,
        "public_forecast": legacy_replay["public_facts"]["public_hydrological_forecast"],
        "tradeoff": reliability_tradeoff(early_replay["cost"], late_replay["cost"],
                                         early_replay["shortage"], late_replay["shortage"]),
        "difference_from_2027_late_fixture": "The replay has an 18 t binding regular-lower reservation. "
            "The remaining 8 t use late-lower at 9 500 RUB/t instead of regular-lower at 4 000 RUB/t.",
    }
    consolidation = run_experiments()["consolidation"]
    controls["synthetic_consolidation"] = {
        "status": "independently_simulated", "matched_recipient_service": consolidation["matched_recipient_service"],
        **{
            marker: {key: consolidation[side]["expected"][key]["value"]
                     for key in ("transport_cost_rub", "delivered_t", "on_time_t", "shortage_t",
                                 "fleet_load_factor", "loaded_transport_legs")}
            for marker, side in (("baseline", "before"), ("alternative", "after"))
        },
    }
    cut = date(2026, 9, 21)
    provider = ForecastProducts(data_root / "yana", hardened=True)
    bundle = provider.report(cut, external=published_forecast(cut))
    cases = {}
    for policy in ("reactive", "external"):
        checked = evaluate_policy(*policy_case(dataset, bundle, policy))["strategies"]["milp"]
        if checked["status"] != "independently_checked":
            raise RuntimeError(f"expected a checked replay policy, got {checked['status']}")
        cases[policy] = {"planned": checked["planned"], "outcomes": checked["outcomes"]}
    planned_delta = cases["external"]["planned"]["cost_rub"] - cases["reactive"]["planned"]["cost_rub"]
    early_stress, wait_stress = (cases[key]["outcomes"]["stress"] for key in ("external", "reactive"))
    shortage = wait_stress["shortage_t"] - early_stress["shortage_t"]
    controls["replay_2026"] = {
        "status": "checked_synthetic_replay_with_historical_signal", "as_of": cut.isoformat(),
        "forecast_origin": "published_external", "model_fixture_sha256": dataset.digest,
        "cases": cases, "additional_planned_cost_rub": planned_delta, "prevented_shortage_stressed_t": shortage,
        "planned_cost_per_prevented_shortage_stressed_t_rub": planned_delta / shortage if shortage > 0 else None,
        "additional_controllable_cost_in_stress_branch_rub": early_stress["cost_rub"] - wait_stress["cost_rub"],
        "potential_losses_valuation": None, "source": "research/stage51_decisions.py",
    }
    return controls


def _replay_sensitivity(replay):
    rows = []
    period = 90

    def add(dimension, value, unit, effect, rationale, *, status="computed", detail=None, source=None):
        trace = evidence(period, unit, rationale, source=source)
        rows.append(sensitivity_row(dimension, value, unit, effect, trace, status=status, detail=detail))

    costs = replay["cases"]
    for loss in (0, 15_000, 30_000, 60_000):
        early, wait = (costs[key]["outcomes"] for key in ("external", "reactive"))
        args = {
            "detection": .8, "false_alarm": .2,
            "wait_clear": wait["clear"]["cost_rub"] + loss * wait["clear"]["shortage_t"],
            "wait_stress": wait["stress"]["cost_rub"] + loss * wait["stress"]["shortage_t"],
            "early_clear": early["clear"]["cost_rub"] + loss * early["clear"]["shortage_t"],
            "early_stress": early["stress"]["cost_rub"] + loss * early["stress"]["shortage_t"],
        }
        first = warning_policy_economics(stressed_weight=0, **args)
        threshold = first["break_even_stressed_weight"]
        grid = [0, .1, .25, .5, .75, .9, 1]
        if threshold is not None and threshold not in grid:
            grid.append(threshold)
        for q in sorted(grid):
            outcome = warning_policy_economics(stressed_weight=q, **args)
            add("early_warning_weight", q, "доля сценария", -outcome["alert_policy_delta_rub"],
                "Дерево clear/stress × alert/no-alert на синтетических исходах реплея. "
                "p(alert|stress)=0,8, p(alert|clear)=0,2 и цена дефицита заданы для чувствительности.",
                detail={"assumed_loss_rub_per_t": loss, **outcome}, source="research/stage51_decisions.py")
        if loss == 30_000:
            outcome = warning_policy_economics(stressed_weight=.25, can_act=False, **args)
            add("early_warning_no_reserve", .25, "доля сценария", None,
                "У ранней реакции нет допустимого резервного ресурса. Порог не применяется.",
                status="infeasible_action", detail=outcome, source="research/stage51_decisions.py")
    return rows


def run(data_root):
    lorp = demo_economic_inputs()
    demonstration = load_profile(data_root, "demo_river_b").manifest.economics.model_dump()
    controls = _control_cases(data_root)
    early = controls["replay_2026"]
    archive = Path(__file__).parent / "results_stage5_1/fleet.json"
    previous = json.loads(archive.read_text(encoding="utf-8"))["economics"]["matched_service_demo_calculator"]
    lorp_report = demo_report(lorp, organization_id="lorp")
    return {
        "schema": "zavoz.stage7-economics-experiments.v1",
        "perspective": "carrier", "status": "synthetic_and_assumption_based",
        "economic_reports": {
            "lorp": lorp_report,
            "demo_river_b": demo_report(demonstration, organization_id="demo_river_b"),
        },
        "prior_stage51_report_reference": {
            "source": "research/results_stage5_1/fleet.json", "sha256": sha256(archive.read_bytes()).hexdigest(),
            "status": "read_preserved_artifact_not_reexecuted",
            "net_effect_rub": {s: {k: {"value": a["net_effect_rub"], "period_days": a["inputs"]["period_days"]}
                                   for k, a in phases.items()} for s, phases in previous["scenarios"].items()},
        },
        "controls": controls,
        "sensitivity": lorp_report["sensitivity"] + _replay_sensitivity(early),
        "operationally_authorized": False,
    }


def _write_tables(output, report):
    with (output / "economics.csv").open("w", encoding="utf-8", newline="") as stream:
        fields = (
            "organization_id", "scenario", "phase", "period_days", "line_id", "category", "label", "unit",
            "before_quantity", "after_quantity", "rate_rub", "applicability", "cap_rub", "baseline_rub",
            "alternative_rub", "line_result_rub", "phase_result_rub", "conditional_phase_result_rub", "break_even_rub",
            "break_even_fraction", "pool_can_cover", "source", "evidence_status", "as_of", "scope",
            "rationale", "uncertainty",
        )
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for organization, block in report["economic_reports"].items():
            for case, phases in block["scenarios"].items():
                for phase, item in phases.items():
                    threshold = item["break_even"]
                    for line in item["line_items"]:
                        trace = line["evidence"]
                        writer.writerow({
                            "organization_id": organization, "scenario": case, "phase": phase,
                            "period_days": item["period_days"], "line_id": line["id"],
                            "evidence_status": trace["status"], "unit": trace["unit"],
                            **{key: trace[key] for key in ("source", "as_of", "scope", "rationale", "uncertainty")},
                            **{key: line[key] for key in ("category", "label", "before_quantity", "after_quantity",
                                                       "rate_rub", "applicability", "cap_rub", "baseline_rub", "alternative_rub")},
                            "line_result_rub": line["net_effect_rub"], "phase_result_rub": item["net_effect_rub"],
                            "conditional_phase_result_rub": item["conditional_net_effect_rub"],
                            "break_even_rub": threshold["required_avoided_expenses_rub"],
                            "break_even_fraction": threshold["required_avoided_fraction"],
                            "pool_can_cover": threshold["achievable_from_pool"],
                        })
    with (output / "economics-sensitivity.csv").open("w", encoding="utf-8", newline="") as stream:
        fields = ("dimension", "parameter_value", "parameter_unit", "effect_rub", "region", "status", "detail_json",
                  "source", "evidence_status", "as_of", "period_days", "scope", "rationale", "uncertainty")
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for item in report["sensitivity"]:
            trace = item["evidence"]
            writer.writerow(
                {key: item[key] for key in ("dimension", "parameter_value", "parameter_unit", "effect_rub", "region", "status")}
                | {key: trace[key] for key in ("source", "as_of", "period_days", "scope", "rationale", "uncertainty")}
                | {"evidence_status": trace["status"],
                   "detail_json": json.dumps(item["detail"], ensure_ascii=False) if "detail" in item else ""}
            )


def _plot(output, sensitivity):
    from matplotlib import use
    use("Agg")
    from matplotlib import pyplot as plt
    from matplotlib.ticker import EngFormatter

    dimensions = {
        "waiting_rate": ("Ожидание", "₽/ч"),
        "emergency_rate": ("Аварийное обслуживание", "₽/событие"),
        "reserve_rate": ("Резервный рейс", "₽/рейс"),
        "qualifying_event_count": ("Подходящие срывы", "число событий"),
        "implementation_multiplier": ("Внедрение", "множитель ставки"),
        "recurring_multiplier": ("Эксплуатация", "множитель ставки"),
        "paid_margin_per_t": ("Условная маржа", "₽/т"),
        "available_programme_budget": ("Лимит расходов пилота", "₽"),
        "early_warning_weight": ("Действие по предупреждению", "условный вес неблагоприятной ветви"),
    }
    dim_colors = ("#345c76", "#2b6f53", "#a05b2c", "#785781")
    fig, axes = plt.subplots(3, 3, figsize=(13.5, 9.5), constrained_layout=True)
    for axis, (key, (name, unit)) in zip(axes.flat, dimensions.items()):
        group = [row for row in sensitivity if row["dimension"] == key]
        axis.set_title(name, loc="left", fontsize=11, fontweight="semibold")
        axis.set_xlabel(unit, fontsize=9)
        axis.axhline(0, color="#8c9a94", linewidth=.9)
        axis.grid(axis="y", alpha=.2)
        axis.yaxis.set_major_formatter(EngFormatter(sep=""))
        if key == "early_warning_weight":
            for color, loss in zip(dim_colors, (0, 15_000, 30_000, 60_000)):
                values = [row for row in group if row["detail"]["assumed_loss_rub_per_t"] == loss]
                axis.plot([row["parameter_value"] for row in values],
                          [row["effect_rub"] for row in values], marker=".", color=color,
                          label=f"{loss / 1000:g} тыс. ₽/т")
            axis.legend(fontsize=7, frameon=False, loc="best")
        else:
            amount = [row for row in group if row["effect_rub"] is not None]
            axis.plot([row["parameter_value"] for row in amount], [row["effect_rub"] for row in amount],
                      marker="o", markersize=3.5, color="#226b49")
            if key == "available_programme_budget":
                axis.axvspan(0, 326_000, color="#ead7c9", alpha=.45)
                axis.set_xlim(0, 412_000)
                axis.annotate("финансирования\nнедостаточно", (148_000, -.12e6), ha="center",
                              fontsize=8, color="#70462d")
            if unit.startswith("₽"):
                axis.xaxis.set_major_formatter(EngFormatter(sep=""))
        axis.set_ylabel("Эффект, ₽", fontsize=9)
    fig.suptitle("Чувствительность условной экономики ЛОРП · базовый 90-дневный пилот", fontsize=15)
    fig.savefig(output / "economics-sensitivity.png", dpi=150, bbox_inches="tight")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=Path("data"))
    parser.add_argument("--output", type=Path, default=Path("research/results_stage7"))
    parser.add_argument("--no-plot", action="store_true", help="generate JSON and CSV without matplotlib")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    report = run(args.data_root)
    path = args.output / "economics.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    _write_tables(args.output, report)
    if not args.no_plot:
        with TemporaryDirectory(prefix="stage7-matplotlib-") as config:
            os.environ.setdefault("MPLCONFIGDIR", config)
            _plot(args.output, report["sensitivity"])
    print(f"{path}: {len(report['sensitivity'])} sensitivity observations and {len(report['controls'])} controls")


if __name__ == "__main__":
    main()
