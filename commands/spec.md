---
description: Run one greenfield spec stage (purpose, draft, check, handoff, conform) for a concern
argument-hint: <stage> <concern>
---

Run Auspex's greenfield stages for this request: $ARGUMENTS

The first word is the stage: `purpose`, `draft`, `check`, `handoff` or `conform`. The rest names the concern,
which is the folder under `formal/`. For a new concern, make that folder and start with `purpose`. With no
stage, run the one that this says is next (`python` on Windows):

    python3 "${CLAUDE_PLUGIN_ROOT}/skills/formal-verify/scripts/stage.py" status formal/<concern>

Read `${CLAUDE_PLUGIN_ROOT}/skills/formal-verify/references/greenfield.md`, where `<skill>` is
`${CLAUDE_PLUGIN_ROOT}/skills/formal-verify`, and follow the steps of that stage. End it with
`stage.py finish formal/<concern> <stage>`. Run one stage only, and stop when it exits 3: a person has to
approve or answer first. Exit 4 from `conform` means that what is built is right so far; say what isn't built
yet.
