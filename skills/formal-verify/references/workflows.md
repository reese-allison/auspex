# Workflows W1–W8 (no W7)

Each workflow lists: when to use it, entry criteria, steps, exit criteria, and hand-offs.
W1 is the backbone; the others reuse its steps by number (W1.1 … W1.8, see SKILL.md).

## Contents
- W1 Bug hunt
- W2 Change review (PR / diff)
- W3 Design verification (greenfield spec stages)
- W4 Proof-guided simplification
- W5 Regression guard (CI)
- W6 Drift check
- W8 Explain a trace
- Chaining workflows

---

## W1 Bug hunt

**Use when** the user asks to find bugs, races, or unsafe behavior in existing code.

**Entry:** a repository and a named area, or enough context to pick one.
If the user gives no area, do a 10-minute triage pass: grep for shared mutable state
(locks, `async`/`await`, goroutines, channels, threads, queues, caches, retries, `setTimeout`,
DB transactions, `SELECT … FOR UPDATE`, compare-and-swap, event emitters, webhook handlers,
schedulers, graph/DAG code). Propose the top three concerns with a one-line risk each and
let the user pick, or pick the highest-risk one if they said "just go".

**Steps:** W1.1–W1.8 in SKILL.md.

**Exit:** every finding is *confirmed* (reproduced + fixed or fix proposed), *suspected*
(counterexample, no reproduction yet — say why), or *refuted* (model error found and fixed).
Report published. Follow-ups offered: W4, W5.

**Budget guidance:** a first model should check in minutes, not hours. If TLC runs over
~10 minutes at the smallest meaningful bounds, the model is too detailed — abstract more
before scaling up. Stop and report partial results if a concern is not converging after
several modeling rounds; say what blocked it.

---

## W2 Change review

**Use when** the user asks whether a PR, branch, or diff introduces races or breaks
invariants.

1. Read the diff. List the shared state it touches and the call paths that reach that state.
2. If a spec for the area already exists (look in `formal/`, `specs/`, `tla/`, `proofs/`),
   update it to the new code (mirror the diff in the model, update CORRESPONDENCE.md) and
   re-run it. That is the cheapest and strongest review.
3. If no spec exists, model *only* the changed protocol plus the minimum context needed
   for the properties (W1.1–W1.5 with a tight scope).
4. Also model the pre-change code when a finding appears, and check the property there.
   "New in this PR" versus "pre-existing" changes what the reviewer should do.
5. Report per finding: introduced / pre-existing / fixed-by-this-PR.

**Exit:** a review verdict with evidence; optional inline PR comments if the user asks.

---

## W3 Design verification (greenfield spec stages)

**Use when** there is no code yet, or the user wants a design checked before a rewrite:
requirements, a design doc, an RFC, an ADR or a whiteboard protocol.

W3 runs as five stages. Each stage ends in files and one line appended to
`formal/<concern>/log.md`: `<date> <stage>: <what it produced, or why it stopped>` (see
`examples/lease/formal/lease/log.md`). A decision, and each check round, gets a line of its
own. The user approves twice: the property list (stage 1) and
the handoff (stage 4). Everything else runs without stopping. Run one stage at a time with
the `/auspex:spec <stage> <concern>` command, or all of them in order. When there is no user
to ask (an unattended or offline run), write the choice you made and why as a `log.md` line
at each approval stop and carry on. That includes picking one reading of an ambiguous
requirement: pick the reading that keeps the requirement strongest, say so in `SPEC.md` as an
open question for the design owner, and log it. Never silently weaken one.

**Layout.** W3 keeps everything for a concern flat in `formal/<concern>/`: `SPEC.md`,
`log.md`, one spec file `<Spec>.tla` with its properties in it, the configs, `checks.json`,
`CORRESPONDENCE.md`, `trace.json` and `evidence/` (saved logs). The scripts expect one spec
file, so W3 does not use the `tla/` folder or a separate `Properties.tla`, and it needs no
`formal/README.md`. "Frozen" properties means the approved
property table in `SPEC.md`: the definitions in the spec must keep meaning what the table
says. `examples/lease/` at the repo root is a worked run.

**Inputs.** Requirement pages: one Markdown file per requirement, named by its ID
(`REQ-1.md`), each holding the statement and where it came from. They live in `req/` at the
repo root unless the project already keeps them somewhere else; `checks.json` points at that
folder with `"cites": {"wiki": "<path from checks.json>"}`. A wiki tool can write these, or
the user can. If there are none, stage 1 writes a minimal page per requirement it reads from
the design doc, from `assets/REQ.md`: ID, type, `status: draft`, level, sources as a file
and line range, the day written as `last-verified`, who wrote it, and a one-sentence
statement. These are the fields qwiki (the wiki tool) uses, so its lint can adopt the pages
later; with qwiki, the pages live in `wiki/req/` and `cites.wiki` points at `wiki/`. The level is `must`, `should` or `may` as the source says; a design note that
states plain facts ("a seat must never", "every job ends", "only one worker") is `must`.
Mark each page as written by Auspex. Auspex never edits requirement pages it did not write;
a requirement it finds later (stage 3) gets a new page and a `log.md` line.

