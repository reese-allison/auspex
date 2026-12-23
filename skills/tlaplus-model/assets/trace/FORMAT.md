# Trace format, version 1

What a trace helper writes and `scripts/trace_check.py` reads. A helper in any language that
passes `scripts/trace_conformance.py` can be used; Python, Go, TypeScript and Rust ones sit beside
this page. Each is one file to copy into the project.

## The file

UTF-8, one JSON object per line, each line ended by `\n`. One file is one history that starts in
the spec's initial state. The first line is the header:

```json
{"auspex_trace": 1, "helper": "go", "name": "first test", "run": "9f2c"}
```

`auspex_trace` is the format version. `name` is the name given to `new_trace`, or `""`. `run` copies
`AUSPEX_TRACE_RUN`, or is `""`; `trace_check.py --run` sets it to tell its own traces from old ones.

Every other line is one step:

```json
{"action": "Grant", "args": {"w": "w1"}, "vars": {"holder": "w1", "token": 1}}
```

- `action`: the spec's name for it. `args`: its parameters by the spec's names. Both `args` and
  `vars` are always there, `{}` when empty.
- `vars`: spec variables the code can see after the step. One left out is not compared.
- Values are strings, whole numbers, `true`/`false`, lists and objects. No `null` and no fractions:
  TLA+ has neither, so a helper refuses them. A set is a list with no repeats, sorted.

## Where it goes

| Set | `new_trace(name)` | `step(...)` |
|---|---|---|
| neither | does nothing | does nothing |
| `AUSPEX_TRACE_DIR` | starts `<name>.ndjson` there, emptying an older one | adds to the newest file |
| only `AUSPEX_TRACE` | does nothing | adds to that file, header first if it is new or empty |

With both set and no `new_trace` yet, steps go to `AUSPEX_TRACE`. In a file name, each run of
characters other than letters, digits, `_`, `.` and `-` becomes `_`, then `.` and `_` are trimmed from
both ends; an empty name becomes `trace`. A name already used in this process gets `-2`, `-3` and so on,
so one test can't erase another's trace.

## Order

A step is written whole, under a lock, before `step` returns. Call it inside the code's own critical
section, right after the change, so the order of lines is the order of changes. Tests that run at
the same time in one process share the newest file, so run traced tests one at a time.
