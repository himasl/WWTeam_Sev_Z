import json
from pathlib import Path

import pytest

from research.stage91_strategies import compare_strategies
from zavoz.codec import decode
from zavoz.economics_stage91 import corridor_economics
from zavoz.simulation import evaluate

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def comparison():
    return compare_strategies(ROOT / "data/yana")


def test_rejected_original_is_distinct_from_verified_stop(comparison):
    case = comparison["cases"]["yana_2026_09_22"]
    assert case["original_unmodified"]["status"] == "rejected"
    assert case["original_unmodified"]["outcome"] is None
    assert case["original_before_tightening"]["outcome"]["transport_spend_rub"] == 24_000
    original = case["strategies"]["original"]
    assert (original["action"], original["delivered_t"], original["shortage_t"]) == ("stop", 0, 10)
    assert original["transport_spend_rub"] == 0
    assert all(row["verified"] and row["snapshot_sha256"] == case["snapshot_sha256"]
               for row in case["strategies"].values())


def test_common_snapshot_distinguishes_mode_access_from_algorithm(comparison):
    cases = comparison["cases"]
    results = cases["yana_2026_09_22"]["strategies"]
    assert results["river_milp"]["delivered_t"] == 0
    for method in ("strong", "multimodal_milp"):
        row = results[method]
        assert (row["delivered_t"], row["on_time_t"], row["shortage_t"]) == (8, 8, 2)
        assert row["cost_by_mode"] == {"transfer": 5_200, "road": 50_000}
        assert row["plan"] == {"one": {"road_transfer": 8}}
    for case in cases.values():
        assert case["strategies"]["river_milp"]["solver"]["status"] == "optimal"
        assert case["strategies"]["multimodal_milp"]["solver"]["status"] == "optimal"
    assert cases["normal_river"]["strategies"]["multimodal_milp"]["transport_spend_rub"] == 24_000
    assert cases["low_depth"]["strategies"]["river_milp"]["delivered_t"] == 5
    assert cases["low_depth"]["strategies"]["multimodal_milp"]["delivered_t"] == 10
    assert cases["ice_no_alternative"]["strategies"]["multimodal_milp"]["delivered_t"] == 0
    assert cases["ice_budget_cap"]["strategies"]["multimodal_milp"]["transport_spend_rub"] == 16_800
    assert cases["ice_budget_cap"]["original_before_tightening"]["reason"] == "controllable budget exceeded"


def test_economics_separates_replay_shadow_and_deployment(comparison):
    result = corridor_economics(comparison)
    replay = result["replay"]
    assert replay["additional_spend_rub"] == 55_200
    assert replay["shortage_avoided_t"] == 8
    assert replay["break_even_disruption_rub_per_t"] == 6_900
    assert replay["realized_net_effect_rub"] is None
    assert replay["sensitivity"][2]["conditional_net_before_program_rub"] == 40_800
    assert result["shadow"]["program_cost_rub"] == 286_000
    assert result["shadow"]["executed_recommendation_effect_rub"] == 0
    assert result["shadow"]["observed_net_effect_rub"] is None
    phases = result["deployment"]["scenarios"]
    assert phases["base"]["pilot_90d"]["expected_net_effect_rub"] == -224_250
    assert phases["base"]["year_12m"]["expected_net_effect_rub"] < 0
    assert phases["optimistic"]["year_12m"]["expected_net_effect_without_penalties_rub"] == 251_000
    assert result["observed_effect"]["net_effect_rub"] is None


def test_generated_json_matches_replay_and_economics(comparison):
    folder = ROOT / "research/results_stage9_1"
    computed = {"strategies": comparison, "economics": corridor_economics(comparison)}
    for name, expected in computed.items():
        assert json.loads((folder / f"{name}.json").read_text()) == expected

    for case in computed["strategies"]["cases"].values():
        problem = decode(case["snapshot"])
        for plan in case["strategies"].values():
            execution = evaluate(problem, plan["plan"])
            assert execution.snapshot_sha256 == case["snapshot_sha256"]
            assert execution.cost == plan["transport_spend_rub"]
            assert execution.shortage == plan["shortage_t"]
