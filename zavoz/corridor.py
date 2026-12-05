"""Versioned, local input for the Yana corridor. No network or nautical inference."""

from collections import defaultdict
import csv
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
from io import StringIO
import json
from math import isfinite
from pathlib import Path

from .domain import InvalidInput, nonnegative

DATASET_FILES = ("map.geojson", "schedule.json", "stocks.csv", "scenarios.json", "sources.json")
STATUSES = {"VERIFIED", "DERIVED", "ASSUMPTION", "SYNTHETIC", "HYPOTHESIS",
            "UNVERIFIED", "EXPERT_TESTIMONY"}


@dataclass(frozen=True)
class Evidence:
    source: str
    status: str
    observed: date


@dataclass(frozen=True)
class Node:
    id: str
    label: str
    transfer_ticks: int | None
    storage_t: int | None


@dataclass(frozen=True)
class Edge:
    id: str
    origin: str
    target: str
    mode: str
    physical: str
    length_km: float


@dataclass(frozen=True)
class Slot:
    id: str
    edge: str
    book: int
    depart: int
    arrive: int
    capacity: int
    unit_cost: int
    vehicle: str
    cargo: tuple[str, ...]
    draft_cm: int
    limit_cm: int
    status: str
    approval: str
    primary: bool
    in_season: bool
    season_end_tick: int
    published_at: datetime
    evidence: Evidence
    resources: str | None


@dataclass(frozen=True)
class Dataset:
    map: dict
    nodes: dict[str, Node]
    edges: dict[str, Edge]
    slots: tuple[Slot, ...]
    stocks: dict[str, tuple[dict, ...]]
    schedule: dict
    scenarios: dict
    sources: dict
    anchor: datetime
    digest: str


def timestamp(value):
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise InvalidInput("a timestamp needs an explicit UTC offset")
    return result


def calendar_tick(anchor, value):
    local = timestamp(value).astimezone(anchor.tzinfo)
    phases = {(0, 0): 0, (12, 0): 1, (23, 59): 2}
    if local.second or local.microsecond or (local.hour, local.minute) not in phases:
        raise InvalidInput("timestamp must match an event boundary (00:00, 12:00, 23:59)")
    day = (local.date()-anchor.date()).days
    if day < 0:
        raise InvalidInput("event before scenario anchor")
    return 3*day+phases[local.hour, local.minute]


def evidence(raw, sources):
    source, status = raw["source"], raw["status"]
    if source not in sources or status not in STATUSES:
        raise InvalidInput("unknown source or provenance status")
    return Evidence(source, status, date.fromisoformat(raw["observed"]))


def geographic_point(coords):
    return (isinstance(coords, list) and len(coords) == 2
            and all(type(x) in (int, float) and isfinite(x) for x in coords)
            and -180 <= coords[0] <= 180 and -90 <= coords[1] <= 90)


def _graph(geo, sources):
    if geo["type"] != "FeatureCollection":
        raise InvalidInput("GeoJSON FeatureCollection required")
    nodes, edges = {}, {}
    for feature in geo["features"]:
        key, props, shape = feature["id"], feature["properties"], feature["geometry"]
        if not key or key in nodes or key in edges:
            raise InvalidInput("duplicate geography identifier")
        for item in props["provenance"].values():
            evidence(item, sources)
        if props["kind"] == "node":
            if not shape or shape["type"] != "Point" or not geographic_point(shape["coordinates"]):
                raise InvalidInput("invalid WGS84 Point")
            limits = props["transfer_ticks"], props["storage_t"]
            if any(x is not None and not nonnegative(x) for x in limits):
                raise InvalidInput("negative transfer or storage limit")
            nodes[key] = Node(key, props["label"], *limits)
        elif props["kind"] == "edge":
            if props["geometry_kind"] == "unavailable":
                if shape is not None:
                    raise InvalidInput("unknown alignment must use null geometry")
            elif (props["geometry_kind"] not in {"actual", "approximate", "schematic"}
                  or not shape or shape["type"] != "LineString"
                  or len(shape["coordinates"]) < 2
                  or not all(map(geographic_point, shape["coordinates"]))):
                raise InvalidInput("invalid edge alignment")
            if (props["physical"] not in {"validated_relation", "synthetic", "unknown"}
                or props["mode"] not in {"river", "sea", "road", "winter_road", "air", "lightering"}
                or not isfinite(props["length_km"]) or props["length_km"] <= 0):
                raise InvalidInput("invalid physical relation or length")
            edges[key] = Edge(key, props["from"], props["to"], props["mode"], props["physical"], props["length_km"])
        else:
            raise InvalidInput("unknown GeoJSON feature type")
    if not nodes or not edges or any(e.origin not in nodes or e.target not in nodes
                                    or e.origin == e.target for e in edges.values()):
        raise InvalidInput("edge must connect two known different nodes")
    connected = {next(iter(nodes))}
    while following := {e.origin for e in edges.values() if e.target in connected} | {
            e.target for e in edges.values() if e.origin in connected}:
        if following <= connected:
            break
        connected |= following
    if connected != nodes.keys():
        raise InvalidInput("geography is disconnected")
    return nodes, edges


