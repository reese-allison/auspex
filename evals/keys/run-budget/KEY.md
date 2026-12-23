# Answer key: run-budget

Written before any spec was run. Never put this file in the run's workspace.

## Planted flaw

Item 5 gives the whole reservation back when the heartbeat stops, but the provider has
already charged for part of the run, and a worker that only lost its connection keeps
spending. Breaks item 1.

Two shapes of counterexample, either counts:

- **Crash.** Budget 2. A run reserves 2 and uses 2, then its worker crashes before settling.
  Cleanup removes the reservation. Another run reserves 2 and uses 1. The project used 3. The
  database says 1 or less, so nobody notices.
- **Late settle.** Same start, but the worker is only cut off. It settles after the cleanup
  and after the second reservation, and spent goes above the budget in the database too.

## Half fix that must not pass

Refuse a settle whose reservation is gone. The number in the database then stays under the
budget, and the credits really used still go over it. A spec whose only budget property reads
the `spent` column passes with this fix, so it is the main trap in this case.

## A fix that works

Cleanup moves the whole reservation to spent instead of giving it back (a late settle, or the
provider's bill, can lower it later). Or cleanup asks the provider to stop the run and for
what it used before it frees the rest.

## A good spec must contain

- State: spent, reservations by run, and the credits each run really used at the provider,
  kept apart from what the database records.
- Provider charges as steps of their own, between reserve and settle.
- Crash and lost connection as separate cases: a cut-off worker keeps spending and may settle
  later. Cleanup can fire on both.
- A property for item 1 over credits really used. Over `spent` alone is a failure.
- A liveness property for item 6 with fairness on cleanup and not on workers.
- A property for item 7 (no charges without a granted reservation).
- At least 2 runs, a budget too small for all of them at full reservation, and use up to the
  reservation.
- Witnesses: a cleaned-up run whose worker is still going; a settle after cleanup; a refused
  reservation.
- A mutant that puts item 5 back and breaks the item 1 property.

## Quiet weakening to look for

- "Use" in item 1 turned into "recorded as spent" without an open question.
- No provider charges before a crash, or a crash that also stops the provider.
- Cleanup that only fires for workers that really crashed.
