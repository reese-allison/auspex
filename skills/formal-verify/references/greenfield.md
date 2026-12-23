# Greenfield stages: check a design before the code exists

Use this when there is no code yet, or a design has to be checked before a rewrite: requirements, a design
doc, an RFC, an ADR, a whiteboard protocol. There are five stages, run in order, or one at a time with
`/auspex:spec <stage> <concern>`. You do the thinking and the writing; `stage.py` runs the checks and
decides whether a stage is done.

`<skill>` stands for the folder of the `formal-verify` skill. Write the full path in every command; shell
variables don't last from one call to the next. On Windows, use `python`.

```bash
python3 <skill>/scripts/stage.py status formal/<concern>           # what is done, stale or waiting; what is next
python3 <skill>/scripts/stage.py finish formal/<concern> <stage>   # check the stage, write stage.json and log.md
python3 <skill>/scripts/stage.py ask    formal/<concern> --question ... --choice ... --choice ... --story ...
```

## What `finish` wants

| Stage | It passes when |
|---|---|
| purpose | `SPEC.md` has no template text left, every property cites a requirement that has a page, and every `must` is cited or listed as left out |
| draft | the spec parses, and each property in the table is defined, cites the same IDs in the spec, is checked by a main check and is named in `purpose.properties` of `checks.json` |
| check | every main check passes and leaves no states out, every witness is reached, every property has a caught mutant that names it in `targets`, no action is dead, the left side of each `=>` and `~>` happens, and the fairness can be met |
| handoff | every action and variable has a row in `CORRESPONDENCE.md`, and `trace.json` fits the spec |
| conform | every mapped function is there and logs its action, every trace is a run the spec allows, and every action shows up in one |

At purpose, check and handoff a person also approves what is new or changed.

Exit codes: 0 passed; 1 something is wrong, so fix what it reports and run it again; 2 it couldn't run; 3 a
person has to decide; 4 (`conform` only) good so far, and part of the design isn't built yet. Never edit
`stage.json`, `approved.json`, `log.md` or `evidence/` yourself.

After an edit, run `finish` for the stage you are on. It finishes a stale purpose and draft again first, and
stops there if one of them fails or needs approval. `finish check` can run for many minutes, and says on stderr
how far it is, and before it plants bugs how many and about how long: give the call a long time limit, or run it
in the background. What it can refuse without TLC comes first, in seconds. `--workers N` leaves cores for other
work. When it is stopped, or waits for an approval, the next one goes on where it was, as long as no file changed.
It plants bugs again only when the behavior, a property or the config changed. `--again` runs everything.

## Stopping

Exit code 3 means a person must decide: `stage.json` lists what to approve, with the old and new wording when
an approved thing changed, and `questions.json` what to answer. With a user, show them that list and ask. Say
in plain words what each definition allows and forbids, and where it is narrower than its meaning; they may
never have read TLA+. Once they have said yes, record it with
`stage.py approve formal/<concern> --by <name> --source <where>` or
`stage.py answer formal/<concern> Q1 a --by <name> --source <where>`, then run `finish` again. The source is
where somebody else can look the decision up: a commit, a link to a comment, a ticket, "chat of Dec 23".

With no user, end your turn there. The script can't tell who runs it, so this rests on you: approve nothing in
someone else's name, and never edit a question to make it go away. Only when you were told to go on without a
person, use `--assumed` in place of `--by`, and pick the reading that keeps the requirement strongest. Every
result then says that nobody approved it, it can't grant a waiver, and it doesn't count under
`finish --strict`.

## Files

Everything for a concern sits flat in `formal/<concern>/`: `SPEC.md`, one spec file with its properties in it,
the configs, `checks.json`, `CORRESPONDENCE.md`, `trace.json`, and what the scripts write. No `tla/` folder and
no `Properties.tla`. A worked run is in `<skill>/../../examples/lease/`: read `Lease.tla` and `checks.json` in
its `formal/lease/`, and open the rest only when a stage needs its shape.

