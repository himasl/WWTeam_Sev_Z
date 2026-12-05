from pathlib import Path

from zavoz.corridor import load
from zavoz.pilot import build_problem
from zavoz.simulation import evaluate
from zavoz.optimization import solve

DATA = Path(__file__).resolve().parents[1] / "data" / "yana"


def test_geography_and_operational_provenance_remain_distinct():
    dataset = load(DATA)
    assert len(dataset.nodes) == 3
    assert {n.id for n in dataset.nodes.values()} == {"nizhneyansk", "severny", "ust-kuiga"}
    assert all(s.evidence.status == "SYNTHETIC" for s in dataset.slots)


def test_closed_demo_generates_and_checks_onward_routes():
    p, metadata = build_problem(load(DATA), "early")
    assert p.lots[0].performed
    assert all(leg.id not in p.lots[0].performed for leg in p.legs)
    assert any(r.approval == "requires_consent" for r in p.routes)
    result = solve(p)
    assert result.plan is not None
    assert evaluate(p, result.plan).shortage == result.evaluation.shortage
    assert metadata["recommendations_operationally_authorized"] is False

from dataclasses import replace
import json
import shutil

import pytest
from hypothesis import given, settings, strategies as st

from research.yana_alignment import clip
from zavoz.corridor import calendar_tick, timestamp
from zavoz.domain import InvalidInput, Lot, tick
from zavoz.pilot import bounded_comparison, run
from zavoz.routing import generate


def copy_data(tmp_path):
    return Path(shutil.copytree(DATA, tmp_path/"snapshot"))


@pytest.mark.parametrize("filename,mutation", [
    ("map.geojson", "latitude"),
    ("map.geojson", "duplicate"),
    ("map.geojson", "disconnect"),
    ("schedule.json", "units"),
    ("schedule.json", "slot_date"),
    ("schedule.json", "duplicate_slot"),
])
def test_rejects_corrupted_input(tmp_path, filename, mutation):
    root = copy_data(tmp_path)
    file = root/filename
    obj = json.loads(file.read_bytes())
    if mutation == "latitude":
        obj["features"][0]["geometry"]["coordinates"][1] = 91
    elif mutation == "duplicate":
        obj["features"].append(obj["features"][0])
    elif mutation == "disconnect":
        obj["features"].pop()
    elif mutation == "units":
        obj["units"] = "kg,JPY,mm,km,event_tick"
    elif mutation == "slot_date":
        obj["slots"][0]["depart"] = "2027-07-19T11:00:00+10:00"
    else:
        obj["slots"].append(obj["slots"][0])
    file.write_text(json.dumps(obj))
    with pytest.raises(InvalidInput):
        load(root)


def test_canonical_local_clock_and_reproducible_data(tmp_path):
    one = load(DATA)
    two = load(copy_data(tmp_path))
    assert one.digest == two.digest
    assert calendar_tick(one.anchor, "2027-07-12T14:00:00+00:00") == 3
    with pytest.raises(InvalidInput, match="UTC offset"):
        timestamp("2027-07-12T00:00:00")
    assert clip(json.loads((DATA/"map.geojson").read_bytes()),
                (DATA/"raw/yana-waterwaymap.geojson").read_bytes()) == one.map


def test_missing_stale_and_future_evidence(tmp_path):
    root = copy_data(tmp_path)
    with pytest.raises(InvalidInput, match="stale or future"):
        build_problem(load(root), "stale")
    sc = root/"scenarios.json"
    document = json.loads(sc.read_bytes())
    document["cases"][0]["branches"][0]["probability_provenance"]["observed"] = "2028-01-01"
    sc.write_text(json.dumps(document))
    with pytest.raises(InvalidInput, match="unavailable"):
        build_problem(load(root), "normal")
    (root/"stocks.csv").unlink()
    with pytest.raises(InvalidInput, match="stocks.csv"):
        load(root)


@settings(max_examples=15, derandomize=True, deadline=None)
@given(st.integers(0, 12))
def test_no_path_can_skip_transfer_dwell(minimum):
    d = load(DATA)
    d = replace(d, nodes=d.nodes | {"severny": replace(d.nodes["severny"],
                                                       transfer_ticks=minimum)})
    lot = Lot("test", "nizhneyansk", 20, tick(3))
    paths = generate(d, (lot,), {"ust-kuiga"}, as_of=3)
    legs = {l.id: l for l in paths.legs}
    for route in paths.routes:
        assert len(route.legs) == 2
        first, last = [legs[k] for k in route.legs]
        assert first.origin == lot.node
        assert first.target == last.origin
        assert last.depart-first.arrive >= minimum
        assert route.book <= first.depart