1. **Purpose and properties** (`/auspex:spec purpose`). Read the requirement pages and any
   ADRs. Write `formal/<concern>/SPEC.md` from `assets/SPEC.md`:
   - the purpose statement (tlaplus-model step 0),
   - the actors, state, messages and failure assumptions (crash, message loss, duplication,
     reordering, clock skew, pauses, several servers acting at once). Wrong failure
     assumptions are the most common design-spec mistake, so each one is listed as a line the
     user can strike, and anything the notes leave out that the model has to decide (for
     example, that one worker runs one job at a time) as an assumption too,
   - a property table: name, kind (invariant, action property, liveness), plain meaning and
     the requirement IDs it cites,
   - each `must` requirement either covered by a property or listed as out of the spec with
     a reason,
   - contradictions and gaps in the requirements as open questions, never guessed at.

   **Stop for approval.** A wrong property list makes every later check meaningless.
   The approved list is frozen: later stages may not weaken or drop a property without the
   user's OK, and any such change is recorded in `log.md`. Adding a property is always
   allowed and gets a `log.md` line; add it to `purpose.properties` in `checks.json` too,
   with a `@cite` naming the requirement or the decision it came from.
2. **Draft** (`/auspex:spec draft`). Follow the tlaplus-model loop. Action names come from
   requirement verbs (`RequestLease` from REQ-3). Put `\* @cite REQ-n` on or above every
   property definition. Leave out `\* src:` tags: there is no code yet; they go in at
   conform. Choose variable shapes the code can log later (see "Loggable state"
   in `tlaplus-model/references/trace-validation.md`): top-level sets, sequences, records and
   functions over constants work, and so do functions whose domain grows as rows are created
   (`DOMAIN status`), which is how to model a database table. A set nested inside a function,
   or a domain the code can't know (`1..MaxHolds`), forces a rework at handoff. Write the spec, its configs and a
   first `checks.json` with `cites` pointing at the requirement folder:
   - main checks: a small config with safety and liveness, and a larger safety-only one,
   - a witness for each fault assumption that is a state the system can reach (a paused
     worker, a lost message, an expired hold not yet cleaned up) and for the left side of
     each implication. An assumption that is a fairness claim ("the sweeper eventually
     runs") has no witness; an unfair mutant checks it instead,
   - one hand-written mutant per purpose property, and an unfair mutant for each liveness
     property. A mutant aimed at an action property uses `"expect": "action"`.
3. **Check** (`/auspex:spec check`). Run `tlc_check.py suite`. On a failure, read
   `tlc_summarize.py` output, never the raw log. Decide which it is:
   - a spec mistake (the spec doesn't say what the requirements say: wrong atomicity, a
     guard the requirements state but the spec left out, a variable left unconstrained): fix
     the spec and re-run,
   - a design gap (the spec says what the requirements say, and that still allows a bad
     behavior; a fix needs a guard, a check or a rule the requirements don't mention): write
     it up as an open question in
     `SPEC.md` with the counterexample in domain words. Never close a design gap with a quiet
     spec edit, a new fairness condition or a state constraint. With a user, stop and ask.
     With no user, or once the user picks a fix: record the fix as a decision in `SPEC.md`
     and `log.md`, change the design in the spec, add a mutant that reverts exactly that fix
     (it must fail on the property the gap broke), and re-run.

   Once every main check passes, run `-coverage 1` once on the main config (`tlc.py` with
   `-- -coverage 1`, then read `tlc.log`) and treat an action with 0 states generated as a
   spec mistake. Then run `mutate.py run` on the main config and add the useful mutants from
   `mutate.py checks` to the suite, each with `targets` set to the property `mutate.py run`
   showed catching it (earlier, while the spec still fails, every
   generated mutant fails too and shows nothing). `mutate.py run` exits 1 when some
   property is never broken by its automatic mutants. That doesn't fail the stage on its own:
   check that a hand-written suite mutant breaks it, or explain in `SPEC.md` why nothing can
   (or add the mutant that does). Read every survivor and say in `SPEC.md` whether it is
   harmless or shows a missing property.

   Three repair rounds at most for spec mistakes, then stop and report what is still
   failing. Rounds that apply a recorded design decision, or add a property mutation showed
   was missing, don't count toward the three; log each round either way. A timed-out run is `INCONCLUSIVE` and fails the stage. When the suite passes, fill
   in the results section of `SPEC.md` in the tlaplus-model report shape, with the bounds.
4. **Handoff** (`/auspex:spec handoff`). Write `CORRESPONDENCE.md` with each action mapped
   to the function that will own it and each variable to the code state that holds it
   (write `app/x.py:` with no lines until the code exists; `correspondence_check.py` flags
   those as unfilled), the trace hook contract (which `step()` call goes where, using
   `tlaplus-model/assets/trace/python/auspex_trace.py`), a `trace.json` whose constants
   include every id the tests will use, and seed tests. Seed tests go in the project's test
   folder and call the API the handoff names (the functions in `CORRESPONDENCE.md`), so they
   fail until the code exists. Write one per witness, and one per counterexample from a
   mutant that reverts a design decision, driving the code through the same steps
   (`parse_tlc_trace.py` turns a saved suite log into the step list). **Stop for approval** before coding starts.
5. **Conform** (`/auspex:spec conform`). Once code exists, check that each mapped action
   calls the trace helper and that `trace.json` sits next to the spec. Run the tests with
   `AUSPEX_TRACE_DIR` set to a folder, so each test that calls `auspex_trace.new_trace()`
   writes its own file (one history per file; see trace-validation.md), and replay the
   folder with `trace_check.py`. A rejected trace names the first step the spec does not
   allow. Then fill in the code paths in `CORRESPONDENCE.md`, add a `\* src:` tag above each
   action in the spec, and run
   `correspondence_check.py`; it only checks that each pointer's file and lines exist, so
   also read each mapped function once. Runs in CI too (W5); after that, W6 covers drift.

**Exit:** a spec that passes its suite at stated bounds, a `SPEC.md` the user approved with
its results and decisions, a handoff package, and (after conform) traces from the tests that
the spec accepts. `SPEC.md` is W3's report: `findings.json` and the Artifact report
(report-artifact.md) are for bug hunts (W1) and are optional here. Coding is not a stage: any
coding agent works from the handoff, naming the requirement IDs and spec actions each task
implements.

---

## W4 Proof-guided simplification

**Use when** a model has passed (W1/W3 output, or an existing spec/proof), and the user
wants to remove complexity, or asks "do we still need this lock/check/retry?".

Hand off to the `proof-simplify` skill. It needs the passing model, its frozen properties,
and CORRESPONDENCE.md. If any of these are missing, run W1 first. Otherwise there is
nothing to justify a deletion.

---

## W5 Regression guard

**Use when** a spec exists and the user wants it enforced going forward.

1. Split configs into a fast CI config (smallest bounds that still catch every past bug,
   under ~2 minutes) and a nightly/deep config.
2. Add every confirmed bug's trace as a regression. In TLA+: the fixed spec must pass. Also
   keep a "bug mode" config (constant `BugFixEnabled = FALSE`) that must *fail*. This proves
   the check still has teeth.
3. Add the code-level reproduction tests to the normal test suite.
4. Add the CI job (`references/ci-and-drift.md` has GitHub Actions templates).
5. Add a CODEOWNERS or PR-template nudge: changes to files in CORRESPONDENCE.md require
   the spec to be updated or explicitly waived.

---

## W6 Drift check

**Use when** code changed since the spec was written, or before trusting an old spec.

1. Read CORRESPONDENCE.md. For each row, check the referenced `file:line` still exists and
   still does what the row says (`git log -L` or `git diff <spec-commit>..HEAD -- <files>`).
2. Classify each row: *unchanged*, *moved* (update the pointer), *changed semantics*
   (update the model), *deleted* (remove from model or flag).
3. Look for new code paths that touch the modeled state but have no row (grep the state's
   identifiers). These are the dangerous drifts.
4. Update the model, re-run, and report drift items alongside any new findings.
5. Where it is feasible, add trace validation or model-based testing
   (`tlaplus-model/references/trace-validation.md`). It detects drift continuously
   instead of by audit.

---

## W8 Explain a trace

**Use when** the user pastes TLC/Apalache/Quint output and wants
to understand it.

1. Parse it (`tlaplus-model/scripts/parse_tlc_trace.py` for TLC text or JSON output).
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

## Chaining workflows

Typical chains:
- **W1 → W4 → W5**: find and fix bugs, simplify using what was proven, lock it in CI.
- **W3 → implement → W6 → W5**: verify the design, build it, confirm code matches the spec, guard it.
- **W2 → W1**: a PR review that finds a pre-existing bug becomes a full hunt on that concern.

At the end of any workflow, name the next useful workflow in one line and let the user choose.
