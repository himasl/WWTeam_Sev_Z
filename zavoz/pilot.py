"""Compile scheduled corridor cases and run the offline Yana demonstration."""

import argparse
from dataclasses import asdict
from datetime import datetime, time, timedelta
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter

from .codec import encode
from .corridor import Dataset, calendar_tick, evidence, load, timestamp
from .domain import Condition, InfeasiblePlan, InvalidInput, Lot, Network, Problem, Scenario, Site, history, indexed, nonnegative, validate
from .heuristics import heuristic
from .optimization import baseline_limits, checked_candidate, solve
from .planning import report
from .routing import generate
from .simulation import evaluate, score

SCHEMA = "zavoz.corridor-report.v1"
MODEL_VERSION = "yana-compiler-2"
TARGETS = {"severny", "ust-kuiga"}


def build_problem(data: Dataset, case_id: str, *, receiver_ids=None):
    """Compile the dated graph and orders, with a compatibility adapter for Yana shocks."""
    targets = TARGETS if receiver_ids is None else frozenset(receiver_ids)
    try:
        cases = {c["id"]: c for c in data.scenarios["cases"]}
        if len(cases) != len(data.scenarios["cases"]) or case_id not in cases:
            raise InvalidInput(f"unknown or duplicate pilot case {case_id!r}")
        case = cases[case_id]
        cut = calendar_tick(data.anchor, case["as_of"])
        reveal = calendar_tick(data.anchor, case["reveal"])
        if cut % 3 or reveal < cut or cut < 3:
            raise InvalidInput("pilot cut must be beginning of a modeled day")
        history = evidence(case["assumptions"], data.sources)
        if history.observed > (data.anchor+timedelta(days=cut//3)).date():
            raise InvalidInput("scenario evidence published after cut")
        rows = data.stocks.get(case_id, ())
        if {r["site"] for r in rows} != targets:
            raise InvalidInput("missing receiving sites in inventory snapshot")
        horizon = data.schedule["days"]
        if horizon < 1:
            raise InvalidInput("empty horizon")
        sites = []
        for row in sorted(rows, key=lambda r: r["site"]):
            if row["at"] != cut:
                raise InvalidInput(f"stale or future inventory snapshot for {row['site']}")
            if evidence(row, data.sources).observed > (data.anchor+timedelta(days=cut//3)).date():
                raise InvalidInput("inventory source evidence not available at cut")
            sites.append(Site(row["site"], row["stock_t"],
                              (row["rate_t_per_day"],)*horizon, row["capacity_t"],
                              observed_at=cut, priority=data.schedule["priority_category"],
                              commitment=row["commitment_t"], due_day=horizon,
                              mandatory=int(row.get("mandatory_t") or 0)))
        raw_lot = data.schedule["lot"]
        if (timestamp(raw_lot["published_at"]) > data.anchor+timedelta(days=cut//3)
            or evidence(raw_lot["provenance"], data.sources).observed >
                (data.anchor+timedelta(days=cut//3)).date()):
            raise InvalidInput("cargo handoff information was unavailable at cut")
        lot = Lot(raw_lot["id"], raw_lot["node"], raw_lot["tonnes"],
                  max(cut, calendar_tick(data.anchor, raw_lot["ready"])),
                  performed=tuple(raw_lot["completed"]), sunk=raw_lot["sunk_rub"])
        if lot.node not in data.nodes:
            raise InvalidInput("unknown handoff for cargo in transit")
        locks = case.get("locks", {})
        locked_slots = {leg for key in locks for leg in key.partition(":")[2].split("/")}
        paths = generate(data, (lot,), targets, as_of=cut, locked_slots=locked_slots)
        slot_by_id = indexed(data.slots)
        known_slots = slot_by_id.keys()
        usable = indexed(paths.legs)
        stock_by_site = indexed(sites)
        primary = {}
        for r in paths.routes:
            if r.id in paths.primary:
                target = usable[r.legs[-1]].target
                if target not in primary or len(r.legs) < len(primary[target].legs):
                    primary[target] = r
        scenarios, descriptions = [], []
        for raw in case["branches"]:
            src = evidence(raw["probability_provenance"], data.sources)
            if src.observed > (data.anchor+timedelta(days=cut//3)).date():
                raise InvalidInput("probability source was unavailable at cut")
            shocks = raw.get("demand_shocks", {})
            if receiver_ids is None and raw["ust_kuiga_cold_extra_t_per_day"]:
                shocks = {"ust-kuiga": {"start_day": 6,
                                        "extra_t_per_day": raw["ust_kuiga_cold_extra_t_per_day"]}}
            if (not raw["version"] or not isinstance(shocks, dict) or not shocks.keys() <= targets
                    or any(set(shock) != {"start_day", "extra_t_per_day"}
                           or type(shock["start_day"]) is not int or shock["start_day"] < 1
                           or not nonnegative(shock["extra_t_per_day"])
                           for shock in shocks.values())):
                raise InvalidInput("invalid demand shock or scenario version")
            if not raw["conditions"].keys() <= known_slots:
                raise InvalidInput("scenario references a nonexistent slot")
            conditions = {k: Condition(**v) for k, v in raw["conditions"].items()}
            if any(c.status not in {"confirmed", "forecast", "closed", "unknown"}
                   or not nonnegative(c.delay) or c.capacity is not None
                   and not nonnegative(c.capacity) for c in conditions.values()):
                raise InvalidInput("invalid slot condition")
            conditions = {
                k: Condition("closed") if slot_by_id[k].arrive+v.delay > slot_by_id[k].season_end_tick
                else v for k, v in conditions.items()
            }
            adjusted = {
                site: tuple(d + (shock["extra_t_per_day"] if day >= shock["start_day"] else 0)
                            for day, d in enumerate(stock_by_site[site].demand, 1))
                for site, shock in shocks.items()
            }
            scenarios.append(Scenario(raw["id"], raw["probability"], raw["signal"],
                {k: v for k, v in conditions.items() if k in usable}, adjusted))
            descriptions.append(raw | {"information_at": case["reveal"]})
        orders = {route.id: stock_by_site[site].commitment for site, route in primary.items()}
        for key, qty in locks.items():
            orders[key] = qty
        problem = Problem(
            f"{data.schedule['version']}:{case_id}:{data.digest[:12]}",
            horizon, tuple(sites), (lot,), paths.legs, paths.routes, tuple(scenarios),
            reveal=reveal, as_of=cut, budget=data.schedule["horizon_budget_rub"],
            resources=data.schedule["resources_t"],
            storage={n.id: n.storage_t for n in data.nodes.values() if n.storage_t is not None},
            reference={s.id: dict(orders) for s in scenarios}, locks=locks,
        )
        validate(problem)
        evidence(data.schedule["priority_provenance"], data.sources)
        return problem, {
            "case": case_id, "source_digest": data.digest, "as_of": case["as_of"],
            "scenarios": descriptions, "geography": "mixed field-level provenance",
            "stocks_provenance": {r["site"]: {k: r[k] for k in (
                "source", "status", "observed", "timestamp")} for r in rows},
            "slot_provenance": {s.id: asdict(s.evidence) for s in data.slots},
            "lot_provenance": raw_lot["provenance"],
            "priority_provenance": data.schedule["priority_provenance"],
            "excluded_slots": paths.excluded,
            "candidate_count": len(paths.routes), "recommendations_operationally_authorized": False,
            "candidate_catalog": {r.id: asdict(r) for r in paths.routes},
            "commitment_semantics": "commitment_t is a soft target; optional mandatory_t is enforced",
            "leg_to_display_edge": {s.id: s.edge for s in data.slots if s.id in usable},
        }
    except InvalidInput:
        raise
    except (AttributeError, TypeError, KeyError, ValueError) as exc:
        raise InvalidInput(f"invalid pilot case: {exc}") from exc


def event_date(start, event):
    base = start.date()+timedelta(days=event//3)
    phase = (time(0), time(12), time(23, 59))[event % 3]
    return datetime.combine(base, phase, tzinfo=start.tzinfo).isoformat()


def explain_changes(p, result):
    """Hold other orders fixed to explain marginal service, target and cost effects."""
    if result["recommended"] is None:
        return
    network = Network(p)
    base = evaluate(p, result["recommended"])
    scenarios = indexed(p.active)
    for change in result["changes"]:
        route = network.routes[change["route"]]
        observed = scenarios[change["scenario"]]
        journey = network.journey(route, observed)
        change["handles_same_cargo_at"] = [
            network.legs[key].target for key in route.legs[:-1]
        ]
        terminal = network.legs[route.legs[-1]]
        change["nominal_arrival_tick"] = terminal.arrive
        change["modes"] = [network.legs[key].mode for key in route.legs]
        change["vehicle_ids"] = [network.legs[key].vehicle for key in route.legs]
        if journey:
            change["scenario_arrival_tick"] = journey.arrival
        if journey is None and change["before_t"] > change["after_t"]:
            change["explanation"] = {"type": "scenario_route_unavailable"}
            continue
        counter = {key: items.copy() for key, items in result["recommended"].items()}
        for s in p.active:
            if history(p, s, route) == history(p, observed, route):
                counter[s.id][route.id] = change["before_t"]
        try:
            simulated = evaluate(p, counter)
        except InfeasiblePlan as exc:
            change["explanation"] = {"type": "isolated_reversal_infeasible",
                                     "constraint": str(exc)}
            continue
        change["explanation"] = {
            "type": "isolated_reversal_holding_other_orders_fixed",
            "expected_shortage_without_change_t": simulated.shortage,
            "expected_shortage_with_change_t": base.shortage,
            "target_penalty_without_change": simulated.targets,
            "target_penalty_with_change": base.targets,
            "expected_cost_without_change_rub": simulated.cost,
            "expected_cost_with_change_rub": base.cost,
        }


def run(data_dir, case, *, time_limit=2.0):
    begin = perf_counter()
    dataset = load(data_dir)
    parsed = perf_counter()
    problem, context = build_problem(dataset, case)
    compiled = perf_counter()
    result = report(problem, time_limit=time_limit)
    explain_changes(problem, result)
    window = result["decision_window"]
    if window and window["latest"] is not None:
        window["latest_calendar"] = event_date(dataset.anchor, window["latest"])
        window["conditional_on_approved_slots"] = True
        window["operationally_authorized"] = False
        window["assumed_consent"] = sorted({
            r["route"] for r in result["changes"] if r["after_t"] > 0
            and r["approval"] == "requires_consent"
        })
    result.update(schema=SCHEMA, corridor=context, map=dataset.map,
                  model_version=MODEL_VERSION)
    result["timing_seconds"] = {
        "load_validate": parsed-begin,
        "generate_normalize": compiled-parsed,
        "all_policies_independent_replay_window_report": perf_counter()-compiled,
        "pipeline_total": perf_counter()-begin,
    }
    return result


def bounded_comparison(p, seconds):
    """Same cooperative wall cutoff per policy, including model build and setup."""
    if not .001 <= seconds <= 30:
        raise InvalidInput("benchmark budget must be between .001 and 30 seconds")
    results = {}
    for kind in ("strong", "milp", "hybrid"):
        start = perf_counter()
        deadline = start+seconds
        status, plan = "heuristic", None
        if kind in {"strong", "hybrid"}:
            cap = start+seconds*.35 if kind == "hybrid" else deadline
            plan = heuristic(p, wall_deadline=cap)
        if kind in {"milp", "hybrid"}:
            answer = solve(p, time_limit=seconds, wall_deadline=deadline, fallback=plan)
            status, plan = answer.status, answer.plan
        value = None
        if plan is not None:
            try:
                value = checked_candidate(p, plan, baseline_limits(p), None)
            except InfeasiblePlan:
                status = "unverified"
        elapsed = perf_counter()-start
        results[kind] = {"status": status, "elapsed_s": elapsed, "budget_s": seconds,
                         "cooperative_overrun_s": max(0, elapsed-seconds),
                         "score": score(value) if value else None,
                         "score_by_deadline": score(value) if value and elapsed <= seconds else None}
    return results


def dumps(payload):
    return json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2,
                      default=lambda x: x.isoformat())


def _write_atomic(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                            delete=False) as f:
        temp = Path(f.name)
        f.write(payload+"\n")
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description="Autonomous pilot on the Yana corridor")
    parser.add_argument("--data", type=Path, default=Path("data/yana"))
    parser.add_argument("--case", default="early")
    parser.add_argument("--snapshot", action="store_true")
    parser.add_argument("--benchmark-seconds", type=float)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--cache", type=Path, help="trusted local result directory")
    opt = parser.parse_args()
    try:
        if opt.benchmark_seconds is not None or opt.snapshot or opt.cache:
            data = load(opt.data)
            problem, _ = build_problem(data, opt.case)
        if opt.benchmark_seconds is not None:
            output = dumps(bounded_comparison(problem, opt.benchmark_seconds))
        elif opt.snapshot:
            output = encode(problem)
        elif opt.cache:
            token = sha256(f"{MODEL_VERSION}:{data.digest}:{opt.case}".encode()).hexdigest()
            path = opt.cache/(token+".json")
            if path.exists():
                stored = json.loads(path.read_text(encoding="utf-8"))
                if (stored.get("model_version") != MODEL_VERSION
                    or stored.get("corridor", {}).get("source_digest") != data.digest
                    or stored["corridor"]["case"] != opt.case):
                    raise InvalidInput("cache key does not match snapshot")
                stored["cache_hit"] = True
                output = dumps(stored)
            else:
                computed = run(opt.data, opt.case)
                if (computed["corridor"]["source_digest"] != data.digest
                    or computed["corridor"]["case"] != opt.case):
                    raise InvalidInput("snapshot changed during cache write")
                output = dumps(computed | {"cache_hit": False})
                _write_atomic(path, output)
        else:
            output = dumps(run(opt.data, opt.case))
        if opt.output:
            _write_atomic(opt.output, output)
        else:
            print(output)
    except (InvalidInput, OSError, json.JSONDecodeError) as exc:
        parser.exit(2, f"Input error: {exc}\n")


if __name__ == "__main__":
    main()
