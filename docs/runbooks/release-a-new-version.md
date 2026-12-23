---
# yaml-language-server: $schema=../../.lore/schemas/runbook.schema.json
type: Runbook
title: Release a new version
summary: "Bump the version, run the full checks, rerun the lease example, validate the plugin manifest, then tag."
generated:
  by: lore/0.8.0
  at: 2026-09-23T02:24:13.567Z
---

# Release a new version

## Purpose

Ship a new plugin version that users receive through `/plugin update`.

## Prerequisites

- A clean working tree on `main`.
- Toolchains installed; `claude` CLI available.

## Steps

1. Choose the version. `docs/reference/for-programs.md`, "Versions", says what counts as breaking.
2. Set it in `.claude-plugin/plugin.json`, and date the entry in `CHANGELOG.md`. A rule that can fail a
   suite which passed before needs a line under "Upgrading".
3. Run the lease example's stages again (`stage.py finish`), since its evidence names the version.
4. Verify, the second line with a Python that has nothing installed, the oldest one at hand:
   ```bash
   python3 scripts/check.py full
   <bare python> scripts/check.py compat
   claude plugin validate .
   ```
5. For changed skill text, run at least the trigger evals ([Run plugin evals](run-plugin-evals.md))
   and compare with the last run.
6. Put the work on `main` as one commit with a message written by hand:
   ```bash
   git switch -c release-X.Y.Z origin/main && git merge --squash <the working branch> && git commit
   ```
   The message must not hold `[skip ci]` anywhere. GitHub skips the run when the newest commit of a pull
   request has it, and a required check then stays pending; a squash that copies the old messages into its own
   skips the run on `main` too. A pull request keeps its commits for good, so push only this branch.
7. Wait for the `checks` run on `main` to pass on Linux, macOS and Windows.
8. Tag that commit `vX.Y.Z` and push the tag. The tag is what another tool and the CI job in
   `skills/formal-verify/references/ci-and-drift.md` pin; raise it there for the next version.

## Rollback

Revert the release commit and release a new patch version. Never reuse a version number.
