"""Conditional consequences and warning thresholds for paired outcomes."""

from math import fsum, isfinite
from .domain import InvalidInput


def conditional_outcomes(problem, branches):
    """The simulator supplied complete daily receipts and shortages for every branch."""
    if set(branches) != {item.id for item in problem.active}:
        raise InvalidInput("risk requires independently simulated outcomes for every active branch")
    sites = {}
    for site in problem.sites:
        rows = [branches[scenario.id]["sites"][site.id] for scenario in problem.active]
        weights = [scenario.probability for scenario in problem.active]
        due = site.due_day or problem.days
        shortage = [sum(row["missed"]) for row in rows]
        unmet_deadline = [row["on_time"] < site.commitment for row in rows] if site.commitment > 0 else None
        arrivals = {}
        for scenario, row in zip(problem.active, rows):
            days = [day for day, delivered in enumerate(row["arrivals"]) if delivered > 0]
            arrivals[scenario.id] = {"first_day": min(days, default=None), "last_day": max(days, default=None)}
        sites[site.id] = {
            "deadline_day": due, "committed_target_t": site.commitment,
            "delivery_deadline": {"status": "conditional_given_joint_weights" if unmet_deadline is not None
                                  else "not_applicable_no_target",
                                  "probability": fsum(w for w, missed in zip(weights, unmet_deadline)
                                                      if missed) if unmet_deadline is not None else None},
            "inventory_shortage": {"probability": fsum(w for w, missed in zip(weights, shortage) if missed),
                                   "range_t": [min(shortage), max(shortage)]},
            "delivery_eta": {"status": "conditional_simulated_day_bounds", "by_scenario": arrivals,
                             "has_no_delivery_branch": any(row["first_day"] is None for row in arrivals.values())},
        }
    return {"status": "conditional_given_joint_weights", "calibrated": False,
            "weights": {scenario.id: scenario.probability for scenario in problem.active},
            "natural_restriction": {"status": "uncalibrated_scenario_inputs", "probability": None},
            "recipients": sites, "authorizes_navigation": False}


def warning_economics(baseline, action, loss_rub_t, stress_weights, *,
                      reserve_available=True, booking_window_open=True):
    """Compare early action within each of two identical outcome worlds."""
    fields = ("cost_rub", "shortage_t")
    if set(baseline) != {"clear", "stress"} or set(action) != set(baseline):
        raise InvalidInput("matching clear and stress outcomes are required")
    inputs = [loss_rub_t, *(row[field] for policy in (baseline, action)
                            for row in policy.values() for field in fields)]
    if not all(type(value) in (float, int) and isfinite(value) and value >= 0 for value in inputs):
        raise InvalidInput("loss and costs must be finite nonnegative quantities")
    if not all(type(value) in (float, int) and isfinite(value) and 0 <= value <= 1
               for value in stress_weights):
        raise InvalidInput("joint stress weights must lie in [0, 1]")
    delta = {world: (action[world]["cost_rub"] - base["cost_rub"]
                    + loss_rub_t * (action[world]["shortage_t"] - base["shortage_t"]))
             for world, base in baseline.items()}
    difference = delta["clear"] - delta["stress"]
    crossing = delta["clear"] / difference if difference else None
    if crossing is not None and not 0 <= crossing <= 1:
        crossing = None
    allowed = reserve_available and booking_window_open
    return {
        "status": ("reserve_unavailable" if not reserve_available else "booking_deadline_passed"
                   if not booking_window_open else "synthetic_sensitivity"),
        "loss_rub_per_shortage_t": loss_rub_t, "delta_clear_rub": delta["clear"],
        "delta_stress_rub": delta["stress"], "indifference_stress_weight":
            crossing if allowed else None, "calibrated": False,
        "sensitivity": [{"stress_weight": p, "delta_rub": (1 - p) * delta["clear"] + p * delta["stress"],
                         "action_allowed": allowed} for p in stress_weights],
    }
