"""Shared synthetic Yana multimodal control; no real slots or vehicle specifications."""
from .criticality import POLICY
from .domain import Leg, Lot, Problem, Route, Scenario, Site
from .navigation_stage51 import VesselProfile
from .stage9_transport import RiverEnvelope, RoadEnvelope

STATION = "yana-ust-kuyga"
SEGMENT = "ust-kuyga-severny"


def schedule(*, winter="confirmed", road="closed", budget=90_000):
    """All schedules, rates, cargo and vehicle envelopes are synthetic."""
    return Problem(
        "yana-stage9-demonstration-v1", 3,
        (Site("receiver", 0, (0, 0, 10), 12, commitment=10, due_day=3),),
        (Lot("fuel", "hub", 10, destination="receiver"),),
        (
            Leg("river", "hub", "receiver", 9, 10, 10, 2000, vehicle="demo-barge", draft_cm=155, allowed_cm=170,
                fixed_cost=4000),
            Leg("transfer", "hub", "yard", 3, 4, 10, 400, resource="pump", mode="transfer", fixed_cost=2000),
            Leg("winter", "yard", "receiver", 5, 7, 10, 4000, vehicle="demo-truck-w", mode="winter-road",
                status=winter, fixed_cost=6000),
            Leg("road", "yard", "receiver", 5, 7, 10, 5500, vehicle="demo-truck-r", mode="road",
                status=road, fixed_cost=6000),
        ),
        (Route("original", "fuel", ("river",), 0),
         Route("winter_transfer", "fuel", ("transfer", "winter"), 0, transfer=1),
         Route("road_transfer", "fuel", ("transfer", "road"), 0, transfer=1)),
        (Scenario("one", 1.0, "known"),), budget=budget, resources={"pump": 8},
        storage={"hub": 10, "yard": 8}, reference={"one": {"original": 10}},
        guard_reference=False, operational_policy=POLICY)


def envelopes():
    return ({"river": RiverEnvelope(SEGMENT, STATION,
                                    VesselProfile("demo-barge", ((0, 100), (10, 155)), 10, "synthetic"),
                                    frozenset({"open_water"}), .25)},
            {"winter": RoadEnvelope(8, 18), "road": RoadEnvelope(8, 20)})


