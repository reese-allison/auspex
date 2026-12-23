#!/usr/bin/env python3
"""Turn a TLC counterexample into a step list with changed variables and code pointers.

Input (auto-detected):
  * JSON written by `tlc -dumpTrace json cex.json`   (preferred: exact action names + params)
  * TLC's plain text output (stdout of a failing run) (fallback)

Code pointers: for each action, the spec is scanned for a `\\* src: path:lines` comment
on the line above the action's definition, on the definition line itself, or inside
its body. Pass the spec with --spec (defaults to the module named in the trace, looked
up next to the trace file).

Usage:
  parse_tlc_trace.py cex.json [--spec Spec.tla] [--format md|json] [--hide var1,var2]
  parse_tlc_trace.py tlc-output.txt --format md

The JSON output matches the `trace` array of formal-verify/assets/findings.schema.json.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tla_env import SetupError, read_text, run_script, tolerant_output

SRC_TAG = re.compile(r"\\\*\s*src:\s*(\S+)")
TEXT_STATE = re.compile(r"^State (\d+): <(.+?)>\s*$")
TEXT_STUTTER = re.compile(r"^State (\d+): Stuttering\s*$")
TEXT_BACK = re.compile(r"^Back to state (\d+)(?:: <(.+?)>)?\s*$")
TEXT_ACTION = re.compile(r"^(\w+)(?:\((.*?)\))?\s+line (\d+), col \d+ to line (\d+), col \d+ of module (\w+)")
TEXT_ONLY_VARIABLE = re.compile(r"^([A-Za-z_]\w*) = (.*)$")  # one-variable spec: no "/\ "
DEF_RE = re.compile(r"^(\w+)\s*(?:\([^)]*\))?\s*==")
COMMENT_RE = re.compile(r"^\s*(\\\*|\(\*|\*)")

SrcTags = dict[tuple[str, str], str]  # (module, operator) -> path:lines
State = dict[str, object]


class Raw(str):
    """A value already in TLA+ text form (from TLC's text output)."""

    __slots__ = ()


@dataclass
class Step:
    """One state of a counterexample and the action that led to it."""

    number: int
    action: str
    state: State = field(default_factory=dict)
    params: str = ""
    module: str | None = None

    def label(self) -> str:
        return f"{self.action}({self.params})" if self.params else self.action


# --------------------------------------------------------------------------- values
def tla_value(v: object) -> str:
    """Render a JSON-decoded TLC value compactly, close to TLA+ syntax."""
    if isinstance(v, Raw):
        return str(v)
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, str):
        return json.dumps(v)
    if isinstance(v, list):
        return "<<" + ", ".join(tla_value(x) for x in v) + ">>"
    if isinstance(v, dict):
        return "[" + ", ".join(f"{k} |-> {tla_value(x)}" for k, x in v.items()) + "]"
    return str(v)


def changed(prev: State | None, cur: State) -> dict[str, str]:
    if prev is None:
        return {k: tla_value(v) for k, v in cur.items()}
    out = {}
    for k, v in cur.items():
        old = prev.get(k)
        if old == v:
            continue
        if isinstance(v, dict) and isinstance(old, dict):
            keys = [f"{key} |-> {tla_value(x)}" for key, x in v.items() if old.get(key) != x]
            out[k] = ", ".join(keys) + " (changed keys)"
        else:
            out[k] = tla_value(v)
    return out


# --------------------------------------------------------------------------- code pointers
def index_file(path: Path) -> dict[str, str]:
    """Map operator name -> src tag for one module. A tag belongs to a definition if it is
    in the contiguous comment block directly above it, or on/inside its body."""
    lines = read_text(path).splitlines()
    defs = [(i, m.group(1)) for i, line in enumerate(lines) if (m := DEF_RE.match(line))]
    idx: dict[str, str] = {}
    for n, (i, name) in enumerate(defs):
        start = i
        while start > 0 and COMMENT_RE.match(lines[start - 1]):
            start -= 1
        end = defs[n + 1][0] if n + 1 < len(defs) else len(lines)
        while end - 1 > i and COMMENT_RE.match(lines[end - 1]):
            end -= 1                      # trailing comment block belongs to the next definition
        # Read upward from the definition first: the nearest tag above wins.
        for line in lines[start:i][::-1] + lines[i:end]:
            if m := SRC_TAG.search(line):
                idx[name] = m.group(1)
                break
    return idx


