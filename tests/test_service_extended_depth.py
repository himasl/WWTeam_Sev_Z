from pathlib import Path

from fastapi.testclient import TestClient

from zavoz.service.api import create_app


ROOT = Path(__file__).resolve().parents[1]
TOKENS = {"analyst": ("analyst", "analyst")}


def test_extended_depth_endpoint_is_cutoff_safe_and_read_only(tmp_path):
    with TestClient(create_app(
        db_path=tmp_path / "extended-depth.sqlite",
        data_dir=ROOT / "data/yana",
        tokens=TOKENS,
    )) as client:
        response = client.get(
            "/api/v1/stage93/extended-depth-trajectory"
            "?reach_id=ust-kuyga-severny&as_of=2026-09-22&horizon_days=3",
            headers={"Authorization": "Bearer analyst"},
        )

    assert response.status_code == 200
    result = response.json()
    assert result["as_of"] == "2026-09-22"
    assert result["history"]
    assert all(row["published_date"] <= "2026-09-22" for row in result["history"])
    assert all(len(row["source_pdf_sha256"]) == 64 for row in result["history"])
    assert all(row["target_date"] > "2026-09-22" for row in result["forecasts"])
    assert len(result["quality_metrics"]) == 6
    assert result["data_provenance"]["model_metrics_are_operationally_validated"] is False
    assert result["operationally_authorized"] is False
