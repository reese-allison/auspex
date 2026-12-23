# Correspondence: lease

Written by the handoff stage before any code existed. Each function is named, not numbered, so
the map needed no change once `code/lease.py` was written. Paths are relative to `examples/lease/`.

## Map

| Model element | Code | Kind | Abstraction | Notes |
|---|---|---|---|---|
| `Request(w)` | `code/lease.py#LeaseServer.request` | action | the request and its answer are one call in code | logged |
| `Grant(w)` | `code/lease.py#LeaseServer.request` | action | | logged |
| `Refuse(w)` | `code/lease.py#LeaseServer.request` | action | | logged |
| `Expire` | `code/lease.py#LeaseServer.request` | action | the server notices expiry lazily, on the next request | not logged: `free_actions` in `trace.json` |
| `Write(w)` | `code/lease.py#Bucket.write` | action | | logged, accepted or refused |
| `Release(w)` | `code/lease.py#LeaseServer.release` | action | | logged |
| `holder` | `LeaseServer.holder` | variable | `None` is the string `"none"` | |
| `token` | `LeaseServer.token` | variable | | |
| `pending` | `LeaseServer.pending` | variable | logged as a sorted list | |
| `log`, `lastToken` | `Bucket.log`, `Bucket.last_token` | variable | | |
| `owned` | each worker's own copy of its token | variable | not logged; the checker infers it | |
| `lateWrite`, `ended` | no code: history variables | variable | only properties and witnesses read them | |

## Assumptions

- A1 to A5 from `SPEC.md`. A5 (no message loss between server and bucket) holds trivially
  here because everything is in one process.

## Granularity

One action per `step()` call, each made inside the object's lock after the change. The code
merges `Request` with its answer into one method call, which is safe because the method holds
the server lock for the whole call. The trace still logs them as separate steps.

## Trace hook contract

Each step writes one JSON line through `auspex_trace.step()`:
`{"action": "Grant", "args": {"w": "w1"}, "vars": {"holder": "w1", "token": 1, "pending": []}}`.
Only spec variables the code can see go in `vars`. Tracing is on only when `AUSPEX_TRACE`
or `AUSPEX_TRACE_DIR` is set.

## Seed tests

- `code/scenario.py`: a worker pauses past its term, the next holder writes, then the paused
  worker writes with its old token. Built from the `W_StaleHolder` witness. The bucket must
  refuse the stale write.
- Still to write: a test from `W_LateWriteAccepted`, once open question 1 in `SPEC.md` has an
  answer.