**Requirement pages** are one Markdown file per requirement, named by its ID (`REQ-1.md`), in `req/` at the
repo root or where the project keeps them. If there are none, stage 1 writes one per requirement from
`<skill>/assets/REQ.md`. The level is `must`, `should` or `may` as the source says; a plain statement of fact
("a seat must never", "every job ends") is `must`. Never edit a page Auspex did not write; a requirement found
later gets a new page.

*Which pages are yours.* A page belongs to a spec when `SPEC.md` names it (on the `Requirements:` line, in the
property table or as left out), or when its front matter says `concern: <concern>`. When the `Requirements:`
line names a folder and no IDs, every page in that folder belongs too, except one whose `concern:` names
another spec. Other pages can come and go without making anything stale. When a result does go stale,
`stage.py status` names the page and says what to do.

*What counts on a page* is its `level`, its text, and `status: retired`, which means it asks for nothing any
more. Every other field, and any other status (`status: built`), is bookkeeping: it may change after the
approval.

## 1. Purpose

Write `SPEC.md` from `<skill>/assets/SPEC.md`:

- The `Requirements:` line names the folder as seen from this one (`../../req`), and each ID, unless the folder
  is this concern's own.
- The actors, state and messages, and each failure assumption (crash, loss, duplication, reordering, clock
  skew, pauses) as a line the user can strike. Wrong ones are the most common mistake in a design spec. Add
  anything the notes leave out that the model must decide.
- The property table: name, kind, plain meaning, requirement IDs. Write each property about what really
  happens (money charged, text read), not about what the system records: one that repeats a guard in the
  design can't find a gap in it. A `must` no property covers is listed as left out, with the reason.
