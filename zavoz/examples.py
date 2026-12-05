"""Named synthetic scenarios, none of which represent operator records."""

from .domain import Condition, Leg, Lot, Problem, Route, Scenario, Site, tick


def control(probability=0.3, early_capacity=20, reserve=True, mandatory=True):
    sites = tuple(
        Site(name, stock, (5,) * 20, 100, commitment=target if mandatory else 0,
             mandatory=target if mandatory else 0)
        for name, stock, target in (("A", 60, 40), ("B", 90, 10))
    )
    lots, legs, routes = [], [], []
    regular, emergency = {}, {}
    for site, amount in zip(sites, (40, 10)):
        lots.append(Lot(site.id, "source", amount, destination=site.id))
        for prefix, book_day, arrival, cost, resource in (
            ("early", 0, tick(5), 6000, "advance"),
            ("normal", 6, tick(10), 4000, None),
            ("reserve", 6, tick(15, after=True), 16000, None),
        ):
            key = f"{prefix}-{site.id}"
            book = tick(book_day)
            legs.append(Leg(key, "source", site.id, book, arrival, amount, cost,
                            resource=resource, mode="reserve" if prefix == "reserve" else "river"))
            routes.append(Route(key, site.id, (key,), book))
        regular[f"normal-{site.id}"] = amount
        emergency[f"reserve-{site.id}"] = amount
    normal_closed = {key: Condition("closed") for key in regular}
    reserve_closed = {key: Condition("closed") for key in emergency}
    return Problem(
        "control-v2", 20, sites, tuple(lots), tuple(legs), tuple(routes),
        (Scenario("normal", 1-probability, "normal", reserve_closed),
         Scenario("failed", probability, "failed",
                  normal_closed if reserve else normal_closed | reserve_closed)),
        reveal=tick(6), resources={"advance": early_capacity},
        reference={"normal": regular, "failed": emergency if reserve else {}},
    )


def onward(signal_day=1, reserve=True, probability=0.4):
    legs = (
        Leg("river", "Hub", "A", tick(4)+1, tick(5), 10, 3000, mode="river"),
        Leg("transfer", "Hub", "Yard", tick(3), tick(3)+1, 10, 750, mode="transfer"),
        Leg("road", "Yard", "A", tick(3)+2, tick(4), 10, 4500, mode="road"),
    )
    routes = (
        Route("river", "cargo", ("river",), tick(4)),
        Route("reserve", "cargo", ("transfer", "road"), tick(2),
              approval="requires_consent", transfer=1),
    )
    closed = {"river": Condition("closed")}
    if not reserve:
        closed["road"] = Condition("closed")
    return Problem(
        "onward-v2", 8, (Site("A", 10, (2,)*8, 30, commitment=10),),
        (Lot("cargo", "Hub", 10, tick(3), performed=("upstream",), sunk=15000),),
        legs, routes, (Scenario("normal", 1-probability, "normal"),
                       Scenario("closed", probability, "closed", closed)),
        reveal=tick(signal_day), storage={"Yard": 10},
        reference={"normal": {"river": 10}, "closed": {}},
    )
