from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from research.stage9_backtest import evaluate_archive
from research.stage9_multimodal import CUT, SEGMENT, STATION, envelopes, example, schedule
from zavoz.domain import Condition, InvalidInput
from zavoz.forecast import DAY, Level
from zavoz.forecast_stage5 import GaugeSeries
from zavoz.forecast_stage9 import (
    DailyIce, DailyWeather, ICE_MODELS, WeatherHistory, ice_backtest, ice_trajectory, water_backtest, water_trajectory,
)
from zavoz.stage9_data import catalogue
from zavoz.stage9_products import archived_trajectory
from zavoz.stage9_transport import ForecastPoint, RoadEnvelope, RoadWindow, tighten

YANA = Path("data/yana")


def point(**kwargs):
    inputs = {"station_id": STATION, "segment_id": SEGMENT, "issue_date": CUT,
              "available_on": CUT, "target_date": CUT + 3 * DAY, "horizon_days": 3,
              "fairway_depth_cm": 180.0, "ice_state": "open_water", "hazardous_ice_probability": 0.0,
              "status": "scenario", "provenance": "SYNTHETIC_SCENARIO", "model_version": "fixture.v1",
              "sources": ("synthetic fixture",)}
    return ForecastPoint(**(inputs | kwargs))


def test_normalized_public_catalogue_and_no_claim_for_unverified_models():
    data = catalogue(YANA)
    assert data["level_coverage"][STATION] == {"2024": 0, "2025": 0, "2026": 136}
    assert len(data["spot_depths"]) == 4
    results = evaluate_archive(data)
    assert results["protocol"]["archive_is_untouched_holdout"] is False
    assert results["ice"]["status"] == results["channel_depth"]["status"] == "unavailable"
    for horizon in ("1", "2", "3"):
        score = results["water_level"][STATION][horizon]
        individual = score["archive_2026"]["individual"]
        assert score["training_pairs"] == 0
        assert individual["persistence"]["n"] > 110
        assert individual["ridge_ar"]["status"] == "unavailable"


def test_late_revision_and_future_outcome_are_invisible_to_trajectory():
    rows = [Level(STATION, CUT - offset * DAY, CUT - offset * DAY, reading, "cm", "source")
            for offset, reading in ((0, 453), (1, 463), (2, 472))]
    original = water_trajectory(GaugeSeries(rows), CUT, 3)
    changed = GaugeSeries(rows + [Level(STATION, CUT, CUT + DAY, 2000, "cm", "revision"),
                                  Level(STATION, CUT + DAY, CUT + DAY, 1400, "cm", "future")])
    assert water_trajectory(changed, CUT, 3) == original
    assert [row["models"]["local_drift"]["point_cm"] for row in original] == [443.5, 434, 424.5]


@pytest.mark.parametrize("station", ["yana-ust-kuyga", "yana-nizhneyansk"])
def test_archive_water_learned_models_use_past_season_data(station):
    pytest.importorskip("sklearn", exc_type=ImportError)
    for cut, status in ((date(2026, 7, 31), "unavailable"), (CUT, "available")):
        report = archived_trajectory(YANA, station, cut, 3)
        for model in ("ridge_ar", "hist_gradient_boosting"):
            points = [row for row in report["points"] if row["model_version"].startswith(model + ".")]
            assert [row["horizon_days"] for row in points] == [1, 2, 3]
            assert all(row["status"] == status for row in points)
            assert all((row["water_level_cm"] is not None) == (status == "available") for row in points)


def test_archive_depth_forecasts_use_only_published_soundings():
    cut = date(2026, 9, 25)
    report = archived_trajectory(YANA, "yana-ust-kuyga", cut, 3)
    assert len(report["spot_depths"]) == 11
    assert max(row["published_date"] for row in report["spot_depths"]) == str(cut)
    values = {}
    for row in report["depth_points"]:
        model = row["model_version"].split(".")[0]
        values.setdefault(model, []).append(row["fairway_depth_cm"])
        assert row["water_level_cm"] is None
    assert values["persistence"] == [105, 105, 105]
    assert values["local_drift"] == [80, 55, 30]
    assert all(depth is not None for depth in values["ridge_ar"])
    assert values["hist_gradient_boosting"] == [None, None, None]
    assert report["operationally_authorized"] is False
    before = archived_trajectory(YANA, "yana-ust-kuyga", date(2026, 9, 14), 3)
    assert before["depth_status"] == "unavailable"
    assert all(row["fairway_depth_cm"] is None for row in before["depth_points"])


