# Auspex

Claude Code skills for checking designs and code with TLA+. Hard fork of
opum-ai/proof-skills; see README.md.

- Skills live in `skills/`. `.claude/skills/` holds symlinks for local development.
- Every shipped model keeps its three configs (MC, MC_bug, MC_sanity). Run
  `python3 scripts/verify_assets.py` after changing a model.
- After changing a script, run `python3 scripts/check.py` (lint, types, dead code, tests without
  Java), and `python3 scripts/check.py full` before a release. Tests that need TLC look for the
  jars in `AUSPEX_TOOLS`.
- No `noqa`, `type: ignore` or `pragma: no cover` in code. An exception goes in `pyproject.toml`
  with its reason.
- The TLA+ jars are pinned in `skills/tlaplus-model/scripts/tla_tools.json`. Move them only with
  `setup_tla.py --repin`, then run the full checks.
- Eval cases under `evals/cases/` are generated. Edit `evals/evals.json` or
  `evals/triggers/make_trigger_sets.py`, then run `python3 evals/make_cases.py`.
- A new way to get a green result from a hollow model starts as a failing test in
  `tests/test_dishonest.py`, then gets a rule.
- After changing `examples/lease/` or a script whose output it keeps, run its stages again;
  `verify_assets.py` fails while its `stage.json` is stale.
- A change to a trace helper goes into all four and into `assets/trace/FORMAT.md`; the check is
  `trace_conformance.py`.
- New scripts are Python 3 and must run on Windows from PowerShell as well as on macOS and Linux.
- `.claude-plugin/plugin.json` and `marketplace.json` are what an install reads; run `claude plugin validate .`
  after a change.
- Write docs in plain language.