def src_index(spec: Path | None) -> SrcTags:
    """Map (module, operator) -> src tag across every .tla file next to the spec, so tags
    are found even when the checked root module EXTENDS the spec that holds them."""
    if not spec or not spec.parent.is_dir():
        return {}
    return {(f.stem, name): tag
            for f in sorted(spec.parent.glob("*.tla")) if "_TTrace_" not in f.name
            for name, tag in index_file(f).items()}


def lookup(idx: SrcTags, module: str | None, name: str) -> str | None:
    if module and (module, name) in idx:
        return idx[(module, name)]
    hits = {tag for (_, operator), tag in idx.items() if operator == name}
    return hits.pop() if len(hits) == 1 else None


# --------------------------------------------------------------------------- reading a trace
def as_object(v: object) -> dict[str, object]:
    if not isinstance(v, dict):
        raise TypeError(f"expected a JSON object, not {type(v).__name__}")
    return v


def as_list(v: object) -> list[object]:
    if not isinstance(v, list):
        raise TypeError(f"expected a JSON list, not {type(v).__name__}")
    return v


def numbered_state(v: object) -> tuple[int, State]:
    """A `[n, {variables}]` pair of a -dumpTrace file."""
    number, state = as_list(v)
    if not isinstance(number, int):
        raise TypeError("a state needs a number")
    return number, as_object(state)


def json_step(entry: object) -> Step:
    """One `[before, {name, location, context, parameters}, after]` action of a -dumpTrace file."""
    _, raw_meta, after = as_list(entry)
    meta = as_object(raw_meta)
    context = as_object(meta.get("context") or {})
    names = [str(p) for p in as_list(meta.get("parameters") or [])]
    module = as_object(meta.get("location") or {}).get("module")
    number, state = numbered_state(after)
    return Step(number, str(meta.get("name", "?")), state,
                ", ".join(tla_value(context[p]) for p in names if p in context),
                str(module) if module else None)


def from_json(doc: dict[str, object]) -> list[Step]:
    cex = as_object(doc.get("counterexample", doc))
    actions = as_list(cex.get("action") or [])
    if actions:
        _, first = numbered_state(as_list(actions[0])[0])
        return [Step(1, "Init", first), *map(json_step, actions)]
    states = [numbered_state(s) for s in as_list(cex.get("state") or [])]
    return [Step(number, "?" if number > 1 else "Init", state) for number, state in states]


class TextTrace:
    """Reads the behavior TLC prints, one line at a time."""

    def __init__(self) -> None:
        self.steps: list[Step] = []
        self.current: Step | None = None
        self.last_var: str | None = None

    def add(self, step: Step, *, open_state: bool) -> None:
        self.steps.append(step)
        self.current = step if open_state else None
        self.last_var = None

    def heading(self, line: str) -> bool:
        """Read a line that starts or repeats a state. False when it is something else."""
        if m := TEXT_STUTTER.match(line):      # liveness: the behavior stops changing here
            prev = self.steps[-1].state if self.steps else {}
            self.add(Step(int(m.group(1)), "Stuttering", dict(prev)), open_state=False)
        elif m := TEXT_BACK.match(line):       # liveness: the behavior loops back to an earlier state
            number = int(m.group(1))
            target: State = next((s.state for s in self.steps if s.number == number), {})
            action = TEXT_ACTION.match(m.group(2) or "")
            back = f"back to state {number}"
            self.add(Step(len(self.steps) + 1, f"{action.group(1)}, {back}" if action else back,
                          dict(target), module=action.group(5) if action else None), open_state=False)
        elif m := TEXT_STATE.match(line):
            self.add(self.state_step(int(m.group(1)), m.group(2)), open_state=True)
        else:
            return False
        return True

    @staticmethod
    def state_step(number: int, label: str) -> Step:
        if m := TEXT_ACTION.match(label):
            return Step(number, m.group(1), params=m.group(2) or "", module=m.group(5))
        return Step(number, "Init" if label.startswith("Initial predicate") else label.split(maxsplit=1)[0])

    def value(self, line: str) -> None:
        """Read a `/\\ x = 1` line of the current state, or the next line of a long value."""
        if self.current is None:
            return
        state = self.current.state
        only = None if state else TEXT_ONLY_VARIABLE.match(line)
        if line.startswith("/\\ ") and " = " in line:
            name, text = line[3:].split(" = ", 1)
            self.last_var = name.strip()
            state[self.last_var] = Raw(text.strip())
        elif only:
            self.last_var = only.group(1)
            state[self.last_var] = Raw(only.group(2).strip())
        elif line.startswith("  ") and self.last_var:
            state[self.last_var] = Raw(f"{state[self.last_var]} {line.strip()}")
        elif not line.strip() and state:
            self.current = None


