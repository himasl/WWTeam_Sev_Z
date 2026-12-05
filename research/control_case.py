"""Reproduce the two-settlement synthetic control with Python's standard library."""

from fractions import Fraction


def simulate(early, failed, *, reserve=True, late_day=15, after_demand=True,
             adaptive=False):
    """Return daily records as (received, served, unserved, ending stock)."""
    settlement_rows = []
    for initial, commitment, advance in zip((60, 90), (40, 10), early):
        stock = initial
        remainder = commitment - advance
        if failed and adaptive:
            future_demand = 5 * (20 - late_day + int(not after_demand))
            stock_at_arrival = max(0, initial + advance - (100 - future_demand))
            remainder = min(remainder, max(0, future_demand - stock_at_arrival))
        rows = []
        for day in range(1, 21):
            before = advance if day == 5 else 0
            after = 0
            if not failed and day == 10:
                before += remainder
            if failed and reserve and day == late_day:
                if after_demand:
                    after = remainder
                else:
                    before += remainder
            served = min(5, stock + before)
            ending = stock + before - served + after
            rows.append((before + after, served, 5 - served, ending))
            assert ending >= 0
            assert initial + sum(row[0] for row in rows) == ending + sum(
                row[1] for row in rows)
            stock = ending
        settlement_rows.append(rows)
    return settlement_rows


def metrics(early, p, *, reserve=True, **policy):
    ok = simulate(early, False, reserve=reserve, **policy)
    fail = simulate(early, True, reserve=reserve, **policy)
    deficits = tuple(sum(row[2] for row in rows) for rows in fail)
    assert all(row[2] == 0 for rows in ok for row in rows)
    normal_cost = 6000 * sum(early) + 4000 * (50 - sum(early))
    reserved_tons = sum(row[0] for rows in fail for row in rows) - sum(early)
    failure_cost = 6000 * sum(early) + 16000 * reserved_tons
    return (max(deficits) if p else 0, p * sum(deficits),
            (1 - p) * normal_cost + p * failure_cost)



def competing_slots():
    """Two deliveries due on days 2 and 3, with shared and A-only slots."""
    allowed = (("A", "B", None), ("A", None))
    due = {"A": 2, "B": 3}
    arrival = (1, 2)
    need = 10

    def unserved(plan):
        return sum(
            need for site, deadline in due.items()
            if not any(target == site and day <= deadline
                       for target, day in zip(plan, arrival))
        )

    # Earliest-stockout first, selecting the earliest available feasible slot.
    greedy = ("A", None)
    all_plans = [(shared, dedicated) for shared in allowed[0]
                 for dedicated in allowed[1]]
    best = min(all_plans, key=unserved)
    assert best == ("B", "A")
    assert (unserved(greedy), unserved(best)) == (10, 0)
    print(f"slot assignment: greedy={greedy}, optimum={best}; unserved 10 vs 0 t")


def main():
    plans = [(a, b) for a in range(21) for b in range(11) if a + b <= 20]
    assert len(plans) == 176
    for p, expected in zip(map(Fraction, ('0', '.1', '.3', '1')),
                           (200_000, 272_000, 348_000, 600_000)):
        baseline = metrics((0, 0), p)
        best = min(metrics(plan, p) for plan in plans)
        winners = [plan for plan in plans if metrics(plan, p) == best]
        assert best == (0, 0, expected)
        assert baseline[1:] == (15 * p, 200_000 + 600_000 * p)
        print(f'p={p}: base={baseline}; best={best}; winners={winners}')
    p = Fraction(3, 10)
    assert metrics((0, 0), p, after_demand=False) == (10, 3, 380_000)
    assert metrics((0, 0), p, adaptive=True) == (15, Fraction(9, 2), 308_000)
    # Strong stock-first rule fills all 20 early tonnes at A in this scenario.
    assert metrics((20, 0), p) == min(metrics(plan, p) for plan in plans)
    competing_slots()
    assert min(metrics(plan, p, reserve=False) for plan in plans) == (20, 9, 204_000)
    assert sum(metrics(plan, Fraction(1, 6)) == (0, 0, 300_000) for plan in plans) == 21
    for label, allocation in [('base', (0, 0)), ('early', (15, 5))]:
        for failed in (False, True):
            rows = simulate(allocation, failed)
            assert all(sum(r[0] for r in site) == volume
                       for site, volume in zip(rows, (40, 10)))
            print(f'{label}, failed={failed}, day, A(received served missed stock), B(...)')
            for day, pair in enumerate(zip(*rows), 1):
                print(day, *pair)


if __name__ == '__main__':
    main()
