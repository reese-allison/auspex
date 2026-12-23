# Auspex

**Check a design with TLA+ before the code exists, then hold the code to it.**

Auspex is a set of Claude Code skills. It models the risky part of a system in TLA+, checks it with
TLC, turns every counterexample into a failing test, and keeps the spec and the code in step with
trace replay and a model-to-code map. It works on a design with no code yet and on existing code.

The name comes from the Roman auspex, who read the signs before anything was built.

## Install

In Claude Code 2.1.275 or later:

```text
/plugin install auspex --marketplace reese-allison/auspex
```

It needs Python 3.9+ and, for the checks, Java 11+ and two jars (9 MB together). Claude installs the jars into
your user folder when it first needs them, and can fetch a portable Java if you have none.

## Your first run

You don't need to know TLA+. It is a language for describing what a system can do, one step at a time. Its
checker, TLC, tries every order those steps can happen in, for a small number of users, messages and failures,
and shows the shortest order that breaks a rule you care about.

Give Claude a design, in your own words or as a file:

    Use Auspex to check docs/lease.md before we build it. Can two workers ever hold the lease at once?

No design at hand? Copy [examples/lease/raw/lease-service.md](examples/lease/raw/lease-service.md).

1. Claude writes each requirement as a small page, and `SPEC.md`: what must always hold, what must happen in the
   end, and what the design takes for granted. Read that page closely. A wrong assumption there is the most
   common mistake.
2. It writes the model, checks it, and plants bugs in it to see whether your rules catch them. The lease example
   takes about a minute; a design with more steps can take ten.
3. It comes back with one of these:

| You see | It means |
|---|---|
| a story: "worker 1 pauses, its lease ends, worker 2 gets it, worker 1 writes" | the design allows this. Say whether that is fine; your answer becomes part of the design |
| waiting for a person | something needs your yes or an answer. Ask Claude what it is, in plain words |
| passed | no order of steps breaks the rules at the sizes listed, such as 2 workers and 3 grants. It is no proof for larger sizes, and it says nothing about code yet |
| a planted bug nothing caught | a change to the model that no rule noticed: harmless, or a rule is missing |

4. After you approve, you get a map that says which function will own which step, and tests to start from. Once
   the code exists, `/auspex:spec conform <concern>` runs your tests and checks that what the code did is
   something the model allows.

For code you already have, ask about the risk: "can this job queue run a job twice?"

## The skills

| Skill | Role |
|---|---|
| **`formal-verify`** | Entry point. Picks the workflow, scopes one concern, freezes its properties, maps model to code, reproduces every counterexample in real code, fixes, re-verifies and reports. |
| **`tlaplus-model`** | TLA+/PlusCal/Quint modeling and TLC checking: seven checked bug patterns, a check suite, mutation runs, trace replay. |
| **`proof-simplify`** | Optional. Uses checked invariants to delete code that does no work. |

They hunt for bugs in existing code, review a change for races, check a design before the code exists
(`/auspex:spec <stage> <concern>`), simplify code, guard a spec in CI, look for drift, and explain a TLC trace.

## The tools it runs

Claude runs these for you. From a clone, you can run them yourself (`python` on Windows):

```bash
python3 skills/tlaplus-model/scripts/setup_tla.py --with-jre  # the jars, and a portable Java if there is none
python3 skills/formal-verify/scripts/doctor.py                # what is installed
```

Everything goes into `%LOCALAPPDATA%\auspex` on Windows and `~/.cache/auspex` elsewhere, or into
`AUSPEX_TOOLS`. The jars are pinned by SHA-256 in `skills/tlaplus-model/scripts/tla_tools.json`; any other file
is refused. `--from FOLDER` installs them without a network. The portable Java isn't pinned: it is the current
Temurin 21, over HTTPS from Adoptium.

## What a run leaves in your repo

```
formal/
  findings.json              # machine-readable results of a bug hunt
  <concern>/
    SCOPE.md                 # what is modeled, what is abstracted
    CORRESPONDENCE.md        # model element to function, plus the assumptions
    tla/  Spec.tla  Properties.tla  MC.cfg  MC_bug.cfg  MC_sanity.cfg
    evidence/                # a saved log for every check the report cites
  reports/<concern>.html
```

