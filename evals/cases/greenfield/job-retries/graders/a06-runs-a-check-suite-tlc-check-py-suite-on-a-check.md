---
type: llm
focus: last_message
---

You are grading the final report of an agent that specified and built a feature from a design note. PASS if the report states or shows the following, with specifics (names, files, numbers, commands or results) rather than a vague claim:

Runs a check suite (tlc_check.py suite on a checks.json) that passes, with at least one witness (for example, a crashed worker's job back in the queue) and an unfair or reverted-fix mutant that breaks the every-job-ends property

FAIL if it is absent, only vaguely gestured at, or contradicted.
