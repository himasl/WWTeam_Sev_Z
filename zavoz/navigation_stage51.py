"""Conservative passage checks and bounded comparisons of ice events."""

from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction
from math import floor

from .domain import InvalidInput


@dataclass(frozen=True)
class Window:
    starts: datetime
    ends: datetime

    def __post_init__(self):
        if any(value.utcoffset() is None for value in (self.starts, self.ends)) or self.starts >= self.ends:
            raise InvalidInput("passage intervals require ordered timezone-aware times")

    def covers(self, other):
        return self.starts <= other.starts and other.ends <= self.ends

    def overlaps(self, other):
        return self.starts < other.ends and other.starts < self.ends


@dataclass(frozen=True)
class Direction:
    section: str
    direction: str


@dataclass(frozen=True)
class Notice:
    reach: Direction
    window: Window
    available_at: datetime
    state: str
    source: str
    max_draft_cm: int | None = None

    def __post_init__(self):
        if self.available_at.utcoffset() is None or self.state not in {"open", "restricted", "closed"}:
            raise InvalidInput("invalid date or authority state")
        if not self.source or self.max_draft_cm is not None and (
                type(self.max_draft_cm) is not int or self.max_draft_cm <= 0):
            raise InvalidInput("invalid authority evidence")


@dataclass(frozen=True)
class ChannelDepth:
    reach: Direction
    window: Window
    available_at: datetime
    lower_cm: int
    source: str
    unit: str = "cm"

    def __post_init__(self):
        if (self.available_at.utcoffset() is None or self.unit != "cm" or not self.source
                or type(self.lower_cm) is not int or self.lower_cm <= 0):
            raise InvalidInput("physical depth requires a positive cm lower bound and dated source")


@dataclass(frozen=True)
class VesselProfile:
    vessel: str
    draft_points: tuple
    under_keel_cm: int
    origin: str

    def __post_init__(self):
        if (self.origin not in {"synthetic", "verified_profile"}
                or type(self.under_keel_cm) is not int or self.under_keel_cm <= 0
                or len(self.draft_points) < 2 or self.draft_points[0][0] != 0
                or any(type(q) is not int or type(d) is not int or q < 0 or d <= 0
                       for q, d in self.draft_points)
                or any(q >= nq or d > nd for (q, d), (nq, nd) in zip(self.draft_points, self.draft_points[1:]))):
            raise InvalidInput("invalid vessel profile, cargo capacity, or under-keel allowance")

    def tonnes_at(self, limit_cm):
        if limit_cm < self.draft_points[0][1]:
            return None
        for (q, depth), (next_q, next_depth) in zip(self.draft_points, self.draft_points[1:]):
            if limit_cm < next_depth:
                return floor(q + Fraction((next_q-q) * (limit_cm-depth), next_depth-depth))
        return self.draft_points[-1][0]


def check_passage(*, reach, trip, as_of, vessel, load_t, notices=(), depths=(), forecast_alert=False):
    """Check a complete directed transit under entered evidence, without issuing clearance."""
    if as_of.utcoffset() is None or type(load_t) is not int or load_t < 0:
        raise InvalidInput("invalid decision date or load")
    known = [row for row in notices if row.reach == reach and row.available_at <= as_of
             and row.window.overlaps(trip)]
    closures = [row for row in known if row.state == "closed"]
    restrictions = [row for row in known if row.state == "restricted"]
    covers = [row for row in known if row.window.covers(trip) and row.state in {"open", "restricted"}]
    depths_now = [row for row in depths if row.reach == reach and row.available_at <= as_of
                  and row.window.overlaps(trip)]
    output = {"section": reach.section, "direction": reach.direction, "forecast_alert": forecast_alert,
              "requested_load_t": load_t, "maximum_load_t": None, "authorizes_navigation": False,
              "depth_lower_cm": None, "safe_draft_cm": None,
              "evidence": sorted({row.source for row in [*known, *depths_now]}),
              "profile_origin": vessel.origin if vessel else None}
    if closures:
        return output | {"status": "closed", "reason": "applicable published closure"}
    if not covers or any(row.max_draft_cm is None for row in restrictions):
        return output | {"status": "unknown", "reason": "no complete or quantified authority window"}
    if not any(row.window.covers(trip) for row in depths_now) or vessel is None:
        return output | {"status": "unknown", "reason": "no physical depth bound or vessel profile"}
    lower = min(row.lower_cm for row in depths_now)
    bounds = [row.max_draft_cm for row in known if row.max_draft_cm is not None]
    limit = min([lower - vessel.under_keel_cm, *bounds])
    allowed = vessel.tonnes_at(limit)
    feasible = allowed is not None and load_t <= allowed
    return output | {"depth_lower_cm": lower, "safe_draft_cm": limit, "maximum_load_t": allowed,
                     "status": "scenario_available" if feasible else "restricted",
                     "reason": ("within entered bounds" if feasible else "draft or capacity exceeds bounds")}


def ice_error_bounds(point, first_with_event=None, last_without_event=None):
    """A marker with a known upper date and an optional strictly earlier lower date."""
    if first_with_event is None or last_without_event is None:
        return None
    earliest = last_without_event.toordinal() + 1
    latest = first_with_event.toordinal()
    if earliest > latest:
        raise InvalidInput("inconsistent ice observation interval")
    target = point.toordinal()
    low, high = target - latest, target - earliest
    return {"earliest_possible": date.fromordinal(earliest).isoformat(),
            "latest_possible": first_with_event.isoformat(),
            "signed_error_days": [low, high],
            "absolute_error_days": [0 if low <= 0 <= high else min(abs(low), abs(high)),
                                    max(abs(low), abs(high))]}


def ice_status(evidence, as_of):
    visible = [row for row in evidence if row["available_at"] <= as_of.isoformat()]
    active = [row for row in visible if row["status"] == "published_external_forecast"
              and (row.get("valid_time") or "") >= as_of.isoformat()]
    return {"status": "external_forecast_available" if active else "unverified",
            "model_status": "insufficient_comparable_seasons", "active_external": active,
            "dated_evidence": visible, "authorizes_navigation": False}
