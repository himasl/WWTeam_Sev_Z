"""Adapter from the corridor fixture and imported snapshots to service records."""

from dataclasses import asdict
from datetime import timedelta
import csv
import json
from math import isfinite

from ..codec import decode, encode
from ..corridor import load, timestamp
from ..domain import InfeasiblePlan, InvalidInput, indexed
from ..heuristics import fixed
from ..planning import decision_window, risk, transport_risk
from ..simulation import evaluate
from ..navigation_forecast import NavigationArchive
from ..pilot import build_problem, event_date
from .store import digest

LIMITS = {"sites": 30, "lots": 50, "legs": 200, "routes": 300, "scenarios": 8}
IMPORT_MODES = frozenset({"river", "sea", "maritime", "road", "truck", "winter_road",
                          "air", "rail", "transfer", "reserve"})
SOURCE = "Yana 2026 pilot fixture"
KINDS = frozenset(("settlements", "receivers", "warehouses", "nodes", "segments", "vehicles",
                   "resources", "lots", "voyages", "plans", "in_transit", "stocks", "demand",
                   "hydrology", "ice", "restrictions", "scenarios", "sources", "slots"))
UNAVAILABLE = {
    "lighterage": "no verified lighter, mooring and transfer slot",
    "winter_road": "no usable slot with seasonal and contractual compatibility",
    "air": "no usable slot with verified cargo and airport compatibility",
}


def snapshot_records(problem, dataset=None, context=None, forecast=None):
    records = []

    def add(kind, key, value):
        records.append((kind, key, value))

    for site in problem.sites:
        add("receivers", site.id, asdict(site))
        add("stocks", site.id, {"amount_t": site.stock, "observed_at_tick": site.observed_at})
        add("demand", site.id, {"t_per_day": site.demand})
    for lot in problem.lots:
        add("lots", lot.id, asdict(lot))
        if lot.performed:
            add("in_transit", lot.id, asdict(lot))
    for leg in problem.legs:
        add("voyages", leg.id, {"planned": asdict(leg), "actual": None})
    for vehicle in sorted({leg.vehicle for leg in problem.legs if leg.vehicle}):
        legs = sorted((x for x in problem.legs if x.vehicle == vehicle), key=lambda x: (x.depart, x.id))
        add("vehicles", vehicle, {
            "mode": legs[0].mode, "candidates": [asdict(x) for x in legs],
            "actual_position": None, "actual_voyages": None, "actual_load_t": None, "actual_idle_hours": None,
            "capacity_basis": "allowed tonnes per modeled slot",
            "occupancy_basis": "planned intervals only",
            "cycle_coverage": "candidate movements only; ballast/return/handling require supplied slots",
        })
    for name, amount in problem.resources.items():
        add("resources", name, {"capacity_t": amount})
    for scenario in problem.scenarios:
        add("scenarios", scenario.id, asdict(scenario))
        add("plans", scenario.id, problem.reference.get(scenario.id, {}))
        for leg, condition in scenario.conditions.items():
            ref = ":".join(part.replace("%", "%25").replace(":", "%3A")
                           for part in (scenario.id, leg))
            add("restrictions", ref, asdict(condition))
    if dataset:
        for node in dataset.nodes.values():
            add("nodes", node.id, asdict(node))
            if node.id in {x.id for x in problem.sites}:
                add("settlements", node.id, asdict(node))
            if node.storage_t is not None:
                add("warehouses", node.id, asdict(node))
        for edge in dataset.edges.values():
            add("segments", edge.id, asdict(edge))
        for key, source in dataset.sources.items():
            add("sources", key, source)
        excluded = context["excluded_slots"]
        distances = context["leg_to_display_edge"]
        usable = {x.id for x in problem.legs}
        for slot in dataset.slots:
            if slot.id not in context["slot_provenance"]:
                continue
            add("slots", slot.id, asdict(slot) | {
                "eligible_at_cut": slot.id in usable, "exclusion": excluded.get(slot.id),
                "display_edge": distances.get(slot.id),
            })
        for record in context["observations"]:
            add("hydrology", f"{record['station']}:{record['observation_date']}:{record['published_date']}", record)
        add("ice", "coverage", forecast.get("ice", {}))
    return sorted(records, key=lambda record: record[:2])


