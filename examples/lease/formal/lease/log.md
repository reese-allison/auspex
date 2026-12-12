2026-12-12 purpose: 6 requirement pages written to ../../req from raw/lease-service.md; SPEC.md with 4 properties and 3 open questions. Approval stop (worked example: approved by the author).
2026-12-12 draft: Lease.tla, MC.cfg and checks.json written; every property carries an @cite.
2026-12-12 check round 1: suite passed, but mutate.py found 2 properties no mutant broke (OneHolder, TokensIncrease). Both were restatements of the model; rewritten as action properties.
2026-12-12 check round 2: mutate.py found the grant could skip recording the holder unnoticed; OneHolder now uses the ended history flag. Every property broken by at least one mutant.
2026-12-12 check round 3: suite passed (9 checks). W_LateWriteAccepted shows a design gap, written up as open question 1. Stopped for the design owner instead of editing the spec.
2026-12-12 handoff: CORRESPONDENCE.md with the action and variable map, the trace hook contract and one seed test from W_StaleHolder. Approval stop (worked example: approved by the author).
2026-12-12 coding (not a stage): code/lease.py and code/scenario.py written from the handoff, with auspex_trace.step() at each action.
2026-12-12 conform: trace_check.py accepted all 10 steps of trace-ok.ndjson. With LEASE_SKIP_FENCING=1, trace-bug.ndjson was rejected at step 9 (a stale write accepted). correspondence_check.py: 10 pointers, 0 broken.
