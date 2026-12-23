# Chapter-by-chapter rules

Each chapter of *Practical TLA+: Planning Driven Development* (Hillel Wayne, Apress 2018) is
summarized below in my own words. For each chapter: what it teaches, the mistakes it warns
against, and the checks this skill turns them into. The suite runner enforces most of
them by now, and the skills don't ask an agent to read this page; it says why the rules are there.

The book's text was **not** used. Lessons come from the book's chapter list, its published
example code and errata (github.com/Apress/practical-tla-plus), the author's free companion
site learntla.com, and the official TLA+ tools docs. "Source coverage" under each chapter says which
of these backed it, and flags where coverage is thin. See `practical-tla-sources.md` for the URLs.

## Contents

- Part I: The Semantics of TLA+ and PlusCal
  - Ch 1 An Example · Ch 2 PlusCal · Ch 3 Operators and Functions · Ch 4 Constants, Models, and Imports · Ch 5 Concurrency · Ch 6 Temporal Logic
- Part II: Applying TLA+
  - Ch 7 Algorithms · Ch 8 Data Structures · Ch 9 State Machines · Ch 10 Ambiguity and Feature Interaction · Ch 11 Case Study: MapReduce
- Appendices A (Mathematics), B (PT library), C (PlusCal to TLA+)

---

## Ch 1: An Example

**Teaches.** The whole workflow on one small concurrent system: two transfers moving money between
accounts, where a withdrawal and its deposit happen in separate steps. The spec states a safety
rule (no account goes negative) and an "eventually everything adds up" rule.

**Mistakes it guards against.**
- Assuming code that is correct with one actor stays correct with two. The bug only appears when two transfers interleave.
- Forgetting that between two labels the world is in an intermediate state (money in flight), so a conservation rule can only be checked at the right moments or as an eventual property.
- Writing an eventual property and believing it, when nothing in the spec forces progress. The published example declares no fairness.

**Checks.**
- R1.1: Model at least two concurrent actors whenever the real system has them. Add a witness that two of them are mid-operation at once.
- R1.2: Write the purpose (here, conservation and no overdraft) as named properties before running TLC (SKILL step 1).
- R1.3: Every `<>`/`~>` property gets an explicit fairness decision and an unfair mutant that must fail (see Ch 6).

**Source coverage.** Example code (`Chapter 1/wire.tla`) and learntla core pages (PlusCal, invariants, temporal properties). Good.

---

## Ch 2: PlusCal

**Teaches.** The PlusCal language: variables, labels as the unit of atomicity, `while`, `if`,
`assert`, macros, and the two nondeterminism constructs, `either … or` and `with x \in S`. The
example code includes a sorting-into-bins program checked with asserts, and a message-passing example
where an unordered "network" (a set) delivers messages out of order until the sender is changed
to keep only one message in flight.

**Mistakes it guards against.**
- Misplacing labels. Everything under one label is one atomic step, so a label too coarse hides races and one too fine adds impossible ones. Label rules: one assignment per variable per label (use `||` for simultaneous), labels after `goto`, a label at the start of `while`, none inside macros or `with`.
- Believing the network or environment is ordered and reliable when the spec makes it so. A set models reordering, and an `either … or skip` branch models loss.
- Using `assert` as the main check. It stops the run, and its trace leaves out the step that failed.
- Picking one input instead of all of them. Use `with x \in S` / `\in` initial values so TLC explores every choice.
- Unbounded `while TRUE` loops that make the state space infinite.

**Checks.**
- R2.1: Witness for each nondeterministic branch that matters, such as a reordered delivery, a dropped message or a failure path. If the branch is never taken, the witness passes and the suite fails.
- R2.2: Mutant that makes one atomic label into two, and one that merges two labels. Both should change the result if label placement matters.
- R2.3: Prefer `INVARIANT` over `assert` for the purpose properties. Keep asserts for "this branch can't happen" sanity checks.
- R2.4: Bound every loop by a constant, or give it a variant and a termination property (Ch 6).

**Source coverage.** Example code (`Chapter 2/recycler.tla`, `telephone.tla`, `telephone.2.tla`) and learntla core "Writing Specifications" and "Nondeterminism". Good.

---

## Ch 3: Operators and Functions

**Teaches.** TLA+ expressions: operators, sets, `\A`/`\E`, `CHOOSE`, functions and function sets
`[S -> T]`, sequences, `LET`, and recursion. The example code solves a knapsack problem purely
with operators, by enumerating every candidate and picking the best with `CHOOSE`. The errata
replaces quantifying over tuples (`\A <<x, y>> \in …`) with `\X` forms.

