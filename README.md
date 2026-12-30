# Corvane Flight Finishing — weekly coat plan

A planning tool for Tessa. It sequences the open order book across the three coat
booths for one week, shows her which orders are at risk and why, and lets her see
what the alternative plan would have cost.

Dana does this on Fridays in a spreadsheet and it takes six hours. This does it in
about a second, and it shows its working — which matters more, because Tessa has
never made a plan and is going to have to defend this one.

## Running it

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
PYTHONPATH=. python3 -m uvicorn app.main:app --reload
```

Then open <http://127.0.0.1:8000>. No build step, no database to set up: it reads
`data/corvane.db` read-only.

Two checks are worth running:

```bash
PYTHONPATH=. python3 -m app.verify     # 88 invariants -> "all checks passed"
python3 tests/test_ui.py               # clicks every control -> "no problems"
```

`tests/test_ui.py` needs Playwright (`pip install playwright && playwright install
chromium`). It is the only extra dependency and the app does not need it.

## The week it plans

**Monday 11 to Thursday 14 January 2027, with Friday as ship-only.**

That shape is derived, not assumed. Every one of the 1,074 historical pickups
happened at 05:00 on a weekday, and 100% of them were finished the day before. So
work has to be done by the end of the previous working day, which makes Thursday
the last day anything can be *produced* for this week. Eleven of the 22 orders ship
Friday, but no order has a Friday finish date at all — the latest finish-by in the
book is Thursday. So Friday is roughly 42 free booth-hours, and it is where a bad
Monday goes.

Of 1,123 orders in the book, **22 are open** (1,074 shipped, 27 cancelled), all due
12–15 January.

## What it decides, and why

**Deadlines are derived, not read.** An order's due date is not its deadline. The
tool works back through the contract: whether the term is measured on shipment or
delivery, the grace days, that customer's median transit, the Friday 05:00 pickup,
and the fact that weekends collapse. Taking `due_date` at face value is the single
biggest way to get this wrong.

**Two sequencing rules, with a recommendation.** *Earliest deadline* is the
default. *Batch by material* groups by metal and chemistry to cut changeovers. The
page says which one wins and by how much, so the choice is visible rather than
buried — Tessa can see the path was not arbitrary, and override it if she knows
something the data does not.

**Cleaning crews are a parameter, and three sources had to be reconciled to set
the default.** `the-shop.md` says "There is one cleaning crew." `cleaning_log`
shows crew A and crew B overlapping on 50 occasions, with crew B working four days
before the planning date. `employees` has no cleaning department at all.

`crew_plan` explains all three. It is the daily staffing sheet, and it covers the
exact week being planned: every day carries **one to five operators above baseline
line staffing, with five on Thursday** — the day everything has to finish. Baseline
is each line's own median staffing across the whole roster rather than a flat
assumption, so the figure adapts to a shop where lines are normally crewed
differently. There is no cleaning department because a cleaning crew is operators
stepped off a line, and the roster shows there are bodies to step off every day of
this week. So two simultaneous cleandowns is not an assumption; it is staffable
from their own plan, and the page reads that from `crew_plan` at load rather than
taking my word for it.

The toggle stays, because staffing is a daily decision Tessa may need to override,
and because the gap between one crew and two is the most important number on the
page. But the default of two is now evidence, not a coin toss.

**Two shifts, one production day.** `crew_plan` also shows two staffed shifts a
day, which I checked against the working-time model and deliberately did not
build in. A booth is available 06:00–20:00 regardless of which shift is standing
at it, so shift structure changes who runs the job, not when the job can run. It
would start to matter for operator qualification (see Known gaps), where *which*
shift a person works decides whether a line can run at all.

**Overtime is granted per order, not per week.** The brief says days run 06:00 to
20:00 "with overtime to 22:00" — overtime exists, it is not the standard day. So an
order is placed inside the normal day first, and only borrows the 20:00–22:00
window when that is the single thing that saves its date. The page reports the
hours the plan *spends*, by day, not the hours it is *allowed* to spend. A plan
that needs 1.9 hours on Thursday says so; the other three days still end at 20:00.

**Capability is inferred from run history, because there is no capability column.**
`lines.csv` does not say what each line can do. Five or more historical runs of a
product format on a line is read as competence at that format. This matters: B1
takes primer only, B2 takes dry film and primer, B3 takes bond only. Inferring by
*alloy* instead — which I did first — gives a materially different and wrong answer.

**Prep is scheduled but not drawn.** Every order's prep is placed backwards from
its coat slot so it lands just inside the hold window, but the Gantt shows coating
only. Tessa's decisions are about booths; showing three stages triples the visual
load for information she cannot act on. The detail panel gives prep timing per
order, and a flag fires if the hold window is at risk.

## What the data says that the brief does not

**Dana's chemistry cleandown is real, and the schema does not price it.** She says
switching "chromate to chrome-free" needs a clean, and `cleandowns` prices metal
changes only. `cleaning_log` prices it: 43 cleandowns were logged with no metal
change at all, every one booked at 45 minutes.

The log also settles how the two combine. 407 metal-change cleandowns were booked
at exactly the matrix value; 125 were booked at 45 where the matrix says 15 — a
chemistry change riding along with a cheap metal clean, charged at the stricter
rate. **Not one row was booked at matrix + 45.** So the rule is
`max(metal, 45 if chemistry changes)`: the line is cleaned once, to whichever
standard is higher. Missing this hides about five hours of cleandown a week and
three late orders.

The 45 is **measured from `cleaning_log` at load time**, not written into the
source. If Corvane's chemistry clean were 30 minutes, the tool would charge 30. The
first version of this had the number hardcoded after I derived it by hand, which is
the same mistake as not reading `crew_plan` — the evidence was in the data and the
code still only had my conclusion.

**`tables.csv` is the most useful file in `data/`, and it is 2 KB.** It gives the
provenance and last-updated date of all 43 tables, which is what tells you which
duplicate to trust. `rates` was last updated **2025-11-03** and `time_studies`
**2023-05-18** — fourteen months and three and a half years stale. I infer coating
rates from the 3,250 rows of `runs` instead, which is floor-scanner data updated
the day before planning. Same for cleandowns: the `cleandowns` matrix comes from
the office system, and Dana says the office system is always a day behind, while
`cleaning_log` is floor terminals. When those two disagreed about the chemistry
clean, the floor data won — and `tables.csv` is why that was the defensible call
rather than a hunch.

**The second cleaning crew is worth five orders, and the third is worth nothing.**

| crews | late | booth idle |
|---|---|---|
| 1 | 5 | 57.2 h |
| 2 | **0** | 4.7 h |
| 3 | 0 | 0.2 h |
| 4 | 0 | 0.2 h |

Two is not a floor I hope is sufficient — it is the knee of the curve, the point
where the constraint stops binding. A third crew buys 4.5 hours of booth idle and
zero orders; a fourth buys nothing measurable at all. `crew_plan` says two is
staffable every day of this week, so the recommendation is both justified and
achievable. The page states this under the toggle rather than asking Tessa to pick
a number she has no basis to pick. Nothing else on the page comes close — overtime
rescues one order, and perfect changeover sequencing is worth 15 minutes (see
below). If Tessa gets one decision right this week, it is this one.

**"Halvard pays the bills" is miscalibrated.** Halvard has three grace days
measured on delivery. Merrow Jets and Larkmoor Satellite have zero. Sequencing by
who shouts loudest costs on-time performance against the customers who actually
have no slack.

**"81% last quarter" hides one bad month.** Monthly on-time runs 98, 88, 86, 86,
then **70** in December. The quarter average conceals a single sharp failure, which
is a different problem with a different fix.

**Two orders cannot be made at all.** 4137 and 4158 have masked parts arriving at
08:00 on the day they must ship. Seven orders in total are awaiting material. The
scheduler currently assumes material is on hand, so these are reported rather than
modelled — see Known gaps.

**Cleandowns run over book 17% of the time**, mean +10 minutes, worst +44. The plan
uses booked times, so it is slightly optimistic by construction.

**I1 has exactly one qualified operator** by training expiry, which is a
single-point failure the plan does not currently price.

## What I measured and chose not to build

The *batch by material* rule groups by metal and chemistry. Going further —
brute-forcing the best of the 5,040 orderings of the seven (metal, chemistry)
groups — comes to **195 minutes of changeover against 210** for the best metal-only
order. Fifteen minutes, against 18.5 hours of total cleandown and a crew decision
worth five orders. I wrote the optimiser, measured it, and left it out.

The same measurement turned up something better: **grouping the queue does not
group the machines.** Three booths run in parallel and each pays for its own
sequence, so a tidy global sort gets dealt out across B1/B2/B3 and shredded on the
way in. Tightening the global sort made cleaning slightly *worse*. Making batching
actually work means letting the strategy influence booth assignment, which is an
architectural change rather than a sort key — and it is the first thing I would do
next.

## Known gaps

- **Material readiness is not a constraint.** Seven orders cannot start when the
  scheduler assumes they can. They are flagged, not scheduled around.
- **Operator qualification is not modelled**, so I1's single qualified operator is
  reported but not respected. This is where the two-shift structure in `crew_plan`
  would start to bite: if that one qualified person works shift 1, I1 cannot run on
  shift 2 at all, and the plan would happily schedule it. Cross-referencing
  `training`, `employees.shift` and `crew_plan` is the next constraint I would add,
  ahead of anything else on this list.
- **Crew count is a single number for the week**, where `crew_plan` gives it per day
  and per shift. I had this listed as the next thing to build until I measured it:
  the constraint saturates at two crews (see below), so per-day capacity would
  change nothing. It is left out on purpose rather than left undone.
- **Booked cleandown times are used**, not the 17% overrun the log shows.
- **One week only.** Friday overtime is implemented and correct but unreachable
  here, because nothing in this book is due to finish Friday; it would matter for an
  order shipping the following Monday.
- **Greedy, not optimal.** Flow-shop scheduling with sequence-dependent setup times
  is NP-hard. This is a heuristic with the invariants to prove it is at least
  self-consistent; it is not a solver. At 22 orders, CP-SAT would be tractable and
  is the honest next step if the plan needs to be provably good rather than good.

## Layout

```
app/data.py        reads the db; infers rates and per-line capability
app/deadlines.py   turns contract terms into a real finish-by date
app/schedule.py    the scheduler, both rules, the working-time arithmetic
app/main.py        FastAPI; serves the plan and the page
app/verify.py      88 invariants across both rules, crew counts and overtime
static/index.html  the whole UI, no build step
tests/test_ui.py   Playwright: clicks every block, row and toggle
```
