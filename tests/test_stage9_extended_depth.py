import csv
from datetime import date, timedelta

from zavoz.stage9_extended_depth import extended_depth_trajectory


FIELDS = (
    "bulletin_date", "published_date", "reach_id", "reach", "sounding_location",
    "depth_relation", "depth_cm", "width_m", "extraction_status",
    "source_pdf_url", "source_pdf_sha256", "page",
)


def _write_archive(path):
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS)
        writer.writeheader()
        for offset in range(31):
            day = date(2026, 9, 1) + timedelta(days=offset)
            writer.writerow({
                "bulletin_date": day.isoformat(),
                "published_date": day.isoformat(),
                "reach_id": "ust-kuyga-severny",
                "reach": "Усть-Куйга — Северный",
                "sounding_location": "Куйгинский",
                "depth_relation": ">" if offset == 4 else "=",
                "depth_cm": 999 if offset == 30 else 175 - offset * 2,
                "width_m": 40,
                "extraction_status": "parsed",
                "source_pdf_url": f"https://example.test/{day.isoformat()}.pdf",
                "source_pdf_sha256": "a" * 64,
                "page": 1,
            })


def test_extended_depth_trajectory_is_cutoff_safe_and_separates_margin(tmp_path):
    path = tmp_path / "depths.csv"
    _write_archive(path)

    result = extended_depth_trajectory(
        path, "ust-kuyga-severny", date(2026, 9, 20), horizon_days=3,
    )

    assert result["history"][-1]["published_date"] == "2026-09-20"
    assert all(row["bulletin_date"] <= "2026-09-20" for row in result["history"])
    assert any(row["depth_relation"] == ">" for row in result["history"])
    assert result["exact_training_rows"] == 19
    assert all(row["status"] == "available" for row in result["forecasts"])
    assert all(row["margin_status"] == "estimated" for row in result["forecasts"])
    assert all(row["planning_lower_depth_cm"] is not None for row in result["forecasts"])
    assert len(result["quality_metrics"]) == 6
    assert all(row["sample_count"] > 0 for row in result["quality_metrics"])
    assert all("diagnostic only" in row["scope"] for row in result["quality_metrics"])
    assert result["data_provenance"]["source"] == "official_rech22_bulletin"
    assert result["operationally_authorized"] is False


def test_missing_reach_data_returns_explicit_unavailable_forecasts(tmp_path):
    path = tmp_path / "depths.csv"
    _write_archive(path)

    result = extended_depth_trajectory(
        path, "severny-nizhneyansk", date(2026, 9, 20), horizon_days=1,
    )

    assert result["history"] == []
    assert result["forecasts"][0]["status"] == "unavailable"
    assert result["forecasts"][0]["depth_cm"] is None
    assert result["data_provenance"]["data_range"] is None
