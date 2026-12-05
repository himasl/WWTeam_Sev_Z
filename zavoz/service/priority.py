"""Register immutable Stage 7 cases on an explicitly authorized request."""

import json

from ..codec import decode, encode
from ..stage7_cases import PREFIX, build_priority_case, dated_assessment, fixture
from .store import Missing
from .work import preflight, snapshot_records

BASE_SCOPE = "early"
UNCHANGED_FACTS = ("nodes","segments","slots","ice","hydrology","sources","warehouses","settlements")


def inventory(profile):
    spec = fixture(profile.organization_id, profile.corridor_id)
    return {
        "schema":"zavoz.priority-case-grid.v1", "policy":"criticality_v1", "base_case":BASE_SCOPE,
        "budgets_rub":spec["budget_rub"] if spec else [],
        "demo_budget_rub":spec["recommended_demo_budget_rub"] if spec else None,
        "provenance":"SYNTHETIC", "operationally_authorized":False,
    }


def prepare(store, profile, budget, actor):
    spec = fixture(profile.organization_id, profile.corridor_id)
    if spec is None:
        raise Missing("prepared priority scenario unavailable for this profile")
    base_id = store.snapshot_head(BASE_SCOPE)
    base = store.snapshot(base_id)
    problem = build_priority_case(decode(base["payload"]), spec, budget)
    receivers = dated_assessment(problem, base["context"].get("as_of"))
    stocks_provenance = dict(base["context"].get("stocks_provenance", {}))
    for site in problem.sites:
        if site.id == spec["critical_receiver"]:
            stocks_provenance[site.id] = {
                "status":"SYNTHETIC", "source":"stage7_criticality_fixture",
                "timestamp":base["context"].get("as_of"),
            }
    key = PREFIX+str(budget)
    context = base["context"] | {
        "case":key, "base_snapshot_id":base_id,
        "preflight":preflight(problem), "priority":receivers,
        "stocks_provenance":stocks_provenance,
        "lot_provenance":{"status":"SYNTHETIC","source":"stage7_criticality_fixture"},
        "commitment_semantics":"Original targets remain soft; shared diesel lot reduced by a synthetic assumption.",
    }
    inherited = [(kind, row["id"], row["data"]) for kind in UNCHANGED_FACTS
                 for row in store.facts(base_id,kind)]
    synthetic_source = ("sources","stage7_criticality_fixture",{
        "title":"Stage 7 prepared priority and budget fixture", "status":"SYNTHETIC",
        "scope":"residual stock/cargo and remaining monetary limit", "as_of":receivers["as_of"],
    })
    facts = sorted([*inherited, synthetic_source, *snapshot_records(problem)], key=lambda row:row[:2])
    snapshot_id = store.put_snapshot(key, json.loads(encode(problem)), context, facts,
                                     actor=actor, activate=True)
    return {"snapshot_id":snapshot_id,"case":key,"priority":receivers}
