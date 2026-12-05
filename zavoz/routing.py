"""Enumerate time- and resource-feasible paths in a small scheduled corridor."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta

from .corridor import Dataset
from .domain import InvalidInput, Leg, Lot, Route


@dataclass(frozen=True)
class Paths:
    legs: tuple[Leg, ...]
    routes: tuple[Route, ...]
    primary: tuple[str, ...]
    excluded: dict[str, str]


def generate(data: Dataset, lots: tuple[Lot, ...], targets, *, as_of: int,
             max_paths: int = 2000, locked_slots=()) -> Paths:
    usable = {}
    excluded = {}
    outgoing = defaultdict(list)
    for slot in data.slots:
        edge = data.edges[slot.edge]
        reason = None
        if (slot.published_at > data.anchor+timedelta(days=as_of//3)
            or slot.evidence.observed > (data.anchor+timedelta(days=as_of//3)).date()):
            reason = "source_unavailable_at_cut"
        elif (slot.book < as_of and slot.id not in locked_slots) or slot.depart < as_of:
            reason = "booking_closed"
        elif edge.physical == "unknown" or slot.status != "confirmed":
            reason = "availability_unconfirmed"
        elif slot.approval == "forbidden":
            reason = "permission_forbidden"
        elif not slot.in_season:
            reason = "outside_season"
        elif data.schedule["cargo"] not in slot.cargo or slot.draft_cm > slot.limit_cm:
            reason = "cargo_or_draft_incompatible"
        elif slot.capacity == 0:
            reason = "zero_capacity"
        if reason:
            excluded[slot.id] = reason
            continue
        usable[slot.id] = slot
        outgoing[edge.origin].append(slot)

    routes, primary = [], []
    for lot in lots:
        stack = [(lot.node, lot.release, (lot.node,), (), 0)]
        while stack:
            node, ready, visited, path, transfer = stack.pop()
            if (path and node in targets and lot.destination in (None, node)):
                name = lot.id+":"+"/".join(s.id for s in path)
                approval = ("requires_consent" if any(
                    s.approval == "requires_consent" for s in path) else "internal")
                routes.append(Route(name, lot.id, tuple(s.id for s in path),
                                    min(s.book for s in path), approval, transfer))
                if len(routes) > max_paths:
                    raise InvalidInput("route generation limit exceeded; narrow the corridor")
                if all(s.primary for s in path):
                    primary.append(name)
            for slot in reversed(outgoing[node]):
                edge = data.edges[slot.edge]
                if (slot.id in lot.performed or edge.target in visited
                    or slot.depart < ready or slot.arrive > data.schedule["days"]*3+2):
                    continue
                minimum = data.nodes[node].transfer_ticks
                if path and minimum is None:
                    continue
                new_transfer = max(transfer, minimum or 0) if path else 0
                if path and (slot.depart < ready+new_transfer or any(
                        b.depart < a.arrive+new_transfer for a, b in zip(path, path[1:]))):
                    continue
                stack.append((edge.target, slot.arrive, visited+(edge.target,),
                              path+(slot,), new_transfer))
    relevant = {key for route in routes for key in route.legs}
    legs = []
    for key in sorted(relevant):
        slot = usable[key]
        edge = data.edges[slot.edge]
        legs.append(Leg(slot.id, edge.origin, edge.target, slot.depart, slot.arrive,
                        slot.capacity, slot.unit_cost, resource=slot.resources,
                        vehicle=slot.vehicle, mode=edge.mode, status=slot.status,
                        draft_cm=slot.draft_cm, allowed_cm=slot.limit_cm))
    return Paths(tuple(legs), tuple(routes), tuple(primary), excluded)