def from_text(text: str) -> list[Step]:
    trace = TextTrace()
    for raw in text.splitlines():
        line = raw.rstrip()
        if not trace.heading(line):
            trace.value(line)
    return trace.steps


def read_steps(text: str) -> list[Step]:
    """The steps of a counterexample, from a -dumpTrace JSON file or TLC's own output."""
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        doc = None
    # Only a JSON object can be a -dumpTrace file; anything else is read as TLC text.
    if isinstance(doc, dict):
        try:
            return from_json(doc)
        except (TypeError, IndexError, ValueError):  # some other JSON
            return []
    return from_text(text)


# --------------------------------------------------------------------------- writing it out
def trace_items(steps: list[Step], srcs: SrcTags, hide: set[str]) -> list[dict[str, object]]:
    """The steps in the shape of findings.schema.json's `trace` array."""
    out: list[dict[str, object]] = []
    prev = None
    for s in steps:
        state = {k: v for k, v in s.state.items() if k not in hide}
        item: dict[str, object] = {"step": s.number, "action": s.label(), "changed": changed(prev, state)}
        if s.params:
            item["actor"] = s.params
        if tag := lookup(srcs, s.module, s.action):
            item["code"] = tag
        out.append(item)
        prev = state
    if out:
        out[-1]["violation"] = True   # TLC reports the violating state last (safety)
    return out


def markdown(items: list[dict[str, object]]) -> str:
    rows = ["| # | Action | Code | Changed |", "|---|---|---|---|"]
    for item in items:
        values = item["changed"] if isinstance(item["changed"], Mapping) else {}
        what = "; ".join(f"`{k}` = {v}" for k, v in values.items()) or "(stutter)"
        what = what.replace("|", "\\|")  # keep TLA+ `|->` from splitting table cells
        mark = " ⚠" if item.get("violation") else ""
        rows.append(f"| {item['step']} | `{item['action']}`{mark} | {item.get('code', '')} | {what} |")
    return "\n".join(rows)


def trace_table(text: str, spec: Path) -> str | None:
    """The counterexample in `text` as a Markdown table, or None when there is none."""
    steps = read_steps(text)
    return markdown(trace_items(steps, src_index(spec), set())) if steps else None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("trace", type=Path)
    ap.add_argument("--spec", type=Path)
    ap.add_argument("--format", choices=["md", "json"], default="md")
    ap.add_argument("--hide", default="", help="comma-separated variables to omit (auxiliary vars)")
    args = ap.parse_args()

    tolerant_output()
    if not args.trace.is_file():
        raise SetupError(f"no such file: {args.trace}")
    steps = read_steps(read_text(args.trace))
    if not steps:
        print("no counterexample found in input", file=sys.stderr)
        return 1
    module = next((s.module for s in steps if s.module), None)
    spec = args.spec or (args.trace.parent / f"{module}.tla" if module else None)
    items = trace_items(steps, src_index(spec), {h for h in args.hide.split(",") if h})
    print(json.dumps(items, indent=2) if args.format == "json" else markdown(items))
    return 0


if __name__ == "__main__":
    sys.exit(run_script(main))