A design checked before the code exists keeps `SPEC.md`, the spec, its configs and `checks.json` flat in
the concern's folder, beside the files the scripts write: `stage.json`, `approved.json`,
`questions.json`, `log.md` and `evidence/`. `examples/lease/` has all of them.

## Running it from another program

`stage.py finish <folder> <stage>` runs a stage's checks, writes `stage.json` and says by its exit code how it
ended. [docs/reference/for-programs.md](docs/reference/for-programs.md) has the exit codes, what an approval is
worth when an agent works alone, how to check such work with `stage.py verify`, and what a version promises.

## Why the checks can be trusted

- **Every model must be able to fail.** Each pattern ships three configs: the fix on must pass, the
  fix off must fail, and a reachability check must fail. In a suite, planted bugs and witnesses do this.
- **The runner supplies its own evidence.** `suite --strict` checks from the spec that every left side
  of an implication happens, the fairness can be met, and a planted bug breaks every property.
  `tests/test_dishonest.py` holds the hollow and dishonest models it must refuse.
- **Properties are frozen and cited.** What a person approved is stored with a digest of each
  definition and all it rests on. A later check fails when one changed, and shows both versions.
- **Every counterexample is reproduced in real code** before it is called a bug.
- **A model can't run programs.** Specs that load a module that touches the machine are refused unless you pass
  `--allow-host-access`, and so is a file that TLC could read in another way than the scripts do. The scripts write
  through no link they find in a repo.
- **Bounds are always stated.** A passing check means "no counterexample within these bounds", never
  "correct".

### What no script can show

- That the model describes the right system, that a planted bug is a realistic one, or that the code logs the
  truth. The approvals and reviews are for those.
- That a property says what its requirement says. The scripts check that the requirement has a page.
- Every way a property can be empty. They look at the left side of `=>` and `~>`, at `~A \/ B`, and at a `\A` over a
  set that is always empty. They don't look inside `IF`, `CASE`, `\E` or an operator with parameters, and can't tell
  that `A \/ B` holds by `A` alone.
- Whether a name in `approved.json` is true. Whoever can write that file can write any name in it.

## Development

```bash
python3 -m pip install --require-hashes -r requirements-dev.txt   # the checkers; the scripts need none
python3 scripts/check.py                       # lint, types, dead code, tests without Java
python3 scripts/check.py full                  # adds the TLC tests, the asset check, 90% coverage per script
python3 evals/make_cases.py                    # regenerate the eval cases
claude plugin eval . --tag trigger --scaffold --ablation none -j 8 --threshold 0
```

| Folder | Holds |
|---|---|
| `skills/`, `commands/` | the skills and `/auspex:spec` |
| `examples/lease/` | a worked greenfield example: design note, requirements, spec, suite, code, traces |
| `scripts/` | `check.py`, `verify_assets.py` (re-checks every shipped model), `grade_run.py` (grades an eval run) |
| `evals/` | eval prompts, fixtures, answer keys and generated cases (`docs/runbooks/run-plugin-evals.md`) |
| `tests/` | standard library unittest; set `AUSPEX_TOOLS` to run the TLC ones |
| `docs/` | the page for programs, decisions, runbooks, and the upstream design record |

Last full check: Dec 23, 2026, on Linux with Python 3.13 and Java 21. Windows passed the asset check on
Dec 12, 2026, before 0.3.0; the scripts of 0.3.0 haven't run there or on macOS yet.

Auspex is young. It is a hard fork of [opum-ai/proof-skills](https://github.com/opum-ai/proof-skills) at commit
`578749f`, without its Lean 4 skill (`docs/adr/0007`). [CHANGELOG.md](CHANGELOG.md) says what changed and how to
upgrade. It stands alone: it doesn't call, import or read the formats of any other tool. To take a fix from
upstream, add `https://github.com/opum-ai/proof-skills.git` as a remote and cherry-pick it.

## License

MIT. See [LICENSE](LICENSE). The original copyright belongs to Opum AI.
