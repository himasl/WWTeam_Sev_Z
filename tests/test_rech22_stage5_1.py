from collections import Counter
import csv
from datetime import date, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re

from research.fetch_rech22 import DATE_OCR, INDEX_ROW, PDF_HEADING

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "yana"
FULL = DATA / "stage5_1" / "bulletin_observations.csv"
ACQUISITION = ROOT / "research" / "results_stage5_1" / "bulletin-acquisition.json"


def rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def test_full_bulletin_run_has_exact_provenance_and_known_gaps():
    audit = json.loads(ACQUISITION.read_text(encoding="utf-8"))
    readings = rows(FULL)
    assert audit["csv_sha256"] == sha256(FULL.read_bytes()).hexdigest()
    assert audit["index_entries_by_year"] == {"2026": 138}
    assert audit["pdfs_with_validated_header_and_date"] == 138
    assert Counter(row["station"] for row in readings) == {"Усть-Куйга": 136, "Нижнеянск": 138}
    documents = {row["date"]: row for row in audit["pdfs"]}
    assert len({doc["pdf_sha256"] for doc in documents.values()}) == 138
    keys = {(row["station"], row["observation_date"]) for row in readings}
    assert len(keys) == len(readings) == 274
    origin = date(2026, 5, 27)
    assert set(documents) == {(origin + timedelta(days=day)).isoformat() for day in range(138)}
    assert {day for day in documents if ("Усть-Куйга", day) not in keys} == {"2026-06-07", "2026-09-06"}
    for row in readings:
        assert row["observation_date"] == row["published_date"]
        assert row["published_timezone"] == "unspecified" and row["unit"] == "cm"
        entry = documents[row["published_date"]]
        assert row["source_pdf_sha256"] == entry["pdf_sha256"]
        assert re.fullmatch(r"[a-f0-9]{64}", row["source_pdf_sha256"])
        assert row["source_pdf_url"] == entry["pdf_url"]
        assert row["published_time_as_listed"] == entry["published_time_as_listed"]
        assert int(row["level_raw"]) == entry["observations_cm"][row["station"]]


def test_stage5_1_preserves_levels_and_hashes_from_both_legacy_files():
    latest = {(row["station"], row["observation_date"]): row for row in rows(FULL)}
    old = rows(DATA / "raw" / "hydro_archive.csv") + rows(DATA / "stage5" / "levels_supplement.csv")
    assert len(old) == 89
    for row in old:
        current = latest[row["station"], row["observation_date"]]
        for field in ("level_raw", "source_pdf_sha256", "published_time_as_listed"):
            assert current[field] == row[field]


def test_rech22_handles_abbreviated_listing_and_ocr_header():
    example = (
        '<a href="/detail.php?code=rech-sever-08-06-2026" class="l-inherit l-hover-primary">'
        'РЕЧ- север 08.06.2026</a></div><div class="t--1 c-text-secondary">'
        '08.06.2026 12:54:45</div>'
    )
    assert INDEX_ROW.search(example)[2] == "08.06.2026 12:54:45"
    header = PDF_HEADING.search("РЕЧ-22 север ll,|0,2026 УРОВНИ / ЛЕДОВЫЕ\n"
                                "ЯВЛЕНИЯ (ТЕМПЕРАТУРА ВОДЫ) река Яна Верхоянск 268")
    assert header[1].translate(DATE_OCR) == "11.10.2026"
