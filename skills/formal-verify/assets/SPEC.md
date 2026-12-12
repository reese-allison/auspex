# Spec: <concern>

Status: draft | approved <date> | checked <date>
Requirements: `<folder of REQ-n.md pages>`

## Purpose

<One or two sentences: what must always hold, and what must eventually happen. Name the
properties that encode each part.>

## Model

- **Actors:** <who acts, and how many the model uses>
- **State:** <each variable, and the code state it will stand for>
- **Actions:** <each action, and the requirement verb it comes from>

## Assumptions

Each line is something the design relies on. Strike any that is wrong before approving.

- A1: <e.g. a client can pause for longer than its lease term>
- A2: <e.g. the storage service checks fencing tokens on every write>

## Properties

| Property | Kind | Meaning | Cites |
|---|---|---|---|
| `<Name>` | invariant / action property / liveness | <plain words> | REQ-n |

Requirements left out of the spec, with the reason:

- <REQ-n: why it is not modeled, or "none">

## Open questions

- <contradictions and gaps found in the requirements or by a counterexample, in plain words>

## Results

<Filled in by stage 3 in the tlaplus-model report shape: purpose, what was checked and at
which bounds, fairness assumed, witnesses reached, mutants caught, what is not covered.>
