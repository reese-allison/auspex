# Auspex

**Check a design with TLA+ before the code exists, then hold the code to it.**

Auspex is a set of Claude Code skills for agentic coding on greenfield and brownfield
projects. It models the risky part of a system in TLA+, checks it with TLC, turns every
counterexample into a failing test, and keeps the spec and the code in step with trace
replay and a model-to-code map. It pairs with Specula,
which writes specs from existing code: Auspex starts from requirements.

The name comes from the Roman auspex, who read the signs before anything was built.

**Status:** early. This is a hard fork of
[opum-ai/proof-skills](https://github.com/opum-ai/proof-skills) at commit `578749f`
(v0.1.1, Sept 25, 2026), MIT licensed. The Lean 4 skill and Opum's internal `lore` and
`quest` tooling have been removed. The rest of the build plan is below.

## The skills

| Skill | Role |
|---|---|
| **`formal-verify`** | Entry point. Picks the workflow, scopes one concern, harvests and freezes properties, maps model to code, reproduces every counterexample in real code, fixes, re-verifies, and writes the report. |
| **`tlaplus-model`** | TLA+/PlusCal/Quint modeling and TLC checking. Seven checked bug patterns, a TLC wrapper that prints code-mapped traces, and a trace-validation harness. |
| **`proof-simplify`** | Optional. Uses checked invariants to delete code that does no work, each deletion justified by a re-check or a refinement check. |

### Workflows

1. **Bug hunt.** "Why do we double-charge?"
2. **PR review for races.**
3. **Design verification** before code exists. This becomes the greenfield pipeline.
4. **Proof-guided simplification.** "Do we still need this lock?"
5. **CI regression guard.**
6. **Spec/code drift check.**
8. **Explain a TLC trace.**

Workflow 7 (escalating from TLA+ to Lean) was removed with the Lean skill. The numbers are
kept so the upstream references still line up.

## Toolchains

TLA+ needs Java 11+ and `tla2tools.jar`. Quint and Apalache are optional.

```bash
python3 skills/formal-verify/scripts/doctor.py                # what's installed
python3 skills/tlaplus-model/scripts/setup_tla.py --with-jre  # tla2tools + CommunityModules (+ portable JRE)
```

On Windows, use `python` in place of `python3`; the scripts are the same. Everything goes
into `%LOCALAPPDATA%\auspex` on Windows and `~/.cache/auspex` elsewhere. Set
`AUSPEX_TOOLS` to put it somewhere else.

## What a run leaves in your repo

```
formal/
  findings.json              # machine-readable results (drives the report)
  <concern>/
    SCOPE.md                 # what is modeled, what is abstracted
    CORRESPONDENCE.md        # model element to file:line, plus the assumptions
    tla/  Spec.tla  Properties.tla  MC.cfg  MC_bug.cfg  MC_sanity.cfg
    evidence/                # a saved log for every check the report cites
    repro/                   # reproductions, when you don't want new tests in your suite
  reports/<concern>.html     # local copy of the report
```

## Why the checks can be trusted

- **Every model must be able to fail.** Each spec ships three configs: the fix on and the
  check must pass, the fix off and it must fail, and a reachability check that must fail.
- **Every counterexample is reproduced in real code** before it is called a bug.
- **Properties are frozen and cited.** Any weakening is flagged in the report.
- **Bounds are always stated.** A passing check means "no counterexample within these
  bounds", never "correct".

`scripts/verify_assets.py` re-checks every shipped model, the check-suite example, `mutate.py`, `tlc_summarize.py` and the greenfield lease example and its trace replay. All 33
checks passed on Dec 12, 2026, both on Linux and from PowerShell on Windows (Python 3.13, Java 21), with the TLC v1.8.0 release from `setup_tla.py`. The upstream results and evaluation numbers are in
[opum-ai/proof-skills](https://github.com/opum-ai/proof-skills).

## Build plan

Auspex is the greenfield spec tool, one of four separate tools. The wiki tool, the
brownfield tool (Specula as it is, for now) and a tool that combines all three are built
apart from it, so Auspex only shares plain files with them: a wiki folder of `<ID>.md`
pages that the cite check reads, and `formal/<concern>/` folders with a `checks.json`.

Each step is done when it runs from PowerShell on Windows without WSL2.

- [x] Fork, then remove `lean-model`, workflow 7, `.lore/`, `.quest/` and the Lean half of the asset check
- [x] Port `tlc.sh`, `setup_tla.sh`, `doctor.sh` and `verify-assets.sh` to Python
- [x] Merge tla-skill into `tlaplus-model`, with a JSON check manifest and its suite checks: property coverage, mutant adequacy, same bounds and the cite check. The cite check finds `@cite` IDs and checks each has a page in the wiki folder the manifest names; the wiki tool checks the pages themselves.
- [x] `mutate.py` (guard, assign, compare and fairness mutants, with a report of which property caught which) and `tlc_summarize.py` (result and first counterexample as a short changed-values table)
- [x] Run `scripts/verify_assets.py` from PowerShell on Windows: 33 of 33 passed
- [x] Rewrite workflow 3 as five greenfield spec stages (purpose, draft, check, handoff, conform) with a `/auspex:spec` command, and run purpose, draft and check on a lease example in `examples/lease/`
- [x] Handoff, a Python trace helper and `trace_check.py`, which writes the trace harness from the spec and finds the first refused step; the lease example now has code, a correspondence map and two traces (one accepted, one rejected)
- [x] One greenfield eval case in `evals/`: `seat-holds`, a design note with a planted double-booking gap
- [x] Review: unit tests for every script (`tests/`, 197 tests), a second greenfield case (`job-retries`, a liveness gap), and fixes from two fresh runs of the five stages

Moved out of Auspex: the `project-wiki` skill and `wiki_lint.py` go to the wiki tool, and
`specula_import.py` goes to the combining tool.

## Repository layout

```
.claude-plugin/plugin.json           plugin manifest (the repo root is the plugin root)
skills/formal-verify/                orchestrator: workflows, correspondence, reproduction, report contract
skills/tlaplus-model/                TLA+ skill: scripts/, assets/patterns/, references/
skills/proof-simplify/               simplification skill: assets/tla/, references/
commands/spec.md                     /auspex:spec <stage> <concern>, one greenfield stage at a time
examples/lease/                      worked greenfield example: design note, requirement pages, spec, suite, code, traces
.claude/skills/*                     symlinks to the plugin skills (local development)
evals/                               eval cases, prompts, five buggy fixtures and two greenfield design notes
scripts/verify_assets.py             re-check every shipped model
tests/                               unit tests for the scripts (standard library unittest)
docs/                                upstream design record; see docs/adr/0007 for the fork
```

## Development

```bash
python3 scripts/verify_assets.py               # all models behave as documented
python3 -m unittest discover -s tests          # script tests; set AUSPEX_TOOLS to run the TLC ones
claude plugin validate .                       # manifest check
python3 evals/triggers/make_trigger_sets.py    # regenerate trigger sets
python3 evals/make_cases.py                    # regenerate eval cases
claude plugin eval . --tag trigger --scaffold --ablation none -j 8 --threshold 0
```

## Upstream

To pull a fix from upstream:

```bash
git remote add upstream https://github.com/opum-ai/proof-skills.git
git fetch upstream
git cherry-pick <commit>
```

## License

MIT. See [LICENSE](LICENSE). The original copyright belongs to Opum AI.
