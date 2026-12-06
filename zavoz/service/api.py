"""Authenticated, local REST entry point for the autonomous stage 4 demo."""

from contextlib import asynccontextmanager
from datetime import date
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from starlette._utils import get_route_path

from ..business import calculate_economics, demo_economic_inputs
from ..corridor import load
from ..codec import decode
from ..domain import InvalidInput
from ..economics_stage7 import compare_verified_plans, demo_report as economics_report
from ..economics_stage9 import pilot_economics
from ..forecast_products import ForecastProducts
from ..forecast_stage9 import END as STAGE9_END, GAUGES as STAGE9_GAUGES, START as STAGE9_START
from ..stage9_products import archived_trajectory
from ..stage9_extended_depth import extended_depth_trajectory
from ..navigation_forecast import NavigationArchive, published_forecast
from ..navigation_stage51 import ice_status
from ..risk_stage51 import conditional_outcomes
from ..stage93_corridor import corridor_closure_report
from ..stage93_replay import rolling_depth_replay
from . import contracts as dto
from .contracts import SnapshotId
from .history import SIGNALS, LegacyReplayUnavailable, read_history, select_history
from .file_lock import exclusive_lock
from .jobs import Jobs
from .profiles import EconomicInputs, LOCAL_ID, compile_cases, legacy_profile
from .priority import inventory, prepare
from ..stage7_cases import verified_budget
from .store import Conflict, Missing, Store
from .stage91 import Stage91Input, prepare_depth_run
from .work import KINDS, UNAVAILABLE, ingest, seed, seed_hardening

ROOT = Path(__file__).resolve().parents[2]
PREFIX = "/api/v1"
ROLES = {"dispatcher", "approver", "analyst", "admin"}
WRITE = ("dispatcher", "admin")
UPLOAD_BYTES = 524288
COMMAND_BYTES = 16384
RecordId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
HistoryLimit = Annotated[int, Query(ge=1,le=50)]
HistoryCase = Annotated[str | None, Query(max_length=128)]



class BodyLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope,receive,send)
            return
        limit = UPLOAD_BYTES if get_route_path(scope) in {
            PREFIX+"/snapshots", PREFIX+"/stage91/prepare"
        } else COMMAND_BYTES
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            part = message.get("body", b"")
            if len(body)+len(part) > limit:
                response = JSONResponse({"detail":f"request exceeds {limit} bytes"},413)
                await response(scope,receive,send)
                return
            body.extend(part)
            if not message.get("more_body"):
                break

        delivered = False

        async def replay_body():
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type":"http.request","body":bytes(body),"more_body":False}

        await self.app(scope,replay_body,send)



class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RunInput(StrictModel):
    snapshot_id: SnapshotId
    budget_seconds: Annotated[float, Field(strict=True, ge=.05, le=45, allow_inf_nan=False)] = 10.0


class RunStatus(BaseModel):
    id: str
    snapshot_id: SnapshotId
    forecast_id: SnapshotId
    actor: str
    algorithm: str
    parameters: dict[str, Any]
    status: Literal["queued","running","verified","infeasible","timed_out","cancelled","failed"]
    error: str | None
    created_at: str
    started_at: str | None
    finished_at: str | None


class DraftStatus(BaseModel):
    id: str
    run_id: str
    alternative_id: str
    actor: str
    status: Literal["draft","requires_approval","prototype_approved","rejected","stale"]
    snapshot_id: SnapshotId
    forecast_id: SnapshotId
    decision: Literal["approve","reject"] | None
    reason: str | None
    decided_by: str | None
    created_at: str
    is_current: bool
    operationally_authorized: Literal[False]


class Alternative(BaseModel):
    run_id: str
    id: str
    plan: dict[str, dict[str, int]] | None
    independent: dict[str, Any]
    kpis: dto.KPIReport | None
    status: Literal["verified","rejected"]


class Alternatives(BaseModel):
    run_id: str
    items: list[Alternative]



class DraftInput(StrictModel):
    run_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    alternative_id: Literal["fixed","reactive","stock","strong","milp"]


class Decision(StrictModel):
    decision: Literal["approve","reject"]
    reason: Annotated[str, Field(max_length=1000)] = ""


def identities(tokens, token_file):
    if tokens is None:
        if token_file is None:
            raise RuntimeError("configure ZAVOZ_TOKENS_FILE with a private role token file")
        with Path(token_file).open(encoding="utf-8") as file:
            if os.fstat(file.fileno()).st_mode & 0o077:
                raise RuntimeError("role token file must be private")
            tokens = json.load(file)
        if not all(len(k) >= 32 for k in tokens):
            raise RuntimeError("configured tokens must have at least 32 characters")
    result = []
    actors = set()
    for token, (actor, role) in tokens.items():
        if role not in ROLES or not actor or actor in actors:
            raise RuntimeError("configure unique actor identities and valid roles")
        actors.add(actor)
        result.append((sha256(token.encode()).digest(), actor, role))
    if not result:
        raise RuntimeError("at least one role token is required")
    return result