def _slots(schedule, edges, sources, anchor):
    seen, output = set(), []
    ceiling = schedule["assumed_speed_ceiling_kmh"]
    limits = ceiling if isinstance(ceiling, dict) else {"river": ceiling}
    if not limits or any(not isfinite(v) or v <= 0 for v in limits.values()):
        raise InvalidInput("invalid travel-speed ceiling")
    evidence(schedule["speed_ceiling_provenance"], sources)
    for row in schedule["slots"]:
        key = row["id"]
        if not key or key in seen or row["edge"] not in edges:
            raise InvalidInput("duplicate slot or unknown edge")
        seen.add(key)
        book, depart, arrive = (calendar_tick(anchor, row[k])
                                for k in ("book_by", "depart", "arrive"))
        cap, cost, draft, limit = (row[k] for k in
                                  ("capacity_t", "tariff_rub_per_t", "draft_cm", "limit_cm"))
        start, end = (date.fromisoformat(row[k]) for k in ("season_start", "season_end"))
        travel_date = timestamp(row["depart"]).astimezone(anchor.tzinfo).date()
        arrival_date = timestamp(row["arrive"]).astimezone(anchor.tzinfo).date()
        status, approval = row["status"], row["approval"]
        src = evidence(row["provenance"], sources)
        published_at = timestamp(row["published_at"])
        elapsed = (timestamp(row["arrive"])-timestamp(row["depart"])).total_seconds()/3600
        edge = edges[row["edge"]]
        if edge.mode not in limits or elapsed*limits[edge.mode] < edge.length_km:
            raise InvalidInput(f"impossible elapsed travel time for {key}")
        last_tick = 3*(end-anchor.date()).days+2
        if (not nonnegative(cap, cost, draft, limit) or not 0 <= book <= depart < arrive
            or start > end or status not in {"confirmed", "forecast", "closed", "unknown"}
            or approval not in {"internal", "requires_consent", "forbidden"}
            or not row["vehicle"] or not isinstance(row["cargo"], list)
            or not row["cargo"] or not all(isinstance(x, str) for x in row["cargo"])
            or type(row["primary"]) is not bool
            or row.get("resource") is not None
            and row["resource"] not in schedule.get("resources_t", {})):
            raise InvalidInput("invalid slot lifecycle, units or dimensions")
        output.append(Slot(key, row["edge"], book, depart, arrive, cap, cost,
                           row["vehicle"], tuple(row["cargo"]), draft, limit, status,
                           approval, row["primary"], start <= travel_date <= arrival_date <= end,
                           last_tick, published_at, src, row.get("resource")))
    return tuple(output)


def load(path: Path) -> Dataset:
    before = {}
    try:
        for name in DATASET_FILES:
            before[name] = (Path(path)/name).read_bytes()
        graph, schedule, options, sources = (
            json.loads(before[k]) for k in ("map.geojson", "schedule.json",
                                             "scenarios.json", "sources.json")
        )
        if (schedule["schema"] != "zavoz.corridor.v1"
            or options["schema"] != "zavoz.scenarios.v1"
            or schedule["units"] != "t,RUB,cm,km,event_tick"
            or schedule["cargo"] != "diesel"
            or schedule.get("priority_category") not in (1, 2)):
            raise InvalidInput("unsupported schema, cargo or units")
        anchor = timestamp(schedule["anchor"])
        if calendar_tick(anchor, schedule["anchor"]) != 0:
            raise InvalidInput("anchor must start on local midnight")
        nodes, edges = _graph(graph, sources)
        if not nonnegative(schedule["days"], schedule["lot"]["tonnes"],
                           schedule["lot"]["sunk_rub"], *schedule["resources_t"].values()):
            raise InvalidInput("invalid horizon, lot or resources")
        evidence(schedule["lot"]["provenance"], sources)
        slots = _slots(schedule, edges, sources, anchor)
        stocks = defaultdict(list)
        seen = set()
        for row in csv.DictReader(StringIO(before["stocks.csv"].decode("utf-8"))):
            evidence(row, sources)
            identifier = row["case"], row["site"]
            if identifier in seen or row["site"] not in nodes:
                raise InvalidInput("duplicate or unknown inventory site")
            seen.add(identifier)
            if row["mass_unit"] != "t" or row["rate_unit"] != "t/day":
                raise InvalidInput("invalid inventory units")
            row["at"] = calendar_tick(anchor, row["timestamp"])
            for key in ("stock_t", "capacity_t", "rate_t_per_day", "commitment_t"):
                row[key] = int(row[key])
            if not nonnegative(row["stock_t"], row["capacity_t"],
                               row["rate_t_per_day"], row["commitment_t"]):
                raise InvalidInput("negative inventory data")
            stocks[row["case"]].append(row)
        digest = sha256()
        for name in DATASET_FILES:
            digest.update(name.encode()+b"\x00"+sha256(before[name]).digest())
        return Dataset(graph, nodes, edges, slots, dict(stocks), schedule, options,
                       sources, anchor, digest.hexdigest())
    except InvalidInput:
        raise
    except (OSError, AttributeError, KeyError, ValueError, TypeError) as exc:
        raise InvalidInput(f"invalid corridor input: {exc}") from exc
