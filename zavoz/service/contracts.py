"""Public response envelopes for the dispatcher API and its OpenAPI schema."""

from typing import Annotated, Any, Literal

from pydantic import Field
from typing_extensions import NotRequired, TypedDict

SnapshotId = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
JsonObject = dict[str, Any]
Plan = dict[str, dict[str, int]]


class ErrorDetail(TypedDict):
    detail: str


class FieldIssue(TypedDict):
    loc: list[str | int]
    msg: str
    type: str


class RequestFieldErrors(TypedDict):
    detail: list[FieldIssue]


class Health(TypedDict):
    status: Literal["ok"]
    operationally_authorized: Literal[False]


class SnapshotRef(TypedDict):
    snapshot_id: SnapshotId


class SnapshotMetadata(TypedDict):
    id: SnapshotId
    scope: str
    version: str
    as_of: int
    provenance: str
    created_at: str


class SnapshotHead(SnapshotMetadata):
    current: Literal[0, 1]


class SnapshotList(TypedDict):
    items: list[SnapshotHead]


class SnapshotPayload(TypedDict):
    schema: Literal["zavoz.snapshot.v1"]
    problem: JsonObject


class SnapshotDetail(SnapshotMetadata):
    payload: SnapshotPayload
    context: JsonObject


class Fact(TypedDict):
    id: str
    data: JsonObject


class FactList(SnapshotRef):
    kind: str
    items: list[Fact]


class Preflight(TypedDict):
    risk_basis: str
    transport: dict[str, dict[str, float]]
    reference_supply: dict[str, JsonObject]
    action_window: JsonObject | None
    action_window_status: str
    affected: list[JsonObject]


class Corridor(SnapshotRef):
    case: str
    provenance: str
    as_of: str | None
    forecast_id: SnapshotId
    forecast_status: str
    forecast_scenario: NotRequired[JsonObject]
    as_of_tick: int
    fleet: list[Fact]
    cargo_in_transit: list[Fact]
    receivers: list[Fact]
    restrictions: list[Fact]
    confirmed_slots: list[Fact]
    excluded_slots: dict[str, str]
    preflight: Preflight
    unavailable_alternatives: dict[str, str]
    operationally_authorized: Literal[False]


class CorridorMap(SnapshotRef):
    geojson: JsonObject | None


class SourceList(SnapshotRef):
    as_of: str | None
    items: list[Fact]
    slot_provenance: JsonObject
    stocks_provenance: JsonObject


class Vessel(SnapshotRef):
    vehicle: str
    mode: str
    candidates: list[JsonObject]
    actual_position: JsonObject | None
    actual_voyages: list[JsonObject] | None
    actual_load_t: int | None
    actual_idle_hours: float | None
    capacity_basis: str
    occupancy_basis: str
    cycle_coverage: str


class ArchiveForecast(TypedDict):
    schema: Literal["zavoz.yana-navigation-forecast.v1"]
    status: Literal["archive_replay", "stale_latest_observation", "insufficient_data"]
    as_of: str | None
    cutoff_basis: str
    horizons_days: list[int]
    archive: JsonObject
    stations: dict[str, JsonObject]
    public_forecast: JsonObject | None
    ice: dict[str, JsonObject]
    passage_window: JsonObject
    eta: JsonObject
    fuel_consumption: JsonObject
    delivery_risk: JsonObject
    authorizes_navigation: Literal[False]


class UnavailableForecast(TypedDict):
    schema: Literal["zavoz.navigation-forecast.v1"]
    status: Literal["unavailable"]
    as_of_tick: int
    authorizes_navigation: Literal[False]


class ForecastProduct(TypedDict):
    station_id: str
    target: str
    unit: str
    issued_at: str
    available_at: str
    availability_basis: str
    valid_time: str
    valid_from: NotRequired[str]
    horizon_days: int | None
    point: int | float | None
    interval: JsonObject | None
    model_id: str
    model_version: str
    dataset_sha256: SnapshotId
    quality: JsonObject
    origin: Literal["own_model", "published_external"]
    source: str | None
    observation_time: str | None
    status: str
    selected: bool
    limitations: list[str]


class ForecastProducts(TypedDict):
    schema: Literal["zavoz.forecast-products.v1"]
    as_of: str
    status: str
    model_status: str
    artifact_sha256: SnapshotId | None
    products: list[ForecastProduct]
    ice: JsonObject
    passage_window: JsonObject
    delivery_risk: JsonObject
    eta: JsonObject
    authorizes_navigation: Literal[False]


class ProfileContext(TypedDict):
    organization_id: str
    organization_label: str
    corridor_id: str
    corridor_label: str
    configuration_version: str
    timezone: str
    provenance: Literal["SYNTHETIC", "MIXED_HISTORICAL_SYNTHETIC"]
    legacy_yana: bool
    api_base: str
    snapshot_import: Literal["operator_import", "local_manifest"]


