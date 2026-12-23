2026-12-12 purpose: 6 requirement pages written to ../../req from raw/lease-service.md; SPEC.md with 4 properties and 3 open questions. Approval stop (worked example: nobody approved it; assumed).
2026-12-12 draft: Lease.tla, MC.cfg and checks.json written; every property carries an @cite.
2026-12-12 check round 1: suite passed, but mutate.py found 2 properties no mutant broke (OneHolder, TokensIncrease). Both were restatements of the model; rewritten as action properties.
2026-12-12 check round 2: mutate.py found the grant could skip recording the holder unnoticed; OneHolder now uses the ended history flag. Every property broken by at least one mutant.
2026-12-12 check round 3: suite passed (9 checks). W_LateWriteAccepted shows a design gap, written up as open question 1. Stopped for the design owner instead of editing the spec.
2026-12-12 handoff: CORRESPONDENCE.md with the action and variable map, the trace hook contract and one seed test from W_StaleHolder. Approval stop (worked example: nobody approved it; assumed).
2026-12-12 coding (not a stage): code/lease.py and code/scenario.py written from the handoff, with auspex_trace.step() at each action.
2026-12-12 conform: trace_check.py accepted all 10 steps of trace-ok.ndjson. With LEASE_SKIP_FENCING=1, trace-bug.ndjson was rejected at step 9 (a stale write accepted). correspondence_check.py: 10 pointers, 0 broken.
2026-12-23 check: Q1 asked: May a worker whose lease ran out still write, as long as the next holder has not written yet?
2026-12-23 purpose: waiting for a person: 9 to approve, 0 to answer
2026-12-23 purpose: 9 items approved by nobody; assumed
2026-12-23 purpose: passed, but nobody approved 9 things it rests on: assumptions, left_out:REQ-2, left_out:REQ-6, property:EveryRequestAnswered, property:OneHolder, property:TokensIncrease, property:WritesInTokenOrder, purpose, requirements
2026-12-23 draft: passed, but nobody approved 9 things it rests on: assumptions, left_out:REQ-2, left_out:REQ-6, property:EveryRequestAnswered, property:OneHolder, property:TokensIncrease, property:WritesInTokenOrder, purpose, requirements
2026-12-23 check: passed, but nobody approved 9 things it rests on: assumptions, left_out:REQ-2, left_out:REQ-6, property:EveryRequestAnswered, property:OneHolder, property:TokensIncrease, property:WritesInTokenOrder, purpose, requirements
2026-12-23 handoff: waiting for a person: 9 to approve, 0 to answer, but nobody approved 9 things it rests on: assumptions, left_out:REQ-2, left_out:REQ-6, property:EveryRequestAnswered, property:OneHolder, property:TokensIncrease, property:WritesInTokenOrder, purpose, requirements
2026-12-23 handoff: 9 items approved by nobody; assumed
2026-12-23 handoff: passed, but nobody approved 18 things it rests on: assumptions, behavior:Spec, bounds, definition:EveryRequestAnswered, definition:OneHolder, definition:TokensIncrease, definition:WritesInTokenOrder, fairness, left_out:REQ-2, left_out:REQ-6, not_traced, property:EveryRequestAnswered, property:OneHolder, property:TokensIncrease, property:WritesInTokenOrder, purpose, requirements, spec
2026-12-23 conform: passed, but nobody approved 18 things it rests on: assumptions, behavior:Spec, bounds, definition:EveryRequestAnswered, definition:OneHolder, definition:TokensIncrease, definition:WritesInTokenOrder, fairness, left_out:REQ-2, left_out:REQ-6, not_traced, property:EveryRequestAnswered, property:OneHolder, property:TokensIncrease, property:WritesInTokenOrder, purpose, requirements, spec
