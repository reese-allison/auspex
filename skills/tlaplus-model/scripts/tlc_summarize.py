#!/usr/bin/env python3
"""Turn a TLC run into a short summary a model can act on, instead of the raw log.

It gives the result, the property that failed, the state count and the first
counterexample as a table of what changed at each step. Functions and records are
diffed by key, so `pc = (p1 :> "Read" @@ p2 :> "Acquire")` becomes `pc[p1] = "Read"`
when only p1 moved. Long traces keep their first and last steps, and long values are
clipped. On a parse or evaluation error it gives TLC's error lines and nothing else.

Input, detected from the file:
  * a TLC log: the output of tlc.py or java tlc2.TLC, or a log tlc_check.py saved
  * a results file from `tlc_check.py suite --json`: every failed check is summarized

Usage:
  python tlc_summarize.py run.log [--max-steps 20] [--max-value 100] [--hide var1,var2]
  python tlc_summarize.py results.json

Exit code: 0 when the run (or every check) passed, 1 when it found a violation or an error.
The summary prints either way, so exit 1 is a result, not a crash. 2 when the input is missing.

Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from parse_tlc_trace import State, Step, from_text
from tla_cfg import split_top
from tla_env import SetupError, read_text, run_script, tolerant_output
from tlc_output import classify_log, distinct_states, search_depth, violated_names

EXIT_RE = re.compile(r"RESULT: exit (\d+)")
RESULT_TEXT = {
    "pass": "no error found",
    "safety": "invariant violated",
    "liveness": "temporal property violated",
    "action": "action property violated",
    "deadlock": "deadlock reached",
    "assumption": "an ASSUME is false",
    "assert": "a PlusCal assert failed",
    "eval_error": "TLC hit an evaluation error",
    "parse_error": "the spec doesn't parse",
    "config_error": "the cfg is wrong",
    "timeout": "the run timed out",
    "error": "TLC stopped with an error",
}
EXPLAINED_BY_TLC = {"parse_error", "config_error", "eval_error", "error", "assumption"}
KEY_AND_VALUE = 2
SHOULD_HAVE_TRACE = {"safety", "liveness", "action", "deadlock", "assert"}


@dataclass(frozen=True)
class Limits:
    """How much of a counterexample to print."""

    steps: int = 20
    value: int = 100
    hide: frozenset[str] = field(default_factory=frozenset)


# --------------------------------------------------------------------------- TLC's own message
SKIP_LINE = re.compile(
    r"This was probably caused|See the User Output|The behavior up to this point|"
    r"^Error: The following behavior|^\d[\d,]* states generated|depth of the complete|^Finished|"
    r"^RESULT:|^LOG:|^TRACE:|^\||^Starting|^Running|^Progress|^Computing|^Implied|"
    r"^Semantic processing|^Parsing file|^Picked up|^Checking|^Model checking|^The exception was a |"
    r"SANY2? Version|^Residual stack trace")
STACK_LINE = re.compile(r"\s*(at |java\.|tlc2\.|util\.|\.\.\. \d+ more)")
FIRST_ERROR = re.compile(r"error|Attempted to|\*\*\*", re.I)


def without_states(lines: Iterable[str]) -> Iterator[str]:
    """Drop the state dump: each `State 3:` heading and the lines up to the next blank one."""
    in_state = False
    for line in lines:
        if re.match(r"State \d+:", line):
            in_state = True
        elif in_state:
            in_state = bool(line)
        else:
            yield line


def error_lines(text: str, limit: int = 12) -> list[str]:
    """TLC's own error message, without stack traces, progress lines or the state dump."""
    out: list[str] = []
    started = False
    lines = (line.rstrip() for line in text.splitlines())
    for line in without_states(x for x in lines if not STACK_LINE.match(x)):
        started = started or bool(FIRST_ERROR.search(line))
        if not started or not line.strip() or SKIP_LINE.search(line.strip()):
            continue
        message = line.lstrip(": ").strip()
        if message not in out:
            out.append(message)
        if len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------------- diffing values
def as_map(v: str) -> dict[str, str] | None:
    """Read a TLC function `(a :> 1 @@ b :> 2)` or record `[a |-> 1, b |-> 2]` into a dict."""
    v = v.strip()
    if v.startswith("(") and v.endswith(")") and ":>" in v:
        pairs = [split_top(part, ":>") for part in split_top(v[1:-1], "@@")]
    elif v.startswith("[") and v.endswith("]") and "|->" in v and " EXCEPT " not in v:
        pairs = [split_top(part, "|->") for part in split_top(v[1:-1], ",")]
    else:
        return None
    if any(len(pair) != KEY_AND_VALUE for pair in pairs):
        return None
    return {pair[0]: pair[1] for pair in pairs}


def clip(v: str, n: int) -> str:
    v = " ".join(v.split())
    return v if len(v) <= n else v[: n - 1] + "…"


def changed_keys(name: str, old: str, new: str) -> list[tuple[str, str]] | None:
    """What changed inside a function or record, or None when it can't be read key by key."""
    before, after = as_map(old), as_map(new)
    if before is None or after is None or before.keys() != after.keys():
        return None
    return [(f"{name}[{key}]", value) for key, value in after.items() if before[key] != value]


def diff(prev: State | None, cur: State, max_value: int) -> list[str]:
    out: list[tuple[str, str]] = []
    for name, value in cur.items():
        new = str(value)
        if prev is None or name not in prev:
            out.append((name, new))
            continue
        old = str(prev[name])
        if old != new:
            keys = changed_keys(name, old, new)
            out += [(name, new)] if keys is None else keys
    return [f"{name} = {clip(value, max_value)}" for name, value in out]


