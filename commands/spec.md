---
description: Run one greenfield spec stage (purpose, draft, check, handoff, conform) for a concern
argument-hint: <stage> <concern>
---

Run Auspex's greenfield spec workflow (formal-verify, workflow W3) for this request: $ARGUMENTS

The first word is the stage: `purpose`, `draft`, `check`, `handoff` or `conform`. The rest
names the concern, which is the folder under `formal/`. With no stage, read
`formal/<concern>/log.md` and run the next stage that has not finished.

Load the `formal-verify` skill and follow the stage's steps in
`references/workflows.md` under W3. Stop where that stage says to stop for approval. Append
one line to `formal/<concern>/log.md` when the stage ends, saying what it produced or why it
stopped.
