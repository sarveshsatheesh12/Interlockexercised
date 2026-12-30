"""FastAPI app. One endpoint, one page.

Both schedules are computed on load and sent together, so flipping the rule in
the browser is instant and the two can be compared without a round trip. At 22
orders that costs nothing; at 500 it would become a query parameter.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse

from app.data import load
from app.deadlines import WEEK_END, WEEK_START, compute
from app.schedule import (SHIFT_END, SHIFT_END_OVERTIME, SHIFT_START, STRATEGIES, build,
                          working_minutes_between)

app = FastAPI(title="Corvane weekly plan")
STATIC = Path(__file__).resolve().parent.parent / "static"

plan_input = load()
deadlines = compute(plan_input)
orders = {o.id: o for o in plan_input.orders}

WEEK_OPEN = datetime.combine(WEEK_START, SHIFT_START)
DAYS = [WEEK_START + timedelta(days=i) for i in range((WEEK_END - WEEK_START).days + 1)]


def offset(t: datetime) -> float:
    """Minutes into the working week, so nights collapse on the chart."""
    return working_minutes_between(WEEK_OPEN, t)


def clean_reason(from_alloy, to_alloy, from_chem, to_chem, minutes: int) -> str:
    """Why this line had to be cleaned, in Tessa's words.

    Two things trigger a cleandown and the booked time is the stricter of the two,
    so a job can be charged 45 minutes for a chemistry change even when the metal
    change on its own would only have cost 15.
    """
    if not minutes:
        return ""
    metal = from_alloy and from_alloy != to_alloy
    chem = from_chem and from_chem != to_chem
    if metal and chem:
        return f"{from_alloy} to {to_alloy}, and {from_chem} to {to_chem}"
    if chem:
        return f"{from_chem} to {to_chem}"
    return f"{from_alloy} to {to_alloy}"


def serialise(strategy: str, crews: int = 2, overtime: bool = False) -> dict:
    plan = build(plan_input, deadlines, strategy, crews=crews, overtime=overtime)
    late = set(plan.late)

    previous_chem: dict[str, str] = {}
    previous_alloy: dict[str, str] = {}
    blocks = []
    for b in sorted([x for x in plan.blocks if x.stage == "coat"], key=lambda x: x.start):
        o = orders[b.order_id]
        blocks.append({
            "from_alloy": previous_alloy.get(b.line),
            "order_id": b.order_id,
            "line": b.line,
            "customer": o.customer,
            "alloy": o.alloy,
            "chemistry": o.chemistry,
            "qty": o.qty,
            "product": o.product_code,
            "priority": o.priority,
            "start": offset(b.start),
            "end": offset(b.end),
            "start_label": b.start.strftime("%a %H:%M"),
            "end_label": b.end.strftime("%a %H:%M"),
            "hours": round(working_minutes_between(b.start, b.end, b.day_end) / 60, 1),
            "chemistry": o.chemistry,
            "from_chemistry": previous_chem.get(b.line),
            "changeover": b.changeover_minutes,
            "clean_reason": clean_reason(previous_alloy.get(b.line), o.alloy,
                                         previous_chem.get(b.line), o.chemistry,
                                         b.changeover_minutes),
            "clean_start": offset(b.clean_start) if b.clean_start else None,
            "crew_wait": b.crew_wait_minutes,
            "late": b.order_id in late,
        })
        previous_alloy[b.line] = o.alloy
        previous_chem[b.line] = o.chemistry

    prep = {b.order_id: b for b in plan.blocks if b.stage == "prep"}
    inspect = {b.order_id: b for b in plan.blocks if b.stage == "inspect"}
    prep_early = set(plan.prep_before_week)
    prep_clash = set(plan.prep_conflicts)

    risks = []
    for o in plan_input.orders:
        d = deadlines[o.id]
        flags = []
        if o.id in prep_early:
            flags.append("prep must start Friday")
        if o.id in prep_clash:
            flags.append("no prep line free in hold window")
        if o.id in set(plan.inspect_late):
            flags.append("inspection finishes after the deadline")
        if o.hold_hours is None:
            flags.append("no hold window recorded")
        pb, ib = prep.get(o.id), inspect.get(o.id)
        risks.append({
            "inspect_line": ib.line if ib else None,
            "inspect_start": ib.start.strftime("%a %H:%M") if ib else None,
            "inspect_end": ib.end.strftime("%a %H:%M") if ib else None,
            "dry_hours": o.dry_hours,
            "prep_line": pb.line if pb else None,
            "prep_start": pb.start.strftime("%a %d %b %H:%M") if pb else None,
            "prep_end": pb.end.strftime("%a %H:%M") if pb else None,
            "hold_hours": o.hold_hours,
            "order_id": o.id,
            "customer": o.customer,
            "alloy": o.alloy,
            "qty": o.qty,
            "priority": o.priority,
            "coat_hours": o.hours["coat"],
            "due": o.due,
            "finish_by": d.finish_by.strftime("%a %d %b"),
            "ship_by": d.latest_ship.strftime("%a %d %b"),
            "measured_by": d.measured_by,
            "grace_days": d.grace_days,
            "penalty": d.penalty_pct_per_day,
            "slack_days": d.slack_days,
            "late": o.id in late,
            "flags": flags,
        })
    # Anything that will actually miss sorts first, however much room it had;
    # after that, least room, then biggest penalty.
    risks.sort(key=lambda r: (not r["late"], not r["flags"], r["slack_days"],
                              -r["penalty"], r["order_id"]))
    flags_by_order = {r["order_id"]: r["flags"] for r in risks}
    for b in blocks:
        b["flags"] = flags_by_order.get(b["order_id"], [])

    production_days = len([d for d in DAYS if d != WEEK_END])
    per_booth_capacity = production_days * 14
    booths = {}
    for line in plan_input.lines["coat"]:
        mine = [b for b in plan.blocks if b.stage == "coat" and b.line == line]
        coating = sum(working_minutes_between(b.start, b.end, b.day_end) for b in mine) / 60
        cleaning = sum(b.changeover_minutes for b in mine) / 60
        waiting = sum(b.crew_wait_minutes for b in mine) / 60
        booths[line] = {
            "name": plan_input.line_info.get(line, {}).get("name", line),
            "coating": round(coating, 1),
            "cleaning": round(cleaning, 1),
            "waiting": round(waiting, 1),
            "spare": round(max(per_booth_capacity - coating - cleaning - waiting, 0), 1),
            "capacity": per_booth_capacity,
        }
    raw = {"coating": 0.0, "cleaning": 0.0, "waiting": 0.0}
    for line in plan_input.lines["coat"]:
        mine = [b for b in plan.blocks if b.stage == "coat" and b.line == line]
        raw["coating"] += sum(working_minutes_between(b.start, b.end, b.day_end) for b in mine) / 60
        raw["cleaning"] += sum(b.changeover_minutes for b in mine) / 60
        raw["waiting"] += sum(b.crew_wait_minutes for b in mine) / 60
    totals = {k: round(v, 1) for k, v in raw.items()}
    totals["spare"] = round(
        per_booth_capacity * len(booths) - raw["coating"] - raw["cleaning"] - raw["waiting"], 1
    )
    totals["capacity"] = per_booth_capacity * len(booths)

    return {
        "blocks": blocks,
        "risks": risks,
        "booths": booths,
        "totals": totals,
        "summary": {
            "late": len(plan.late),
            "cleaning_hours": round(plan.changeover_hours, 1),
            "crew_wait_hours": round(plan.crew_wait_hours, 1),
            "overtime_hours": plan.overtime_hours,
            "overtime_by_day": {d.isoformat(): h for d, h in plan.overtime_by_day.items()},
            "makespan_hours": round(plan.makespan_hours, 1),
        },
    }


@app.get("/api/plan")
def api_plan(crews: int = 2, overtime: bool = False) -> JSONResponse:
    shift_end = SHIFT_END
    minutes_per_day = (
        datetime.combine(WEEK_START, shift_end) - datetime.combine(WEEK_START, SHIFT_START)
    ).total_seconds() / 60
    return JSONResponse({
        "week": {
            "days": [
                {
                    "date": d.isoformat(),
                    "label": d.strftime("%a %d %b"),
                    "ship_only": d == WEEK_END,
                }
                for d in DAYS
            ],
            "minutes_per_day": minutes_per_day,
            "shift": [SHIFT_START.strftime("%H:%M"), shift_end.strftime("%H:%M")],
        },
        "lines": plan_input.lines["coat"],
        "capacity_hours": len([d for d in DAYS if d != WEEK_END]) * len(plan_input.lines["coat"]) * 14,
        "demand_hours": round(sum(o.hours["coat"] for o in plan_input.orders), 1),
        "crews": crews,
        "overtime": overtime,
        # What each crew count is worth, so the page can justify its default
        # instead of asking Tessa to pick a number she has no basis to pick.
        # Three is included to show the constraint saturates at two.
        "chemistry_clean_minutes": plan_input.chemistry_clean_minutes,
        "spare_operators": plan_input.spare_operators,
        "crew_comparison": [
            {
                "crews": n,
                "late": len(build(plan_input, deadlines, "deadline", crews=n, overtime=overtime).late),
                "idle_hours": round(
                    build(plan_input, deadlines, "deadline", crews=n, overtime=overtime).crew_wait_hours, 1
                ),
                "late_ids": sorted(
                    build(plan_input, deadlines, "deadline", crews=n, overtime=overtime).late
                ),
            }
            for n in (1, 2, 3)
        ],
        "line_info": plan_input.line_info,
        "capability": {k: sorted(v) for k, v in plan_input.capability.items()},
        "stages": {s: plan_input.lines[s] for s in ("prep", "coat", "inspect")},
        "strategies": {name: serialise(name, crews, overtime) for name in STRATEGIES},
    })


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")
