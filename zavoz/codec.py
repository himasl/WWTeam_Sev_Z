"""Snapshot codec for the versioned local JSON contract."""

from dataclasses import asdict
import json

from .domain import Condition, InvalidInput, Leg, Lot, Problem, Route, Scenario, Site, validate

SCHEMA = "zavoz.snapshot.v1"


def snapshot_data(problem):
    data = asdict(problem)
    if data["operational_policy"] is None:
        del data["operational_policy"]
    return data


def encode(problem):
    validate(problem)
    return json.dumps({"schema": SCHEMA, "problem": snapshot_data(problem)},
                      ensure_ascii=False, allow_nan=False, sort_keys=True)


def decode(payload):
    try:
        if payload["schema"] != SCHEMA:
            raise InvalidInput("unsupported snapshot schema")
        raw = dict(payload["problem"])
        raw["sites"] = tuple(Site(**(x | {"demand": tuple(x["demand"])}))
                             for x in raw["sites"])
        raw["lots"] = tuple(Lot(**(x | {"performed": tuple(x.get("performed", ())) }))
                            for x in raw["lots"])
        raw["legs"] = tuple(Leg(**x) for x in raw["legs"])
        raw["routes"] = tuple(Route(**(x | {"legs": tuple(x["legs"])}))
                              for x in raw["routes"])
        raw["scenarios"] = tuple(Scenario(**(x | {
            "conditions": {k: Condition(**v) for k, v in x.get("conditions", {}).items()},
            "demand": {k: tuple(v) for k, v in x.get("demand", {}).items()},
        })) for x in raw["scenarios"])
        raw["reconciled"] = tuple(tuple(row) for row in raw.get("reconciled", ()))
        problem = Problem(**raw)
        validate(problem)
    except (TypeError, KeyError, AttributeError) as exc:
        raise InvalidInput(f"malformed snapshot: {exc}") from exc
    return problem
