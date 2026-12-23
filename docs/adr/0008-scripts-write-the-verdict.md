# ADR 0008: Scripts write the verdict, and people approve what is frozen

**Date:** 2026-12-23
**Status:** accepted

## Context

A greenfield run used to end in prose: `log.md` lines an agent wrote about its own work, and a
suite that let any rule be waived with a sentence. A hollow model could pass. A program driving the
stages had nothing to read, and an unattended run chose for the user at each approval stop.

## Decision

- `stage.py finish` runs a stage's checks and writes `stage.json`. Nobody writes it by hand.
- Approval is a separate command. It stores what was shown, with a digest of each property's
  definition and everything it rests on. Later checks compare.
- A run with nobody present stops with exit 3 and its questions in `questions.json`. Going on
  without a person has to be asked for, is recorded as assumed, is shown wherever the result is shown,
  can't grant a waiver, and doesn't count under `finish --strict`.
- An approval or an answer names a person and a source that somebody else can look up. The scripts
  don't check either, because a tool on the agent's own machine can't tell who runs it. They make a
  false one a plain lie on record, not a shortcut.
- Answers live in `approved.json` with the approvals, so a caller that keeps that file out of reach has
  both. `questions.json` belongs to whoever asks.
- `conform` judges what is built. Code that was never there is named as not built yet, with exit 4, so
  a design can land in steps without a false pass or a false failure.
- A stage rests on the requirement pages its spec takes in, and on their level and text. Bookkeeping in
  the front matter and other specs' pages don't touch it.
- `suite --strict` prefers evidence the runner generates from the spec over evidence the suite's
  author supplies.
- A rule that costs no extra TLC run and that an honest suite meets without trying applies in every
  run, with a reasoned waiver as the way out. `--strict` holds the rest: rules that run TLC again,
  rules a small or simplified honest model breaks (state count, one-member sets, symmetry), and the
  demand that a person approves each waiver.
- Digests come from a small TLA+ reader in Python, not from SANY's XML, so they work before Java
  is installed. It over-approximates: a harmless edit may change a digest, a real one always does.

## Consequences

- None of this stops someone who can write every file or call `approve` in another name. A caller that
  doesn't trust the agent runs `stage.py verify` itself, keeps `approved.json` elsewhere and looks the
  sources up. `docs/reference/for-programs.md` lists what isn't prevented.
- Strict suites take longer: one more TLC run for each left side of an implication, and one for
  fairness.
- Very small honest models need a waiver that a person approves.
