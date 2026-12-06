from datetime import date, timedelta

from research.extended_season_model_validation import evaluate


def test_time_split_models_keep_heldout_targets_out_of_training():
    observations = {}
    start = date(2026, 6, 1)
    for offset in range(122):
        day = start + timedelta(days=offset)
        observations[day] = {
            "date": day,
            "published": day,
            "depth_cm": 180 - offset // 4 + offset % 3,
            "relation": ">" if offset == 50 else "=",
            "reach": "Demo reach",
        }

    metrics, predictions = evaluate({"demo-reach": observations})

    assert {row["model"] for row in metrics} == {
        "persistence", "trend", "ridge_ar", "hist_gradient_boosting",
    }
    assert all(row["status"] == "evaluated" for row in metrics)
    assert all(row["train_target_end"] <= "2026-07-31" for row in metrics)
    heldout = [row for row in predictions if row["split"] == "test"]
    assert heldout
    assert all(row["target_date"].startswith("2026-09-") for row in heldout)
    assert all(row["known_through"] <= row["issue_date"] for row in heldout)
