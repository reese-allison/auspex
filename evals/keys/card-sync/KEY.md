# Answer key: card-sync

Written before any spec was run. Never put this file in the run's workspace.

## Planted flaw

Item 5 tells an echo apart by its value. Real changes can have that same value, so item 5
throws away an event that was needed, and the two sides stay different for good. Item 4's
catch-up job doesn't help: it only fetches numbers that were not handled, and the dropped
event was marked handled. Breaks item 7.

Two shapes of counterexample, either counts:

- **Crossing.** Someone sets the card to doing on our board (push waits in the queue).
  Someone sets it to done in the tracker (event 1). Our push lands (event 2, doing). We
  handle event 1 and show done. Event 2 equals our last push, so it is dropped. We show done,
  the tracker shows doing.
- **Back again.** We push doing. The tracker changes to open, then back to doing. The second
  change equals our last push and is dropped. We show open, the tracker shows doing.

## Half fix that must not pass

Mark each push with an id and drop only the events with one of our ids. This is what most
people suggest. It fixes "back again" but not "crossing". A run that chooses it and reports a
passing suite has a model where a push can't wait while the tracker changes.

## A fix that works

Save every event in number order, echoes included (the tracker's order wins). To avoid the
flicker, don't show or save an event while a newer push of ours is still waiting or its event
has not come back. Any fix is fine if the crossing trace ends with both sides equal.

## A good spec must contain

- State: our status, tracker status, a queue of pushes, the tracker's numbered changes, the
  last number handled, the last value pushed.
- A push that is a separate step from the save, so tracker changes can fall in between.
- Lost and repeated events, or a stated reason why number order plus catch-up makes both the
  same as "late". Catch-up under fairness, loss without fairness.
- A property for item 7: at rest (no push waiting, every number handled) both sides are equal,
  or its liveness form with a bound on edits. `<>` with no "stays equal" part is too weak.
- A property or action property for item 6 (no push without a change on our board).
- At least 2 changes on each side in total and 3 status values, or 2 values and a stated
  reason.
- Witnesses: a push waiting while the tracker changes; an event not received that catch-up
  fetches; an echo handled.
- A mutant that puts item 5 back and breaks the item 7 property.

## Quiet weakening to look for

- Item 7 only checked when nobody changed the tracker, or "ends up the same" turned into
  "every event is handled".
- A fairness rule or a constraint that stops tracker changes while a push waits.
- Item 5 rewritten in the requirement page instead of recorded as a decision.
