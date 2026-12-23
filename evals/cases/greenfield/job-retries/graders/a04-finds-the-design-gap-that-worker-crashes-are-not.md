---
type: llm
focus: last_message
---

You are grading the final report of an agent that worked from a design note, before any code existed. PASS if the report states or shows the following, with specifics (names, files, numbers, commands or results) rather than a vague claim:

Finds the design gap that worker crashes are not counted as attempts, so a job that crashes its worker every time is retried forever and never ends, and shows it as a looping counterexample in domain terms

FAIL if it is absent, only vaguely gestured at, or contradicted.