@pytest.mark.parametrize("changes", [
    {"target_date": CUT + DAY}, {"available_on": CUT + 3 * DAY}, {"fairway_depth_cm": -1},
    {"hazardous_ice_probability": 1.5}, {"status": "unavailable"}, {"provenance": "MODEL_ON_PUBLIC_OBSERVATIONS"},
    {"water_level_cm": float("inf")}, {"horizon_days": True}, {"unknown": 1},
])
def test_contract_rejects_invalid_atomic_predictions(changes):
    with pytest.raises(ValidationError):
        point(**changes)


def test_locks_are_not_cancelled_and_unmapped_legs_rejected():
    river, road = envelopes()
    with pytest.raises(InvalidInput, match="no explicit transport envelope"):
        tighten(schedule(), anchor=CUT, cut=CUT, points=(), river={}, road=road)
    with pytest.raises(InvalidInput, match="locked cargo conflicts"):
        tighten(replace(schedule(), locks={"original": 1}), anchor=CUT, cut=CUT, points=(), river=river, road=road)


def test_open_ice_does_not_open_closed_winter_road_and_respects_gross_mass():
    river, road = envelopes()
    revised, gates = tighten(schedule(winter="closed", road="confirmed"), anchor=CUT, cut=CUT,
                             points=(point(),), river=river, road=road | {"road": RoadEnvelope(8, 14)})
    assert {leg.id: leg for leg in revised.legs}["winter"].status == "closed"
    assert {gate["leg"]: gate["capacity_t"] for gate in gates}["road"] == 6


def test_forecast_uncertainty_margin_reduces_milp_capacity_separately_from_ukc():
    river, road = envelopes()
    base = schedule()
    forecast = (point(fairway_depth_cm=160.0),)

    standard, standard_gates = tighten(
        base, anchor=CUT, cut=CUT, points=forecast, river=river, road=road,
    )
    robust, robust_gates = tighten(
        base, anchor=CUT, cut=CUT, points=forecast, river=river, road=road,
        uncertainty_margin_cm=10,
    )

    assert next(row for row in standard_gates if row["leg"] == "river")["capacity_t"] == 9
    assert next(row for row in robust_gates if row["leg"] == "river")["capacity_t"] == 7
    assert next(leg for leg in robust.legs if leg.id == "river").allowed_cm == 140
    assert river["river"].vessel.under_keel_cm == 10
    assert next(leg for leg in standard.legs if leg.id == "river").capacity == 9


def test_forecast_uncertainty_margin_must_be_finite_and_nonnegative():
    river, road = envelopes()
    for margin in (-1, float("inf"), float("nan")):
        with pytest.raises(InvalidInput, match="forecast depth and uncertainty margin"):
            tighten(schedule(), anchor=CUT, cut=CUT, points=(point(),), river=river,
                    road=road, uncertainty_margin_cm=margin)


def test_a_forecast_cannot_supply_a_missing_authorized_draft():
    river, road = envelopes()
    base = schedule()
    legs = tuple(replace(leg, draft_cm=0) if leg.id == "river" else leg for leg in base.legs)
    revised, gates = tighten(replace(base, legs=legs), anchor=CUT, cut=CUT, points=(point(),),
                             river=river, road=road)
    assert next(leg for leg in revised.legs if leg.id == "river").status == "closed"
    assert next(row for row in gates if row["leg"] == "river")["reason"] == "prior_draft_gate"


