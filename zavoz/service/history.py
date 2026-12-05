"""Public historical comparison and point-in-time synthetic receipt delays."""

from datetime import date
from hashlib import sha256
import json

from ..business import reliability_tradeoff
from ..corridor import load
from ..pilot import build_problem, explain_changes
from ..planning import report

SIGNALS = {f"2026-09-{day}": day-21 for day in range(21,26)}


class LegacyReplayUnavailable(RuntimeError):
    pass


def read_history(artifact, root):
    from research.yana_retro2026 import WARNING_URL, replay_data

    history = json.loads(artifact.read_text(encoding="utf-8"))
    archive_hash = sha256((root/"raw/hydro_archive.csv").read_bytes()).hexdigest()
    if history["hydro_archive_sha256"] != archive_hash:
        raise LegacyReplayUnavailable("historical replay does not match the hydrology archive")
    variants = history["modelled_replay"]
    early = variants["after_public_forecast"]["counterfactual"]
    late = variants["after_published_restriction"]["counterfactual"]
    dataset = load(root)
    delayed = {}
    for signal, delay in SIGNALS.items():
        if not 1 <= delay <= 3:
            continue
        fixture, mode = replay_data(dataset,archive_hash,before_action=True,receipt_delay_days=delay)
        problem, provenance = build_problem(fixture,mode)
        result = report(problem,time_limit=2)
        explain_changes(problem,result)
        delayed[signal] = {
            "as_of":provenance["as_of"],"status":result["solution"]["status"],
            "window":result["decision_window"],"knowledge_source":WARNING_URL,
            "knowledge_type":"hypothetical delay in receiving the 21 September bulletin",
            "modelled_plan":result["original"],"changes":result["changes"],
            "modelled_fixed":brief(result["comparisons"].get("fixed")),
            "counterfactual":brief(result["solution"]["evaluation"]),
            "project_risk_by_recipient":result["recommended_risk"],
            "gate_is_official_permission":False,
        }
    return history | {
        "receipt_delay_experiments":delayed,
        "effect":reliability_tradeoff(early["cost"],late["cost"],early["shortage"],late["shortage"])
    }


def brief(evaluation):
    return {key:evaluation[key] for key in ("cost","shortage","probability")} if evaluation else None


def select_history(history, signal):
    if signal is None:
        return history | {"view":"retrospective_comparison"}
    delay = SIGNALS[signal]
    facts = history["public_facts"]
    known = {"public_hydrological_forecast":facts["public_hydrological_forecast"]}
    if delay == 4:
        known["same_day_restriction_notice"] = facts["same_day_restriction_notice"]
    if date.fromisoformat(signal) >= date.fromisoformat(facts["prior_ice_warning"]["issued"]):
        known["prior_ice_warning"] = facts["prior_ice_warning"]
    variants = history["modelled_replay"]
    if delay == 0:
        selected = variants["after_public_forecast"]
    elif delay == 4:
        selected = variants["after_published_restriction"]
    else:
        selected = history["receipt_delay_experiments"][signal]
    return {"schema":history["schema"], "view":"point_in_time_replay", "signal_date":signal,
            "public_facts_available":known, "selected_scenario":selected,
            "provenance":"SYNTHETIC operational records around dated public publications"}
