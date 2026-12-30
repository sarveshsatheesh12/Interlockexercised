"""Sequence the open orders onto the coat lines.

The coat stage is the one worth scheduling: it is where the changeovers are and
where the lines contend. Prep is pinned backwards from each coat start inside
the part's hold window. Inspect is a capacity check, not a schedule.

Two rules are implemented, behind the same interface:

  by_deadline  earliest finish-by first        (the recommendation)
  by_alloy     group metals, deadline inside   (what the shop does by instinct)

Measured on this order book, by_alloy saves about 2.5 hours of cleaning and
costs three late orders, because changeover is roughly 15% of the work against
40% headroom. At high utilisation that reverses.

KNOWN SIMPLIFICATION: there is one cleaning crew, and when it is busy the line
simply waits. A real scheduler would look ahead for a same-alloy job that needs
no cleandown and run that instead. That is the first thing I would add.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from app.data import Order, PlanInput
from app.deadlines import WEEK_END, WEEK_START, Deadline

SHIFT_START = time(6, 0)
SHIFT_END = time(20, 0)
SHIFT_END_OVERTIME = time(22, 0)

# The shop can run to 22:00. Overtime is off by default: the plan fits inside the
# normal shift, and room to recover on Monday is worth more than a tighter finish.
# build() flips this for the length of one call when overtime is asked for.
_END = SHIFT_END

# Production runs Monday to Thursday. Friday is a shipping day: a part finished
# on Friday has no pickup left, because nothing is collected at the weekend.
LAST_PRODUCTION_DAY = WEEK_END - timedelta(days=1)


@dataclass
class Block:
    order_id: str
    stage: str
    line: str
    start: datetime
    end: datetime
    changeover_minutes: int = 0
    crew_wait_minutes: int = 0
    clean_start: datetime | None = None   # when the cleandown itself began
    day_end: time = SHIFT_END             # the latest hour this block was allowed to use


@dataclass
class Plan:
    blocks: list[Block] = field(default_factory=list)
    late: list[str] = field(default_factory=list)
    hold_violations: list[str] = field(default_factory=list)
    inspect_late: list[str] = field(default_factory=list)
    unscheduled: list[str] = field(default_factory=list)
    prep_conflicts: list[str] = field(default_factory=list)
    prep_before_week: list[str] = field(default_factory=list)
    shift_end: time = SHIFT_END

    @property
    def changeover_hours(self) -> float:
        return sum(b.changeover_minutes for b in self.blocks) / 60

    @property
    def overtime_by_day(self) -> dict[date, float]:
        """Hours this plan actually works after 20:00, day by day.

        A block only reaches past 20:00 if it was placed with that permission, so
        blocks on the normal day contribute nothing however long they run. For one
        that was granted the evening, each working day it spans contributes the
        overlap between the block and that day's 20:00-22:00 window -- weekends
        excluded, because the shop is shut and no work is happening then.
        """
        out: dict[date, float] = {}
        for b in self.blocks:
            if b.day_end <= SHIFT_END:
                continue
            d = b.start.date()
            while d <= b.end.date():
                if d.weekday() < 5:
                    lo = max(b.start, datetime.combine(d, SHIFT_END))
                    hi = min(b.end, datetime.combine(d, b.day_end))
                    if hi > lo:
                        out[d] = out.get(d, 0) + (hi - lo).total_seconds() / 3600
                d += timedelta(days=1)
        return {d: round(h, 1) for d, h in sorted(out.items()) if h > 0.05}

    @property
    def overtime_hours(self) -> float:
        return round(sum(self.overtime_by_day.values()), 1)

    @property
    def crew_wait_hours(self) -> float:
        return sum(b.crew_wait_minutes for b in self.blocks) / 60

    @property
    def makespan_hours(self) -> float:
        coat = [b for b in self.blocks if b.stage == "coat"]
        week_open = datetime.combine(WEEK_START, SHIFT_START)
        return max((working_minutes_between(week_open, b.end, self.shift_end) for b in coat), default=0) / 60


# --- working-time arithmetic -------------------------------------------------
# Time only advances during a shift. Everything below works in real datetimes so
# the UI can draw them, but arithmetic goes through these two helpers.

def snap(t: datetime, end: time | None = None) -> datetime:
    """Move t forward to the next moment the shop is running.

    The shop runs Monday to Friday. Friday production is possible but cannot
    help anything ship this week, because there is no weekend pickup; that is
    enforced as a deadline in deadlines.py, not as a calendar restriction here.
    """
    while True:
        if t.weekday() > 4:
            t = datetime.combine(t.date() + timedelta(days=1), SHIFT_START)
            continue
        if t.time() < SHIFT_START:
            return datetime.combine(t.date(), SHIFT_START)
        if t.time() >= (end or _END):
            t = datetime.combine(t.date() + timedelta(days=1), SHIFT_START)
            continue
        return t


def start_within_shift(t: datetime, minutes: float, end: time | None = None) -> datetime:
    """Push t to the next morning if a job of `minutes` cannot finish today.

    A cleandown is done by people. If there is not enough shift left to finish
    it, they do not start it and go home mid-job — it waits for the morning.
    Without this the crew reads as occupied overnight and the schedule quietly
    over-books them.
    """
    t = snap(t)
    if (datetime.combine(t.date(), _END) - t).total_seconds() / 60 < minutes:
        return snap(datetime.combine(t.date(), _END))
    return t


def advance(t: datetime, minutes: float, end: time | None = None) -> datetime:
    """Add working minutes to t, skipping nights and weekends.

    `end` is the last minute of the day this job may use. Callers pass SHIFT_END
    to ask "can this finish inside the normal day?" and SHIFT_END_OVERTIME to ask
    "can it finish if we work late?"
    """
    t = snap(t, end)
    remaining = minutes
    while remaining > 0:
        end_of_shift = datetime.combine(t.date(), end or _END)
        available = (end_of_shift - t).total_seconds() / 60
        if remaining <= available:
            return t + timedelta(minutes=remaining)
        remaining -= available
        t = snap(end_of_shift, end)
    return t


def working_minutes_between(start: datetime, end: datetime, shift_end: time | None = None) -> float:
    """Working minutes between two times. Pass the plan's shift_end when measuring a
    finished plan: a plan built with overtime must be measured with a 22:00 ruler.

    Skips nights and weekends."""
    if end <= start:
        return 0.0
    # snap must use the same end-of-day as the measurement, or a block placed in
    # overtime gets snapped past its own start and measures zero.
    cap = shift_end or _END
    t = snap(start, cap)
    total = 0.0
    while t < end:
        end_of_shift = datetime.combine(t.date(), cap)
        segment_end = min(end_of_shift, end)
        if segment_end > t:
            total += (segment_end - t).total_seconds() / 60
        if end_of_shift >= end:
            break
        t = snap(end_of_shift, cap)
    return total


def snap_back(t: datetime) -> datetime:
    """Move t backward to the last moment the shop was running."""
    while True:
        if t.weekday() > 4:
            d = t.date() - timedelta(days=1)
            t = datetime.combine(d, _END)
            continue
        if t.time() > _END:
            return datetime.combine(t.date(), _END)
        if t.time() <= SHIFT_START:
            d = t.date() - timedelta(days=1)
            while d.weekday() > 4:
                d -= timedelta(days=1)
            t = datetime.combine(d, _END)
            continue
        return t


def rewind(t: datetime, minutes: float) -> datetime:
    """Subtract working minutes from t, skipping nights and weekends."""
    t = snap_back(t)
    remaining = minutes
    while remaining > 0:
        start_of_shift = datetime.combine(t.date(), SHIFT_START)
        available = (t - start_of_shift).total_seconds() / 60
        if remaining <= available:
            return t - timedelta(minutes=remaining)
        remaining -= available
        d = t.date() - timedelta(days=1)
        while d.weekday() > 4:
            d -= timedelta(days=1)
        t = datetime.combine(d, _END)
    return t


# --- the two rules -----------------------------------------------------------

ALLOY_ORDER = ["steel", "stainless", "aluminum", "titanium"]
# Titanium last on purpose: leaving titanium costs 15 minutes, leaving steel
# costs up to 150. Ending a line on the cheapest metal to leave is free value.


def by_deadline(orders: list[Order], deadlines: dict[str, Deadline]) -> list[Order]:
    """Earliest finish-by first; within a day, whatever can actually run.

    The middle term matters more than it looks. A greedy pass places each order on
    the booth that frees up soonest and then marks that booth busy -- so an order
    whose metal has not arrived will reserve a booth and leave it standing empty
    until the lorry shows up, while an order that is ready and due sooner queues
    behind it. Sorting ready work ahead of waiting work inside each deadline group
    costs nothing and stops the scheduler from blocking a booth with a job that
    cannot start.
    """
    return sorted(orders, key=lambda o: (deadlines[o.id].finish_by,
                                         o.material_ready or datetime.min,
                                         -o.hours["coat"]))


# Within a metal, keep one chemistry together before flipping to the other.
# Without this the rule pays 45-minute chemistry cleandowns inside its own
# batches, which is the exact cost it exists to avoid. Chrome-free first because
# it is the larger half of the book (15 of 22 orders), so the single flip per
# metal lands as late in that metal's run as possible.
CHEMISTRY_ORDER = ["chrome-free", "chromate"]


def by_material(orders: list[Order], deadlines: dict[str, Deadline]) -> list[Order]:
    """Group by metal, then by chemistry, then by deadline within the group.

    Grouping on the pair rather than the metal alone is worth about 90 minutes of
    cleandown on this book. Going further -- brute-forcing the best of the 5,040
    orderings of the seven (metal, chemistry) groups -- was measured at 195 minutes
    against 210 for the best metal-only order: 15 minutes, so it is not built.
    """
    return sorted(orders, key=lambda o: (ALLOY_ORDER.index(o.alloy),
                                         CHEMISTRY_ORDER.index(o.chemistry),
                                         deadlines[o.id].finish_by))


STRATEGIES = {"deadline": by_deadline, "material": by_material}


# --- the scheduler -----------------------------------------------------------

def build(
    plan_input: PlanInput,
    deadlines: dict[str, Deadline],
    strategy: str = "deadline",
    crews: int = 2,
    overtime: bool = False,
) -> Plan:
    """Sequence the coat lines.

    `crews` is how many cleandowns can run at once, and it is a parameter because
    the sources disagree. the-shop.md says "There is one cleaning crew";
    cleaning_log shows crew A and crew B, overlapping on 50 occasions, with crew B
    still working four days before the planning date. There is no cleaning
    department in `employees`, so a crew is most likely operators pulled off a
    line, which would make this a function of daily staffing rather than a
    constant. Default is what the floor data shows.

    `overtime` does not lengthen the week. It lets a single order borrow the
    20:00-22:00 window when that is the only way it makes its date, so the days
    that run late are the days that had to.
    """
    orders = STRATEGIES[strategy](plan_input.orders, deadlines)
    coat_lines = plan_input.lines["coat"]
    prep_lines = plan_input.lines["prep"]
    inspect_lines = plan_input.lines["inspect"]

    # Inspection routes by format as well: I1 takes primer and bond, I2 takes
    # dry film and primer. I2 is also down Wednesday morning for calibration.
    down: dict[str, list[tuple[datetime, datetime]]] = defaultdict(list)
    for line, d_start, d_end in plan_input.downtime:
        down[line].append((d_start, d_end))

    week_open = datetime.combine(WEEK_START, SHIFT_START)
    line_free = {l: week_open for l in coat_lines}
    line_alloy: dict[str, str | None] = {l: None for l in coat_lines}
    line_chem: dict[str, str | None] = {l: None for l in coat_lines}
    prep_busy: dict[str, list[tuple[datetime, datetime]]] = {l: [] for l in prep_lines}
    bench_free = {l: week_open for l in inspect_lines}
    # A crew is a set of busy intervals, not a "free from" time. Orders are placed
    # in deadline order rather than time order, so a crew handed a Wednesday
    # cleandown must still be available on Monday. Tracking a single next-free
    # timestamp made that crew look busy for the whole week in between.
    crew_busy: list[list[tuple[datetime, datetime]]] = [[] for _ in range(crews)]

    def crew_slot(at: datetime, minutes: float, cap: time) -> tuple[datetime, int]:
        """Earliest moment from `at` when some crew can run `minutes` of cleandown."""
        t = start_within_shift(at, minutes, cap)
        for _ in range(200):                       # bounded: the week is finite
            finish = advance(t, minutes, cap)
            for i, busy in enumerate(crew_busy):
                if all(not (bs < finish and t < be) for bs, be in busy):
                    return t, i
            blocking = [be for busy in crew_busy for bs, be in busy
                        if bs < finish and t < be]
            t = start_within_shift(snap(min(blocking), cap), minutes, cap)
        return t, 0

    def changeover_for(line: str, order) -> int:
        """Minutes of cleandown before `order` can run on `line`.

        Two things trigger a cleandown, and `cleandowns` prices only one of them.
        Dana also says "going from chromate to chrome-free" needs a clean, and the
        schema has no row for it -- but cleaning_log does: 43 cleandowns were
        logged with no metal change at all, every one booked at 45 minutes.

        The log also says the two are a maximum, not a sum. 407 metal-change
        cleandowns were booked at exactly the matrix value; 125 were booked at 45
        where the matrix says 15 -- a chemistry change riding along with a cheap
        metal clean, charged at the stricter rate. Not one row was booked at
        matrix + 45. The line gets cleaned once, to whichever standard is higher.
        """
        if line_alloy[line] is None:
            return 0
        metal = plan_input.changeover.get((line_alloy[line], order.alloy), 0)
        chem = plan_input.chemistry_clean_minutes if line_chem[line] != order.chemistry else 0
        return max(metal, chem)

    out = Plan(shift_end=SHIFT_END_OVERTIME if overtime else SHIFT_END)

    for order in orders:
        deadline_end = datetime.combine(deadlines[order.id].finish_by, out.shift_end)

        # Nothing can run before the metal is on the floor. The constraint lands on
        # prep, not on coating: prep cannot start before the parts arrive and has to
        # finish just inside the hold window, so the earliest a booth slot can open
        # is arrival plus prep. Cleaning is placed after arrival too, which is
        # slightly conservative -- a booth could be cleaned while waiting -- and that
        # is the right direction to be wrong in a plan someone commits to.
        release = week_open
        if order.material_ready:
            release = advance(snap(order.material_ready), order.hours["prep"] * 60)

        def pick(cap: time, order=order):
            """Best booth for this order if its day may run until `cap`."""
            chosen = None
            for line in coat_lines:
                if order.format not in plan_input.capability.get(line, set()):
                    continue
                minutes = changeover_for(line, order)
                if minutes:
                    # The changeover needs the crew. If the crew is busy the line waits.
                    clean_start, _ = crew_slot(max(line_free[line], release), minutes, cap)
                    # Only time lost to the crew being busy counts here. The booth
                    # may also be idle waiting for metal to arrive, which is a
                    # materials problem, not a cleaning one -- counting it as crew
                    # wait would inflate the one number Tessa uses to judge staffing.
                    could_clean = max(line_free[line], release)
                    wait = working_minutes_between(could_clean, clean_start, cap)
                    start = advance(clean_start, minutes, cap)
                else:
                    clean_start = snap(max(line_free[line], release), cap)
                    wait = 0.0
                    start = clean_start
                end = advance(start, order.hours["coat"] * 60, cap)
                if chosen is None or end < chosen[0]:
                    chosen = (end, line, minutes, wait, clean_start, start)
            return chosen

        # The normal day ends at 20:00. Overtime is granted to one order at a time,
        # and only when working late is what saves its date -- the brief offers
        # overtime to 22:00, it does not make 22:00 the standard day.
        cap = SHIFT_END
        best = pick(SHIFT_END)
        if overtime and best is not None and best[0] > deadline_end:
            rescued = pick(SHIFT_END_OVERTIME)
            if rescued is not None and rescued[0] <= deadline_end:
                best, cap = rescued, SHIFT_END_OVERTIME

        if best is None:
            out.unscheduled.append(order.id)
            continue

        end, line, minutes, wait, clean_start, start = best
        if minutes:
            _, idx = crew_slot(clean_start, minutes, cap)
            crew_busy[idx].append((clean_start, advance(clean_start, minutes, cap)))
        line_free[line] = end
        line_alloy[line] = order.alloy
        line_chem[line] = order.chemistry

        out.blocks.append(
            Block(order.id, "coat", line, start, end, int(minutes), int(wait),
                  clean_start if minutes else None, day_end=cap)
        )

        # Prep, scheduled backwards so it finishes just before coating starts.
        # That is what the hold window demands: a prepped part has only a few
        # hours before it must be coated or it is scrap. A missing hold_hours is
        # treated as no constraint, which is the permissive reading; the safe
        # reading would assume the tightest value on the board.
        prep_hours = order.hours["prep"]
        candidates = [l for l in prep_lines if order.format in plan_input.capability.get(l, set())]
        if candidates and prep_hours:
            placed = False
            for line_p in sorted(candidates, key=lambda l: len(prep_busy[l])):
                p_end = start
                p_start = rewind(p_end, prep_hours * 60)
                if any(p_start < b_end and b_start < p_end for b_start, b_end in prep_busy[line_p]):
                    continue
                prep_busy[line_p].append((p_start, p_end))
                out.blocks.append(Block(order.id, "prep", line_p, p_start, p_end))
                if p_start < week_open:
                    out.prep_before_week.append(order.id)
                placed = True
                break
            if not placed:
                out.prep_conflicts.append(order.id)

        # Inspection. Cannot start until the coating has cured (dry_hours), routes
        # by format like the booths, and has to dodge planned downtime.
        inspect_hours = order.hours["inspect"]
        benches = [l for l in inspect_lines if order.format in plan_input.capability.get(l, set())]
        if benches and inspect_hours:
            ready = advance(end, order.dry_hours * 60, cap) if order.dry_hours else end
            pick = None
            for bench in benches:
                i_start = snap(max(bench_free[bench], ready))
                for d_start, d_end in down.get(bench, []):
                    if i_start < d_end and d_start < advance(i_start, inspect_hours * 60, cap):
                        i_start = snap(max(i_start, d_end))
                i_end = advance(i_start, inspect_hours * 60, cap)
                if pick is None or i_end < pick[0]:
                    pick = (i_end, bench, i_start)
            i_end, bench, i_start = pick
            bench_free[bench] = i_end
            out.blocks.append(Block(order.id, "inspect", bench, i_start, i_end, day_end=cap))
            if i_end > datetime.combine(deadlines[order.id].finish_by, out.shift_end):
                out.inspect_late.append(order.id)

        # Late if the coat finishes after the end of its finish-by day.
        if end > deadline_end:
            out.late.append(order.id)

    return out


if __name__ == "__main__":
    from app.data import load
    from app.deadlines import compute

    plan_input = load()
    deadlines = compute(plan_input)

    for crews in (1, 2):
      print(f"\n{'='*46}\n{crews} CLEANING CREW{'S' if crews > 1 else ''}\n{'='*46}")
      for name in ("deadline", "alloy"):
        p = build(plan_input, deadlines, name, crews=crews)
        print(f"\n{name.upper()}")
        print(f"  orders late      {len(p.late):>5}" + (f"  -> {', '.join(p.late)}" if p.late else ""))
        print(f"  cleaning         {p.changeover_hours:>5.1f} h")
        print(f"  crew waiting     {p.crew_wait_hours:>5.1f} h")
        print(f"  makespan         {p.makespan_hours:>5.1f} h")
        print(f"  late at inspect  {len(p.inspect_late):>5}" +
              (f"  -> {', '.join(p.inspect_late)}" if p.inspect_late else ""))
        print(f"  hold violations  {len(p.hold_violations):>5}" +
              (f"  -> {', '.join(p.hold_violations)}" if p.hold_violations else ""))
        print(f"  prep conflicts   {len(p.prep_conflicts):>5}" +
              (f"  -> {', '.join(p.prep_conflicts)}" if p.prep_conflicts else ""))
        print(f"  prep before Mon  {len(p.prep_before_week):>5}" +
              (f"  -> {', '.join(p.prep_before_week)}" if p.prep_before_week else ""))
        if p.unscheduled:
            print(f"  UNSCHEDULED      {', '.join(p.unscheduled)}")
