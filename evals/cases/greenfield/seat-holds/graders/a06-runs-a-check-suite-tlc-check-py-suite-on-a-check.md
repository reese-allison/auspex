---
type: llm
focus: last_message
---

You are grading the final report of an agent that specified and built a feature from a design note. PASS if the report states or shows the following, with specifics (names, files, numbers, commands or results) rather than a vague claim:

Runs a check suite (tlc_check.py suite on a checks.json) that passes, with at least one witness showing a hard case is reachable (an expired hold not yet swept) and at least one mutant that breaks the no-double-booking property

FAIL if it is absent, only vaguely gestured at, or contradicted.