def test_season_incompatibility_and_approval_are_excluded():
    d = load(DATA)
    d = replace(d, slots=tuple(
        replace(s, in_season=False) if s.id == "late-upper" else
        replace(s, draft_cm=999) if s.id == "early-upper" else
        replace(s, approval="forbidden") if s.id == "regular-upper" else s
        for s in d.slots))
    paths = generate(d, (Lot("cargo", "nizhneyansk", 20, tick(3)),),
                     {"ust-kuiga"}, as_of=3)
    assert not paths.routes
    assert paths.excluded["late-upper"] == "outside_season"
    assert paths.excluded["early-upper"] == "cargo_or_draft_incompatible"
    assert paths.excluded["regular-upper"] == "permission_forbidden"
    assert paths.excluded["unconfirmed-upper"] == "availability_unconfirmed"


@pytest.mark.parametrize("case,shortage", [
    ("normal", 0), ("early", 0), ("late", 6), ("limited_reserve", 4),
    ("no_reserve", 14), ("forecast_error", 8), ("probabilistic", 3),
])
def test_uses_current_model_to_compute_each_scenario(case, shortage):
    result = run(DATA, case)
    assert result["solution"]["evaluation"]["shortage"] == pytest.approx(shortage)
    assert result["validation"] == "passed"
    assert result["corridor"]["recommendations_operationally_authorized"] is False
    if case == "early":
        assert result["decision_window"]["latest_calendar"] == "2027-07-14T00:00:00+10:00"


def test_policy_budget_and_hybrid_validation():
    p, _ = build_problem(load(DATA), "early")
    results = bounded_comparison(p, .03)
    assert set(results) == {"strong", "milp", "hybrid"}
    assert all(r["budget_s"] == .03 for r in results.values())
    assert results["strong"]["score"] is not None
    assert results["milp"]["score"] is not None


def test_speed_and_late_season_scenario_are_checked(tmp_path):
    root = copy_data(tmp_path)
    schedule = root/"schedule.json"
    document = json.loads(schedule.read_bytes())
    upper = next(x for x in document["slots"] if x["id"] == "early-upper")
    original = upper["depart"]
    upper["depart"] = original.replace("12:00:00", "23:59:00")
    schedule.write_text(json.dumps(document))
    with pytest.raises(InvalidInput, match="impossible elapsed"):
        load(root)
    upper["depart"] = original
    upper["season_end"] = upper["arrive"][:10]
    schedule.write_text(json.dumps(document))
    rules = root/"scenarios.json"
    config = json.loads(rules.read_bytes())
    target = next(x for x in config["cases"] if x["id"] == "early")
    target["branches"][0]["conditions"]["early-upper"] = {"delay": 3}
    rules.write_text(json.dumps(config))
    p, _ = build_problem(load(root), "early")
    assert p.active[0].conditions["early-upper"].status == "closed"
    assert all(not q or "early-upper" not in name
               for name, q in solve(p).plan["closed"].items())


def test_no_future_slots_or_handoffs(tmp_path):
    root = copy_data(tmp_path)
    file = root/"schedule.json"
    x = json.loads(file.read_bytes())
    next(row for row in x["slots"] if row["id"] == "early-upper")["published_at"] = (
        "2028-01-01T00:00:00+10:00")
    file.write_text(json.dumps(x))
    p, meta = build_problem(load(root),"early")
    assert meta["excluded_slots"]["early-upper"] == "source_unavailable_at_cut"
    assert all("early-upper" not in x.legs for x in p.routes)
    x["lot"]["published_at"] = "2028-01-01T00:00:00+10:00"
    file.write_text(json.dumps(x))
    with pytest.raises(InvalidInput, match="handoff information"):
        build_problem(load(root),"early")


def test_demo_offline_and_every_change_explained(monkeypatch):
    import socket

    def unexpected(*args, **kwargs):
        raise AssertionError("offline demo tried to use the network")

    monkeypatch.setattr(socket, "getaddrinfo", unexpected)
    monkeypatch.setattr(socket, "create_connection", unexpected)
    monkeypatch.setattr(socket.socket, "connect", unexpected)
    r = run(DATA, "early")
    assert r["decision_window"]["conditional_on_approved_slots"]
    assert r["decision_window"]["operationally_authorized"] is False
    assert all(c["explanation"]["type"] for c in r["changes"])


def test_historical_replay_uses_only_publications_available_on_each_cut():
    from research.yana_retro2026 import make_report
    r = make_report(DATA)
    assert r["public_facts"]["public_hydrological_forecast"]["calendar_days_before_restriction"] == 4
    first = r["modelled_replay"]["after_public_forecast"]
    late = r["modelled_replay"]["after_published_restriction"]
    assert first["as_of"].startswith("2026-09-22")
    assert late["as_of"].startswith("2026-09-26")
    assert list(late["modelled_plan"].values())[0]["demo-diesel:regular-lower"] == 18
    assert first["counterfactual"]["shortage"] < late["counterfactual"]["shortage"]
    assert r["forecast_risk_calibration"]["status"] == "insufficient_labels"
