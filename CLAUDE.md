# Auspex

Claude Code skills for checking designs and code with TLA+. Hard fork of
opum-ai/proof-skills; see README.md for the build plan.

- Skills live in `skills/`. `.claude/skills/` holds symlinks for local development.
- Every shipped model keeps its three configs (MC, MC_bug, MC_sanity). Run
  `python3 scripts/verify_assets.py` after changing a model.
- After changing a script, run `python3 -m unittest discover -s tests` (tests that need TLC
  skip unless Java and the jars are found; set `AUSPEX_TOOLS` to point at them).
- Eval cases under `evals/cases/` are generated. Edit `evals/evals.json` or
  `evals/triggers/make_trigger_sets.py`, then run `python3 evals/make_cases.py`.
- New scripts are Python 3 and must run on Windows from PowerShell as well as on macOS and Linux.
- Write docs in plain language.
