# Check recipes

Copy-paste patterns for the checks in SKILL.md.

## Contents
1. Purpose properties
2. Reachability witnesses (must fail)
3. Planted bugs / mutants (must fail)
4. Fairness and liveness
5. Termination vs deadlock
6. Action properties
7. Model sizing, `ASSUME`, model values, symmetry
8. Bounding infinite models
9. Manifest snippets for each kind of check

---

## 1. Purpose properties

Name them for the goal, not the mechanism:

```tla
\* Safety part of the purpose
NoLostUpdate   == (\A p \in Procs: pc[p] = "Done") => counter = Cardinality(Procs)
MoneyConserved == alice + bob + InFlight = Total
\* Liveness part of the purpose
EveryRequestAnswered == \A c \in Clients: (status[c] = "waiting") ~> (status[c] = "answered")
ResultSettles  == <>[](result = Sum(input))
```

`TypeOK` is never a purpose property. If the only invariant is `TypeOK`, the suite hasn't checked anything about behavior.

## 2. Reachability witnesses

A witness is an invariant claiming a situation **never** happens. TLC must violate it, and the
trace shows how to get there. Prefix them `W_` so they're easy to keep out of the main cfg.

```tla
\* concurrency: two processes between check and act
W_Race      == ~(\E p, q \in Procs: p # q /\ pc[p] = "Act" /\ pc[q] = "Act")
\* resource limits: the bound is hit
W_QueueFull == Len(queue) < MaxQueue
\* faults: a failure branch is taken
W_Crash     == \A w \in Workers: status[w] # "broken"
\* antecedent of an implication or leads-to is reachable
W_AllDone   == ~(\A p \in Procs: pc[p] = "Done")
\* a specific value is reachable (learntla "Nondeterminism" trick)
W_Target    == total # 417
```

Rules:
- One witness per hard case listed in step 3 of SKILL.md, and one per left side of an `=>` or `~>`, unless the suite runs with `--strict`, which checks those itself.
- Run witnesses in a cfg **without** the temporal properties (faster, and the safety trace is what you want).
- A witness that *passes* is a finding: the model can't reach the case. Enlarge the constants, add the missing `either` branch, or replace a `CHOOSE` with `\E`.
- Witnesses for **state-machine states**: one per state value, `W_InState_Locked == state # "locked"`.

## 3. Planted bugs / mutants

A mutant is a small edit to a temporary copy of the spec that should break a named property.
The runner applies `old → new` (the `old` text must occur exactly once), retranslates PlusCal, and
requires the expected failure. Edit the **PlusCal algorithm** text, not the generated translation.

| Mutation | Expected | Catches the gap where… |
|---|---|---|
| Split `Inc: x := x + 1;` into `Read: tmp := x; Write: x := tmp + 1;` | safety | the purpose invariant can't see lost updates |
| Delete an `await` guard | safety | the guard isn't what keeps the invariant true |
| Move a check into a separate label from its action | safety | check-then-act races aren't covered |
| Replace a lock release with `skip` | deadlock | deadlock checking is off or the model never contends |
| `WF_vars(Step(p))` → `TRUE`; in PlusCal, `fair process` → `process` (or `fair+` → `fair`) | liveness | the liveness property is vacuous |
| Remove the `either` failure branch | pass, with the witness for the failure as the invariant | (shows the fault path is what reaches the case; no evidence by itself) |
| Off-by-one: `<` → `<=` at a capacity check | safety | boundary values aren't in the model |
| Replace the algorithm with the naive version | safety (cost invariant) | the purpose doesn't include the cost bound |
| Drop a message send / reply | deadlock or liveness | request/response liveness isn't checked |

At least one mutant must target each purpose property (the runner checks this via `targets`).
A mutant counts for the property TLC says it broke. One that deadlocks, or breaks something not
in `targets`, doesn't count, and with several `targets` only the ones that broke are covered.
Every mutant has to say what it expects. One that expects `pass`, to show a change is harmless,
runs but counts as no evidence.
If a mutant survives, don't delete it. It's telling you the properties are too weak.

## 4. Fairness and liveness

PlusCal:

```
--fair algorithm name        \* whole uniprocess algorithm weakly fair
fair process w \in Workers   \* weak fairness for each process
fair+ process car = "car"    \* strong fairness
Wait:+ await light = "green"; \* label strongly fair inside a fair process (errata p101)
```

TLA+:

```tla
Spec == Init /\ [][Next]_vars /\ \A p \in Procs: WF_vars(Proc(p))
\* strong fairness for an action only enabled intermittently
FairSpec == Spec /\ SF_vars(CarGo)
```

Choosing: weak fairness (WF) says an action that stays continuously enabled eventually happens. Strong
fairness (SF) says an action enabled infinitely often eventually happens. Use SF when the
enabling condition flickers (locks contended by others, lights cycling). Make **only** the
components that really progress fair. A crashing worker shouldn't be fair.

Property shapes:

```tla
Termination   == <>(\A p \in ProcSet: pc[p] = "Done")   \* generated by the translator
LeadsTo       == \A c \in Clients: Requested(c) ~> Answered(c)
Settles       == <>[](result = Expected)
Recurs        == []<>(light = "green")
NoStarvation  == \A p \in Procs: []<>(pc[p] = "CS")      \* catches livelock in retry loops
```