**Mistakes it guards against.**
- `CHOOSE` is deterministic, and it is an error when nothing satisfies it. A "best" defined with strict `>` against all others has no witness when there's a tie.
- Quantifier traps: `\A i, j \in S: f[i] # f[j]` fails because `i = j` is included, so guard it with `i # j =>`. Also, `=>` inside `\E` is vacuously true.
- `=` vs `==`, sequences being 1-indexed, comparing values of different types (an error in TLC).
- State-space blowups: `[A -> B]` has |B|^|A| elements, and `SUBSET` of a big set is enormous.

**Checks.**
- R3.1: Test operators alone before using them. Use a scratch module or `ASSUME`-style checks of known inputs and outputs (for example `ASSUME Max({1,3,2}) = 3`), including a tie and an empty input.
- R3.2: For each `CHOOSE`, either show its predicate is satisfiable in every reachable state (an invariant `\E x \in S: P(x)`), or replace it with `\E`/`with` when the choice belongs to the environment.
- R3.3: Grep the spec for `\A i, j` without `i # j`, and `\E … =>`.

**Source coverage.** Example code (`Chapter 3/knapsack.tla`, `PT/PT.tla`), errata, learntla core "Operators and Values" and "Structured Data". Good.

---

## Ch 4: Constants, Models, and Imports

**Teaches.** Using the TLC configuration to generalize a spec: `CONSTANT`s set per model, model
values, `ASSUME`, `EXTENDS`/`INSTANCE` for modules, and model-checking settings. The errata adds
that `EXTENDS` must come first and that a module must not instance itself.

**Mistakes it guards against.**
- Hardcoding sizes, so the model can never grow to the size where the bug lives.
- Accepting nonsense constants (empty process set) that make everything pass vacuously.
- Using numbers or strings as sentinels, then doing accidental arithmetic on them.
- Using symmetry sets as a free speedup. They don't work with liveness, and they're only sound if the spec really is symmetric.

**Checks.**
- R4.1: Every constant is used through the cfg, and every one has an `ASSUME`.
- R4.2: Run at two sizes at least: a small one to iterate, and the largest that fits for the final run. Report both sizes and their distinct-state counts.
- R4.3: `SYMMETRY` only in safety-only models. The runner flags `SYMMETRY` combined with `PROPERTY`.
- R4.4: Model values for sentinels and opaque IDs.

**Source coverage.** No folder for this chapter in the published code. Lessons come from the
chapter title, the errata entries for its pages, learntla core "Parameterizing Specs", topic
"Beyond the Toolbox", and the TLC docs. Learntla's "Modules" page wasn't read, so import rules beyond the
errata are from the official docs only. **Partial coverage.**

---

## Ch 5: Concurrency

**Teaches.** Multiple processes (`process p \in S`, `self`, local variables), `await`, procedures,
and how interleaving creates bugs. The example code covers a shared resource pool where the check
and the use are split across labels, and a reader/writer queue that grows from an unbounded queue
read without a guard into bounded, blocking versions with failure messages and several readers.

**Mistakes it guards against.**
- Check-then-act across labels. An `await` guards only its own label, so a condition checked in one step can be false by the next.
- Unguarded reads of an empty queue, and unbounded queues that make the model infinite.
- Blocking forever. Every process waiting on an `await` is a deadlock, and it only shows with deadlock checking on.
- Too few processes (or one reader) to show the race.

**Checks.**
- R5.1: Witness that two processes are between their check and their act at the same time.
- R5.2: Mutant that splits an atomic `await`+update into two labels. It must break the purpose invariant.
- R5.3: Deadlock checking is on. A mutant that drops a release or a send must produce `Deadlock reached`.
- R5.4: Bound queues with a constant, and add a witness that the queue becomes full.
- R5.5: Use at least 2 of each kind of concurrent actor (2 readers, not 1).

**Source coverage.** Example code (`Chapter 5/cache.*.tla`, `server.*.tla`), learntla core "Concurrency". Good.

---

## Ch 6: Temporal Logic

**Teaches.** Liveness: `[]`, `<>`, `~>`, `<>[]`, `[]<>`, stuttering, and weak vs strong
fairness (`fair`, `fair+`, `WF`, `SF`). The example code covers mutual exclusion with flags, a version
where threads back off and retry, a version with a turn variable, and a traffic light where the car
needs *strong* fairness to eventually go. The errata clarifies that `A:+` makes a label strongly fair
inside a fair process, and that global and per-process fairness differ.