class CorridorIndex(TypedDict):
    context: ProfileContext
    cases: list[SnapshotHead]


class Station(TypedDict):
    station_id: str
    source_id: str
    label: str
    reach_ids: list[str]
    unit: Literal["cm"]
    vertical_datum: str
    visibility: Literal["public", "private"]
    provenance: Literal["OBSERVED_PUBLIC", "OBSERVED_PRIVATE", "SYNTHETIC"]
    data_status: Literal["historical_replay", "configured", "unavailable"]


class StationList(TypedDict):
    context: ProfileContext
    items: list[Station]


class RegistryResponse(TypedDict):
    context: ProfileContext
    as_of: str
    historical_only: bool
    artifact_sha256: NotRequired[SnapshotId | None]
    items: list[JsonObject]


class Fallback(TypedDict):
    policy: str
    used: bool
    reason: str | None


class PortableForecast(TypedDict):
    schema: Literal["zavoz.portable-forecast.v1"]
    target: str
    station_id: str
    source_id: str
    unit: str
    vertical_datum: str
    horizon_days: int
    as_of: str
    issued_at: str
    available_at: str | None
    valid_time: str | None
    observation_time: str | None
    status: Literal["available", "stale", "unavailable"]
    point: float | None
    interval: JsonObject | None
    model_id: str | None
    model_version: str | None
    model_status: str
    artifact_sha256: SnapshotId | None
    dataset_sha256: SnapshotId | None
    provenance: str | None
    quality: JsonObject | None
    fallback: Fallback
    reason: str | None
    limitations: list[str]
    authorizes_navigation: Literal[False]


class ProfileForecasts(TypedDict):
    schema: Literal["zavoz.profile-forecasts.v1"]
    status: Literal["available", "unavailable", "stale"]
    organization_id: str
    corridor_id: str
    configuration_version: str
    as_of: str
    products: list[PortableForecast]
    limitations: list[str]
    authorizes_navigation: Literal[False]


class Stage91DepthStress(TypedDict):
    schema: Literal["zavoz.stage91.depth-stress.v1"]
    status: Literal["scenario"]
    selection: JsonObject
    observations: list[JsonObject]
    data_sha256: SnapshotId
    trajectories: dict[str, JsonObject]
    ice_observations: list[JsonObject]
    ice_trajectories: dict[str, JsonObject]
    points: list[JsonObject]
    authorizes_navigation: Literal[False]


class ForecastResponse(TypedDict):
    forecast_id: SnapshotId | None
    forecast: Annotated[
        ArchiveForecast | UnavailableForecast | ForecastProducts | ProfileForecasts | Stage91DepthStress,
        Field(discriminator="schema")
    ]


class ForecastPolicyReplay(TypedDict):
    schema: Literal["zavoz.stage5-forecast-replay.v1"]
    model_artifact: SnapshotId | None
    input_dataset_sha256: SnapshotId
    public_facts: JsonObject
    replays: dict[str, JsonObject]
    sensitivity_threshold_cm: JsonObject
    reserve_and_tariff_sensitivity: JsonObject
    rolling_bookings: JsonObject
    gauge_warning_counts: JsonObject
    scoring: str
    authorizes_navigation: Literal[False]
    elapsed_s: float
    snapshot_cases: dict[str, SnapshotId]


class HardenedForecast(TypedDict):
    bundle: ForecastProducts
    research_archive_status: Literal["requires_separate_gmvo_download"]
    ice: JsonObject
    navigation: JsonObject
    risk: JsonObject
    eta: JsonObject


class HardenedReplay(TypedDict):
    schema: Literal["zavoz.stage51-decisions.v1"]
    fixture_sha256: SnapshotId
    forecast_artifact: SnapshotId | None
    status: Literal["synthetic_retrospective"]
    outcomes_are_synthetic: Literal[True]
    generated_policy_count: int
    by_cut: dict[str, JsonObject]
    controls: JsonObject
    economics: JsonObject
    gauge_counts: JsonObject
    navigation: JsonObject
    joint_scenarios: JsonObject
    elapsed_s: float
    snapshot_cases: dict[str, SnapshotId]


class RunForecastImpact(SnapshotRef):
    forecast_id: SnapshotId
    scenario: JsonObject | None
    consequences: JsonObject
    decision_window: JsonObject | None


class RunResult(SnapshotRef):
    forecast_id: SnapshotId
    algorithm: str
    status: Literal["verified", "infeasible"]
    report: JsonObject
    comparisons_kpi: dict[str, JsonObject]
    child_pipeline_seconds: float
    queue_and_child_seconds: float


class Verification(TypedDict):
    run_id: str
    alternative_id: str
    status: Literal["verified", "rejected"]
    independent: JsonObject


class OriginalPlan(SnapshotRef):
    original: Plan


