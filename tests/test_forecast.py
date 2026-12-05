from datetime import date, timedelta

from zavoz.forecast import Level, backtest, brier, forecast, ice_window, transport_condition


def series(n=19):
    start = date(2026, 9, 1)
    return [Level("test", t := start+timedelta(days=i), t, 100+i*i, "fixture", "SYNTHETIC")
            for i in range(n)]


def test_forecast_does_not_read_future_and_compares_identical_origins():
    rows = series()
    cut = rows[11].observed
    assert forecast(rows, cut) == forecast(rows[:12], cut)
    actual = backtest(rows)
    assert actual["n"] > 0
    assert len({v["n"] for v in actual["metrics"].values()}) == 1
    assert actual["metrics"]["ridge_ar"]["mae"] < actual["metrics"]["persistence"]["mae"]


def test_published_date_controls_assimilation_even_if_measurement_was_earlier():
    rows = series(6)
    row = rows[-1]
    delayed = Level(row.station, row.observed, row.observed+timedelta(1),
                    row.value, row.unit, row.source)
    output = forecast(rows[:-1]+[delayed], row.observed)
    assert output["status"] == "stale_latest_observation"
    assert output["forecasts"]["persistence"] == rows[-2].value


def test_no_false_ice_calibration_or_clearance():
    now = date(2026, 9, 24)
    assert transport_condition(issued=now+timedelta(1), as_of=now,
                               official="confirmed").status == "unknown"
    assert transport_condition(issued=now, as_of=now, official="closed").status == "closed"
    assert brier(((.4,1),))["status"] == "insufficient_labels"
    assert ice_window([], station="A", event="freeze_up", season=2027,
                      as_of=now)["status"] == "insufficient_comparable_seasons"


def test_replay_threshold_rejects_mismatched_unit(tmp_path):
    import pytest
    from research.yana_retro2026 import read_archive
    from zavoz.domain import InvalidInput

    file = tmp_path/"hydro.csv"
    file.write_text("station,observation_date,published_date,level_raw,unit,source_url\n"
                    "Усть-Куйга,2026-09-23,2026-09-23,4.46,m,example\n")
    with pytest.raises(InvalidInput, match="centimetres"):
        read_archive(file)