def preflight(problem, *, solve_window=False):
    transport = transport_risk(problem)
    legs = indexed(problem.legs)
    routes = [route for route in problem.routes
              if any(value > 0 for value in transport.get(route.id, {}).values())]
    try:
        supply = risk(problem,evaluate(problem,fixed(problem),enforce_contract=False))
    except InfeasiblePlan:
        supply = {}
    cutoff = decision_window(problem,time_limit=.5) if solve_window else None
    return {
        "risk_basis": "conditional scenario weights; not calibrated operational probabilities",
        "transport": transport, "reference_supply": supply, "action_window": cutoff,
        "action_window_status": "modeled_conditional" if cutoff else "requires_calculation",
        "affected": [{"route": r.id, "lot": r.lot, "receiver": legs[r.legs[-1]].target,
                      "vehicles": sorted({legs[key].vehicle for key in r.legs if legs[key].vehicle})}
                     for r in routes],
    }



def register_case(store, dataset, problem, context, key, cut, forecast, observations, *, profile=None):
    future = {key for key, reason in context["excluded_slots"].items()
              if reason == "source_unavailable_at_cut"}
    context["excluded_slots"] = {key: value for key, value in context["excluded_slots"].items()
                                 if key not in future}
    context["slot_provenance"] = {key: value for key, value in context["slot_provenance"].items()
                                  if key not in future}
    summary = preflight(problem, solve_window=True)
    window = summary["action_window"]
    if window and window["latest"] is not None:
        window["latest_calendar"] = event_date(dataset.anchor, window["latest"])
    context |= {
        "observations": [row for row in observations if row["published_date"] <= cut.isoformat()],
        "forecast_id": store.put_forecast(forecast), "map": dataset.map,
        "preflight": summary, "anchor": dataset.anchor.isoformat(),
        "leg_distances_km": {leg: dataset.edges[edge].length_km
                             for leg, edge in context["leg_to_display_edge"].items()},
        "forecast_binding": ("conditional 2026 forecast-driven planning case"
                             if "forecast_scenario" in context else
                             "archived analytics only; transport gates come from scenario constraints"),
        "unavailable_alternatives": UNAVAILABLE,
    }
    if profile is not None:
        context |= {
            "organization_id": profile.organization_id,
            "corridor_id": profile.corridor_id,
            "configuration_version": profile.configuration_version,
            "timezone": profile.timezone,
            "profile_sha256": digest(profile.manifest.model_dump(mode="json")),
            "economic_inputs": profile.manifest.economics.model_dump(),
            "forecast_binding": "water level is advisory; the dated slot, draft and scenario gates control passage",
            "unavailable_alternatives": {
                "external_reserve": "no inter-organization contract or available slot is modeled",
            },
        }
    return store.put_snapshot(key, json.loads(encode(problem)), context,
                              snapshot_records(problem, dataset, context, forecast),
                              actor="fixture", seed=profile is None and "forecast_scenario" not in context,
                              activate=profile is not None)


def seed(store, root, *, archive=None, products=None):
    from research.stage5_replay import CUTS, POLICIES, create_case, scope

    dataset = load(root)
    archive = archive if archive is not None else NavigationArchive(root)
    archive_id = store.put_forecast(archive.default)
    observations = []
    try:
        with (root/"raw/hydro_archive.csv").open(encoding="utf-8-sig", newline="") as file:
            observations = list(csv.DictReader(file))
    except FileNotFoundError:
        pass
    for case in dataset.scenarios["cases"]:
        key = case["id"]
        try:
            problem, context = build_problem(dataset, key)
        except InvalidInput:
            if key != "stale":
                raise
            continue
        # The fixture cut is at midnight, while publication time zone is unspecified.
        as_of = timestamp(context["as_of"]).date() - timedelta(days=1)
        register_case(store, dataset, problem, context, key, as_of, archive.at(as_of), observations)
    if products is not None:
        from ..forecast_products import SUPPLEMENT

        combined = observations.copy()
        if (root / SUPPLEMENT).is_file():
            with (root / SUPPLEMENT).open(encoding="utf-8-sig", newline="") as file:
                combined.extend(csv.DictReader(file))
        for cut in (CUTS[0], CUTS[-1]):
            bundle = products.report(cut, external=archive.at(cut)["public_forecast"])
            for policy in POLICIES:
                fixture, problem, context = create_case(dataset, bundle, policy)
                register_case(store, fixture, problem, context, scope(cut, policy), cut, bundle, combined)
    return archive_id