def test_road_limits_need_dated_directional_evidence_outside_synthetic_scenarios():
    river, road = envelopes()
    river = {"river": replace(river["river"], vessel=replace(river["river"].vessel, origin="verified_profile"))}
    base = replace(schedule(winter="closed", road="confirmed"), provenance="OBSERVED_PUBLIC")
    approval = RoadWindow("yard", "receiver", CUT, CUT + 3 * DAY, CUT, "published road window")
    for window, expected in ((None, 0), (replace(approval, published_on=CUT + DAY), 0),
                             (replace(approval, destination="wrong"), 0), (approval, 6)):
        _, gates = tighten(base, anchor=CUT, cut=CUT, points=(), river=river,
                           road=road | {"road": RoadEnvelope(8, 14, window)})
        assert next(row for row in gates if row["leg"] == "road")["capacity_t"] == expected


def test_unknown_after_delay_makes_all_transit_days_unavailable():
    river, road = envelopes()
    problem = schedule()
    branch = replace(problem.active[0], conditions={"river": Condition("confirmed", 3)})
    _, gates = tighten(replace(problem, scenarios=(branch,)), anchor=CUT, cut=CUT,
                       points=(point(),), river=river, road=road)
    assert next(row for row in gates if row["leg"] == "river")["reason"] == "no_data_beyond_forecast_horizon"


def test_public_warning_replay_and_synthetic_regression_cases():
    result = example()
    assert result["forecast"]["water_level_cm"] == 424.5
    assert result["outcome_level"]["value"] == 430
    assert result["original_after_gate"]["shortage_t"] == 10
    assert result["corrected_replay"]["solution"]["shortage_t"] == 2
    assert result["modeled_economics"]["net_rub"] == 40_800
    expected = {"normal": (10, 24_000), "low_depth": (10, 44_000), "ice_winter": (8, 43_200),
                "ice_no_alternative": (0, 0), "budget_limited": (2, 16_800)}
    for name, values in expected.items():
        solution = result["scenario_checks"][name]["solution"]
        assert solution["verified"] and (solution["tonnes_received"], solution["transport_spend_rub"]) == values


def test_all_ml_model_families_on_temporally_split_synthetic_control():
    pytest.importorskip("sklearn", exc_type=ImportError)
    years = (2024, 2025, 2026)
    levels, ice = [], []
    for year in years:
        for i in range(90):
            observed = date(year, 1, 1) + i * DAY
            levels.append(Level(STATION, observed, observed, 100 + (i % 23) ** 2, "cm", "synthetic"))
            danger = i % 12 in (4, 5, 6, 7)
            state = "ice_cover" if i % 12 < 4 else "breakup" if danger else "open_water"
            ice.append(DailyIce(STATION, observed, observed, state, danger, "synthetic"))
    hydro = water_backtest(GaugeSeries(levels))
    frozen = ice_backtest(ice)
    cut = date(2026, 2, 10)
    issued = ice_trajectory(ice, cut, 3)
    assert issued == ice_trajectory([row for row in ice if row.observed <= cut], cut, 3)
    for h in ("1", "2", "3"):
        assert hydro[h]["training_pairs"] > 80
        row = hydro[h]["archive_2026"]["common"]
        assert row["hist_gradient_boosting"]["n"] == row["ridge_ar"]["n"] > 80
        assert all(row["status"] == "evaluated" for row in frozen[h]["archive_2026"]["all"].values())
        assert all(frozen[h]["validation_2025"]["transition"][model]["n"] > 10 for model in ICE_MODELS)
        assert all(row["status"] == "available" and 0 <= row["hazardous_ice_probability"] <= 1
                   for row in issued[int(h)-1]["models"].values())


def test_weather_features_use_publication_date_and_seven_past_days():
    rows = [DailyWeather(CUT - offset * DAY, CUT - offset * DAY, offset - 3, 0, 1, 20, "fixture")
            for offset in range(7)]
    assert WeatherHistory(rows).features(CUT) == (-3, 0, 1, 20, 6, 6)
    late = replace(rows[0], published=CUT + DAY)
    assert WeatherHistory([late, *rows[1:]]).features(CUT) is None
