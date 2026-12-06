#!/usr/bin/env python3
"""Audit a user-provided monthly Yana CSV without treating it as ground truth."""

from __future__ import annotations

import argparse
import csv
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path


EXPECTED_FIELDS = {
    "year", "month_num", "year_month", "station", "reference_gauge",
    "latitude", "longitude", "avg_water_level_cm", "avg_water_temp_c",
    "ice_regime", "navigation_possible", "approx_breakup_date",
    "approx_freeze_up_date",
}


def audit(path: Path) -> dict:
    contents = path.read_bytes()
    with path.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        fields = reader.fieldnames or []
        rows = list(reader)
    if not EXPECTED_FIELDS.issubset(fields):
        raise ValueError(f"CSV is missing required fields: {sorted(EXPECTED_FIELDS - set(fields))}")

    stations = sorted({row["station"] for row in rows})
    years = sorted({int(row["year"]) for row in rows})
    keys = [(row["year_month"], row["station"]) for row in rows]
    duplicate_count = len(keys) - len(set(keys))
    expected_keys = {
        (f"{year}-{month:02d}", station)
        for year in years
        for month in range(1, 13)
        for station in stations
    }
    missing_keys = sorted(expected_keys - set(keys))
    event_counts = Counter(
        (row["station"], row["year"], row["approx_breakup_date"], row["approx_freeze_up_date"])
        for row in rows
    )
    ice_values = {
        str(month): sorted({row["ice_regime"] for row in rows
                            if int(row["month_num"]) == month})
        for month in range(1, 13)
    }
    navigation_values = {
        str(month): sorted({row["navigation_possible"] for row in rows
                            if int(row["month_num"]) == month})
        for month in range(1, 13)
    }
    zero_temperature_rows = {
        str(month): sum(
            float(row["avg_water_temp_c"]) == 0
            for row in rows if int(row["month_num"]) == month
        )
        for month in range(1, 13)
    }
    station_details = {}
    for station in stations:
        records = [row for row in rows if row["station"] == station]
        station_details[station] = {
            "coordinates_and_reference": sorted({
                (row["latitude"], row["longitude"], row["reference_gauge"])
                for row in records
            }),
            "water_level_cm_range": [
                min(float(row["avg_water_level_cm"]) for row in records),
                max(float(row["avg_water_level_cm"]) for row in records),
            ],
            "water_temperature_c_range": [
                min(float(row["avg_water_temp_c"]) for row in records),
                max(float(row["avg_water_temp_c"]) for row in records),
            ],
        }
    return {
        "classification": "UNVERIFIED; not eligible as observed ground truth",
        "source_filename": path.name,
        "source_sha256": sha256(contents).hexdigest(),
        "fields": fields,
        "rows": len(rows),
        "years": years,
        "stations": stations,
        "rows_by_year": dict(sorted(Counter(row["year"] for row in rows).items())),
        "duplicate_year_month_station_keys": duplicate_count,
        "missing_year_month_station_keys": missing_keys,
        "station_details": station_details,
        "ice_regime_values_by_calendar_month": ice_values,
        "navigation_values_by_calendar_month": navigation_values,
        "zero_temperature_row_counts_by_month": zero_temperature_rows,
        "annual_event_pair_counts_by_station_and_year": {
            "|".join(key): count for key, count in sorted(event_counts.items())
        },
        "provenance_fields_present": [
            field for field in ("source", "source_url", "retrieved_at", "published_at",
                                "vertical_datum", "quality_flag", "measurement_count")
            if field in fields
        ],
        "december_2026_rows": [
            {key: row[key] for key in ("station", "year_month", "avg_water_level_cm",
                                       "avg_water_temp_c")}
            for row in rows if row["year_month"] == "2026-12"
        ],
        "audit_scope": "structure and internal consistency only; no source authentication",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_path", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = audit(args.csv_path)
    rendered = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()