def create_app(*, db_path=None, data_dir=None, tokens=None, workers=1, queue_capacity=4, profile=None):
    if not (1 <= workers <= 2 and 0 <= queue_capacity <= 8):
        raise ValueError("use 1–2 workers and 0–8 waiting jobs")
    db_path = Path(db_path or os.environ.get("ZAVOZ_DB", ".local/zavoz.sqlite")).resolve()
    if profile is not None and data_dir is not None:
        raise ValueError("use a profile or the legacy data directory")
    profile = profile or legacy_profile(Path(data_dir or ROOT/"data/yana"))
    data_dir = profile.root
    store = Store(db_path, organization_id=profile.organization_id)
    bearer = HTTPBearer(auto_error=False)

    @asynccontextmanager
    async def lifespan(app):
        app.state.identities = identities(tokens, os.environ.get("ZAVOZ_TOKENS_FILE"))
        db_path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        try:
            with exclusive_lock(db_path.with_suffix(db_path.suffix+".lock")):
                from .tenancy import bind_database, verify_database_owner

                if profile.legacy_yana:
                    verify_database_owner(db_path, profile.organization_id)
                else:
                    bind_database(db_path, profile.organization_id)
                store.migrate()
                store.recover()
                from .products import ProfileProducts

                if profile.legacy_yana:
                    seed_legacy(app)
                    app.state.profile_products = ProfileProducts(profile, app.state.hardened_products)
                else:
                    app.state.profile_products = ProfileProducts(profile)
                    dataset, cases = compile_cases(profile)
                    app.state.default_cut, app.state.archive = app.state.profile_products.seed(store, dataset, cases)
                app.state.jobs = Jobs(store, workers, queue_capacity)
                try:
                    yield
                finally:
                    app.state.jobs.close()
        except BlockingIOError as exc:
            raise RuntimeError("database is already served by another process") from exc

    def seed_legacy(app):
        app.state.navigation_archive = NavigationArchive(data_dir)
        app.state.products = ForecastProducts(data_dir)
        dataset = load(data_dir)
        app.state.corridor_digest = dataset.digest
        app.state.hardened_products = ForecastProducts(data_dir, hardened=True)
        navigation_evidence = data_dir / "stage5_1/bulletin_navigation_evidence.json"
        app.state.hardened_navigation = (json.loads(navigation_evidence.read_text(encoding="utf-8"))["items"]
                                         if navigation_evidence.is_file() else [])
        app.state.archive = seed(store, data_dir, archive=app.state.navigation_archive,
                                 products=app.state.products)
        app.state.hardening_cases = seed_hardening(store, data_dir, dataset, app.state.hardened_products)
        try:
            app.state.retro = read_history(ROOT/"research/results_stage3/retro2026.json", data_dir)
        except (FileNotFoundError, LegacyReplayUnavailable):
            app.state.retro = None
        app.state.default_cut = app.state.hardened_products.default_cut or date.min

    errors = {
        status: {
            "description": label,
            "model": dto.ErrorDetail | dto.RequestFieldErrors if status == 422 else dto.ErrorDetail,
        }
        for status, label in (
            (400, "Invalid request body"), (401, "Authentication required"),
            (403, "Role lacks permission"), (404, "Unknown record"),
            (409, "State conflict or checked result unavailable"), (413, "Request too large"),
            (415, "Unsupported media type"), (422, "Request validation failed"),
            (429, "Compute queue full"),
        )
    }
    app = FastAPI(responses=errors,title="Завозу Быть! Offline dispatcher API", version="1.0.0", lifespan=lifespan,
                  docs_url=None,redoc_url=None,description=(
                      "Autonomous prototype. Tonnes, RUB, cm, days and model ticks. "
                      "Approval does not authorize an operation. See docs/design/DATA_CONTRACTS.md."))

    app.add_middleware(BodyLimit)

    def principal(request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
        if credentials and len(credentials.credentials) <= 512:
            key = sha256(credentials.credentials.encode()).digest()
            for stored, actor, role in request.app.state.identities:
                if compare_digest(key,stored):
                    return actor,role
        raise HTTPException(401,"valid bearer token required",headers={"WWW-Authenticate":"Bearer"})

    def roles(*allowed):
        def require(user=Depends(principal)):
            if user[1] not in allowed:
                raise HTTPException(403,"operation not permitted for this role")
            return user
        return require

    def require_yana(user=Depends(principal)):
        if not profile.legacy_yana:
            raise Missing("historical Yana product unavailable for this profile")
        return user

    def profile_context(request):
        return {
            "organization_id": profile.organization_id, "organization_label": profile.organization_label,
            "corridor_id": profile.corridor_id, "corridor_label": profile.corridor_label,
            "configuration_version": profile.configuration_version, "timezone": profile.timezone,
            "provenance": "MIXED_HISTORICAL_SYNTHETIC" if profile.legacy_yana else "SYNTHETIC",
            "legacy_yana": profile.legacy_yana, "api_base": request.scope.get("root_path", "") + PREFIX,
            "snapshot_import": "operator_import" if profile.legacy_yana else "local_manifest",
        }

    @app.exception_handler(Missing)
    async def missing(request, exc):
        return JSONResponse({"detail":str(exc)},404)

    @app.exception_handler(Conflict)
    async def conflict(request, exc):
        busy = str(exc) == "compute queue is full"
        return JSONResponse({"detail":str(exc)},429 if busy else 409,
                            headers={"Retry-After":"1"} if busy else None)

    @app.exception_handler(InvalidInput)
    async def invalid(request, exc):
        return JSONResponse({"detail":str(exc)},422)

    @app.exception_handler(RequestValidationError)
    async def invalid_fields(request, exc):
        detail = [{key: error[key] for key in ("loc", "msg", "type")} for error in exc.errors()]
        return JSONResponse({"detail": detail}, 422)

    @app.get("/health")
    def health() -> dto.Health:
        return {"status":"ok","operationally_authorized":False}

    @app.get(PREFIX+"/context", tags=["profiles"])
    def current_context(request: Request, user=Depends(principal)) -> dto.ProfileContext:
        return profile_context(request)

    @app.get(PREFIX+"/corridors", tags=["corridor"])
    def corridors(request: Request, user=Depends(principal)) -> dto.CorridorIndex:
        return {"context": profile_context(request),
                "cases": store.list_snapshots(current_only=True)}

    @app.get(PREFIX+"/stations", tags=["forecasts"])
    def stations(request: Request, user=Depends(principal)) -> dto.StationList:
        return {"context": profile_context(request), "items": request.app.state.profile_products.stations()}

    @app.get(PREFIX+"/stage9/trajectory", tags=["forecasts"])
    def stage9_trajectory(
            station_id: Annotated[str, Query(pattern=LOCAL_ID)] = "yana-ust-kuyga",
            horizon_days: Annotated[int, Query(ge=1, le=3)] = 3,
            as_of: date | None = None, user=Depends(require_yana)) -> dto.JsonObject:
        if station_id not in STAGE9_GAUGES:
            raise Missing("stage 9 gauge is not in the catalogue")
        if as_of is not None and not STAGE9_START <= as_of <= STAGE9_END:
            raise InvalidInput("stage 9 archive cut is outside 01.01.2024–05.12.2026")
        try:
            return archived_trajectory(data_dir, station_id, as_of, horizon_days)
        except FileNotFoundError as error:
            raise Missing("stage 9 observation catalogue is not installed") from error

    @app.get(PREFIX+"/stage93/corridor-closure", tags=["forecasts"])
    def stage93_corridor_closure(
            vessel_class: Literal["demo-main", "tz-empty", "tz-loaded"] = "demo-main",
            user=Depends(require_yana)) -> dto.JsonObject:
        path = data_dir / "stage9_1/rech22_depth_width_202609.csv"
        try:
            return corridor_closure_report(path, vessel_class)
        except FileNotFoundError as error:
            raise Missing("Stage 9.3 RECH-22 depth bulletins are unavailable") from error

    @app.get(PREFIX+"/stage93/extended-depth-trajectory", tags=["forecasts"])
    def stage93_extended_depth_trajectory(
            reach_id: Annotated[str, Query(pattern=r"^[a-z0-9-]{1,64}$")] = "ust-kuyga-severny",
            as_of: date = date(2026, 10, 11),
            horizon_days: Annotated[int, Query(ge=1, le=3)] = 3,
            user=Depends(require_yana)) -> dto.JsonObject:
        path = data_dir / "stage9_1/rech22_depth_width_2026.csv"
        try:
            return extended_depth_trajectory(path, reach_id, as_of, horizon_days)
        except FileNotFoundError as error:
            raise Missing("full-season Stage 9.3 RECH-22 depths are unavailable") from error

    @app.get(PREFIX+"/stage93/rolling-replay", tags=["forecasts"])
    def stage93_rolling_replay(
            decision_date: date,
            vessel_class: Literal["demo-main", "tz-empty", "tz-loaded"] = "demo-main",
            show_after: bool = False,
            uncertainty_margin_cm: Annotated[
                float | None, Query(ge=0, le=100000, allow_inf_nan=False)
            ] = None,
            user=Depends(require_yana)) -> dto.JsonObject:
        path = data_dir / "stage9_1/rech22_depth_width_202609.csv"
        try:
            return rolling_depth_replay(
                path, decision_date, vessel_class, show_after=show_after,
                uncertainty_margin_cm=uncertainty_margin_cm,
            )
        except FileNotFoundError as error:
            raise Missing("Stage 9.3 RECH-22 depth bulletins are unavailable") from error

    @app.get(PREFIX+"/stage9/economics", tags=["economics"])
    def stage9_economics(
            realization: Annotated[float | None, Query(ge=0, le=1)] = None,
            annual_active_days: Annotated[int | None, Query(ge=1, le=305)] = None,
            user=Depends(require_yana)) -> dto.JsonObject:
        return pilot_economics(realization=realization, annual_active_days=annual_active_days)

    @app.get(PREFIX+"/stage9/multimodal-replay", tags=["retrospective"])
    def stage9_replay(user=Depends(require_yana)) -> dto.JsonObject:
        path = ROOT / "research/results_stage9/multimodal.json"
        if not path.is_file():
            raise Missing("stage 9 replay has not been built")
        return json.loads(path.read_text(encoding="utf-8"))

    @app.post(PREFIX+"/stage91/prepare", tags=["forecasts"], status_code=201)
    def stage91_prepare(body: Stage91Input, user=Depends(roles(*WRITE))) -> dto.JsonObject:
        if not profile.legacy_yana:
            raise Missing("Yana scenario unavailable for this profile")
        return prepare_depth_run(store, body, user[0])

    @app.get(PREFIX+"/forecast-registry", tags=["forecasts"])
    def forecast_registry(request: Request, as_of: date | None = None,
                          user=Depends(principal)) -> dto.RegistryResponse:
        cut = as_of or request.app.state.default_cut
        if profile.legacy_yana:
            bundle = request.app.state.hardened_products.report(cut, external=published_forecast(cut))
            return {"context": profile_context(request), "as_of": cut.isoformat(),
                    "items": bundle["products"], "artifact_sha256": bundle["artifact_sha256"],
                    "historical_only": True}
        return {"context": profile_context(request), "as_of": cut.isoformat(),
                "items": request.app.state.profile_products.catalog(cut), "historical_only": False}

    @app.get(PREFIX+"/forecast-selection", tags=["forecasts"])
    def forecast_selection(
            request: Request,
            station_id: Annotated[str, Query(pattern=LOCAL_ID)],
            source_id: Annotated[str, Query(pattern=LOCAL_ID)],
            target: Annotated[str, Query(pattern=LOCAL_ID)],
            vertical_datum: Annotated[str, Query(pattern=LOCAL_ID)],
            horizon_days: Annotated[int, Query(ge=1, le=3)] = 3,
            unit: Annotated[str, Query(pattern=LOCAL_ID)] = "cm",
            as_of: date | None = None,
            model_id: Annotated[str | None, Query(pattern=LOCAL_ID)] = None,
            user=Depends(principal)) -> dto.PortableForecast:
        return request.app.state.profile_products.predict(
            station_id=station_id, source_id=source_id, target=target, unit=unit,
            vertical_datum=vertical_datum, horizon_days=horizon_days,
            as_of=as_of or request.app.state.default_cut, model_id=model_id,
        )

    @app.get(PREFIX+"/snapshots",tags=["snapshots"])
    def snapshots(user=Depends(principal)) -> dto.SnapshotList:
        return {"items": store.list_snapshots()}

    @app.post(PREFIX+"/snapshots",status_code=201,tags=["snapshots"],
              openapi_extra={"requestBody":{"required":True,"content":{"application/json":{"schema":{
                  "type":"object","required":["schema","problem"],"properties":{
                      "schema":{"const":"zavoz.snapshot.v1"},"problem":{"type":"object"}}}}}}})
    async def upload(request: Request,user=Depends(roles(*WRITE))) -> dto.SnapshotRef:
        if not profile.legacy_yana:
            raise Conflict("this profile accepts snapshots from its validated local manifest")
        if request.headers.get("content-type","").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415,"expected application/json")
        try:
            payload = json.loads(await request.body())
        except (ValueError, RecursionError) as exc:
            raise InvalidInput("malformed JSON") from exc
        return {"snapshot_id":await run_in_threadpool(ingest,store,payload,user[0])}

    @app.get(PREFIX+"/snapshots/{key}",tags=["snapshots"])
    def snapshot(key: SnapshotId,user=Depends(principal)) -> dto.SnapshotDetail:
        return store.snapshot(key)

    @app.get(PREFIX+"/snapshots/{key}/facts/{kind}",tags=["snapshots"])
    def facts(key: SnapshotId,kind: str,user=Depends(principal)) -> dto.FactList:
        if kind not in KINDS:
            raise Missing("unknown fact type")
        return {"snapshot_id":key,"kind":kind,"items":store.facts(key,kind)}

    @app.get(PREFIX+"/corridor/{case}",tags=["corridor"])
    def corridor(case: str,user=Depends(principal)) -> dto.Corridor:
        key = store.snapshot_head(case)
        row = store.snapshot(key)
        forecast = store.forecast(row["context"]["forecast_id"])
        scenario = row["context"].get("forecast_scenario")
        signal = scenario["signal"] if scenario else {}
        blocked_slot = signal.get("affected_slot") if signal.get("state") in {
            "predicted_restriction", "confirmed_restriction", "unknown"
        } else None
        slots = store.facts(key, "slots")
        confirmed = [x for x in slots if x["id"] != blocked_slot and x["data"]["eligible_at_cut"]
                     and x["data"]["status"] == "confirmed"]
        excluded = dict(row["context"].get("excluded_slots", {}))
        if not profile.legacy_yana:
            branches = [x["data"]["conditions"] for x in store.facts(key, "scenarios")
                        if x["data"]["probability"] > 0]
            for item in confirmed.copy():
                slot_id = item["id"]
                blocked = [branch.get(slot_id, {}).get("status", "confirmed") != "confirmed"
                           or branch.get(slot_id, {}).get("capacity") == 0 for branch in branches]
                if any(blocked):
                    excluded[slot_id] = "closed_in_all_scenarios" if all(blocked) else "scenario_dependent"
                    confirmed.remove(item)
        return {
            "snapshot_id":key,"case":case,"provenance":row["provenance"],
            "as_of":row["context"].get("as_of"),"forecast_id":row["context"]["forecast_id"],
            "forecast_status":forecast["status"],"as_of_tick":row["as_of"],
            "fleet":store.facts(key,"vehicles"),"cargo_in_transit":store.facts(key,"in_transit"),
            "receivers":store.facts(key,"receivers"),"restrictions":store.facts(key,"restrictions"),
            "confirmed_slots":confirmed,
            "excluded_slots":excluded,
            "preflight":row["context"]["preflight"],
            "unavailable_alternatives":row["context"].get("unavailable_alternatives", UNAVAILABLE),
            "operationally_authorized":False,
        } | ({"forecast_scenario": scenario} if scenario else {})

    @app.get(PREFIX+"/corridor/{case}/map",tags=["corridor"])
    def corridor_map(case: str,user=Depends(principal)) -> dto.CorridorMap:
        row = store.snapshot(store.snapshot_head(case))
        return {"snapshot_id":row["id"],"geojson":row["context"]["map"]}

    @app.get(PREFIX+"/corridor/{case}/sources",tags=["corridor"])
    def corridor_sources(case: str,user=Depends(principal)) -> dto.SourceList:
        row = store.snapshot(store.snapshot_head(case))
        return {"snapshot_id":row["id"],"as_of":row["context"].get("as_of"),
                "items":store.facts(row["id"],"sources"),
                "slot_provenance":row["context"].get("slot_provenance",{}),
                "stocks_provenance":row["context"].get("stocks_provenance",{})}

    @app.get(PREFIX+"/snapshots/{key}/fleet/{vehicle}",tags=["corridor"])
    def vessel(key: SnapshotId,vehicle: str,user=Depends(principal)) -> dto.Vessel:
        match = next((r["data"] for r in store.facts(key,"vehicles") if r["id"]==vehicle),None)
        if match is None:
            raise Missing("unknown vehicle")
        return {"snapshot_id":key,"vehicle":vehicle} | match

    @app.get(PREFIX+"/priority/cases", tags=["priority"])
    def priority_grid(user=Depends(principal)) -> dto.PriorityGrid:
        return inventory(profile)

    @app.post(PREFIX+"/priority/cases/{budget_rub}", status_code=201, tags=["priority"])
    def priority_prepare(budget_rub: int, user=Depends(roles(*WRITE))) -> dto.PriorityPrepared:
        return prepare(store, profile, budget_rub, user[0])

    @app.get(PREFIX+"/forecasts",tags=["forecasts"],response_model=dto.ForecastResponse)
    def forecast_archive(request: Request,as_of: date | None=None,user=Depends(principal)):
        if as_of is None:
            key = request.app.state.archive
            return {"forecast_id":key,"forecast":store.forecast(key)}
        if profile.legacy_yana:
            bundle = request.app.state.navigation_archive.at(as_of)
        else:
            bundle = request.app.state.profile_products.bundle(as_of)
        return {"forecast_id":None, "forecast":bundle}

    @app.get(PREFIX+"/forecast-products", tags=["forecasts"],
             response_model=dto.ForecastProducts | dto.ProfileForecasts)
    def forecast_products(request: Request, as_of: date | None = None, user=Depends(principal)):
        if not profile.legacy_yana:
            return request.app.state.profile_products.bundle(as_of or request.app.state.default_cut)
        predictor = request.app.state.products
        cut = as_of or predictor.default_cut or date.min
        archive = request.app.state.navigation_archive.at(cut)
        return predictor.report(cut, external=archive["public_forecast"])

    @app.get(PREFIX+"/forecast-products/hardened", tags=["forecasts"])
    def hardened_forecast(request: Request, as_of: date | None = None,
                          user=Depends(require_yana)) -> dto.HardenedForecast:
        provider = request.app.state.hardened_products
        cut = as_of or provider.default_cut or date.min
        bundle = provider.report(cut, external=published_forecast(cut))
        return {
            "bundle": bundle, "ice": ice_status(provider.ice, cut),
            "research_archive_status": "requires_separate_gmvo_download",
            "navigation": bundle["passage_window"] | {
                "published_evidence": [row for row in request.app.state.hardened_navigation
                                       if row["published_date"] <= cut.isoformat()],
                "authorizes_navigation": False,
            },
            "risk": bundle["delivery_risk"] | {"fallback": "conditional_given_joint_weights"},
            "eta": bundle["eta"] | {"fallback": "conditional_simulated_day_bounds"},
        }

    @app.get(PREFIX+"/forecasts/{key}",tags=["forecasts"],response_model=dto.ForecastResponse)
    def forecast_version(key: SnapshotId,user=Depends(principal)):
        return {"forecast_id":key,"forecast":store.forecast(key)}

    @app.post(PREFIX+"/runs",status_code=202,tags=["runs"],response_model=RunStatus)
    def queue_run(body: RunInput,request: Request,user=Depends(roles(*WRITE))):
        row = store.snapshot(body.snapshot_id)
        key = request.app.state.jobs.enqueue(row,user[0],body.budget_seconds)
        return store.run(key)

    @app.get(PREFIX+"/runs", tags=["runs"])
    def runs_history(limit: HistoryLimit=20, before_id: RecordId | None=None,
                     snapshot_id: SnapshotId | None=None, case: HistoryCase=None,
                     status: Literal["queued","running","verified","infeasible","timed_out","cancelled","failed"] | None=None,
                     user=Depends(principal)) -> dto.HistoryPage:
        return store.history("runs", limit=limit, before_id=before_id, snapshot_id=snapshot_id,
                             scope=case, status=status)

    @app.get(PREFIX+"/runs/{key}",tags=["runs"],response_model=RunStatus)
    def run(key: str,user=Depends(principal)):
        return store.run(key)

    @app.post(PREFIX+"/runs/{key}/cancel",tags=["runs"],response_model=RunStatus)
    def cancel(key: str,request: Request,user=Depends(roles(*WRITE))):
        try:
            request.app.state.jobs.cancel(key,user[0],admin=user[1]=="admin")
        except PermissionError as exc:
            raise HTTPException(403,"run belongs to another dispatcher") from exc
        return store.run(key)

    def completed(key):
        row = store.run(key,result=True)
        if row["result"] is None:
            raise Conflict("no checked result available")
        return row

    @app.get(PREFIX+"/runs/{key}/result",tags=["runs"])
    def result(key: str,user=Depends(principal)) -> dto.RunResult:
        row = completed(key)
        return {"snapshot_id":row["snapshot_id"],"forecast_id":row["forecast_id"],
                "algorithm":row["algorithm"],"status":row["status"]} | row["result"]

    @app.get(PREFIX+"/runs/{key}/alternatives",tags=["runs"],response_model=Alternatives)
    def alternatives(key: str,user=Depends(principal)):
        completed(key)
        return {"run_id":key,"items":store.alternatives(key)}

    @app.get(PREFIX+"/runs/{key}/alternatives/{alternative}/verification",tags=["runs"])
    def verification(key: str,alternative: str,user=Depends(principal)) -> dto.Verification:
        completed(key)
        item = next((x for x in store.alternatives(key) if x["id"]==alternative),None)
        if item is None:
            raise Missing("alternative not found")
        return {"run_id":key,"alternative_id":alternative,"status":item["status"],
                "independent":item["independent"]}

    @app.get(PREFIX+"/runs/{key}/original",tags=["runs"])
    def original(key: str,user=Depends(principal)) -> dto.OriginalPlan:
        row = store.run(key)
        return {"snapshot_id":row["snapshot_id"],
                "original":store.snapshot(row["snapshot_id"])["payload"]["problem"]["reference"]}

    @app.get(PREFIX+"/runs/{key}/diagnosis",tags=["runs"])
    def diagnosis(key: str,user=Depends(principal)) -> dto.Diagnosis:
        report = completed(key)["result"]["report"]
        return {name:report[name] for name in (
            "changes","decision_window","reason_evidence","reference_risk","recommended_risk",
            "transport_risk","aggregate_risk","options","operationally_authorized"
        )}

    @app.get(PREFIX+"/runs/{key}/kpis",tags=["economics"])
    def run_kpis(key: str,user=Depends(principal)) -> dto.RunKPIs:
        row = completed(key)
        return {"items":{x["id"]:x["kpis"] for x in store.alternatives(key)},
                "against_fixed":row["result"]["comparisons_kpi"]}

    @app.get(PREFIX+"/runs/{key}/priority", tags=["priority"])
    def priority_result(key: str, user=Depends(principal)) -> dto.PriorityRun:
        row = completed(key)
        snapshot = store.snapshot(row["snapshot_id"])
        priority = snapshot["context"].get("priority")
        if priority is None:
            raise Missing("run has no versioned priority policy")
        problem = decode(snapshot["payload"])
        alternatives = []
        for record in store.alternatives(key):
            branches = None
            if record["status"] == "verified":
                branches = verified_budget(problem, record["independent"]["evaluation"])
            alternatives.append({"id":record["id"], "status":record["status"], "branches":branches,
                                 "reason":record["independent"].get("reason")})
        solution = row["result"]["report"]["solution"]
        return {
            "schema":"zavoz.priority-run.v1", "run_id":key, "snapshot_id":row["snapshot_id"],
            "forecast_id":row["forecast_id"], "priority":priority,
            "solver":{name:solution[name] for name in (
                "status","solver_status","gap","completed_levels","build_seconds","solve_seconds")},
            "alternatives":alternatives, "operationally_authorized":False,
        }

    @app.get(PREFIX+"/economics/scenarios",tags=["economics"])
    def economic_scenarios(user=Depends(principal)) -> dto.EconomicDemo:
        inputs = demo_economic_inputs() if profile.legacy_yana else profile.manifest.economics.model_dump()
        return {"inputs":inputs,"effect":calculate_economics(inputs)}

    @app.post(PREFIX+"/economics/calculate",tags=["economics"])
    def economics(body: EconomicInputs,user=Depends(principal)) -> dto.EconomicResult:
        return calculate_economics(body.model_dump())

    @app.get(PREFIX+"/economics/v2", tags=["economics"])
    def economics_v2(user=Depends(principal)) -> dto.EconomicV2:
        inputs = demo_economic_inputs() if profile.legacy_yana else profile.manifest.economics.model_dump()
        return economics_report(inputs, organization_id=profile.organization_id)

    @app.get(PREFIX+"/runs/{key}/economics/v2", tags=["economics"])
    def run_economics_v2(key: str, user=Depends(principal),
                         baseline: Literal["fixed","reactive","stock","strong","milp"]="fixed",
                         alternative: Literal["fixed","reactive","stock","strong","milp"]="milp") -> dto.RunEconomicV2:
        row = completed(key)
        records = {record["id"]:record for record in store.alternatives(key)}
        if baseline == alternative:
            raise InvalidInput("select two different alternatives")
        if baseline not in records or alternative not in records:
            raise Missing("alternative not found")
        if row["status"] != "verified" or any(records[name]["status"] != "verified" for name in (baseline, alternative)):
            raise Conflict("economic comparison requires two verified alternatives")
        snapshot = store.snapshot(row["snapshot_id"])
        return compare_verified_plans(
            decode(snapshot["payload"]), records[baseline], records[alternative],
            snapshot_id=snapshot["id"], run_id=key, alternative_id=alternative,
            as_of=snapshot["context"].get("as_of"),
        )

    @app.get(PREFIX+"/runs/{key}/forecast-impact", tags=["runs"])
    def forecast_impact(key: str, user=Depends(principal)) -> dto.RunForecastImpact:
        saved = completed(key)
        body = saved["result"]["report"]
        verified = body["solution"]["evaluation"]
        if verified is None:
            raise Conflict("independently verified recommendation unavailable")
        snapshot = store.snapshot(saved["snapshot_id"])
        problem = decode(snapshot["payload"])
        return {
            "snapshot_id": saved["snapshot_id"], "forecast_id": saved["forecast_id"],
            "scenario": body.get("forecast_scenario"),
            "consequences": conditional_outcomes(problem, verified["branches"]),
            "decision_window": body["decision_window"],
        }

    @app.get(PREFIX+"/retrospective",tags=["retrospective"])
    def retrospective(request: Request,user=Depends(require_yana)) -> dto.RetrospectiveIndex:
        history = request.app.state.retro
        if history is None:
            raise Missing("legacy historical replay source unavailable")
        return {"scenarios":[{"id":key,"as_of":value["as_of"],"type":value["knowledge_type"]}
                             for key,value in history["modelled_replay"].items()],
                "signal_date_values":list(SIGNALS)}

    @app.get(PREFIX+"/retrospective/2026",tags=["retrospective"])
    def replay(request: Request,
               signal_date: Literal["2026-09-21","2026-09-22","2026-09-23","2026-09-24","2026-09-25"] | None=None,
               user=Depends(require_yana)) -> dto.Retrospective:
        history = request.app.state.retro
        if history is None:
            raise Missing("legacy historical replay source unavailable")
        return select_history(history, signal_date)

    @app.get(PREFIX+"/retrospective/2026/forecast-policies", tags=["retrospective"])
    def forecast_policies(request: Request, user=Depends(require_yana)) -> dto.ForecastPolicyReplay:
        from research.stage5_replay import CUTS, POLICIES, scope

        path = ROOT / "research/results_stage5/forecast-replay.json"
        if not path.is_file():
            raise Missing("forecast replay artifact unavailable")
        replay = json.loads(path.read_text(encoding="utf-8"))
        if (replay.get("model_artifact") != request.app.state.products.artifact_sha256
                or replay.get("input_dataset_sha256") != request.app.state.corridor_digest):
            raise Conflict("forecast replay artifact requires offline rebuild")
        scopes = [scope(cut, policy) for cut in (CUTS[0], CUTS[-1]) for policy in POLICIES]
        return replay | {"snapshot_cases": {name: store.snapshot_head(name) for name in scopes}}

    @app.get(PREFIX+"/retrospective/2026/hardening", tags=["retrospective"])
    def hardened_replay(request: Request, user=Depends(require_yana)) -> dto.HardenedReplay:
        path = ROOT / "research/results_stage5_1/decisions.json"
        if not path.is_file():
            raise Missing("offline hardening comparison unavailable")
        replay = json.loads(path.read_text(encoding="utf-8"))
        if (replay.get("fixture_sha256") != request.app.state.corridor_digest
                or replay.get("forecast_artifact") != request.app.state.hardened_products.artifact_sha256
                or not request.app.state.hardening_cases):
            raise Conflict("hardening comparison requires offline rebuild")
        return replay | {"snapshot_cases": request.app.state.hardening_cases}

    @app.get(PREFIX+"/fleet/hardening", tags=["economics"])
    def fleet_hardening(user=Depends(require_yana)) -> dto.JsonObject:
        path = ROOT / "research/results_stage5_1/fleet.json"
        if not path.is_file():
            raise Missing("offline fleet comparison unavailable")
        return json.loads(path.read_text(encoding="utf-8"))

    @app.post(PREFIX+"/drafts",status_code=201,tags=["drafts"],response_model=DraftStatus)
    def create_draft(body: DraftInput,user=Depends(roles(*WRITE))):
        return store.draft(store.create_draft(body.run_id,body.alternative_id,user[0]))

    @app.get(PREFIX+"/drafts", tags=["drafts"])
    def drafts_history(limit: HistoryLimit=20, before_id: RecordId | None=None,
                       snapshot_id: SnapshotId | None=None, case: HistoryCase=None,
                       status: Literal["draft","requires_approval","prototype_approved","rejected","stale"] | None=None,
                       user=Depends(principal)) -> dto.HistoryPage:
        return store.history("drafts", limit=limit, before_id=before_id, snapshot_id=snapshot_id,
                             scope=case, status=status)

    @app.get(PREFIX+"/drafts/{key}",tags=["drafts"],response_model=DraftStatus)
    def read_draft(key: str,user=Depends(principal)):
        return store.draft(key)

    @app.post(PREFIX+"/drafts/{key}/submit",tags=["drafts"],response_model=DraftStatus)
    def submit(key: str,user=Depends(roles(*WRITE))):
        return store.transition(key,user[0],"submit")

    @app.post(PREFIX+"/drafts/{key}/decisions",tags=["drafts"],response_model=DraftStatus)
    def decide(key: str,body: Decision,user=Depends(roles("approver"))):
        return store.transition(key,user[0],body.decision,body.reason)

    @app.get(PREFIX+"/audit",tags=["audit"])
    def audit(limit: Annotated[int,Query(ge=1,le=500)]=100,user=Depends(roles("admin"))) -> dto.AuditLog:
        return {"items":store.audit(limit)}

    return app
