---
name: formal-verify
description: "Checks concurrency, workflow and state logic with TLA+ and a model checker, before or after the code exists. Use it for a design, RFC, ADR, one pager or set of rules with nothing built yet, when someone asks to poke holes in the rules, to spec it first, or whether two people can get the same seat, an item can get stuck, a budget can be overspent, two systems can end up different, or the wrong version can go live. Use it for existing code too: race conditions, double sends, oversells, lost updates, deadlocks, stale caches, retries applied twice, lost or reordered messages, a limiter that lets too much through, 'is this thread-safe', 'can this race', 'formally verify this', a concurrency review of a module or PR. Also for checking that code still matches its spec and for running specs in CI. Users rarely name a formal method; load it anyway. Not for PRDs, tickets, diagrams, API naming, general code review, or fixing a race whose cause is already known."
---

# formal-verify

Formal models find bugs that tests and reviewers miss because they explore *every*
interleaving and *every* small input, not the handful someone thought of. An agent
can now write the models quickly; the hard parts are choosing what to model, keeping the
model honest to the code, and proving a counterexample is real. This skill owns those
parts. Two sibling skills own the rest:

| Skill | Use it for |
|---|---|
| `tlaplus-model` | Writing and checking the model: interleavings, message passing, retries, liveness, protocols. |
| `proof-simplify` | After something is verified: use the proven invariants to delete redundant code, then re-verify. |

**Scripts:** `python3 ${CLAUDE_SKILL_DIR}/scripts/<name>.py` (`python` on Windows). In the reference files,
`<skill>` stands for `${CLAUDE_SKILL_DIR}`. Write the full path in every command; shell variables don't last
from one call to the next.

## Pick the workflow

| The user wants… | Workflow | Read |
|---|---|---|
| "Check this design / protocol before we build it", "spec this before we code it" | **Greenfield**: five stages from requirements to a checked spec and a handoff, also as `/auspex:spec` | `references/greenfield.md` |
| "Find bugs / races in X", "is this safe under concurrency" | **Bug hunt** (default when there is code) | `references/bug-hunt.md` |
| "Review this PR/diff for races" | **Change review**: model only the delta and what it touches | `references/workflows.md` |
| "Simplify this using the proofs", "is this lock/check needed" | **Simplification** | the `proof-simplify` skill |
| "Keep this verified", "add the spec to CI" | **CI guard** | `references/workflows.md` |
| "The code changed, is the spec still right?" | **Drift check** | `references/workflows.md` |
| "Explain this counterexample / TLC trace" | **Explain a trace** | `references/workflows.md` |

Read the one file for the workflow you picked, not all of them. Keep the user informed at step boundaries. At
the end, name the next useful workflow in one line and let the user choose.

## Where files go in the target project

```
formal/
  findings.json                 # a bug hunt's machine-readable results; its report is built from this
  reports/<concern>.html        # local copy of each published report
  <concern>/                    # one directory per scoped concern, kebab-case
    CORRESPONDENCE.md           # model to code map
    evidence/                   # saved logs for every check a report cites
    # bug hunt and change review:
    SCOPE.md  repro/  tla/ Spec.tla Properties.tla MC.cfg MC_live.cfg
    # greenfield, all flat:
    SPEC.md  <Spec>.tla  MC.cfg  checks.json  trace.json
    stage.json  approved.json  questions.json  log.md     # written by scripts/stage.py only
```

Adapt to an existing convention if the repo has one (`specs/`, `tla/`, `proofs/`).

## Honesty rules

- Say exactly what was checked: model bounds (e.g. "2 workers, 3 jobs, ≤2 retries"),
  states explored, depth, which properties. "Verified" without
  bounds is a false claim.
- A passing check means "no counterexample within this model", not "the code is correct".
  Name the abstractions that could hide a bug.
- In existing code, never report a counterexample as a bug until a reproduction fails on the unchanged code.
- Never weaken a frozen property, add a state constraint, or add fairness to make a
  check pass without flagging it in the report as a model change.

## Toolchains

`scripts/doctor.py` says what is installed. `../tlaplus-model/scripts/setup_tla.py` installs the two TLA+ jars
into the user's cache, and with `--with-jre` a portable Java when there is no Java 11 or newer. Ask before
installing anything system-wide.

## Other reference files

- `assets/SPEC.md`, `assets/REQ.md`, `assets/CORRESPONDENCE.md`: page templates.
- `references/choosing-tools.md`: TLA+, Apalache, Quint, or "just write a stress test".
- `references/correspondence.md`: how to map model to code and keep it current.
- `references/reproduce-and-fix.md`: from a trace to a deterministic test, per language.
- `references/report-artifact.md`: what a bug hunt's report has to say.
- `references/ci-and-drift.md`: CI jobs and drift detection.
