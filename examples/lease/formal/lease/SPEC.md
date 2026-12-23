# Spec: lease

Requirements: `../../req`: REQ-1, REQ-2, REQ-3, REQ-4, REQ-5, REQ-6 (pages written by Auspex
stage 1 from `../../raw/lease-service.md`)

## Purpose

The bucket never accepts a write with an older fencing token than one it already accepted
(`WritesInTokenOrder`), the server hands out a new lease only after the last one ended
(`OneHolder`), every grant carries a new token (`TokensIncrease`), and every request is
eventually answered (`EveryRequestAnswered`).

## Model

- **Actors:** workers (2 in the main check, 3 in the safety-only check), one lease server,
  one bucket.
- **State:** `holder` (the server's record), `token` (newest token handed out), `owned`
  (the token each worker believes it holds), `pending` (requests waiting), `log` and
  `lastToken` (writes the bucket accepted). `lateWrite` and `ended` are history variables
  used only by properties and witnesses.
- **Actions:** `Request` (REQ-3), `Grant` and `Refuse` (REQ-1, REQ-3, REQ-4), `Expire`
  (REQ-2), `Write` (REQ-4, REQ-5), `Release` (REQ-6).

## Assumptions

- A1: A worker can pause for longer than its lease term and is not told the lease expired.
  Modeled by `Expire`, which can happen at any time and has no fairness.
- A2: The bucket checks the token on every write and keeps the highest one it accepted.
- A3: The server keeps answering requests (weak fairness on `Grant` or `Refuse` for each
  worker). Nothing is assumed about how often workers write or release.
- A4: A worker asks for the lease only when it believes it holds none. Renewal is not in
  the requirements, so it is not modeled.
- A5: The server, the bucket and the network between them do not lose or reorder messages.

## Properties

| Property | Kind | Meaning | Cites |
|---|---|---|---|
| `OneHolder` | action property | A new lease is granted only after the last one expired or was released | REQ-1 |
| `TokensIncrease` | action property | Every grant gives one worker a new token, one above the last | REQ-4 |
| `WritesInTokenOrder` | invariant | Accepted writes never go back to an older token | REQ-5 |
| `EveryRequestAnswered` | liveness | A worker that asks eventually gets a grant or a refusal | REQ-3 |

Requirements left out of the spec, whole or in part, with the reason:

- REQ-2 is an assumption about the environment (A1), covered by `Expire` and the
  `W_StaleHolder` witness rather than by a property.
- REQ-6 is a `should`. `Release` is modeled, but no property checks that workers release.

## Open questions

1. **A worker whose lease ran out can still write, as long as the next holder has not
   written yet** (`Q1` in `questions.json`). Found by the `W_LateWriteAccepted` witness in stage 3: worker 1 gets token
   1, its lease expires, worker 2 gets token 2, and worker 1's write with token 1 is accepted
   because the bucket has only ever seen token 1. Once worker 2 writes, worker 1 is shut out.
   REQ-5 as written allows this. If the design note's "must not be able to overwrite work done
   by the next holder" should also cover the gap before the next holder's first write, the
   server has to tell the bucket about each grant. The witness stays in the suite either way,
   so the answer is recorded.
2. **Refusing is enough to answer a request.** No requirement says a free lease is
   eventually granted, so a server that always refuses meets REQ-3. Mutant m14 (refuse even
   when the lease is free) survives for this reason. Add a requirement if a free lease must be
   granted.
3. **"At most one worker at a time" (REQ-1) can only hold in the server's records.**
   Because of A1, two workers can each believe they hold the lease (`W_StaleHolder`). The spec
   reads REQ-1 as the server's view and relies on fencing (REQ-5) for safety.

## Survivors

- `Request`: no requirement says when a worker may ask, and a request that is lost (m3) is one nobody made.
- `guard Grant`: a lease for a worker that didn't ask breaks no requirement.
- `assign Grant`: a worker that stays on the list (m11) is answered twice. `ended` is a history variable.
- `guard Refuse`: refusing nobody changes nothing. A server that refuses while the lease is free still meets
  REQ-3 (open question 2).
- `Expire`: a term that ends without a holder changes nothing. When the server doesn't clear its record (m17), it
  hands out fewer leases, never one too many.
- `Write`: the stricter fencing check (m22) turns away more writes than REQ-5 asks for. `lateWrite` is a history
  variable that only a witness reads.
- `Release`: REQ-6 is a `should`, and no property checks it.

## Results

Purpose: as above.
Checked: `TypeOK`, `WritesInTokenOrder`, `OneHolder`, `TokensIncrease` and
`EveryRequestAnswered` held in all 1,332 distinct states with 2 workers, 3 grants and 3
writes. `TypeOK`, `WritesInTokenOrder`, `OneHolder` and `TokensIncrease` held in all 2,892
distinct states with 3 workers, 3 grants and 2 writes.
Fairness assumed: weak fairness on the server answering each worker (A3).
Witnesses reached: a paused worker holding an expired token; writes from two grants; a late
write accepted (open question 1).
Mutants caught: no fencing check -> `WritesInTokenOrder`; grant while held -> `OneHolder`;
token reused -> `TokensIncrease`; no fairness -> `EveryRequestAnswered`. `mutate.py run`
planted 30 mutants: 14 caught, 16 survived, and every property was broken by at least one.
Not covered: more than 3 workers, grants or writes; renewal; message loss between server
and bucket; real clocks (time is the `Expire` action).