**Mistakes it guards against.**
- No fairness. Every behavior is allowed to stop, so every liveness property fails, or, worse, the author removes the property.
- Wrong fairness. Weak fairness doesn't help an action that's enabled only now and then, such as a car waiting for a light that keeps changing. That needs strong fairness.
- Livelock. Threads that keep backing off satisfy every safety property and never progress.
- Reading `<>P` as "P eventually holds for good". It means P holds at some point. Use `<>[]P` for "settles" and `[]<>P` for "recurs".
- Forgetting the `[]`. A bare `P` in a property only checks the initial state.
- Writing transition rules as invariants (`x' > x` as an invariant is meaningless). They're action properties `[][A]_v`, checked under `PROPERTY`, with the quantifier inside the box.

**Checks.**
- R6.1: Every system that must make progress has at least one temporal property in a passing check (the runner enforces this).
- R6.2: Unfair mutant. Removing `fair` (or `+`) must make that property fail. If it doesn't, the property is vacuous or progress comes from somewhere you didn't intend.
- R6.3: For each `P ~> Q`, a witness that P is reachable.
- R6.4: For mutual exclusion and retry loops, check both "never two in the critical section" and "each requester eventually gets in". The second catches livelock.
- R6.5: Separate, smaller model for liveness. No `SYMMETRY` and no state `CONSTRAINT` in it.

**Source coverage.** Example code (`Chapter 6/threads.*.tla`, `traffic.tla`), errata (p101, p102), learntla core "Temporal Properties" and "Action Properties". Good.

---

## Ch 7: Algorithms

**Teaches.** Specifying single-process algorithms against an oracle: write what the answer
*should* be as an operator (max, sum, left-pad), then check the algorithm's output against it over
all inputs in a range. The example code includes a "binary search" that is really linear, caught by
an assert that the number of steps is logarithmic, and a midpoint fix whose overflow concern the
errata says only shows when an overflow invariant is added. (TLA+ integers are unbounded.)

**Mistakes it guards against.**
- Checking only functional output and not the property that motivates the algorithm (logarithmic steps, stability, no overflow). A linear "binary search" returns correct answers.
- Trusting unbounded math. Overflow can't happen unless you model a maximum.
- Testing one input rather than all inputs in a bounded domain.
- An oracle that's wrong. Check it separately (R3.1).

**Checks.**
- R7.1: The purpose of a performance-motivated algorithm includes its cost bound, checked as an invariant on a step counter, not just correctness.
- R7.2: Mutant that replaces the algorithm with the naive version. The cost invariant must catch it.
- R7.3: If the real code has bounded integers, add `MaxInt` and a `NoOverflow` invariant on every intermediate value.
- R7.4: Inputs come from `\in` over all sequences or sets up to a size, including empty and single-element inputs. Add witnesses that they occur.

**Source coverage.** Example code (`Chapter 7/*.tla`) and errata (p121, p125). Learntla has no
algorithms chapter (its Examples section wasn't read). **Partial: rules come mostly from the code.**

---

## Ch 8: Data Structures

**Teaches.** Modeling data structures as math, such as linked lists as pointer functions over
sets of nodes (allowing cycles and rings), and validating the model of the data structure
*before* using it to check an algorithm (here Floyd's cycle detection, with fairness and a
termination property).

**Mistakes it guards against.**
- Modeling only well-formed data. If the generator can't produce a cyclic list, a cycle detector is never tested.
- Not checking the structure operators. A wrong `Cyclic` makes the algorithm's checks meaningless.
- Termination left implicit. A pointer-chasing loop must have a termination property with fairness.

**Checks.**
- R8.1: Witnesses that each shape occurs among generated inputs, such as cyclic, acyclic, empty and single-node.
- R8.2: Check the structure operators with `ASSUME` or a constant-level check (the example code validates its list operators with properties rather than an algorithm).
- R8.3: `Termination` property with fairness, plus an unfair mutant.

**Source coverage.** Example code (`Chapter 8/*.tla`) and learntla "Structured Data". No dedicated learntla page. **Partial.**

---

## Ch 9: State Machines

**Teaches.** Writing systems as explicit state machines, with each transition as an `either` branch
guarded by `await state = From`, and request/response between a client and a server using a
"ghost" history variable that records what really happened so clients can be checked against
it. Learntla adds hierarchical state machines.

**Mistakes it guards against.**
- Transitions that are never enabled (dead branches), so part of the machine is never checked.
- States the machine can get stuck in, where no guard is true.
- Checking a client's view against itself instead of against an independent record of the truth.

**Checks.**
- R9.1: One witness per state (the machine reaches it) and per transition that matters.
- R9.2: Deadlock checking on. A stuck state is a deadlock unless it's a real terminal state, which then needs an explicit stutter step.
- R9.3: Use a ghost/history variable for "what really happened" and check observations against it. Ghost variables must not influence behavior.
- R9.4: For a client/server pair, a liveness property that every request is eventually answered, with fairness on the server.

**Source coverage.** Example code (`Chapter 9/db.tla`, `door.tla`) and learntla topics "Finite State Machines" and "Auxiliary Variables". Good.

---

## Ch 10: Ambiguity and Feature Interaction

**Teaches.** Using a spec on business logic, here a library with book copies, checkouts, returns
and reservation queues that expire. Requirements that are fine alone conflict when combined, and
the spec's job is to expose that ambiguity. The example code states a type invariant (including no
duplicate reservations) and a leads-to liveness property for people who want a book, with fair
processes.

