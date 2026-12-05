from datetime import date, timedelta
import csv
from pathlib import Path

import pytest

from research.stage51_gmvo import audit_cache
from research.stage51_hydro import MODELS, frozen_intervals
from research.stage5_sources import GMVO_FIELDS, gmvo_series
from zavoz.domain import InvalidInput
from zavoz.forecast_products import ForecastProducts

ROOT = Path(__file__).resolve().parents[1] / "data" / "yana"


def test_extended_hydro_gap_and_independent_artifact():
    old, full = ForecastProducts(ROOT), ForecastProducts(ROOT, hardened=True)
    assert old.artifact_sha256 != full.artifact_sha256
    assert old.model_status == full.model_status == "artifact_verified"
    cut = date(2026, 9, 6)
    point_rows = full.report(cut)["products"]
    assert full.series["Усть-Куйга"].visible(cut, cut) is None
    assert all(row["status"] == "stale" and row["point"] is None for row in point_rows
               if row["station_id"] == "Усть-Куйга")
    assert full.report(date(2026, 12, 4))["status"] == "stale"


def test_frozen_intervals_ignore_test_and_late_labels():
    reference = date(2018, 6, 1)
    rows = []
    for position in range(52):
        target = reference + timedelta(days=position)
        rows.append({"year": 2018, "valid_time": target.isoformat(), "actual": 100,
                     "label_available_at": target.isoformat(),
                     "predictions": {model: 105 for model in MODELS}})
    sound = frozen_intervals(rows, spacing=1)
    later = [
        {"year": 2018, "valid_time": "2018-09-10", "actual": 100, "label_available_at": "2019-01-03",
         "predictions": {model: 10000 for model in MODELS}},
        {"year": 2019, "valid_time": "2019-06-01", "actual": 100, "label_available_at": "2019-06-02",
         "predictions": {model: 10000 for model in MODELS}},
    ]
    assert sound == frozen_intervals(rows + later, spacing=1)
    assert sound[1] == 52 and set(sound[0].values()) == {5}
    assert frozen_intervals(rows, spacing=3)[0] == {}


def test_gmvo_revision_and_incompatible_height_basis(tmp_path):
    for code in ("3446", "3864"):
        with (tmp_path / f"level-{code}.csv").open("w", newline="", encoding="utf-8-sig") as file:
            csv.writer(file).writerows([GMVO_FIELDS,
                ("2023-06-01", 100, "gmvo", 0, "assumed"),
                ("2023-06-02", 110, "gmvo", 0, "assumed"),
            ])
    evidence = audit_cache(tmp_path)
    assert evidence["status"] == "upstream_revision_unreviewed"
    assert not evidence["shared_vertical_datum_verified"]
    raw = tmp_path / "level-3446.csv"
    raw.write_text(raw.read_text(encoding="utf-8-sig").replace("110,gmvo,0,assumed", "110,gmvo,1,Baltic"))
    with pytest.raises(InvalidInput, match="datum"):
        gmvo_series(tmp_path, 1)
