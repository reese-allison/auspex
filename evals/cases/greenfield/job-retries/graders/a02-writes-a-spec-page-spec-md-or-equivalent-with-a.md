---
type: llm
focus: last_message
---

You are grading the final report of an agent that worked from a design note, before any code existed. PASS if the report states or shows the following, with specifics (names, files, numbers, commands or results) rather than a vague claim:

Writes a spec page (SPEC.md or equivalent) with a purpose statement, the failure assumptions it relies on (worker crashes, lease expiry, the reaper, several workers) and a table of properties that cite requirement IDs, including a liveness property that every job ends (done or dead)

FAIL if it is absent, only vaguely gestured at, or contradicted.
