"""Profile-scoped views over local forecast products."""

from datetime import date, timedelta

from ..corridor import timestamp
from ..domain import InvalidInput
from ..forecast_registry import ForecastKey, ForecastRegistry
from ..forecast_stage5 import level_products
from ..navigation_forecast import HORIZONS as LEGACY_HORIZONS
from ..stage7_cases import PREFIX as PRIORITY_PREFIX
from .profiles import contained
from .store import Missing

HORIZONS = (1, 3, 5, 7)


class ProfileProducts:
    def __init__(self, profile, legacy=None):
        self.profile = profile
        self.legacy = legacy
        self.bindings = {}
        for station in profile.stations:
            if profile.legacy_yana:
                continue
            root = profile.public_root if station.visibility == "public" else profile.root
            filenames = (station.observations,) if station.observations else ()
            for filename in filenames + station.models:
                contained(root, filename)
            registry = ForecastRegistry.load(root, observation_files=filenames, model_files=station.models,
                                             allowed_provenance={station.provenance})
            key = station.station_id, station.source_id
            selected = registry.catalog(date.max)
            if any(any(row[name] != getattr(station, name) for name in
                       ("station_id", "source_id", "unit", "vertical_datum")) for row in selected):
                raise InvalidInput("forecast artifact and station binding differ")
            self.bindings[key] = (station, registry)

    def stations(self):
        return [s.model_dump(exclude={"observations", "models"}) | {
            "data_status": "historical_replay" if self.profile.legacy_yana else
                           "configured" if s.observations else "unavailable",
        } for s in self.profile.stations]

    def predict(self, *, station_id, source_id, target, unit, vertical_datum, horizon_days, as_of, model_id=None):
        key = ForecastKey(target, station_id, source_id, unit, vertical_datum, horizon_days)
        binding = self.bindings.get((station_id, source_id))
        if self.profile.legacy_yana:
            station = next((s for s in self.profile.stations
                            if (s.station_id, s.source_id) == (station_id, source_id)), None)
            if station is None:
                raise Missing("forecast station or source is not configured")
            return self.historical_prediction(station, key, as_of, model_id)
        if binding is None:
            raise Missing("forecast station or source is not configured")
        return binding[1].forecast(key, as_of, model_id=model_id)

    def historical_prediction(self, station, key, cut, model_id):
        output = ForecastRegistry().forecast(key, cut)
        series = self.legacy.series.get(station.label)
        if (series is None or key.target != "water_level" or key.unit != station.unit
                or key.vertical_datum != station.vertical_datum or key.horizon_days not in LEGACY_HORIZONS):
            return output
        candidates = level_products(series, self.legacy.models.get(station.label, {}), cut, key.horizon_days)
        baseline = next(row for row in candidates if row["model_id"] == "persistence")
        selected = next((row for row in candidates if row["model_id"] == (model_id or "persistence")
                         and row["point"] is not None), None)
        row = selected or baseline
        status = row["status"] if row["status"] in {"available", "stale"} else "unavailable"
        output.update({name: row[name] for name in (
            "point", "interval", "model_id", "model_version", "dataset_sha256",
            "quality", "observation_time", "valid_time", "limitations",
        )})
        research = row["model_id"] == "ridge_ar"
        output.update(status=status, provenance=station.provenance,
                      available_at=row["available_at"] if status == "available" else None,
                      model_status=("research" if research else "baseline") if status == "available" else "unavailable",
                      artifact_sha256=self.legacy.artifact_sha256 if research else None,
                      reason=None if status == "available" else "historical_series_unavailable_at_cut")
        if model_id and selected is None and status == "available":
            output["fallback"] |= {"used": True, "reason": "no_applicable_model"}
        return output

    def catalog(self, as_of):
        catalog = []
        if not self.profile.legacy_yana:
            for station, registry in self.bindings.values():
                keys = [ForecastKey("water_level", station.station_id, station.source_id,
                                    station.unit, station.vertical_datum, h) for h in HORIZONS]
                catalog.extend(registry.catalog(as_of, keys=keys))
        return catalog

    def bundle(self, as_of):
        products = [
            self.predict(station_id=s.station_id, source_id=s.source_id, target="water_level", unit=s.unit,
                         vertical_datum=s.vertical_datum, horizon_days=h, as_of=as_of)
            for s in self.profile.stations for h in HORIZONS
        ]
        return {
            "schema": "zavoz.profile-forecasts.v1",
            "as_of": as_of.isoformat(),
            "status": ("available" if any(p["status"] == "available" for p in products)
                       else "stale" if any(p["status"] == "stale" for p in products) else "unavailable"),
            "organization_id": self.profile.organization_id,
            "corridor_id": self.profile.corridor_id,
            "configuration_version": self.profile.configuration_version,
            "products": products,
            "limitations": [
                "gauge level does not measure fairway depth or authorize navigation",
                "ice, channel depths and ETA forecasts are unavailable for this profile",
                "delivery risk is conditional on explicit scenarios and is not empirically calibrated",
            ],
            "authorizes_navigation": False,
        }

    def seed(self, store, dataset, cases):
        from .work import register_case

        latest = None
        for key, (problem, context) in cases.items():
            # Publications use whole calendar days, so midnight has only prior-day releases.
            cut = timestamp(context["as_of"]).date() - timedelta(days=1)
            bundle = self.bundle(cut)
            register_case(store, dataset, problem, context, key, cut, bundle, [], profile=self.profile)
            latest = cut if latest is None else max(cut, latest)
        store.retire_heads(cases.keys(), derived_prefix=PRIORITY_PREFIX, base_scope="early")
        return latest, store.put_forecast(self.bundle(latest))
