"""Invariant checks on the schedule.

These are not unit tests of functions, they are assertions about the plan the
scheduler produces. Each one is a thing that would be a real failure on the
floor if it were violated. Run across both sequencing rules and both crew
assumptions.

    PYTHONPATH=. python3 -m app.verify
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from app.data import CHEMISTRY_CLEAN_MINUTES, load
from app.deadlines import WEEK_START, compute
from app.schedule import (SHIFT_END, SHIFT_END_OVERTIME, SHIFT_START, STRATEGIES, build,
                          working_minutes_between)

FAILURES: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"    ok    {label}")
    else:
        print(f"    FAIL  {label}  {detail}")
        FAILURES.append(f"{label} {detail}")


def overlaps(a_start, a_end, b_start, b_end) -> bool:
    return a_start < b_end and b_start < a_end


def run(plan_input, deadlines, strategy: str, crews: int, overtime: bool = False) -> None:
    label = f"{strategy} rule, {crews} crew{'s' if crews > 1 else ''}" + (", overtime" if overtime else "")
    print(f"\n  {label}")
    plan = build(plan_input, deadlines, strategy, crews=crews, overtime=overtime)
    end_of_shift = SHIFT_END_OVERTIME if overtime else SHIFT_END
    orders = {o.id: o for o in plan_input.orders}
    by_stage = defaultdict(list)
    for b in plan.blocks:
        by_stage[b.stage].append(b)

    # 1. every open order gets coated exactly once
    coated = [b.order_id for b in by_stage["coat"]]
    check(
        "every order coated exactly once",
        sorted(coated) == sorted(orders) and len(coated) == len(set(coated)),
        f"{len(coated)} blocks for {len(orders)} orders",
    )

    # 2. no two jobs on the same line at the same time
    clashes = []
    per_line = defaultdict(list)
    for b in plan.blocks:
        per_line[b.line].append(b)
    for line, blocks in per_line.items():
        blocks.sort(key=lambda b: b.start)
        for i in range(1, len(blocks)):
            if overlaps(blocks[i - 1].start, blocks[i - 1].end, blocks[i].start, blocks[i].end):
                clashes.append(f"{line}:{blocks[i-1].order_id}/{blocks[i].order_id}")
    check("no two jobs share a line at once", not clashes, "; ".join(clashes[:4]))

    # 3. nothing runs outside the shift or at a weekend
    outside = [
        f"{b.order_id}@{b.line}"
        for b in plan.blocks
        if b.start.weekday() > 4
        or b.start.time() < SHIFT_START
        or b.end.time() > end_of_shift
        or b.end.date() > b.start.date() + timedelta(days=4)
    ]
    check(f"all work inside Mon-Fri 06:00-{end_of_shift.strftime('%H:%M')}", not outside, "; ".join(outside[:4]))

    # 4. a job only runs on a line that has run its format before
    wrong = [
        f"{b.order_id} {orders[b.order_id].format} on {b.line}"
        for b in plan.blocks
        if orders[b.order_id].format not in plan_input.capability.get(b.line, set())
    ]
    check("every job on a line qualified for its format", not wrong, "; ".join(wrong[:4]))

    # 5. the cleandown charged matches the rule: the stricter of the metal clean
    #    (cleandowns matrix) and the chemistry clean (45 min, from cleaning_log).
    bad = []
    for line, blocks in per_line.items():
        coat = sorted([b for b in blocks if b.stage == "coat"], key=lambda b: b.start)
        for i in range(1, len(coat)):
            prev, cur = orders[coat[i - 1].order_id], orders[coat[i].order_id]
            metal = plan_input.changeover.get((prev.alloy, cur.alloy), 0)
            chem = CHEMISTRY_CLEAN_MINUTES if prev.chemistry != cur.chemistry else 0
            want = max(metal, chem)
            if coat[i].changeover_minutes != want:
                bad.append(f"{coat[i].order_id} charged {coat[i].changeover_minutes} want {want}")
    check("cleandown minutes match metal/chemistry rule", not bad, "; ".join(bad[:4]))

    # 6. never more cleandowns in flight than there are crews
    events = [
        (b.clean_start, b.start) for b in by_stage["coat"]
        if b.changeover_minutes and b.clean_start
    ]
    # Sweep for true simultaneity. Counting pairwise overlaps against each
    # interval overstates it: three cleandowns can each overlap a middle one
    # without all three ever running at the same instant.
    marks = sorted([(s, 1) for s, _ in events] + [(e, -1) for _, e in events])
    running = worst = 0
    for _, delta in marks:
        running += delta
        worst = max(worst, running)
    check(f"at most {crews} cleandown(s) at once", worst <= crews, f"peak {worst}")

    # 7. prep finishes inside the hold window
    prep = {b.order_id: b for b in by_stage["prep"]}
    breaches = []
    for b in by_stage["coat"]:
        p = prep.get(b.order_id)
        hold = orders[b.order_id].hold_hours
        if p and hold is not None:
            gap = working_minutes_between(p.end, b.start, b.day_end) / 60
            if gap > hold + 1e-6:
                breaches.append(f"{b.order_id} {gap:.1f}h > {hold}h")
    check("prep lands inside every hold window", not breaches, "; ".join(breaches[:4]))

    # 8. prep never finishes after coating starts
    late_prep = [
        b.order_id for b in by_stage["coat"]
        if b.order_id in prep and prep[b.order_id].end > b.start
    ]
    check("prep always finishes before coating", not late_prep, "; ".join(late_prep[:4]))

    # 9. inspection starts after coating finishes, plus any cure time
    insp = {b.order_id: b for b in by_stage["inspect"]}
    early = []
    for b in by_stage["coat"]:
        i = insp.get(b.order_id)
        if i and i.start < b.end:
            early.append(b.order_id)
    check("inspection never starts before coating ends", not early, "; ".join(early[:4]))

    # 10. the reported late list agrees with the blocks
    recomputed = {
        b.order_id for b in by_stage["coat"]
        if b.end > datetime.combine(deadlines[b.order_id].finish_by, end_of_shift)
    }
    check("late list matches the schedule", recomputed == set(plan.late),
          f"reported {sorted(plan.late)} actual {sorted(recomputed)}")

    # 11. total coat hours scheduled equals total coat hours demanded
    scheduled = sum(working_minutes_between(b.start, b.end, b.day_end) for b in by_stage["coat"]) / 60
    demanded = sum(o.hours["coat"] for o in plan_input.orders)
    check("coat hours scheduled match demand", abs(scheduled - demanded) < 0.15,
          f"{scheduled:.2f} vs {demanded:.2f}")

    print(f"    late {len(plan.late)} | cleaning {plan.changeover_hours:.1f}h | "
          f"idle {plan.crew_wait_hours:.1f}h | makespan {plan.makespan_hours:.1f}h")


if __name__ == "__main__":
    plan_input = load()
    deadlines = compute(plan_input)
    print(f"{len(plan_input.orders)} open orders, week of {WEEK_START}")
    for overtime in (False, True):
        for crews in (1, 2):
            for strategy in STRATEGIES:
                run(plan_input, deadlines, strategy, crews, overtime)
    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILURE(S)")
        for f in FAILURES:
            print("  -", f)
        raise SystemExit(1)
    print("all checks passed")
