# Driving Auspex from a program

Each greenfield stage ends with `skills/formal-verify/scripts/stage.py finish <folder> <stage>`,
which runs the checks and writes `stage.json` (schema: `skills/formal-verify/assets/stage.schema.json`).

| Exit | `state` | Means |
|---|---|---|
| 0 | `passed` | all good |
| 1 | `failed` | something is wrong; `why` says what |
| 2 | nothing written | it couldn't run |
| 3 | `waiting` | a person has to approve or answer something |
| 4 | `partial` | `conform` only: what is built is right so far, and `not_built` names the rest |

`stage.py status --json` says which results are stale, what moved and what to do about it (`changes`),
and which stage is next.

## What an approval is worth

`approve` and `answer` want a name and a source that somebody else can look up, such as a commit, a
link to a comment or a ticket: `--by ann --source "PR 12"`. `stage.json` lists them under `decisions`.
With nobody to ask there is `--assumed`: it is shown wherever the result is shown, `assumed` lists it,
and `finish --strict` doesn't count it. An answer counts only from `approved.json`, so an edit to
`questions.json` answers nothing.

Auspex can't tell a person from an agent, and it doesn't prevent any of this:

- An agent with a shell can put a person's name on an approval, and can write `approved.json`,
  `stage.json` and `evidence/` by hand. Nothing checks that a name or a source is true.
- It can leave a question unasked. A question that vanishes is noticed only while `stage.json` still
  lists it.
- The tests that `conform` runs, and the scripts themselves where it can write them, are its own.

Files an agent can edit prove nothing about that agent. A program that lets one work unattended keeps the
people's decisions in a file the agent can't write, and has every stage run again at the end, on a clean
checkout and with its own copy of Auspex:

```bash
stage.py approve formal/<concern> --by <name> --source <where> --approved FILE   # and answer, the same way
stage.py verify  formal/<concern> --approved FILE --to handoff                   # or conform: leave --to out, add --run
```

`verify` drops the results in `stage.json` and `evidence/`, runs each stage under `--strict`, and stops at the
first that doesn't pass. Go by its exit code, and look the sources up. What it can't see:

- a question that was never asked, or one deleted from both `questions.json` and `stage.json`. Put your own last
  copies of the two back first,
- a function that was there at an earlier `conform` and is gone now. It counts as not built yet: exit 4.

In a repo without such a program, have a person commit `approved.json`, and protect it with code owners.

## Versions

Versions follow [semver](https://semver.org); below 1.0, a breaking change raises the middle number.
Every JSON document the scripts write for a program has `"format": 1`: `stage.json`,
`approved.json`, `questions.json`, and the `--json` output of `tlc_check.py suite`, `mutate.py`,
`trace_check.py`, `correspondence_check.py` and `doctor.py`. So do the trace files. Removing or renaming a
key, changing its type or what a value means, or changing what an exit code means is breaking: it
raises `format` and gets a line under "Upgrading" in the changelog. New keys, new waiver keys, new
wording in messages, a new exit code and a new value of `result`, `state` or `status` are not, so
ignore keys you don't know, don't match on text, and take an exit code you don't know for a failure. A new rule
that can fail a suite which passed before is breaking for the version, not for the format.
