"""Turn an order's `due` date into the date it must actually be finished.

`due` is not a deadline you can schedule against. Three things sit between it
and the floor:

  1. Each customer's contract defines on-time differently. Some are measured on
     the date we ship, some on the date the part is delivered, and each allows a
     different number of grace days.
  2. For the delivered-measured customers, transit has to come off the front.
  3. Carriers collect at 05:00, an hour before the shift starts, and never at
     weekends. So a part shipping Friday has to be finished Thursday, and a
     part that could ship Saturday has to go on Friday instead.

Run this file directly to see what that does to the week.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from app.data import PlanInput

# The week being planned. Friday is a shipping day only: anything produced on
# Friday has no pickup left, because nothing is collected at the weekend.
WEEK_START = date(2027, 1, 11)   # Monday
WEEK_END = date(2027, 1, 15)     # Friday


@dataclass
class Deadline:
    order_id: str
    due: date
    latest_ship: date   # last working day we can hand it to a carrier
    finish_by: date     # last working day production can end
    measured_by: str
    grace_days: int
    transit_days: int
    penalty_pct_per_day: float
    slack_days: int     # production days from Monday up to and including finish_by

    @property
    def exposure(self) -> float:
        """Rough cost of missing this one: tighter and dearer sorts first."""
        return self.penalty_pct_per_day / max(self.slack_days, 1)


def previous_workday(d: date) -> date:
    d -= timedelta(days=1)
    while d.weekday() > 4:
        d -= timedelta(days=1)
    return d


def last_workday_on_or_before(d: date) -> date:
    while d.weekday() > 4:
        d -= timedelta(days=1)
    return d


def compute(plan: PlanInput) -> dict[str, Deadline]:
    out: dict[str, Deadline] = {}

    for order in plan.orders:
        due = date.fromisoformat(order.due)
        contract = plan.contracts.get(order.customer)

        if contract is None:
            # No contract on file: assume the due date is a hard ship date.
            measured_by, grace, penalty = "shipped", 0, 0.0
        else:
            measured_by = contract.measured_by
            grace = contract.grace_days
            penalty = contract.penalty_pct_per_day

        transit = plan.transit_days.get(order.customer, 0) if measured_by == "delivered" else 0

        latest = due + timedelta(days=grace) - timedelta(days=transit)
        latest_ship = last_workday_on_or_before(min(latest, WEEK_END))
        finish_by = previous_workday(latest_ship)

        slack = sum(
            1
            for i in range((finish_by - WEEK_START).days + 1)
            if (WEEK_START + timedelta(days=i)).weekday() <= 4
        )

        out[order.id] = Deadline(
            order_id=order.id,
            due=due,
            latest_ship=latest_ship,
            finish_by=finish_by,
            measured_by=measured_by,
            grace_days=grace,
            transit_days=transit,
            penalty_pct_per_day=penalty,
            slack_days=slack,
        )

    return out


if __name__ == "__main__":
    from collections import Counter, defaultdict

    from app.data import load

    plan = load()
    deadlines = compute(plan)
    orders = {o.id: o for o in plan.orders}

    print("ORDER  CUSTOMER             DUE     SHIP BY  FINISH BY  MEASURED   GRACE  COAT")
    for d in sorted(deadlines.values(), key=lambda x: (x.finish_by, x.order_id)):
        o = orders[d.order_id]
        print(
            f"{d.order_id:<6} {o.customer[:20]:<20} {d.due.strftime('%d %b')}  "
            f"{d.latest_ship.strftime('%a %d')}   {d.finish_by.strftime('%a %d')}     "
            f"{d.measured_by:<9} {d.grace_days:^5}  {o.hours['coat']:>4.1f}h"
        )

    print("\nPRODUCTION LOAD BY DEADLINE")
    load_by_day: dict[date, float] = defaultdict(float)
    count = Counter()
    for d in deadlines.values():
        load_by_day[d.finish_by] += orders[d.order_id].hours["coat"]
        count[d.finish_by] += 1
    cumulative = 0.0
    for day in sorted(load_by_day):
        cumulative += load_by_day[day]
        days_open = sum(
            1 for i in range((day - WEEK_START).days + 1)
            if (WEEK_START + timedelta(days=i)).weekday() <= 4
        )
        capacity = days_open * 3 * 14  # 3 coat lines, 06:00-20:00
        print(
            f"  finish by {day.strftime('%a %d %b')}: {count[day]:>2} orders, "
            f"{load_by_day[day]:>5.1f}h | cumulative {cumulative:>5.1f}h "
            f"of {capacity:>5.1f}h available"
        )

    print("\nWHO IS ACTUALLY TIGHT (least slack first)")
    for d in sorted(deadlines.values(), key=lambda x: (x.slack_days, -x.penalty_pct_per_day))[:8]:
        o = orders[d.order_id]
        print(
            f"  {o.customer[:20]:<20} order {d.order_id}  "
            f"{d.slack_days} production days  penalty {d.penalty_pct_per_day:.1f}%/day"
        )
