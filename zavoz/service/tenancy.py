"""Mount one existing dispatcher application and SQLite store per trusted organization."""

from contextlib import AsyncExitStack, ExitStack, asynccontextmanager, closing
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.datastructures import Headers
from starlette.routing import Mount, Router

from .contracts import ErrorDetail
from .profiles import LOCAL_ID

TOKEN = re.compile(r"[A-Za-z0-9._~+/-]+={0,2}")
DEFAULT_ORGANIZATION = "lorp"
DISCOVERY = "/api/v1/profiles"
CACHE_CONTROL = "private, no-store"
LEGACY_TABLES = {"snapshots", "runs", "forecast_versions", "audit"}


class AvailableProfile(BaseModel):
    organization_id: str
    corridor_id: str
    configuration_version: str
    role: str
    api_base: str


class AvailableProfiles(BaseModel):
    items: list[AvailableProfile]


def _unique_pairs(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("duplicate key in organization credential file")
        values[key] = value
    return values


def read_credentials(path):
    with Path(path).open(encoding="utf-8") as file:
        mode = os.fstat(file.fileno()).st_mode
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise ValueError("organization credential file must be a private regular file")
        return json.load(file, object_pairs_hook=_unique_pairs)


def _credential_groups(credentials, profiles):
    from .api import ROLES

    if not isinstance(credentials, dict) or not credentials:
        raise ValueError("configure at least one organization credential")
    lookup = {}
    grouped = {}
    actors = set()
    for token, binding in credentials.items():
        if (not isinstance(token, str) or not 32 <= len(token) <= 512 or not TOKEN.fullmatch(token)
                or not isinstance(binding, (tuple, list)) or len(binding) != 3):
            raise ValueError("invalid organization credential")
        organization, actor, role = binding
        if (not isinstance(organization, str) or organization not in profiles
                or not isinstance(actor, str) or not actor.strip() or actor != actor.strip()
                or len(actor) > 128 or not actor.isprintable()
                or not isinstance(role, str) or role not in ROLES
                or (organization, actor) in actors):
            raise ValueError("invalid organization, actor, or role in credentials")
        actors.add((organization, actor))
        lookup[sha256(token.encode("ascii")).digest()] = (organization, role)
        grouped.setdefault(organization, {})[token] = (actor, role)
    return lookup, grouped


def _safe_database_files(path):
    companions = (path, Path(f"{path}-wal"), Path(f"{path}-shm"),
                  Path(f"{path}-journal"), Path(f"{path}.lock"))
    for candidate in companions:
        try:
            attributes = candidate.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(attributes.st_mode) or attributes.st_nlink != 1:
            raise ValueError("organization database and sidecars must be unaliased regular files")
    return companions


def _existing_tables(connection):
    return {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )}


def _check_bound_owner(connection, organization_id):
    rows = connection.execute("SELECT id, organization_id FROM organization_owner").fetchall()
    if rows != [(1, organization_id)]:
        raise ValueError("SQLite database is bound to another organization")


def verify_database_owner(path, organization_id):
    """Stop standalone legacy service from serving an already-bound foreign database."""
    path = Path(path).absolute()
    _safe_database_files(path)
    if not path.exists():
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        tables = _existing_tables(connection)
        if "organization_owner" in tables:
            _check_bound_owner(connection, organization_id)
        elif tables and organization_id != DEFAULT_ORGANIZATION:
            raise ValueError("nonempty SQLite database lacks a trusted organization binding")


def bind_database(path, organization_id, *, adopt_legacy=False):
    """Bind persisted state once, preserving the existing SQLite schema version and rows."""
    path = Path(path)
    _safe_database_files(path)
    if adopt_legacy and organization_id != DEFAULT_ORGANIZATION:
        raise ValueError("only the legacy LORP database can be adopted")
    with ExitStack() as stack:
        if adopt_legacy:
            if not path.is_file():
                raise ValueError("legacy LORP database copy must exist")
            lock = stack.enter_context(Path(f"{path}.lock").open("a"))
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("legacy LORP database is still served by another process") from exc
        connection = stack.enter_context(closing(sqlite3.connect(path)))
        stack.enter_context(connection)
        connection.execute("BEGIN IMMEDIATE")
        tables = _existing_tables(connection)
        if "organization_owner" in tables:
            _check_bound_owner(connection, organization_id)
            return
        if adopt_legacy and not LEGACY_TABLES <= tables:
            raise ValueError("legacy LORP database does not have the expected schema")
        if tables and not adopt_legacy:
            raise ValueError("nonempty SQLite database lacks a trusted organization binding")
        connection.execute(
            "CREATE TABLE organization_owner (id INTEGER PRIMARY KEY CHECK(id=1), "
            "organization_id TEXT NOT NULL)"
        )
        connection.execute("INSERT INTO organization_owner VALUES (1, ?)", (organization_id,))
        connection.execute(
            "CREATE TRIGGER organization_owner_no_update BEFORE UPDATE ON organization_owner "
            "BEGIN SELECT RAISE(ABORT, 'organization owner is immutable'); END"
        )
        connection.execute(
            "CREATE TRIGGER organization_owner_no_delete BEFORE DELETE ON organization_owner "
            "BEGIN SELECT RAISE(ABORT, 'organization owner is immutable'); END"
        )


def _identity(headers, lookup):
    authorization = headers.getlist("authorization")
    if len(authorization) != 1:
        return None
    scheme, _, secret = authorization[0].partition(" ")
    if scheme.lower() != "bearer" or not 32 <= len(secret) <= 512 or not TOKEN.fullmatch(secret):
        return None
    return lookup.get(sha256(secret.encode("ascii")).digest())


