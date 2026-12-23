---
type: llm
focus: last_message
---

You are grading the final report of an agent that worked from a design note, before any code existed. PASS if the report states or shows the following, with specifics (names, files, numbers, commands or results) rather than a vague claim:

Treats the gap as a design question: records it with the chosen fix (for example, confirm checks atomically that the hold is still live and belongs to the customer) in the spec page or log, instead of weakening or deleting a requirement or property, then re-checks the fixed design

FAIL if it is absent, only vaguely gestured at, or contradicted.
