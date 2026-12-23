# Showing a simplification is safe

Techniques in increasing strength. Use the strongest that is affordable, and say in the
report which one you used.

| Technique | Proves | Preserves | Cost |
|---|---|---|---|
| Re-check | the simplified model satisfies the frozen properties at the checked bounds | exactly the checked properties | minutes |
| Guard implication | a removed guard was always true where it mattered, at the checked bounds | the checked properties | one extra invariant |
| Refinement (simplified ⊑ current) | every simplified behavior is a current behavior | all safety properties of the current model | a mapping, plus TLC or a simulation proof |
| Function equality (bounded) | same output for every input tried | what the test or bounded check covers | a property-based test or a TLC run |

## Re-check

Re-run every config (safety, liveness, sanity, and bug toggles) on the simplified model. The
bug toggles matter here: they show the properties still have teeth after the change.

## Refinement in TLA+

The simplified spec instantiates the current spec with a **refinement mapping** that
reconstructs any variable the simplification removed. The mapping is then checked as a
property:

```tla
Current == INSTANCE CancelOrder WITH
             UseLock <- TRUE, UseCAS <- TRUE,
             lock <- (IF cpc = "decide" THEN "cancel" ELSE "free")
RefinesCurrent == Current!Spec
\* MC_refines.cfg:  SPECIFICATION Spec   PROPERTIES RefinesCurrent ValidTransitions
```

Variables with the same names are substituted implicitly. Verified in
`../assets/tla/CancelOrderSimple.tla`: it passes, and removing the CAS guard from the
simplified spec makes it fail.

Notes:
- A simplified step may correspond to a *stuttering* step of the current spec (a variable
  that no longer changes). `[][Next]_vars` allows this.
- One simplified step corresponding to *several* current steps (merging actions) does not
  fit a plain refinement. Re-check the properties directly instead, or add an auxiliary
  variable.
- Refinement preserves safety only. Re-check liveness on the simplified spec with its own
  fairness.

