"""Checked Yana bulletin catalogue and separate evidence for water, depth and ice."""
from collections import defaultdict
import csv
from datetime import date
import json
from pathlib import Path
from urllib.parse import urlparse

from .domain import InvalidInput
from .forecast import Level
from .forecast_stage5 import GaugeSeries, fingerprint
from .forecast_stage9 import END, GAUGES, START


FILES = {
    "level": "bulletin_observations.csv",
    "navigation": "bulletin_navigation_evidence.json",
    "ice": "ice_observations.json",
}


def _source_date(observed, published, source):
    day = date.fromisoformat(observed)
    publication = date.fromisoformat(published)
    if publication < day or urlparse(source).scheme != "https" or not urlparse(source).hostname:
        raise InvalidInput("invalid source or date in the stage 9 catalogue")
    return day, publication


def catalogue(yana_dir):
    root = Path(yana_dir) / "stage5_1"
    raw = {}
    with (root / FILES["level"]).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            station = row["station_id"]
            observed, published = _source_date(row["observation_date"], row["published_date"], row["source_pdf_url"])
            if station not in GAUGES or row["station"] != GAUGES[station] or row["unit"] != "cm":
                raise InvalidInput("unexpected gauge, unit, or label in the bulletin archive")
            if not START <= observed <= published <= END:
                continue
            reading = {
                "station_id": station, "observation_date": observed.isoformat(),
                "published_date": published.isoformat(), "value": int(row["level_raw"]), "unit": "cm",
                "source_url": row["source_pdf_url"], "publication_url": row["source_url"],
                "source_sha256": row["source_pdf_sha256"], "datum": row["vertical_datum"],
                "publication_precision": "day; bulletin clock timezone unspecified",
                "provenance": "OBSERVED_PUBLIC",
            }
            key = (station, observed, published)
            if key in raw and raw[key] != reading:
                raise InvalidInput("conflicting same-day observations in bulletin archive")
            raw[key] = reading

    def offered(items, day_key, publication_key):
        for row in items:
            observed, published = _source_date(row[day_key], row[publication_key], row["source"])
            if START <= observed <= published <= END:
                yield row | {"provenance": "OBSERVED_PUBLIC"}

    navigation = json.loads((root / FILES["navigation"]).read_text(encoding="utf-8"))
    ice = json.loads((root / FILES["ice"]).read_text(encoding="utf-8"))
    # Only channel observations qualify here. Forecasts and regulatory windows have separate semantics.
    depths = list(offered((row for row in navigation["items"] if row["kind"] == "channel_depth_observation"),
                          "observed_date", "published_date"))
    ice_events = list(offered((row for row in ice if str(row["status"]).startswith("observed")),
                              "valid_time", "available_at"))
    levels = [raw[key] for key in sorted(raw)]
    groups = defaultdict(set)
    for row in levels:
        groups[row["station_id"], row["observation_date"][:4]].add(row["observation_date"])
    return {"schema": "zavoz.stage9.catalogue.v1", "levels": levels, "spot_depths": depths,
            "ice_events": ice_events, "navigation_evidence": navigation["items"],
            "level_coverage": {key: {str(year): len(groups[key, str(year)]) for year in range(2024, 2027)}
                               for key in GAUGES},
            "cutoff": str(END), "fingerprint": fingerprint([levels, depths, ice_events])}


def gauge_series(dataset, station):
    rows = [row for row in dataset["levels"] if row["station_id"] == station]
    if not rows:
        return None
    if len({row["datum"] for row in rows}) != 1:
        raise InvalidInput("station datum changed; split the series before fitting")
    return GaugeSeries([Level(station, date.fromisoformat(row["observation_date"]),
                              date.fromisoformat(row["published_date"]), row["value"], "cm", row["source_url"])
                        for row in rows])


def depth_observations(path, spot_depths):
    """Published exact depth values for each reach, separate from gauge levels."""
    observations = {(row["reach"], row["observed_date"], row["published_date"]): row
                    for row in spot_depths}
    if path.is_file():
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                if row["depth_relation"] != "=":
                    continue
                source = row["source_pdf_url"]
                observed, published = _source_date(row["bulletin_date"], row["published_date"], source)
                depth = int(row["depth_cm"])
                if START <= observed <= published <= END and depth >= 0:
                    key = row["reach"], str(observed), str(published)
                    previous = observations.get(key)
                    if previous is None or depth <= previous["depth_cm"]:
                        observations[key] = {"reach": row["reach"], "observed_date": str(observed),
                                             "published_date": str(published), "depth_cm": depth,
                                             "crossing": row["sounding_location"], "source_pdf_url": source,
                                             "provenance": "OBSERVED_PUBLIC"}
    return sorted(observations.values(), key=lambda row: (row["observed_date"], row["published_date"]))
