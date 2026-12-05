"""Reviewed local profile manifests and cross-file validation for scheduled corridors."""

from dataclasses import dataclass
from math import isfinite
import json
from pathlib import Path
import re
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ..corridor import DATASET_FILES, load, timestamp
from ..domain import InvalidInput
from ..pilot import build_problem

LOCAL_ID = r"^[a-z0-9][a-z0-9_-]{0,62}$"
Key = Annotated[str, Field(pattern=LOCAL_ID)]
JsonName = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}\.json$")]
PosInt = Annotated[int, Field(gt=0, le=1_000_000)]


class Checked(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class VesselSpec(Checked):
    id: Key
    cargo: Annotated[tuple[Key, ...], Field(min_length=1)]
    capacity_t: PosInt
    min_loaded_draft_cm: PosInt


class Station(Checked):
    station_id: Key
    source_id: Key
    label: Annotated[str, Field(min_length=1, max_length=120)]
    reach_ids: Annotated[tuple[Key, ...], Field(min_length=1)]
    unit: Literal["cm"]
    vertical_datum: Key
    visibility: Literal["public", "private"]
    provenance: Literal["OBSERVED_PUBLIC", "OBSERVED_PRIVATE", "SYNTHETIC"]
    observations: JsonName | None = None
    models: tuple[JsonName, ...] = ()


class Phase(Checked):
    period_days: Annotated[int, Field(gt=0, le=3650)]
    avoidable_expense_pool_rub: Annotated[float, Field(ge=0, le=1e12)]
    avoided_fraction: Annotated[float, Field(ge=0, le=1)]
    available_extra_capacity_t: Annotated[float, Field(ge=0, le=1e9)]
    paying_demand_t: Annotated[float, Field(ge=0, le=1e9)]
    margin_per_t_rub: Annotated[float, Field(ge=-1e9, le=1e9)]
    additional_opex_rub: Annotated[float, Field(ge=0, le=1e12)]
    implementation_rub: Annotated[float, Field(ge=0, le=1e12)]
    recurring_cost_rub: Annotated[float, Field(ge=0, le=1e12)]


class EconomicScenario(Checked):
    before: Phase
    pilot: Phase
    scale: Phase


class EconomicInputs(Checked):
    cautious: EconomicScenario
    base: EconomicScenario


class Manifest(Checked):
    schema_version: Literal[1]
    organization_id: Key
    corridor_id: Key
    configuration_version: Key
    organization_label: Annotated[str, Field(min_length=1, max_length=120)]
    corridor_label: Annotated[str, Field(min_length=1, max_length=120)]
    timezone: Annotated[str, Field(min_length=1, max_length=64)]
    provenance: Literal["SYNTHETIC"]
    receiver_ids: Annotated[tuple[Key, ...], Field(min_length=1, max_length=30)]
    vessels: Annotated[tuple[VesselSpec, ...], Field(min_length=1, max_length=50)]
    allowed_actions: Annotated[tuple[Literal["internal", "requires_consent"], ...], Field(min_length=1)]
    stations: Annotated[tuple[Station, ...], Field(max_length=32)]
    economics: EconomicInputs

    @model_validator(mode="after")
    def check_keys(self):
        for identifiers in (self.receiver_ids, tuple(v.id for v in self.vessels),
                            tuple((g.station_id, g.source_id) for g in self.stations), self.allowed_actions):
            if len(set(identifiers)) != len(identifiers):
                raise ValueError("duplicate profile identifier")
        for station in self.stations:
            if len(set(station.reach_ids)) != len(station.reach_ids) or len(set(station.models)) != len(station.models):
                raise ValueError("duplicate station reference")
            if ((station.visibility == "public" and station.provenance == "OBSERVED_PRIVATE")
                    or (station.visibility == "private" and station.provenance == "OBSERVED_PUBLIC")):
                raise ValueError("station visibility is inconsistent with provenance")
        periods = {phase.period_days for scenario in (self.economics.cautious, self.economics.base)
                   for phase in (scenario.before, scenario.pilot, scenario.scale)}
        if len(periods) != 1:
            raise ValueError("economic scenarios require comparable periods")
        return self


@dataclass(frozen=True)
class Profile:
    organization_id: str
    corridor_id: str
    configuration_version: str
    organization_label: str
    corridor_label: str
    timezone: str
    root: Path
    public_root: Path
    stations: tuple[Station, ...]
    manifest: Manifest | None = None

    @property
    def legacy_yana(self):
        return self.manifest is None


def contained(root: Path, name: str) -> Path:
    path = root / name
    if path.is_symlink() or path.resolve().parent != root.resolve():
        raise InvalidInput("unsafe profile data location")
    return path


def legacy_profile(root: Path) -> Profile:
    stations = tuple(Station(station_id=key, source_id="rech22", label=label, reach_ids=(reach,),
                             unit="cm", vertical_datum=key + "-gauge", visibility="public",
                             provenance="OBSERVED_PUBLIC")
                     for key, label, reach in (("ust-kuiga", "Усть-Куйга", "upper-yana"),
                                               ("nizhneyansk", "Нижнеянск", "lower-yana")))
    return Profile("lorp", "yana", "yana-demo-1", "ПАО «ЛОРП»",
                   "Нижнеянск — Северный — Усть-Куйга", "Asia/Ust-Nera",
                   root, root.parent / "public", stations)


def load_profile(data_root: Path, organization_id: str) -> Profile:
    if not isinstance(organization_id, str) or not re.fullmatch(LOCAL_ID, organization_id) or organization_id == "public":
        raise InvalidInput("invalid organization identifier")
    if organization_id == "lorp":
        return legacy_profile(contained(data_root, "yana"))
    root = contained(data_root, organization_id)
    try:
        manifest = Manifest.model_validate_json(contained(root, "profile.json").read_bytes())
        ZoneInfo(manifest.timezone)
    except ValidationError as exc:
        fields = ", ".join(".".join(map(str, item["loc"])) or "profile" for item in exc.errors()[:5])
        raise InvalidInput(f"invalid profile configuration fields: {fields}") from exc
    except (OSError, ZoneInfoNotFoundError) as exc:
        raise InvalidInput("profile manifest or timezone unavailable") from exc
    if manifest.organization_id != organization_id:
        raise InvalidInput("organization does not match the profile directory")
    return Profile(manifest.organization_id, manifest.corridor_id, manifest.configuration_version,
                   manifest.organization_label, manifest.corridor_label, manifest.timezone,
                   root, contained(data_root, "public"), manifest.stations, manifest)


def compile_cases(profile):
    """Load a portable river dataset and verify all profiles before taking requests."""
    for name in DATASET_FILES:
        contained(profile.root, name)
    dataset = load(profile.root)
    manifest = profile.manifest
    zone = ZoneInfo(profile.timezone)
    vessels = {v.id: v for v in manifest.vessels}

    def check_local(value):
        stamp = timestamp(value)
        if stamp.utcoffset() != stamp.astimezone(zone).utcoffset():
            raise InvalidInput("calendar UTC offset does not match the configured timezone")

    try:
        if dataset.schedule["version"] != profile.configuration_version:
            raise InvalidInput("schedule and manifest configuration versions differ")
        check_local(dataset.schedule["anchor"])
        lot = dataset.schedule["lot"]
        check_local(lot["ready"])
        if not 1 <= dataset.schedule["days"] <= 90 or len(dataset.slots) > 200:
            raise InvalidInput("configuration calculation limits exceeded")
        if any(edge.mode != "river" or edge.physical != "synthetic" for edge in dataset.edges.values()):
            raise InvalidInput("portable prototype supports synthetic river links only")
        if any(reach not in dataset.edges for g in manifest.stations for reach in g.reach_ids):
            raise InvalidInput("station references an unknown reach")
        if any(source.get("status") != "SYNTHETIC" for source in dataset.sources.values()):
            raise InvalidInput("portable fixture sources require SYNTHETIC provenance")
        rows = dataset.schedule["slots"]
        for slot, raw in zip(dataset.slots, rows, strict=True):
            for time_field in ("book_by", "depart", "arrive"):
                check_local(raw[time_field])
            vessel = vessels.get(slot.vehicle)
            if (vessel is None or slot.capacity > vessel.capacity_t
                    or slot.draft_cm < vessel.min_loaded_draft_cm
                    or not set(slot.cargo) <= set(vessel.cargo)):
                raise InvalidInput("slot conflicts with the configured vessel envelope")
            if slot.approval != "forbidden" and slot.approval not in manifest.allowed_actions:
                raise InvalidInput("slot requires an action outside the organization policy")

        raw_cases = dataset.scenarios["cases"]
        cases = {}
        keys = set()
        if not 1 <= len(raw_cases) <= 16:
            raise InvalidInput("1–16 corridor cases are required")
        for case in raw_cases:
            key = case["id"]
            if not isinstance(key, str) or not re.fullmatch(LOCAL_ID, key) or key in keys or key == "imported":
                raise InvalidInput("invalid, duplicate or reserved case identifier")
            keys.add(key)
        for case in raw_cases:
            key = case["id"]
            check_local(case["as_of"])
            check_local(case["reveal"])
            if not 1 <= len(case["branches"]) <= 8:
                raise InvalidInput("1–8 scenario branches are required")
            if any(type(branch["probability"]) not in (int, float) or not isfinite(branch["probability"])
                   for branch in case["branches"]):
                raise InvalidInput("scenario probability must be a finite number")
            for row in dataset.stocks.get(key, ()):
                check_local(row["timestamp"])
            cases[key] = build_problem(dataset, key, receiver_ids=manifest.receiver_ids)
        if set(dataset.stocks) != set(cases):
            raise InvalidInput("inventory references unknown cases")
        return dataset, cases
    except InvalidInput:
        raise
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise InvalidInput("invalid profile calendar or cross-file reference") from exc