**Mistakes it guards against.**
- Writing the spec to match one reading of an ambiguous requirement without saying so.
- Checking each feature separately. Bugs live where reservations, expiries and checkouts interact.
- Liveness for users ("someone who wants a book eventually gets it or stops wanting it") forgotten, because safety rules are easier to state.

**Checks.**
- R10.1: The purpose statement lists each requirement and each interpretation chosen. Ask the user when two readings give different specs.
- R10.2: Witnesses for interactions, where two features are active on the same object at once (a reserved book being returned while a reservation expires).
- R10.3: User-facing leads-to properties, with fairness on the actors whose progress is assumed, and an unfair mutant.
- R10.4: When adding a feature, rerun every old property. A refactor can be checked with an action property equating the old and new actions (learntla "General Tips").

**Source coverage.** Example code (`Chapter 10/library.tla`) and chapter title only. Learntla
has no matching page. **Thin coverage: the rules are inferred from the code and title.**

---

## Ch 11: Case Study: MapReduce

**Teaches.** An end-to-end distributed design. A reducer splits work among workers and combines
results, then the design is extended in stages with worker failure, reassigning work from failed
workers, and worker status tracking. The final result must equal the sum of the inputs eventually.

**Mistakes it guards against.**
- Specifying only the happy path. Workers fail, and the design must say what happens then.
- Fairness that assumes failure away. If every worker is fair, nothing ever fails for long. The example code makes only some workers fair, so recovery has to come from reassignment.
- Edge partitions, such as a worker with no work. A partition with zero items can leave a process waiting forever.
- Correctness stated only at the end of the run. Use an eventual-stable property (`<>[]`) for "result becomes and stays right".

**Checks.**
- R11.1: Fault injection is in the model (an `either` branch that fails, ideally limited by a fault budget variable) with a witness that a failure actually happens.
- R11.2: Fairness on the recovery path, not on the faulty component. An unfair mutant of the recovery path must fail liveness.
- R11.3: Witnesses for edge partitions (a worker with an empty share, all work on one worker).
- R11.4: Grow the spec in stages, as the example code does. Each stage keeps all earlier properties and adds a mutant for its new feature.

**Source coverage.** Example code (`Chapter 11/main.1-3.tla`) and chapter title. Learntla has no
MapReduce page, but its "Message Queues" and "Auxiliary Variables" topics (bounded fault budgets) back R11.1. **Partial.**

---

## Appendices

- **A: Mathematics.** No public source read. **Not covered.** Rules on set and logic operators come from Ch 3 sources instead.
- **B: PT library.** `PT/PT.tla` in the example code: helpers like `Max`, `Min`, `ReduceSet`, `SeqOf`, `TupleOf`. Rule: helpers like these are code too, so check their outputs on small inputs (R3.1) before relying on them.
- **C: PlusCal to TLA+.** Learntla's "TLA+" core page wasn't read. Rules here come from the TLC/translator docs: the translation defines `vars`, `pc`, `Init`, `Next`, `Spec`, `Termination` (in recent versions) and a terminating stutter step. Never edit the translation by hand. Edit the algorithm and retranslate. Pass `-nocfg` so the translator doesn't overwrite your `.cfg`. **Partial.**