## 5. Termination vs deadlock

- TLC checks deadlock by default. **Keep it on.**
- A PlusCal algorithm whose processes all reach `Done` is **not** reported as deadlock, because the translator adds a terminating stutter step.
- In hand-written TLA+, a legitimate end state is reported as deadlock. Fix it in the spec, not the config:

```tla
Terminated == (\A p \in Procs: pc[p] = "Done") /\ UNCHANGED vars
Next == (\E p \in Procs: Step(p)) \/ Terminated
```

- If you really must disable deadlock checking (for example, a reactive system with an intentional sink in an abstraction), put `CHECK_DEADLOCK FALSE` in that check's cfg and a `deadlock_off_reason` in the manifest. The runner refuses otherwise, and never passes `-deadlock`.
- Deadlock and termination aren't the same question. A system can avoid deadlock and still never finish (livelock), so you need `Termination` too.

## 6. Action properties

```tla
CounterMonotonic == [][counter' >= counter]_counter
NoLockStealing   == [][lock # NULL => lock' \in {lock, NULL}]_lock
\* quantifier goes inside the box
EachMonotonic    == [][\A c \in Clients: seen'[c] >= seen[c]]_seen
```

Check them under `PROPERTY`. `[](counter' = counter + 1)` is wrong because stuttering steps exist.

## 7. Model sizing, ASSUME, model values, symmetry

```tla
CONSTANTS Procs, MaxQueue, NULL
ASSUME Procs # {} /\ MaxQueue \in Nat \ {0} /\ NULL \notin Procs
```

cfg:

```
CONSTANTS
    Procs = {p1, p2, p3}
    MaxQueue = 2
    NULL = NULL
```

Identifiers on the right that aren't defined in the spec (`p1`, `NULL`) become **model values**,
which are only equal to themselves.

Symmetry (safety-only models):

```tla
EXTENDS TLC
Perms == Permutations(Procs)
```
```
SYMMETRY Perms
```

Size checklist: ≥2 instances of every concurrent role; 3 for majority or quorum logic; capacity
small enough to fill; inputs that include empty, one element, ties, and the max value; at least one
fault when faults exist. Record each size in the report.

## 8. Bounding infinite models (learntla "Handling Unbound Models")

- Bound loops and counters with constants first.
- A state `CONSTRAINT` (`CONSTRAINT counter <= 5` in cfg) or `TLCGet("level") < 20` prunes exploration. TLC still checks invariants on the states it keeps. It **cuts off behaviors**, so don't combine it with liveness (the runner flags this). The suite asks for a reason: `"waivers": {"narrowed:<check>": "..."}`. Its witnesses and mutants need the same constraint.
- An invariant like `ModelBounded == Len(log) <= 10` that *fails* tells you the model is unbounded.
- `-simulate` samples random behaviors and never proves absence of bugs. Report simulation results as samples.

## 9. Manifest snippets

```json
{"name": "main: safety + liveness", "kind": "main", "cfg": "Spec.cfg", "expect": "pass",
 "min_distinct_states": 20}

{"name": "witness: two workers racing", "kind": "witness",
 "cfg_text": "SPECIFICATION Spec\nCONSTANTS\n  Procs = {p1, p2}\n  NULL = NULL\nINVARIANT W_Race",
 "expect": "safety", "expect_property": "W_Race"}

{"name": "mutant: lost update", "kind": "mutant", "cfg": "Spec.cfg",
 "mutate": [{"old": "Inc: x := x + 1;", "new": "Read: tmp := x; Write: x := tmp + 1;"}],
 "expect": "safety", "targets": "NoLostUpdate"}

{"name": "mutant: no fairness", "kind": "mutant", "cfg": "Spec.cfg",
 "mutate": [{"old": "WF_vars(Step(p))", "new": "TRUE"}],
 "expect": "liveness", "targets": "Termination"}

{"name": "mutant: status can go backwards", "kind": "mutant", "cfg": "Spec.cfg",
 "mutate": [{"old": "status' = \"done\"", "new": "status' = \"open\""}],
 "expect": "action", "targets": "StatusMovesForward"}
```

`expect` is one of `pass`, `safety` (an invariant breaks), `action` (an action property such as
`[][A]_vars` breaks), `liveness` (a temporal property breaks), `deadlock`, `assumption`, `assert`, or
`violation` (any of those). TLC ends with the same exit code (13) for action properties and liveness, so a check that
expects one is also met by the other; use the one that says what you meant, and add
`expect_property` when the config checks more than one property.

`cfg_append` adds lines to a copy of `cfg`. `cfg_text` replaces the cfg entirely.

`"plant_bugs_in": "main: safety + liveness"`, beside `"checks"`, names the main check whose `cfg` file
`stage.py finish check` gives to `mutate.py`. Without it that is the first main check with a `cfg` file.

The runner refuses a manifest whose checks can't show anything, before TLC starts: a witness that
expects `pass` (or leaves `expect` out), a `main` or witness check with `mutate`, a waiver
without a reason in words, and `tlc_args` that could swap the config, hide a failure or write files. Allowed
are `-depth N`, `-simulate num=N`, `-seed N`, `-coverage N`, `-lncheck final`, `-maxSetSize N` and the
fingerprint and checkpoint options. `timeout` is at most 3600 seconds, and a mutation's `file` names a file
beside the spec.
