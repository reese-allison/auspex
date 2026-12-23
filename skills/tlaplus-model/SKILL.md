---
name: tlaplus-model
description: "TLA+/TLC model-checking skill. Use it whenever TLA+, PlusCal, Quint, Apalache, TLC, a .tla/.cfg file, or model-checker output appears. That includes a pasted TLC error or State 1/State 2… counterexample the user wants explained or triaged, even if it looks answerable by reading alone. Also use it to write, run, scale, or fix specs; debug slow or exploding TLC runs; check invariants, liveness, and fairness; replay production logs against a spec; or \"model\"/\"exhaustively check\" concurrent code, protocols, queues, caches, schedulers, leases, retries, sagas and compensating steps, workflow orchestrators, and state machines for races, lost updates, double-spends, deadlocks, and ordering bugs, even for a design with no code yet. Also for \"verify the design\" asks, and for checking whether a green TLC run proves anything. Not for runtime race detectors, Jepsen, Alloy, Lean or Coq proofs, or UI state-machine libraries. Pair with formal-verify for the full bug-hunt loop."
---

# tlaplus-model

TLA+ describes a system as **state** plus **actions** (atomic steps). TLC explores every
interleaving of those actions from every initial state, within the bounds you give it, and
returns the *shortest* trace that breaks a property. That exhaustive search is what finds
races no test would hit. The skill's job is to make the model faithful, small, and able to fail.

When the task is a full bug hunt, follow `formal-verify` for the outer loop: scope, properties,
correspondence map, reproduction, fix, and report. This skill covers the modeling and checking inside it.

## Setup

```bash
python3 ${CLAUDE_SKILL_DIR}/scripts/setup_tla.py --with-jre          # the two jars, and a portable Java if there is none
python3 ${CLAUDE_SKILL_DIR}/scripts/tlc.py Spec.tla --sany-only      # parse and level-check: the fast inner loop
python3 ${CLAUDE_SKILL_DIR}/scripts/tlc.py Spec.tla --config MC.cfg  # model check; writes .tlc-out/MC/{tlc.log,cex.json,trace.md}
python3 ${CLAUDE_SKILL_DIR}/scripts/tlc.py Spec.tla --config MC.cfg -- -simulate num=200000 -depth 60   # random walks for big models
```

Below, `tlc.py` and the other script names stand for `python3 ${CLAUDE_SKILL_DIR}/scripts/<name>` (`python` on
Windows). Write the full path in every command; shell variables don't last from one call to the next.

The scripts need Python 3.9+ and no packages, and run in PowerShell, macOS and Linux. `setup_tla.py` installs
one pinned build of each jar in the user's cache and refuses any other file. `tlc.py` runs SANY, then TLC with
`-workers auto`, saves the JSON counterexample and prints a step table (action, code pointer, changed
variables). It exits with TLC's code: 0 ok, 11 deadlock, 12 invariant, 13 temporal/action property, 10
ASSUME/POSTCONDITION false, 150 parse error. The rest is in `references/tlc-cli.md`.

When a check fails, read `tlc_summarize.py .tlc-out/MC/tlc.log` instead of the raw log.
It gives the result, the broken property and the first counterexample as one row per step
with only what changed, cut down to fit. It also reads a `tlc_check.py suite --json` file and
summarizes each failed check.

## The modeling loop

0. **Write the purpose first.** Before any spec text, write one or two sentences: what must
   this system always guarantee, and what must it eventually do? Name the operators that will
   encode each part, for example `MoneyConserved` (safety) and `EveryRequestAnswered`
   (liveness). `TypeOK` and "no error state" are not the purpose. If the requirement is
   ambiguous, ask, or write down the reading you chose.
1. **Start from a pattern.** `assets/patterns/` has seven small, runnable, checked specs.
   Each has a fix toggle and three configs (`MC.cfg` passes, `MC_bug.cfg` fails, and
   `MC_sanity.cfg` fails on purpose). Copy the closest one, then read `references/patterns.md`.

   | Code shape | Pattern |
   |---|---|
   | read-modify-write, counters, check-then-act, locks | `LostUpdate` |
   | async/await, cache-aside, fill vs. invalidate | `CacheAside` (+ trace validation harness) |
   | retries, webhooks, at-least-once delivery, dedup tables | `IdempotentRetry` |
   | leases, job claiming, leader leases, GC pauses, fencing tokens | `JobLease` |
   | streams, queues, batching, backpressure, end-of-stream | `BatchPipeline` |
   | DAG executors, build systems, workflow engines, graph invariants | `DagScheduler` |
   | persisted status fields, order/payment/ticket lifecycles | `OrderStateMachine` |

2. **Pick the atomicity.** One action is one atomic region of the real code:
   - the code between two `await`s,
   - a locked section,
   - a single shared read or write,
   - a single SQL statement, or
   - one message handler.

   Merging regions the code runs separately hides exactly the race you want. Put
   `\* src: path:lines` above each action. `formal-verify` uses these tags for its
   correspondence map, drift checks, and trace tables.
