# The smaller workflows

A bug hunt is in `bug-hunt.md`, a design with no code yet in `greenfield.md`. `<skill>` stands for the folder
of the `formal-verify` skill.

- Change review (PR / diff)
- Simplification
- CI guard
- Drift check
- Explain a trace
- What follows what

---

## Change review

**Use when** the user asks whether a PR, branch, or diff introduces races or breaks
invariants.

1. Read the diff. List the shared state it touches and the call paths that reach that state.
2. If a spec for the area already exists (look in `formal/`, `specs/`, `tla/`, `proofs/`),
   update it to the new code (mirror the diff in the model, update CORRESPONDENCE.md) and
   re-run it. That is the cheapest and strongest review.
3. If no spec exists, model *only* the changed protocol plus the minimum context needed
   for the properties (steps 1 to 5 of `bug-hunt.md`, with a tight scope).
4. Also model the pre-change code when a finding appears, and check the property there.
   "New in this PR" versus "pre-existing" changes what the reviewer should do.
5. Report per finding: introduced / pre-existing / fixed-by-this-PR.

**Exit:** a review verdict with evidence; optional inline PR comments if the user asks.

---

## Simplification

**Use when** a model has passed, and the user
wants to remove complexity, or asks "do we still need this lock/check/retry?".

Hand off to the `proof-simplify` skill. It needs the passing model, its frozen properties,
and CORRESPONDENCE.md. Without them there is nothing to justify a deletion, so make them first: with a bug
hunt, or with the greenfield stages if the design comes first.

---

## CI guard

**Use when** a spec exists and the user wants it enforced going forward.

1. Split configs into a fast CI config (smallest bounds that still catch every past bug,
   under ~2 minutes) and a nightly/deep config.
2. Add every confirmed bug's trace as a regression. In TLA+: the fixed spec must pass. Also
   keep a "bug mode" config (constant `BugFixEnabled = FALSE`) that must *fail*. This proves
   the check still has teeth. In a check suite the mutants do this; a constant would make it another model.
3. Add the code-level reproduction tests to the normal test suite.
4. Add the CI job. `ci-and-drift.md` has one for a greenfield concern and one for a bug hunt's spec.

---

## Drift check

**Use when** code changed since the spec was written, or before trusting an old spec.

1. For a greenfield concern run `python3 <skill>/scripts/stage.py status formal/<concern>`, which names what
   changed, and `python3 <skill>/scripts/correspondence_check.py formal/<concern> --compare
   formal/<concern>/evidence/code.json`, which lists mapped functions that are gone or were rewritten. Read
   those. Without a kept digest, read each row's code (`git log -L`).
2. Classify each row: *unchanged*, *moved* (update the pointer), *changed semantics*
   (update the model), *deleted* (remove from model or flag).
3. Look for new code paths that touch the modeled state but have no row (grep the state's
   identifiers). These are the dangerous drifts.
4. Update the model, re-run, and report drift items alongside any new findings.
5. Where it is feasible, add trace validation or model-based testing
   (`tlaplus-model/references/trace-validation.md`). It detects drift continuously
   instead of by audit.

---

## Explain a trace

**Use when** the user pastes TLC/Apalache/Quint output and wants
to understand it.

1. Parse it: `python3 <skill>/../tlaplus-model/scripts/parse_tlc_trace.py` reads TLC text or JSON output.
2. For each step, show the action and the variables that *changed*. Map each action to
   code through CORRESPONDENCE.md if one exists.
3. Tell the story in the user's domain terms ("worker A claims job 1, lease expires, worker B
   claims job 1, both commit"). Name the step where the invariant becomes false and the
   earliest step where the run was already doomed.
4. Say whether this is a real bug, a model artifact (over-abstraction, missing guard,
   missing fairness), or a property that is too strong (for example, it should only hold at
   quiescence).
5. For more than a few steps, publish a small Artifact with the trace as a
   sequence diagram (report-artifact.md, "trace-only report").

---

## What follows what

- Bug hunt, simplification, CI guard: find and fix bugs, remove what the model shows is idle, lock it in.
- Greenfield, code, CI guard: check the design, build it, keep both in step.
- A review that finds a bug the change didn't bring becomes a full bug hunt on that concern.
