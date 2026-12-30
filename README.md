# Corvane Flight Finishing — weekly coat plan

A planning tool for Tessa. It sequences the open order book across the three coat
booths for one week, shows her which orders are at risk and why, and lets her see
what the alternative plan would have cost.

Dana does this on Fridays in a spreadsheet and it takes six hours. This does it in
about a second, and it shows its working — which matters more, because Tessa has
never made a plan and is going to have to defend this one.

## Running it

**macOS or Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 -m uvicorn app.main:app
```

**Windows (PowerShell)**

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m uvicorn app.main:app
```

Calling the venv's Python directly avoids PowerShell's execution-policy block on
`Activate.ps1`. If you would rather activate, `.venv\Scripts\Activate.ps1` works
once the policy allows it.

Either way, open <http://127.0.0.1:8000>. No build step and no database to set up:
it reads `data/corvane.db` read-only.

Two checks are worth running, from the same shell:

```bash
python3 -m app.verify     # 88 invariants -> "all checks passed"
python3 tests/test_ui.py  # clicks every control -> "no problems"
```

(On Windows, `.venv\Scripts\python` in place of `python3`.)

`tests/test_ui.py` needs Playwright: `pip install playwright` then
`playwright install chromium`. It is the only extra dependency and the app does not
need it.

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
that needs 0.9 hours on Tuesday says so; the other days still end at 20:00.

**Nothing is scheduled before its metal arrives.** Seven of the 22 orders have
stock marked `due in`: stainless castings land Monday 14:00, masked parts Tuesday
08:00. The constraint binds on prep rather than coating, because prep cannot start
before the parts exist and has to finish just inside the hold window — so the
earliest a booth slot can open is arrival plus prep time. Cleaning is placed after
arrival too, which is marginally conservative (a booth could be cleaned while
waiting), and that is the right direction to be wrong in a plan someone commits to.

This was the single largest correctness fix in the build. Before it, the Gantt put
orders in Monday slots when their metal landed Wednesday — not an incomplete plan
but a wrong one, and the kind a planner would build her week around.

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
standard is higher.

Charging it costs 0.7 hours of extra cleandown and takes the week from **four late
orders to one**. Pricing a changeover correctly changed the sequence, and the better
sequence was worth far more than the extra cleaning. The rule pays for itself many
times over — which is a good argument for the general principle that a planning tool
should model the costs it actually incurs rather than the ones its schema happens to
record.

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

**The second cleaning crew is worth two orders, and the third is worth nothing.**

| crews | late | with overtime | booth idle waiting on a cleaner | cleaning |
|---|---|---|---|---|
| 1 | 3 | **0** | 13.1 h | 17.8 h |
| 2 | **1** | **0** | 3.1 h | 15.2 h |
| 3 | 1 | 0 | 1.4 h | 15.2 h |

Two crews is the knee of the curve: it takes three late orders down to one, cuts
booth idle from 13.1 hours to 3.1, and saves 2.6 hours of cleaning outright by
letting the sequence avoid expensive changeovers. A third crew changes neither the
late count nor the cleaning time. `crew_plan` says two is staffable every day of
this week, so the recommendation is both the best value and achievable.

**Overtime clears the week at any crew count.** 0.9 hours on one Tuesday with two
crews; 1.4 hours with one. That is the cheapest lever on the page, and it is
cheaper than the second crew — though the second crew is what makes the week
comfortable rather than exactly feasible.

The page states this under the toggle rather than asking Tessa to pick a number she
has no basis to pick, and it names the orders no crew count fixes. Nothing else on the page comes close — overtime
rescues one order, and perfect changeover sequencing is worth 15 minutes (see
below). If Tessa gets one decision right this week, it is this one.

**Bond is single-threaded.** B3 is the only booth that can run bond: six orders,
**31.8 coat hours through one cell**, against roughly 56 booth hours in the four
production days. It fits, but with no slack — and three of those six orders are the
ones waiting on metal. With one crew and no overtime it is the first thing to break
(4164 goes late). At two crews it holds. It is the part of this shop with the least
headroom, and the first place a surprise will land.

**"Halvard pays the bills" is half right, and the half that is wrong costs
on-time.** Halvard does carry the steepest penalty in the book at 2%/day — so Dana
is right that missing them hurts most. But they also have **three grace days
measured on delivery**, the most slack of any customer, while Merrow Jets and
Larkmoor Satellite have **zero days, measured on shipment**. So Halvard should not
be sequenced first; they are the customer you can most afford to leave until
Wednesday. Running them early to keep them happy is what pushes the zero-slack
customers late, and the tool sorts by derived finish-by rather than by who shouts
loudest.

**"81% last quarter" hides one bad month.** Monthly on-time runs 97.7, 88.4, 85.9,
86.4, then **70.0** in December. October to December averages 80.8%, which is where
their 81% comes from — so the quarter figure is one sharp failure, not a steady
state. Against the *original* promised date December is 66.2%. A single bad month is
a different problem with a different fix from a chronic one.

**4158 is the only order late at every crew count.** Its masked parts arrive Tuesday
08:00 and it needs 3.9 hours of prep before 6.5 hours of coating — 10.4 hours of work
starting at 08:00, which does not fit before 20:00 once its cleandown is added, but
does fit before 22:00. One crew, two crews or three makes no difference; 0.9 hours of
overtime does. It is a materials conversation wearing a scheduling costume, and the
page names it so Tessa does not spend her staffing lever on it.

**Cleandowns run over book 17% of the time**, mean +9.6 minutes, worst +44. The plan
uses booked times, so it is slightly optimistic by construction.

**I1 has exactly one qualified operator** by training expiry, which is a
single-point failure the plan does not currently price.

## What I measured and chose not to build

The *batch by material* rule groups by metal and chemistry. Going further —
brute-forcing the best of the 5,040 orderings of the seven (metal, chemistry)
groups — comes to **195 minutes of changeover against 210** for the best metal-only
order. Fifteen minutes, against 15.2 hours of total cleandown, a crew decision
worth two orders and an overtime hour worth the rest of them. I wrote the
optimiser, measured it, and left it out.

The same measurement turned up something better: **grouping the queue does not
group the machines.** Three booths run in parallel and each pays for its own
sequence, so a tidy global sort gets dealt out across B1/B2/B3 and shredded on the
way in. Tightening the global sort made cleaning slightly *worse*. Making batching
actually work means letting the strategy influence booth assignment, which is an
architectural change rather than a sort key — and it is the first thing I would do
next.

## Known gaps

- **Operator qualification is not modelled**, so I1's single qualified operator is
  reported but not respected. This is where the two-shift structure in `crew_plan`
  would start to bite: if that one qualified person works shift 1, I1 cannot run on
  shift 2 at all, and the plan would happily schedule it. Cross-referencing
  `training`, `employees.shift` and `crew_plan` is the next constraint I would add,
  ahead of anything else on this list.
- **Crew count is a single number for the week**, where `crew_plan` gives it per day
  and per shift. Thursday carries five spare operators and Friday one, so real
  cleaning capacity is not flat across the week this models as flat. With a third
  crew worth nothing on this book it would change no answer here, but it would on a
  busier week.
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