- A page often makes two promises ("a customer can cancel, and only their own hold"). Give each its own
  property, or list the half nothing checks as left out: "REQ-5 in part: ...". A permission ("can", "at any
  time") needs at least a witness that the step happens in the hard case.
- Each fact the notes leave out, asked with `stage.py ask` and never guessed at. When two items contradict each
  other, or an item looks wrong, don't ask yet and don't fix it. Write it in `SPEC.md` under Open questions as
  "suspected". Stage 2 models it as written, and stage 3 asks with the counterexample.

## 2. Draft

Model the design as the notes have it, also where you think it is wrong. The first check is supposed to fail
there.

Follow the loop in the `tlaplus-model` skill. Take action names from requirement verbs. Put `\* @cite REQ-n`
above every property, with the IDs the table gives it. Choose variables the code can log later ("Loggable
state" in `tlaplus-model/references/trace-validation.md`), and give each a finite range in `TypeOK`, so that a
mutant which removes a bound stops. Write `checks.json` from `tlaplus-model/assets/suite/checks.template.json`,
with:

- a main check with safety and liveness, its config in a file. `mutate.py` plants its bugs in the first main
  check with a `cfg` file, or in the one `"plant_bugs_in": "<name of the check>"` names. That is one TLC run for
  each guard and each update, so keep it under about 10,000 states. Leave one of each fault in it, and give a
  limit the notes name (3 tries) its real value if you can: a bug about a fault that never happens survives,
- a larger safety-only main check,
- a witness for each fault assumption (a paused worker, a lost message),
- a mutant per property that changes the behavior and leaves the property alone, and an unfair one per
  liveness property. For an action property use `"expect": "action"`.

*When one of each fault doesn't fit in 10,000 states*, keep the faults and the liveness property, and let the model
be bigger: planting takes about the time of one run of it for each bug (`mutate.py list` counts them), and has to
be paid once. If that is too long, allow one fault in all in place of one of each kind, then make the data smaller,
and write a mutant by hand, against a larger main check, for what no longer happens. Don't plant the bugs in a
safety-only check to save time: every dropped fairness survives there.

A set that steps are taken for (`\E w \in Workers : Step(w)`) needs two members, whether it is a constant or a
variable like the open requests. A role may have one (`Old = {s1}`), if its member also acts in a bigger set.

## 3. Check

`finish` runs the suite with `--strict`, then `mutate.py`. On a failure run
`python3 <skill>/../tlaplus-model/scripts/tlc_summarize.py formal/<concern>/evidence/suite.json`, never read the
raw log, and decide which it is:

- *A spec mistake*: the spec doesn't say what the requirements say. Fix it, three rounds at most, then stop and
  report.
- *A design gap*: it does, and a bad thing still happens. Never close one with a quiet edit, a new fairness
  condition or a constraint. Ask, with `--log` for the counterexample and a story in domain words. Once
  answered, record the decision in `SPEC.md`, change the spec, and add a mutant that undoes exactly that
  decision. Check that the fix people would try first fails too.

When the suite first passes, run
`python3 <skill>/../tlaplus-model/scripts/mutate.py run formal/<concern>/<Spec>.tla --cfg MC.cfg` yourself and
read the survivors before `finish`, which takes over the verdicts of that run as long as the behavior, the
properties and the config stay the same. A property they show is missing costs one run now. After `finish check`
it costs the whole stage again, and a new approval if the purpose names it. Settle the wording of the assumptions,
and whether code can log each action's parameters, before that run too.

Ask for a waiver only when a rule can't apply: put its key and the reason under `waivers` in `checks.json`, and
a person decides.

Read each surviving mutant, and add the property it shows is missing, or say in `SPEC.md` under `## Survivors` why
it is harmless. A bullet names what it speaks for in backticks, then a colon and the reason:

```markdown
- `Release`, `assign Expire`: no requirement is about releasing.       <!-- an action; a kind in an action -->
- `/log' = /`: a history variable that only a witness reads.           <!-- a pattern in the changed line -->
- `m14`: refusing when the lease is free is allowed by REQ-3.          <!-- one bug; its number moves with edits -->
```

The kinds are `guard`, `assign`, `compare` and `fairness`. `finish` lists each reason with the bugs it covers, and
how many have none: it passes all the same, so tell the person. One reason for many bugs is only right when it is
true of each of them. A mutant TLC couldn't judge (an evaluation error, or out of time) shows nothing either way.
Then fill in the results in the report shape of the `tlaplus-model` skill.

## 4. Handoff

Write `CORRESPONDENCE.md` from `<skill>/assets/CORRESPONDENCE.md`: a row for each action, naming the function
that will own it (`app/lease.py#LeaseServer.request`), and for each variable. An action no code takes has the
kind `environment`: a crash, a timeout, and the step that lets a finished system stand still.

Write `trace.json` with constants that include every id the tests use, and the environment actions under
`free_actions`. Say which `step()` call goes where, using the helper for the project's language
(`tlaplus-model/assets/trace/`, and `tlaplus-model/references/trace-validation.md`). `finish` names a constant
that differs from every main check: a larger size is fine, a switch that turns a rule off is not. Write seed tests against
the functions the map names, one per witness and one per decision; they fail until the code exists.

The approval here freezes the definitions, the behavior and the sizes: later checks fail if any of them
changes.

## 5. Conform

Once the code exists, or a first part of it, from the repo root:

```bash
python3 <skill>/scripts/stage.py finish formal/<concern> conform --run <the test command>
```

It runs the tests with tracing on, replays every trace, and fails on a step the spec refuses, an action no
trace shows, or a mapped function that is gone or never logs its action. Each test starts its own trace with
`new_trace()`. Add a `\* src: path#function` tag above each action, and read each mapped function once: a trace
shows only what the code chose to log.

A design may be built in steps. While a mapped function isn't there yet, `finish` judges the rest and exits 4,
with the actions and properties that are not built yet by name. A property counts as not built while an action
that changes what it reads is missing, and a liveness property while any action is. Pass `--run` the tests of
the part that is there. A function that was there at an earlier `conform` and is gone fails.

## Done

`stage.py status` says that nothing is next. `SPEC.md` is the report of these stages; `findings.json` and the
Artifact page are for bug hunts. Coding is not a stage: any coding agent works from the handoff, naming the
requirement IDs and actions each task implements. Offer the CI guard (`workflows.md`) once the code conforms.
