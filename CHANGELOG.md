# Changelog

What a version number promises is in [docs/reference/for-programs.md](docs/reference/for-programs.md#versions).

## 0.3.0 (unreleased)

Install it from its own repository now: `/plugin install auspex --marketplace reese-allison/auspex`.

### New

**Checking a design before the code exists**

- `stage.py` finishes a stage: it runs the checks, writes `stage.json`, and stops with exit 3 when a person has
  to approve or answer something. `/auspex:spec <stage> <concern>` drives it.
- After an edit, `finish` of a later stage redoes a stale purpose and draft first, and bugs are planted again only
  when the behavior, a property or the config changed. A long run says how far it is.
- `finish check` that was stopped goes on where it was, and takes over what you ran with `mutate.py` by hand. What it
  can refuse without TLC it refuses first, in seconds.
- `SPEC.md` gives a reason for each planted bug that nothing caught: for an action, a kind or a pattern at once.
  `finish` lists the reasons with what each covers, and how many bugs have none.
- `approved.json` keeps what a person approved: each property, the behavior, its fairness and the sizes, each with
  a digest of all it rests on. Later checks fail when one changed, and show both versions.
- An approval or an answer needs a name and a source where somebody else can look it up. With nobody to ask there
  is `--assumed`, which is shown wherever the result is shown and never counts under `--strict`.
- `stage.py verify` runs every stage again, believes nothing an earlier run left behind, and takes decisions only
  from the file you name. It is for a program that lets an agent work alone.
- `conform` works while a design is being built in steps: exit 4 means good so far, and names the code, actions
  and properties that aren't there yet.
- Several specs can share one folder of requirement pages. `stage.py status` says what moved and what to do.

**Checking a model**

- `tlc_check.py suite --strict` checks from the spec itself that the properties can fail, and accepts only waivers
  that a person approved. `--evidence DIR` keeps the logs, without TLC's count for each expression.
- `mutate.py run` says first how many bugs it plants and about how long that takes. `"plant_bugs_in"` in
  `checks.json` names the main check they are planted in.
- Tests can log what the code does, and `trace_check.py --run <tests>` replays it through the spec. There are
  helpers for Python, Go, TypeScript and Rust, and `trace_conformance.py` to test one of your own.
- The model-to-code map can name functions (`app/lease.py#LeaseServer.request`), which survive edits above them.
  `correspondence_check.py` checks a map before the code exists (`--handoff`) and finds code that was rewritten
  since (`--compare`).
- A constant in `trace.json` can be a record, a function, a sequence, a range or a set of those. TLC's config has no
  form for them.
- A sample CI job that runs these scripts.

### Fixed

- Hollow or dishonest suites, specs and traces that came out green are refused, some of them only with `--strict`.
  `tests/test_dishonest.py` has each one.
- A model file could run programs on your machine, or make the checks look at another model than the one you read.
  A cloned repo could point a result file at one of your own files. All of these are refused.
- A name in the `constants` of `trace.json` could replace a definition of the spec, or the comparison with the trace
  itself, so that every trace fitted. Only the spec's constants may stand there now, and `Nat` and `Int`.
- A script that crashed could pass for a check that failed, and a stage could then use an older result. A crash
  ends with 2 now, and old results are removed before a run.
- `mutate.py` waited 300 seconds for each mutant without an end, and ran far more of them than it needed.
- `tlc.py --sany-only` said ok to a formula of the wrong level (a prime in an invariant).
- With Java 8 on the PATH, Auspex blamed the spec. It now names the Java it needs.
- `COMMUNITY_MODULES_JAR` is read like `TLA2TOOLS_JAR`, and "not found" names the variables to set.
- The TLA+ jars come from an address that can't change, and are checked against a fixed SHA-256.
- The three skill descriptions are valid YAML and within 1,024 characters.

### Upgrading from 0.2.0

A suite that passed may fail now. Each problem names the waiver that lets it go; a waiver needs a reason. What to
look for in `checks.json` and the spec:

| Now refused | Do this |
|---|---|
| a witness without `expect`, or a mutant without one | say which failure it must cause |
| `mutate` on a main check or a witness | make it a mutant |
| a mutant that edits a property, or a definition it uses | change the behavior instead |
| `targets` naming a property that didn't break | name the one that did |
| a witness or mutant that fails in the first state | pick a case that takes a step to reach |
| an action no main check ever takes | raise the sizes, or waive `action:<name>` |
| `CONSTRAINT`, `ACTION_CONSTRAINT` or `VIEW` in a main check | waive `narrowed:<check>`; witnesses and mutants need the same constraint |
| a cfg line `A <- B` where `A` isn't a constant | waive `swap:<A>` |
| no property with `<>`, `~>` or fairness | add one, or waive `liveness` |
| `"jar"`, or unusual `java_opts` | drop them, or pass `--allow-host-access` |
| `tlc_args` that write files or take no plain value, and a `timeout` above 3600 | see `check-recipes.md`, section 9 |
| `cites.requirements` that names a folder above the suite | name the folder of the pages |
| `==`, `=>` and other operators written in Unicode, or a `---- MODULE` line in a comment | write ASCII; take the line out |

Other changes a program may notice:

- Every script exits 2 when it couldn't run or crashed. `mutate.py run` does when it judged nothing.
- `mutate.json` says `survived` in lower case. In `suite.json`, `targets` is always a list, and a broken action
  property has the result `action`.
- `trace_check.py --json` prints an object; the list it used to print is in `results`. The replay has to use the
  spec and the next-state relation that the main checks use, and `constants` may name only the spec's constants,
  `Nat` and `Int`.
- `doctor.py` exits 1 when Java or a jar is missing.
- A spec that loads `Json`, `IOUtils` or another module that touches the machine needs `--allow-host-access`, in
  `tlc.py` too.
- `tla2tools.jar` beside the spec is no longer used, and a jar that isn't the pinned build is named; under
  `--strict` it needs the waiver `tools:unpinned`.
- `setup_tla.py --nightly` is gone. Run `setup_tla.py` once to get the pinned jars.
- Old trace files still replay, but `--run` wants the new helper.

## 0.2.0 (2026-12-13)

First version under the name Auspex: a hard fork of opum-ai/proof-skills 0.1.1 without the Lean
skill, with Python scripts in place of bash, the check suite, `mutate.py`, `tlc_summarize.py`, five
greenfield stages, trace replay and a worked lease example.
