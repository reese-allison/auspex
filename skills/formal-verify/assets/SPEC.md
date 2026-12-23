# Spec: <concern>

Requirements: `<folder of the REQ-n.md pages as seen from this one, e.g. ../../req>`<: REQ-1, REQ-2, each one by its ID, unless the folder is this concern's own>

## Purpose

<One or two sentences: what must always hold, and what must happen in the end. Name the properties for each.>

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

Requirements left out of the spec, whole or in part, with the reason (a bullet that starts with an ID counts as
left out; put remarks on other requirements under Model). When only a part is, write "REQ-n in part: ...":

- <REQ-n: why it is not modeled, or "none">

## Open questions

- <suspected: two items that contradict each other, or one that looks wrong, until stage 3 asks with a trace>
- <the ones in questions.json, by id, and the decision once one is answered>

## Survivors

- <`Action`, `kind Action`, `m14` or `/pattern/`: why these planted bugs, which nothing caught, are harmless>

## Results

<Filled in by stage 3 in the tlaplus-model report shape: purpose, what was checked and at
which bounds, fairness assumed, witnesses reached, mutants caught, what is not covered.>
