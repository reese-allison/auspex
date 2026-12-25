# Trace validation: replay real executions through the spec

Model checking asks "can the *model* go wrong?" Trace validation asks "did the *code* do
something the model forbids?" It is the strongest defense against spec drift. In the
Specula ablation (2026, 5 systems) the full pipeline with runtime trace feedback found 62
bugs; an agent that knew TLA+ but had no runtime feedback found 3.

This page is about `scripts/trace_check.py`, which writes the trace spec for you from the spec, a small
`trace.json` and what the tests logged. To write one yourself, or to generate tests from a model, read
`trace-by-hand.md`.

## Steps

1. Copy the helper for the project's language from `assets/trace/` (Python, Go, TypeScript, Rust)
   and call `step("Grant", {"w": worker}, holder=..., token=...)` right after each change that
   matches a spec action, inside the code's own lock. It writes nothing unless a trace variable is
   set. For another language, write a helper to `assets/trace/FORMAT.md` and check it with
   `scripts/trace_conformance.py --run <its conformance program>`.
2. Put a `trace.json` next to the spec: the constants to use (strings for anything the code
   logs as a string), which variables are logged as lists but are sets in the spec, and which
   spec actions the code can't log (`free_actions`, with a `free_budget` of steps allowed
   between two logged ones). A constant that is a record, a function or a set of those is written as
   in the spec, and may use what the spec defines and its other constants:
   `"Trees": "{[up |-> [t \\in Tickets |-> None]]}"`. A bare name stands for a model value.
3. Replay the tests: `trace_check.py trace.json --all-actions --run python -m pytest -q`. It sets the
   trace variables, runs the command and replays only what that run wrote; a file passed by hand
   could be old or typed. A trace is one history from the spec's initial state, so a suite that
   builds a fresh object per test calls `new_trace(name)` at the start of each (a pytest fixture,
   `setUp`, `t.Name()`), and runs its tests one at a time.

`--all-actions` fails when an action shows up in no trace. The output also names the variables no
trace logs: those were never compared with the code.

**Free actions.** An entry in `free_actions` is one of the spec's own actions. One with
parameters is written with its quantifier, exactly as in `Next`:
`"\\E h \\in HoldIds : Expire(h)"` (JSON needs the doubled backslashes). Set `free_budget` to the
most unlogged steps that can really happen between two logged ones in your tests: for a
sweeper that may expire every live hold, that is the most holds a test creates. Too small and
good traces are rejected; much too large and TLC searches longer and accepts more.

**What free actions hide.** The checker may insert a free action wherever it helps, so a
guard that depends on one is never tested by traces. If `Expire` is free, a reaper that takes
back a lease that is still live passes, because the checker slips an `Expire` in first. Cover
such guards with a unit test, and say so in `CORRESPONDENCE.md`.

**Loggable state.** Plan for this at stage 2. The checker can only compare what the code can
write as JSON: top-level sets (as sorted lists), sequences, records and functions whose domain
is a constant the code also knows. For rows created at runtime (a jobs table), use a
function whose domain is the rows that exist so far, `status \in [DOMAIN status -> ...]`,
grown with `status' = status @@ (j :> "queued")`; the code logs it as a JSON object with only
the rows it has. Every id any test uses must be in `trace.json`'s constants, so size those
for your biggest test, not for the model check. A set nested inside a function, a counter the code never
keeps, or a domain like `1..MaxHolds` that depends on the bounds can't be logged, so the
checker either skips it or the spec has to change at handoff.

**Cost.** `trace_check.py` starts TLC once per trace, about a second each before any search,
plus a binary search over prefixes for each rejected trace. A suite of 70 tests takes a
minute or two. In CI, replay a chosen set of tests' traces rather than every test on every
push if that is too slow.

A variable the code leaves out of a step is not checked, so TLC searches every value the spec
allows. An accepted trace means the run was a legal behavior of the spec. For a rejected one,
the script finds the longest prefix the spec accepts and prints the first refused step with
the spec state before it. Exit codes: 0 all accepted, 1 any rejected, 2 setup or TLC error.
An empty trace, or a step that names an action, argument or variable the spec doesn't have,
is a setup error, reported before TLC runs: an empty trace shows nothing, and a misspelled
variable would otherwise go unchecked.

In `examples/lease/`, `code/scenario.py` logs `trace-ok.ndjson` (accepted) and, with
`LEASE_SKIP_FENCING=1`, `trace-bug.ndjson`, which is rejected at step 9 where the bucket
takes a write with an old token.
