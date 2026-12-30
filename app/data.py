"""Read corvane.db into a plan input.

Six tables matter: orders, products, lines, runs, cleandowns, downtime.
Everything else in the export is history or noise.

Two things are not in the database and have to be derived here:
  - which line can run which alloy (lines has no capability column)
  - how long a job takes (no routing or standard-time table)
Both come out of the 3,250 historical rows in runs.
"""

from __future__ import annotations

import sqlite3
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime

TS = "%Y-%m-%d %H:%M"

# A line counts as able to run a product format only if it has done so this many
# times. One or two runs is as likely to be a data error as a real capability.
#
# Format, not alloy, is what routes a job. Every booth has run every metal, but
# B3 "Bond Cell" has only ever run bonded parts and B2 is the only line that has
# run dry film. lines.csv has no capability column; this is the only place that
# constraint exists.
CAPABILITY_MIN_RUNS = 5


# Fallback only. The real figure is measured from cleaning_log at load time by
# _chemistry_clean_minutes(); this is what to use if that table is ever empty.
CHEMISTRY_CLEAN_FALLBACK = 45


@dataclass
class Order:
    id: str
    customer: str
    product_code: str
    alloy: str
    chemistry: str
    format: str
    qty: float
    priority: str
    due: str
    hold_hours: float | None  # None = not recorded
    dry_hours: float = 0.0    # cure time between coating and inspection
    hours: dict[str, float] = field(default_factory=dict)  # stage -> hours
    material_ready: datetime | None = None   # None means the stock is on site


@dataclass
class Contract:
    customer: str
    measured_by: str  # "shipped" or "delivered"
    grace_days: int
    penalty_pct_per_day: float
    target_pct: float


@dataclass
class PlanInput:
    orders: list[Order]
    lines: dict[str, list[str]]            # stage -> line ids
    capability: dict[str, set[str]]        # line -> product formats it can run
    line_info: dict[str, dict]             # line -> name and stage
    changeover: dict[tuple[str, str], int]  # (from alloy, to alloy) -> minutes
    chemistry_clean_minutes: int           # measured from cleaning_log, not assumed
    spare_operators: dict[str, int]        # planning-week date -> operators above baseline
    contracts: dict[str, Contract]
    transit_days: dict[str, int]           # customer -> median pickup to delivery
    downtime: list[tuple[str, datetime, datetime]]


def _rows(con: sqlite3.Connection, table: str) -> list[dict]:
    con.row_factory = sqlite3.Row
    return [dict(r) for r in con.execute(f"select * from {table}")]


def _minutes(start: str, finish: str) -> float | None:
    try:
        return (datetime.strptime(finish, TS) - datetime.strptime(start, TS)).total_seconds() / 60
    except (TypeError, ValueError):
        return None


def _material_ready(con: sqlite3.Connection) -> dict[str, datetime]:
    """When each raw-stock item is actually on the floor.

    `stock.status` is "on site", "low" or "due in". Anything not on site has an
    `arrives` timestamp, and until it lands the parts do not exist, so no stage
    of that order can run. "low" is treated as available: it means a thin bin,
    not an empty one, and nothing in the data says how thin.
    """
    out: dict[str, datetime] = {}
    for r in _rows(con, "stock"):
        if r.get("status") != "due in" or not r.get("arrives"):
            continue
        try:
            out[r["stock"]] = datetime.strptime(str(r["arrives"]), "%Y-%m-%d %H:%M")
        except ValueError:
            continue
    return out


def _chemistry_clean_minutes(con: sqlite3.Connection) -> int:
    """How long a cleandown takes when the metal does not change.

    `cleandowns` is a metal-to-metal matrix and has no row for chemistry, but
    Dana cleans between chromate and chrome-free too. Cleandowns logged with
    identical from_metal and to_metal can only be that second kind, so their
    booked time is the chemistry clean. Measured rather than assumed, so the
    number follows the data if the shop's figure is different.
    """
    rows = [
        r["book_minutes"]
        for r in _rows(con, "cleaning_log")
        if r["from_metal"] == r["to_metal"] and r["book_minutes"] is not None
    ]
    if not rows:
        return CHEMISTRY_CLEAN_FALLBACK
    rows.sort()
    return int(statistics.median(rows))


def _staffing(con: sqlite3.Connection, start: date, end: date) -> dict:
    """Spare operators per day in the week being planned, from crew_plan.

    There is no cleaning department in `employees`, so a cleaning crew is
    operators stepped off a line. Anyone rostered above a line's usual
    complement is therefore someone who could be cleaning instead of producing.
    The baseline is each line's own median staffing across the whole roster, so
    it adapts rather than assuming every line normally runs two people.
    """
    rows = [r for r in _rows(con, "crew_plan") if r.get("people") is not None]
    if not rows:
        return {}
    baseline: dict[str, float] = {}
    by_line: dict[str, list[int]] = defaultdict(list)
    for r in rows:
        by_line[r["line"]].append(r["people"])
    for line, people in by_line.items():
        baseline[line] = statistics.median(people)

    spare: dict[str, int] = {}
    for r in rows:
        day = str(r["date"])
        if not (start.isoformat() <= day <= end.isoformat()):
            continue
        extra = r["people"] - baseline.get(r["line"], 2)
        if extra > 0:
            spare[day] = spare.get(day, 0) + int(extra)
    return dict(sorted(spare.items()))