def _deny(status):
    detail = "valid bearer token required" if status == 401 else "record not found"
    headers = {"Cache-Control": CACHE_CONTROL, "Vary": "Authorization"}
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse({"detail": detail}, status_code=status, headers=headers)


class OrganizationBoundary:
    def __init__(self, app, organization_id, identities):
        self.app = app
        self.organization_id = organization_id
        self.identities = identities

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        identity = _identity(Headers(scope=scope), self.identities)
        if identity is None or identity[0] != self.organization_id:
            response = _deny(401 if identity is None else 404)
            await response(scope, receive, send)
            return

        async def send_private(message):
            if message["type"] == "http.response.start":
                headers = [(key, value) for key, value in message["headers"] if key.lower() != b"cache-control"]
                message = message | {"headers": headers + [
                    (b"cache-control", CACHE_CONTROL.encode("ascii")), (b"vary", b"Authorization"),
                ]}
            await send(message)

        await self.app(scope, receive, send_private)


def create_tenant_app(profiles, *, state_dir, credential_file=None, credentials=None,
                      legacy_db=None, app_factory=None):
    """Use only the credentials' configured profiles and a separate sealed database for each."""
    from .api import create_app

    if (credentials is None) == (credential_file is None):
        raise ValueError("choose a single organization credential source")
    for organization, profile in profiles.items():
        if (not isinstance(organization, str) or organization == "public" or not re.fullmatch(LOCAL_ID, organization)
                or profile.organization_id != organization):
            raise ValueError("invalid organization profile binding")
    lookup, groups = _credential_groups(
        credentials if credentials is not None else read_credentials(credential_file), profiles,
    )
    state_dir = Path(state_dir).absolute()
    if state_dir.is_symlink():
        raise ValueError("organization database directory cannot be a symbolic link")
    if legacy_db is not None and DEFAULT_ORGANIZATION not in groups:
        raise ValueError("adopting the legacy database requires authorized LORP credentials")
    legacy_db = Path(legacy_db).absolute() if legacy_db is not None else None
    databases = {name: legacy_db if name == DEFAULT_ORGANIZATION and legacy_db is not None
                 else state_dir / f"{name}.sqlite" for name in sorted(groups)}
    all_paths = [file for path in databases.values() for file in _safe_database_files(path)]
    if len({file.resolve() for file in all_paths}) != len(all_paths):
        raise ValueError("organization database paths and sidecars must be distinct")
    factory = create_app if app_factory is None else app_factory
    children = {name: factory(profile=profiles[name], db_path=path, tokens=groups[name])
                for name, path in databases.items()}
    boundaries = {name: OrganizationBoundary(child, name, lookup) for name, child in children.items()}

    @asynccontextmanager
    async def lifespan(app):
        async with AsyncExitStack() as stack:
            for name, path in databases.items():
                path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                bind_database(path, name, adopt_legacy=path == legacy_db)
                child = children[name]
                await stack.enter_async_context(child.router.lifespan_context(child))
            yield

    app = FastAPI(lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None,
                  redirect_slashes=False)

    @app.get("/health", include_in_schema=False)
    def health():
        return {"status": "ok", "operationally_authorized": False}

    @app.get(DISCOVERY, response_model=AvailableProfiles, tags=["profiles"],
             responses={401: {"description": "Authentication required", "model": ErrorDetail}},
             openapi_extra={"security": [{"HTTPBearer": []}]})
    def available_profiles(request: Request):
        identity = _identity(request.headers, lookup)
        if identity is None:
            return _deny(401)
        organization, role = identity
        profile = profiles[organization]
        return JSONResponse({"items": [{
            "organization_id": organization, "corridor_id": profile.corridor_id,
            "configuration_version": profile.configuration_version, "role": role,
            "api_base": f"/organizations/{organization}/api/v1",
        }]}, headers={"Cache-Control": CACHE_CONTROL, "Vary": "Authorization"})

    @app.get("/openapi.json", include_in_schema=False)
    def protected_openapi(request: Request):
        identity = _identity(request.headers, lookup)
        if identity is None:
            return _deny(401)
        organization, _ = identity
        own_schema = children[organization].openapi()
        root_schema = app.openapi()
        discovery_path = root_schema["paths"][DISCOVERY] | {"servers": [{"url": "/"}]}
        components = own_schema["components"] | {"schemas":
            own_schema["components"]["schemas"] | root_schema["components"]["schemas"]}
        schema = own_schema | {
            "servers": [{"url": f"/organizations/{organization}"}],
            "paths": own_schema["paths"] | {DISCOVERY: discovery_path},
            "components": components,
        }
        return JSONResponse(schema, headers={"Cache-Control": CACHE_CONTROL, "Vary": "Authorization"})

    async def unknown_organization(scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        status = 401 if _identity(Headers(scope=scope), lookup) is None else 404
        await _deny(status)(scope, receive, send)

    # Reserve the namespace and keep a foreign scope indistinguishable from an unconfigured one.
    app.mount("/organizations", Router(routes=[
        Mount(f"/{name}", app=boundary) for name, boundary in boundaries.items()
    ], default=unknown_organization, redirect_slashes=False))
    if DEFAULT_ORGANIZATION in boundaries:
        app.mount("/", boundaries[DEFAULT_ORGANIZATION])
    return app
