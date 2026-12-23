# CI guards and drift detection

A spec that runs only once rots. Two mechanisms keep it alive:
- **CI** re-checks the model on every change.
- **Drift detection** re-checks that the model still describes the code.

## Config tiers

| Tier | When | Budget | Contents |
|---|---|---|---|
| fast | every PR touching mapped files | < 2 min | smallest bounds that still catch every past bug; all safety invariants; bug-mode configs that must fail |
| deep | nightly | < 60 min | larger bounds, liveness configs, simulation with `-depth 100` |

## GitHub Actions

The job runs Auspex's own scripts from a tagged copy. They install the pinned jars, refuse a spec that could run
programs on the runner, and never count a crash as a check that failed as planned. Don't start `java` on a spec
from a pull request yourself: TLC runs what the spec tells it to.

```yaml
name: tla
on:
  pull_request:
    paths: ["formal/**", "src/**"]        # narrow to the files in CORRESPONDENCE.md
permissions:
  contents: read
jobs:
  tlc:
    runs-on: ubuntu-latest
    timeout-minutes: 20
    env:
      TLA: .auspex/skills/tlaplus-model/scripts
      FV: .auspex/skills/formal-verify/scripts
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with: { persist-credentials: false }
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with: { repository: reese-allison/auspex, ref: v0.3.0, path: .auspex, persist-credentials: false }
      - uses: actions/setup-java@d1374f8ac74474200d16ef8ecee22c7ae7a51880 # v6.3.0
        with: { distribution: temurin, java-version: "21" }
      - run: python3 $TLA/setup_tla.py
      # a greenfield concern: the suite, the tests' traces, and mapped code that was rewritten or is gone
      - run: python3 $TLA/tlc_check.py suite formal/<concern>/checks.json --strict
      - run: python3 $TLA/trace_check.py formal/<concern>/trace.json --all-actions --run <the test command>
      - run: python3 $FV/correspondence_check.py formal/<concern> --compare formal/<concern>/evidence/code.json
      # a bug hunt's spec: the fix has to pass, and without it the bug has to be found
      - run: python3 $TLA/tlc_check.py run formal/<concern>/tla/<Spec>.tla --cfg MC.cfg --expect pass
      - run: python3 $TLA/tlc_check.py run formal/<concern>/tla/<Spec>.tla --cfg MC_bug.cfg --expect violation
```

Keep the lines for the kind of concern you have. `suite` compares the spec with what a person approved in
`approved.json` beside it, so protect that file with a code owner: whoever can change it in the same pull
request can approve their own change.

## Drift detection

`<skill>/scripts/correspondence_check.py formal/` checks every map in the repo. It:
- reads the `src:` tags in `.tla` and `.qnt` files and the CORRESPONDENCE.md rows,
- fails if a mapped file or function is missing, a line range runs past the end of the file, or a
  `\* src:` comment holds a path it can't read (one with a space, for example),
- with `--compare <file from --record>`, fails if a mapped function was rewritten,
- with `--partial`, lets a function be missing that never was there, while the design is still being built,
- with `--since <git-ref>`, lists mapped files changed since that ref, so the PR author must
  confirm the model still matches.

Whether rewritten code still does what the model says needs one of:
- **trace validation:** implementation logs replayed through the spec
  (`tlaplus-model/references/trace-validation.md`). This is the strongest option and runs continuously.
- **model-based testing:** traces generated from the spec drive the real code
  (`quint run --mbt`, or TLC `-simulate` plus a driver).
- **review:** the PR template asks "Does this change behavior described in `formal/*/CORRESPONDENCE.md`?"

## PR nudge

CODEOWNERS entry for mapped paths, or a PR template checkbox:
```
- [ ] This PR touches files listed in formal/*/CORRESPONDENCE.md → spec updated / not needed because …
```