def load(db_path: str = "data/corvane.db") -> PlanInput:
    con = sqlite3.connect(db_path)

    products = {p["product_code"]: p for p in _rows(con, "products")}
    all_orders = {str(o["order_id"]): o for o in _rows(con, "orders")}
    runs = _rows(con, "runs")

    # --- rates and capability, both inferred from run history -------------
    # Rate is minutes per unit, taken as a median: a handful of runs sit far
    # outside the rest and a mean would follow them.
    per_unit: dict[tuple[str, str], list[float]] = defaultdict(list)
    runs_by_line_format: dict[tuple[str, str], int] = defaultdict(int)

    for r in runs:
        order = all_orders.get(str(r["order_id"]))
        if not order or not order["qty"]:
            continue
        product = products.get(order["product_code"])
        if not product:
            continue
        runs_by_line_format[(r["line"], product["format"])] += 1
        mins = _minutes(r["started"], r["finished"])
        if mins and mins > 0:
            per_unit[(r["stage"], order["product_code"])].append(mins / float(order["qty"]))

    rate = {k: statistics.median(v) for k, v in per_unit.items()}

    capability: dict[str, set[str]] = defaultdict(set)
    for (line, fmt), n in runs_by_line_format.items():
        if n >= CAPABILITY_MIN_RUNS:
            capability[line].add(fmt)

    # --- the 22 open orders ----------------------------------------------
    ready = _material_ready(con)
    orders: list[Order] = []
    for o in all_orders.values():
        if o["status"] != "open":
            continue
        p = products[o["product_code"]]
        hold = p["hold_hours"]
        order = Order(
            id=str(o["order_id"]),
            customer=o["customer"],
            product_code=o["product_code"],
            alloy=p["alloy"],
            chemistry=p["chemistry"],
            material_ready=ready.get(p["raw_stock"]),
            format=p["format"],
            qty=float(o["qty"]),
            priority=o["priority"],
            due=o["due"],
            hold_hours=float(hold) if hold not in (None, "") else None,
            dry_hours=float(p["dry_hours"] or 0),
        )
        for stage in ("prep", "coat", "inspect"):
            mins = rate.get((stage, order.product_code))
            order.hours[stage] = round(mins * order.qty / 60, 2) if mins else 0.0
        orders.append(order)
    orders.sort(key=lambda x: int(x.id))

    # --- fixed facts -------------------------------------------------------
    lines: dict[str, list[str]] = defaultdict(list)
    line_info: dict[str, dict] = {}
    for l in _rows(con, "lines"):
        lines[l["stage"]].append(l["line"])
        line_info[l["line"]] = {"name": l["name"], "stage": l["stage"], "installed": l["installed"]}

    changeover = {
        (c["on_the_line"], c["coming_next"]): int(c["minutes"])
        for c in _rows(con, "cleandowns")
    }

    contracts = {
        c["customer"]: Contract(
            customer=c["customer"],
            measured_by=c["on_time_measured_by"],
            grace_days=int(c["days_allowed"]),
            penalty_pct_per_day=float(c["late_penalty_pct_per_day"]),
            target_pct=float(c["on_time_target_pct"]),
        )
        for c in _rows(con, "contracts")
    }

    # Transit only matters for customers measured on delivery, but compute it
    # for everyone so the number is there if a contract changes.
    legs: dict[str, list[int]] = defaultdict(list)
    for s in _rows(con, "shipments"):
        o = all_orders.get(str(s["order_id"]))
        if o and s["picked_up"] and s["delivered"]:
            mins = _minutes(s["picked_up"], s["delivered"])
            if mins is not None:
                legs[o["customer"]].append(round(mins / 1440))
    transit_days = {k: round(statistics.median(v)) for k, v in legs.items()}

    downtime = []
    for d in _rows(con, "downtime"):
        try:
            downtime.append(
                (d["line"], datetime.strptime(d["start"], TS), datetime.strptime(d["end"], TS))
            )
        except (TypeError, ValueError):
            continue

    plan = PlanInput(
        orders=orders,
        lines=dict(lines),
        capability=dict(capability),
        line_info=line_info,
        changeover=changeover,
        chemistry_clean_minutes=_chemistry_clean_minutes(con),
        spare_operators=_staffing(con, date(2027, 1, 11), date(2027, 1, 15)),
        contracts=contracts,
        transit_days=transit_days,
        downtime=downtime,
    )
    con.close()
    return plan


if __name__ == "__main__":
    plan = load()
    print(f"{len(plan.orders)} open orders")
    print(f"coat hours: {sum(o.hours['coat'] for o in plan.orders):.1f}")
    print("\ncoat line capability, by product format (inferred from run history):")
    for line in plan.lines["coat"]:
        print(f"  {line}: {', '.join(sorted(plan.capability.get(line, ())))}")
    from collections import Counter
    print("\nopen orders by format:", dict(Counter(o.format for o in plan.orders)))
    missing = [o.id for o in plan.orders if o.hold_hours is None]
    print(f"\norders with no hold_hours recorded: {len(missing)} -> {', '.join(missing)}")
