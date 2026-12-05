"""Load trusted local fit snapshots and project them to dated forecast products."""

from collections import defaultdict
from datetime import date
import json

from .forecast_stage5 import GaugeSeries, SCHEMA, VERSION, fingerprint, level_products
from .navigation_forecast import ARCHIVE, HORIZONS, PUBLIC_ISSUE, read_level_csv

SUPPLEMENT = "stage5/levels_supplement.csv"
ARTIFACT = "stage5/models.json"
ICE_EVIDENCE = "stage5/ice_evidence.json"
HARDENED_LEVELS = "stage5_1/bulletin_observations.csv"
HARDENED_ARTIFACT = "stage5_1/models.json"
HARDENED_ICE = "stage5_1/ice_observations.json"


def station_series(root, *, extra=None):
    grouped = defaultdict(list)
    sources = {}
    locations = (extra,) if extra and (root / extra).is_file() else (ARCHIVE.as_posix(), SUPPLEMENT)
    for location in locations:
        values, digest = read_level_csv(root / location)
        if digest:
            sources[location] = digest
        for row in values:
            grouped[row.station].append(row)
    return {station: GaugeSeries(rows) for station, rows in grouped.items()}, sources


class ForecastProducts:
    def __init__(self, root, *, hardened=False):
        self.series, self.sources = station_series(root, extra=HARDENED_LEVELS if hardened else None)
        self.default_cut = max((series.last_publication for series in self.series.values()), default=None)
        self.models = {}
        self.artifact_sha256 = None
        self.model_status = "artifact_missing"
        self.ice = []
        if (root / ICE_EVIDENCE).is_file():
            self.ice = json.loads((root / ICE_EVIDENCE).read_text(encoding="utf-8"))
        if hardened and (root / HARDENED_ICE).is_file():
            self.ice.extend(json.loads((root / HARDENED_ICE).read_text(encoding="utf-8")))
        try:
            artifact_path = HARDENED_ARTIFACT if hardened else ARTIFACT
            artifact = json.loads((root / artifact_path).read_text(encoding="utf-8"))
            expected = artifact.pop("artifact_sha256")
            if (artifact["schema"] != SCHEMA or artifact["version"] != VERSION
                    or artifact["sources"] != self.sources or fingerprint(artifact) != expected):
                self.model_status = "artifact_incompatible"
                return
            self.models = artifact["models"]
            self.artifact_sha256 = expected
            self.model_status = "artifact_verified"
        except FileNotFoundError:
            pass
        except (KeyError, TypeError, ValueError):
            self.model_status = "artifact_incompatible"

    def report(self, cut, *, external=None):
        output = [row for station, series in sorted(self.series.items()) for horizon in HORIZONS
                  for row in level_products(series, self.models.get(station, {}), cut, horizon)]
        # A published period minimum is a different target from a point at valid_time.
        if external and cut >= PUBLIC_ISSUE:
            for station, row in external["stations"].items():
                output.append({
                    "station_id": station, "target": "water_level_window_minimum", "unit": "cm",
                    "issued_at": external["published_date"], "available_at": external["published_date"],
                    "availability_basis": "recorded_external_publication_date",
                    "valid_time": external["window_end"], "valid_from": external["window_start"],
                    "horizon_days": None, "point": row["forecast_minimum_cm"], "interval": None,
                    "model_id": "albvvp_public_bulletin", "model_version": "rech-22-2026-09-21",
                    "dataset_sha256": fingerprint([external["source"], station, row["forecast_minimum_cm"]]),
                    "quality": {"comparison": "external period minimum; daily point error incomparable"},
                    "origin": "published_external", "source": external["source"],
                    "observation_time": None,
                    "status": "available" if cut.isoformat() <= external["window_end"] else "expired",
                    "selected": False,
                    "limitations": ["Window minimum and daily point forecast are different targets",
                                    "No navigation clearance"],
                })
        confirmed = [row for row in self.ice if row["available_at"] <= cut.isoformat()]
        levels = [row for row in output if row["origin"] == "own_model"]
        status = ("available" if any(row["status"] == "available" for row in levels)
                  else "stale" if any(row["status"] == "stale" for row in levels)
                  else "insufficient_data")
        return {
            "schema": "zavoz.forecast-products.v1", "as_of": cut.isoformat(),
            "status": status, "model_status": self.model_status,
            "artifact_sha256": self.artifact_sha256, "products": output,
            "ice": {"status": "insufficient_comparable_seasons", "evidence": confirmed},
            "passage_window": {"status": "unknown", "window": None,
                               "reason": "requires verified channel depth, draft, clearance and authority"},
            "delivery_risk": {"status": "insufficient_labels", "probability": None},
            "eta": {"status": "insufficient_movement_history", "arrival": None},
            "authorizes_navigation": False,
        }