# --------------------------------------------------------------------------- the counterexample
def trace_rows(steps: list[Step], limits: Limits) -> list[str]:
    """One table row for each step, with the middle of a long trace left out."""
    rows: list[str] = []
    prev = None
    for s in steps:
        state = {k: v for k, v in s.state.items() if k not in limits.hide}
        what = "; ".join(diff(prev, state, limits.value)) or "(nothing changed)"
        rows.append(f"| {s.number} | `{s.label()}` | {what.replace('|', chr(92) + '|')} |")
        prev = state
    shown = max(1, limits.steps)
    if len(rows) <= shown:
        return rows
    head = min(max(2, shown // 4), shown - 1)  # the last step always shows
    left_out = len(rows) - shown
    return [*rows[:head], f"| … | {left_out} steps left out | |", *rows[head + left_out:]]


def ending(result: str, text: str, names: list[str]) -> str | None:
    """What the last row of the table means."""
    if loop := re.search(r"Back to state (\d+)", text):
        return f"Then the behavior loops back to state {loop.group(1)} forever."
    if re.search(r"State \d+: Stuttering", text):
        return "Then nothing happens forever (stuttering): no step is forced to run."
    if result == "deadlock":
        return "No action is enabled in the last state."
    if result == "safety":
        return f"The last state breaks {', '.join(names) or 'the invariant'}."
    if result == "action":
        return f"The last step breaks {', '.join(names) or 'the action property'}."
    return None


def counterexample(result: str, text: str, names: list[str], limits: Limits) -> list[str]:
    steps = from_text(text) if result != "pass" else []
    if not steps:
        return ["No counterexample found in this log."] if result in SHOULD_HAVE_TRACE else []
    title = (f"Behavior before the error, {len(steps)} states:" if result == "eval_error"
             else f"Counterexample, {len(steps)} states (the first one TLC found):")
    lines = [title, "| # | Action | Changed |", "|---|---|---|", *trace_rows(steps, limits)]
    last = ending(result, text, names)
    return [*lines, last] if last else lines


# --------------------------------------------------------------------------- summary
def summarize_log(text: str, limits: Limits) -> str:
    result = classify_log(text)
    names = violated_names(text)
    code = EXIT_RE.search(text)
    lines = [f"Result: {RESULT_TEXT.get(result, result)}" + (f" (exit {code.group(1)})" if code else "")
             + (f": {', '.join(names)}" if names else "")]
    states, depth = distinct_states(text), search_depth(text)
    if states is not None:
        lines.append(f"States: {states} distinct" + (f", depth {depth}" if depth else ""))
    said = error_lines(text) if result in EXPLAINED_BY_TLC else []
    if said:
        lines += ["TLC said:", *(f"    {line}" for line in said)]
    if result == "eval_error":
        lines.append("An evaluation error isn't a property failure: fix the spec or cfg and run again.")
    return "\n".join([*lines, *counterexample(result, text, names, limits)])


def failed_check(result: dict[str, object], limits: Limits, base: Path) -> list[str]:
    note = f" ({result['note']})" if result.get("note") else ""
    lines = ["", f"## {result['name']}: expected {result['expect']}, got {result['result']}{note}"]
    log = base / str(result.get("log_file") or "")  # a kept evidence folder names logs relative to itself
    return [*lines, summarize_log(read_text(log), limits)] if log.is_file() else lines


def summarize_results(doc: dict[str, object], limits: Limits, base: Path = Path()) -> str:
    passed = bool(doc.get("ok"))
    out = [f"Suite for {Path(str(doc.get('spec', '?'))).name}: {'passed' if passed else 'FAILED'}"]
    results = doc.get("results")
    for r in results if isinstance(results, list) else []:
        if not r.get("ok"):
            out += failed_check(r, limits, base)
    problems = doc.get("audit_problems")
    if isinstance(problems, list) and problems:
        out += ["", "Audit problems:", *(f"- {p}" for p in problems)]
    if passed:
        out.append("Every check met its expectation.")
    return "\n".join(out)


def read_log(path: Path) -> str:
    """The TLC log. tlc.py prints its own short summary with the path of the full log: read that."""
    text = read_text(path)
    named = re.search(r"^LOG:\s+(.+)$", text, re.M)
    if not named or not Path(named.group(1).strip()).is_file():
        return text
    code = EXIT_RE.search(text)
    return read_text(Path(named.group(1).strip())) + (f"\n{code.group(0)}\n" if code else "")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", type=Path, help="a TLC log, or a tlc_check.py --json results file")
    ap.add_argument("--max-steps", type=int, default=20, help="steps to show before cutting the middle")
    ap.add_argument("--max-value", type=int, default=100, help="characters per value before clipping")
    ap.add_argument("--hide", default="", help="comma-separated variables to leave out")
    a = ap.parse_args()
    tolerant_output()
    if not a.input.is_file():
        raise SetupError(f"no such file: {a.input}")
    text = read_log(a.input)
    limits = Limits(a.max_steps, a.max_value, frozenset(h for h in a.hide.split(",") if h))
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        doc = None
    if isinstance(doc, dict) and "results" in doc:
        print(summarize_results(doc, limits, a.input.parent))
        return 0 if doc.get("ok") else 1
    print(summarize_log(text, limits))
    return 0 if classify_log(text) == "pass" else 1


if __name__ == "__main__":
    sys.exit(run_script(main))
