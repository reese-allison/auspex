---
description: 'Greenfield run on the py-seat-holds fixture'
tags: [greenfield, formal-verify]
runs: 1
max_turns: 200
timeout_seconds: 3600
allowed_tools: [Read, Glob, Grep, Skill, Bash, Write, Edit]
append_system_prompt: 'This is an offline evaluation run. There is no Artifact tool and no user to ask: make reasonable choices yourself and go on without a person. Where a workflow stops for approval or an answer, record your choice as assumed and carry on. Where the check finds a design gap, choose a fix, record it as a decision, and do not weaken a requirement to make it pass. End with a final message that summarizes the requirements, the properties and their results (with bounds), the witnesses and planted bugs, the gaps found and the decisions taken, what the code does and how it was shown to match the spec, and what was not verified. git does not work in this sandbox; that is expected.'
---

We haven't built seat holds yet; the design notes are in docs/seat-holds.md. Spec the design before we write any code, check it, then build it in Python under app/ and show that the code does what the spec says.