def seed_hardening(store, root, dataset, products):
    from research.stage51_decisions import CUTS, POLICIES, policy_case, scope
    from ..forecast_products import HARDENED_LEVELS
    from ..navigation_forecast import published_forecast

    archive = root / HARDENED_LEVELS
    if not archive.is_file():
        return {}
    with archive.open(encoding="utf-8-sig", newline="") as file:
        observations = list(csv.DictReader(file))
    snapshots = {}
    cut = CUTS[0]
    bundle = products.report(cut, external=published_forecast(cut))
    for policy in POLICIES:
        fixture, problem, context = policy_case(dataset, bundle, policy)
        name = scope(cut, policy)
        snapshots[name] = register_case(store, fixture, problem, context, name, cut, bundle, observations)
    return snapshots


def check_shape(value, depth=0):
    if depth > 12:
        raise InvalidInput("snapshot nesting is too deep")
    if isinstance(value, dict):
        for key, item in value.items():
            check_shape(key, depth+1)
            check_shape(item, depth+1)
    elif isinstance(value, list):
        for item in value:
            check_shape(item, depth+1)
    elif isinstance(value, str) and (len(value) > 512 or "\x00" in value):
        raise InvalidInput("invalid snapshot string")
    elif type(value) is int and abs(value) > 10**12:
        raise InvalidInput("snapshot integer out of range")
    elif type(value) is float and (not isfinite(value) or abs(value) > 10**12):
        raise InvalidInput("snapshot number out of range")



def ingest(store, raw, actor):
    if not isinstance(raw, dict) or set(raw) != {"schema", "problem"}:
        raise InvalidInput("expected an object with schema and problem")
    check_shape(raw)
    p = raw["problem"]
    if not isinstance(p, dict) or type(p.get("days")) is not int or not 1 <= p["days"] <= 90:
        raise InvalidInput("days must be in 1..90")
    if not isinstance(p.get("version"), str) or not p["version"].strip():
        raise InvalidInput("version must be a nonempty string")
    if p["version"].startswith("stage9:"):
        raise InvalidInput("server-prepared forecast snapshots can be reproduced offline or rerun from history")
    if p.get("operational_policy") is not None:
        raise InvalidInput("operational policies use server-prepared immutable snapshots")
    if type(p.get("guard_reference", True)) is not bool:
        raise InvalidInput("guard_reference must be a boolean")
    for field, cap in LIMITS.items():
        if not isinstance(p.get(field), list) or len(p[field]) > cap:
            raise InvalidInput(f"{field} must be an array of at most {cap} records")
        if any(not isinstance(row, dict) or not isinstance(row.get("id"), str) for row in p[field]):
            raise InvalidInput(f"{field} requires string identifiers")
    if any(type(row.get("compatible", True)) is not bool
           or any(not isinstance(row.get(name), str) for name in ("origin", "target"))
           or row.get("vehicle") is not None and not isinstance(row["vehicle"], str)
           or not isinstance(row.get("mode", "river"), str)
           or row.get("mode", "river") not in IMPORT_MODES
           for row in p["legs"]):
        raise InvalidInput("invalid vehicle, mode, compatibility or leg endpoints")
    if any(not isinstance(row.get("signal"), str) or type(row.get("probability")) not in (int,float)
           for row in p["scenarios"]):
        raise InvalidInput("scenarios require a string signal and numeric probability")
    if p.get("provenance", "SYNTHETIC") != "SYNTHETIC":
        raise InvalidInput("prototype import requires SYNTHETIC provenance")
    try:
        problem = decode(raw)
        canonical = json.loads(encode(problem))
    except (ValueError, OverflowError, TypeError, RecursionError) as exc:
        raise InvalidInput("snapshot failed mathematical validation") from exc
    forecast = store.put_forecast({"schema": "zavoz.navigation-forecast.v1", "status": "unavailable",
                                   "as_of_tick": problem.as_of, "authorizes_navigation": False})
    context = {"provenance": "SYNTHETIC", "forecast_id": forecast, "map": None,
               "preflight": preflight(problem),
               "forecast_binding": "no station mapping or dated publication context supplied",
               "recommendations_operationally_authorized": False}
    return store.put_snapshot("imported", canonical, context, snapshot_records(problem), actor=actor)