3. **Model only what the properties need.** Collections become sets or functions, and
   payloads become small ranges. Keep 2 actors and 2–3 values at first. Time becomes an
   `Expire`/`Timeout` action rather than a clock. The environment (network drop, crash, pause)
   becomes explicit actions, so their interleavings are explored too.
4. **Write properties before running.**
   - **Invariants** hold in every state.
   - **Action properties** constrain every step, e.g. `[][status' # status => <<status, status'>> \in Allowed]_vars`.
   - **Liveness** (`<>`, `~>`) needs fairness (see step 6).

   Guard "coherence" invariants with a quiescence predicate when mid-flight staleness is legitimate.
5. **Prove the model can fail.** Before trusting a green run:
   - (a) a **sanity invariant** that must be violated (for example, "the done state is never
     reached"), which shows the interesting states are reachable;
   - (b) the **bug toggle**: turn the fix off and confirm the target property fails (in a suite, with
     a `mutate` entry and not a constant, so both runs use the same model);
   - (c) `-coverage 1` shows no action with 0 states generated (the table is in `tlc.log`).

   For anything beyond a quick check, put these in a check suite (next section), which enforces them.
6. **Add fairness honestly.** Liveness needs `WF_vars(A)` or `SF_vars(A)` on the actions the
   real system guarantees will eventually run (a scheduler runs ready work, a consumer keeps
   polling). Never put fairness on environment faults, and never add it only to make a
   property pass. Keep liveness and symmetry in separate configs: symmetry reduction is unsound
   for liveness. Each `WF` or `SF` makes the liveness check slower, `SF` most. When one is slow, put the steps
   of one actor under one condition, `WF_vars(A(w) \/ B(w))`, if that still says what the real system
   guarantees.
7. **Read the counterexample.** Use `trace.md`, then tell the story in domain terms. Decide
   between a real bug, a model artifact (a missing guard, or steps merged or split wrongly),
   and a property that is too strong. Hand real bugs back to `formal-verify` for reproduction.
8. **Scale carefully.** Grow one bound at a time. If the state space explodes:
   - add a `SYMMETRY` set (safety only),
   - add a `VIEW` to drop auxiliary variables,
   - add a `CONSTRAINT` (and report it),
   - switch to `-simulate`,
   - use Apalache for bounded symbolic checks (`references/apalache-quint.md`).

## The check suite

A clean TLC run only says the properties you wrote held in the states this model reached.
Most hollow passes come from one of four gaps, and the suite closes each one:

| Gap | Looks like | Check that catches it |
|---|---|---|
| The pass is hollow | only `TypeOK`, or an implication whose left side never holds | mutants that must fail; `--strict` checks each left side itself, and without it a witness for each does |
| The hard case never happens | one process, a queue that can't fill, `CHOOSE` where the environment picks | a witness invariant per hard case that must be violated |
| A loop never ends | no `PROPERTY`, no fairness, deadlock checking turned off | a liveness property under stated fairness, and an unfair mutant that must fail it |
| Nothing checks the purpose | types and "no crash" only | a purpose property that passes and that some mutant breaks |

Put every check in one JSON manifest (main runs, witnesses, mutants, the unfair variant) and run:

```bash
python3 ${CLAUDE_SKILL_DIR}/scripts/tlc_check.py suite path/to/checks.json --strict --evidence path/to/evidence
python3 ${CLAUDE_SKILL_DIR}/scripts/tlc_check.py run Spec.tla --cfg Spec.cfg --expect pass     # one check
```

Start from `assets/suite/checks.template.json`; `assets/suite/example/` is a complete worked
suite. An evaluation or parse error never counts as the expected failure. The suite **fails** when
- a witness passes, a mutant survives or edits a property, or either one runs with other constants,
  or without the `CONSTRAINT`, of the main checks,
- a purpose property is unchecked or no mutant breaks it, a property mentions no variable, or no
  main check has a property with `<>`, `~>` or fairness,
- a witness or mutant already fails in the first state, or an action is never taken,
- a main check leaves states out (`CONSTRAINT`, `ACTION_CONSTRAINT`, `VIEW`, `-simulate`),
- a cfg replaces something that isn't a constant of the spec.

Each problem names the key that waives it: put that key with a reason under `waivers`. In a greenfield stage a
person has to approve it.
`--strict`, which the greenfield stages use, also fails on:
- a property no mutant breaks, a left side of `=>` or `~>` that never happens, a `\A` over a set that is
  always empty, fairness no run can meet,
- a behavior that takes for granted what a liveness property has to show (`<>`, `~>` or a plain `[]` in
  `Spec`; say it with `WF_` or `SF_`),
- a main check under 50 states, a set of one that steps are taken for (`\E w \in Workers : Step(w)`, over a
  constant or a variable), `SYMMETRY`, another `SPECIFICATION`,
- jars that aren't the pinned build, and a waiver a person hasn't approved.

What needs no TLC is refused before the first check runs.

A spec that loads a module able to run commands or touch files (`IOUtils`, `Json`, `CSV`) is
refused by every script. `--allow-host-access` turns that off; use it only on a spec you trust. So is a file
TLC could read in another way than the scripts do: write operators in ASCII (`==`, `=>`, `\in`), and don't put a
`---- MODULE` line in a comment.

Add a `cites` section to make every checked property name the requirement it encodes. Each
invariant and property used by a passing main check (`TypeOK` aside) and each purpose property
then needs a `\* @cite REQ-1` comment directly above or on its definition. Operators you can't
annotate, like PlusCal's generated `Termination`, go in `cites.map`. With
`cites.requirements` set, every ID must have a page (`REQ-1.md`) in that folder:

```json
"cites": {"requirements": "../../req", "map": {"Termination": ["REQ-2"]}}
```

To find properties that catch nothing, plant bugs automatically:

```bash
python3 ${CLAUDE_SKILL_DIR}/scripts/mutate.py run Spec.tla --cfg MC.cfg      # one mutant per site, then which property caught which
python3 ${CLAUDE_SKILL_DIR}/scripts/mutate.py checks Spec.tla --cfg MC.cfg   # the same mutants as checks.json entries
```

It drops guards, loses updates, moves `<`/`<=` boundaries and removes fairness, in the
behavior only. A mutant that ran out of time (5 times the unmutated run, at least 20 seconds) has no
verdict: give every counter a finite range in `TypeOK`, so one that drops a bound stops by itself. One that
ends in an evaluation error has none either. It exits 1 when a property breaks under no mutant, since that property may be
vacuous. That is a prompt to look: an action or liveness property often needs a hand-written
mutant, and once a suite mutant breaks it, the property is covered. It says first how many mutants there are and
about how long they take, and keeps each verdict: run again, it only judges what changed (`--again` for all). A surviving mutant changes
nothing that matters, or shows a missing property. Copy the ones worth keeping into the suite
with a `targets` field.

Witness and mutant recipes are in `references/check-recipes.md`.

Report in this shape, and never write "verified" or "proven correct":

```
Purpose: <the sentence from step 0>
Checked: <properties> held in all <N> distinct states of the model <constants>.
Fairness assumed: <what, and what it means for the real system>.
Witnesses reached: <list>
Mutants caught: <mutation -> which property, deadlock or liveness failure>
Not covered: <bigger sizes, unwritten properties, waivers, abstractions, simulated runs>
```

## Hard-won rules

- `None == -1` needs `EXTENDS Integers`; Naturals has no unary minus. Mixing strings, model
  values, and integers in comparisons is legal only for model values; otherwise use one type per variable.
- `IF … THEN … ELSE …` swallows every conjunct after it. Parenthesize: `x' = (IF c THEN a ELSE b)`.
- Every action must mention every variable (primed, or in `UNCHANGED`). A missing one means
  "any value", which gives states that make no sense. `TypeOK` catches it.
- A terminating system deadlocks by design. Add an explicit `Terminated == Done /\ UNCHANGED vars`
  disjunct rather than disabling deadlock checking; `-deadlock` hides real stuck states.
- Only the agent's *own* modeling choices may change freely. Frozen properties (`Properties.tla`),
  `CONSTRAINT`s, and fairness changes are reported in the findings, never quietly edited.

## Beyond checking a model

- **Trace validation** (strongest drift defense): log events from the real system as ndjson
  and replay them through the spec. `assets/patterns/CacheAside/TraceCacheAside.tla` is a
  working harness (`trace-ok.ndjson` is accepted; `trace-drift.ndjson` is rejected with
  exit 10; `references/trace-by-hand.md`).
  For a new spec, `scripts/trace_check.py` writes the harness for you: the code logs steps with a
  helper from `assets/trace/` (Python, Go, TypeScript, Rust), a small `trace.json` maps them onto the
  spec, and `--run <tests>` replays what the tests logged and names the first step the spec refuses
  (`references/trace-validation.md`).
- **Model-based testing:** generate traces from the model and drive the real code with them
  (`quint run --mbt`, or TLC `-simulate` with `-dumpTrace json`).
- **Refinement:** show a detailed spec implements a simple one (`INSTANCE … WITH`, checked as
  a PROPERTY). `proof-simplify` uses refinement to show a simpler design keeps the guarantees.

## Reference files

- `references/check-recipes.md` — copy-paste witnesses, mutants, fairness, termination, action properties, deadlock, symmetry and bounding.
- `references/patterns.md` — the seven patterns: the bug each one finds, the fix, and how to adapt it.
- `references/tlc-cli.md` — TLC/SANY/PlusCal flags, `.cfg` keywords, exit codes, performance.
- `references/pitfalls.md` — vacuity, over- and under-modeling, liveness traps, agent reward hacking.
- `references/trace-validation.md` — logging steps from code and replaying them with `trace_check.py`.
- `references/trace-by-hand.md` — a trace spec you write yourself, and tests generated from a model.
- `references/apalache-quint.md` — when and how to use Apalache and Quint instead of TLC.