class Diagnosis(TypedDict):
    changes: list[JsonObject]
    decision_window: JsonObject | None
    reason_evidence: JsonObject
    reference_risk: dict[str, JsonObject]
    recommended_risk: dict[str, JsonObject]
    transport_risk: dict[str, JsonObject]
    aggregate_risk: dict[str, JsonObject]
    options: JsonObject
    operationally_authorized: Literal[False]


class Metric(TypedDict):
    value: int | float | None
    unit: str
    formula: str
    source: str
    status: str


class KPIReport(TypedDict):
    schema: Literal["zavoz.business-kpis.v1"]
    problem_version: str
    snapshot_sha256: SnapshotId
    provenance: str
    expected: dict[str, Metric]
    scenarios: dict[str, JsonObject]


class KPIComparison(TypedDict):
    problem_version: str
    before: KPIReport
    after: KPIReport
    delta: dict[str, int | float | None]
    matched_recipient_service: bool
    released_movement_vessel_ticks: Metric


class RunKPIs(TypedDict):
    items: dict[str, KPIReport | None]
    against_fixed: dict[str, KPIComparison]


class EconomicResult(TypedDict):
    schema: Literal["zavoz.economics.v1"]
    currency: Literal["RUB"]
    perspective: Literal["carrier"]
    status: Literal["assumption_based"]
    scenarios: dict[str, dict[str, JsonObject]]
    scope: str
    input_rule: str


class EconomicDemo(TypedDict):
    inputs: JsonObject
    effect: EconomicResult


class RetrospectiveIndex(TypedDict):
    scenarios: list[dict[str, str]]
    signal_date_values: list[str]


class AuditEvent(TypedDict):
    id: int
    actor: str
    action: str
    ref: str
    details: JsonObject
    created_at: str


class AuditLog(TypedDict):
    items: list[AuditEvent]


class RetrospectiveComparison(TypedDict):
    schema: Literal["zavoz.yana-retro2026.v1"]
    view: Literal["retrospective_comparison"]
    hydro_archive_sha256: SnapshotId
    public_facts: JsonObject
    official_forecast_window_check: JsonObject
    chronological_quality: JsonObject
    first_gauge_threshold_forecast_before_restriction: JsonObject
    ice_climatology: JsonObject
    forecast_risk_calibration: JsonObject
    modelled_replay: dict[str, JsonObject]
    receipt_delay_experiments: dict[str, JsonObject]
    limits: list[str]
    seconds: float
    effect: JsonObject


class RetrospectiveSlice(TypedDict):
    schema: Literal["zavoz.yana-retro2026.v1"]
    view: Literal["point_in_time_replay"]
    signal_date: str
    public_facts_available: JsonObject
    selected_scenario: JsonObject
    provenance: str


Retrospective = Annotated[RetrospectiveComparison | RetrospectiveSlice, Field(discriminator="view")]


class PriorityGrid(TypedDict):
    schema: Literal["zavoz.priority-case-grid.v1"]
    policy: Literal["criticality_v1"]
    base_case: str
    budgets_rub: list[int]
    demo_budget_rub: int | None
    provenance: Literal["SYNTHETIC"]
    operationally_authorized: Literal[False]


class PriorityPrepared(SnapshotRef):
    case: str
    priority: JsonObject


class PriorityRun(SnapshotRef):
    schema: Literal["zavoz.priority-run.v1"]
    run_id: str
    forecast_id: SnapshotId
    priority: JsonObject
    solver: JsonObject
    alternatives: list[JsonObject]
    operationally_authorized: Literal[False]


class EconomicV2(TypedDict):
    schema: Literal["zavoz.economics.v2"]
    organization_id: str
    currency: Literal["RUB"]
    perspective: Literal["carrier"]
    status: Literal["assumption_based"]
    period_days: int
    scenarios: dict[str, dict[str, JsonObject]]
    scope: str
    unknown: JsonObject
    legacy_reference: JsonObject
    sensitivity: list[JsonObject]


class RunEconomicV2(SnapshotRef):
    schema: Literal["zavoz.run-economics.v2"]
    run_id: str
    baseline_id: str
    alternative_id: str
    status: Literal["verified_simulation"]
    currency: Literal["RUB"]
    perspective: Literal["carrier"]
    comparison_mode: str
    problem_sha256: SnapshotId
    problem_version: str
    as_of: str | None
    period_days: int
    provenance: str
    baseline: JsonObject
    alternative: JsonObject
    delta: JsonObject
    matched_recipient_service: bool
    shortage_not_worse_by_recipient: bool
    scenarios: JsonObject
    break_even: JsonObject
    evidence: JsonObject
    calibrated: Literal[False]
    operationally_authorized: Literal[False]


class HistoryEntry(SnapshotRef):
    id: str
    scope: str
    status: str
    created_at: str
    actor: str
    forecast_id: SnapshotId


class HistoryPage(TypedDict):
    items: list[HistoryEntry]
    next_before_id: str | None
