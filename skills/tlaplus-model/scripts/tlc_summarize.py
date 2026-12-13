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
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from parse_tlc_trace import from_text  # noqa: E402

EXIT_RE = re.compile(r"RESULT: exit (\d+)")
RESULT_TEXT = {
    "pass": "no error found",
    "safety": "invariant violated",
    "liveness": "temporal property violated",
    "deadlock": "deadlock reached",
    "assumption": "an ASSUME is false",
    "assert": "a PlusCal assert failed",
    "eval_error": "TLC hit an evaluation error",
    "parse_error": "the spec doesn't parse",
    "config_error": "the cfg is wrong",
    "timeout": "the run timed out",
    "error": "TLC stopped with an error",
}


# --------------------------------------------------------------------------- reading TLC output
def classify(text: str) -> str:
    """Classify a TLC log by its messages (the exit code isn't always in the log)."""
    if "Model checking completed. No error has been found." in text:
        return "pass"
    if re.search(r"Invariant \S+ is violated", text):
        return "safety"
    if re.search(r"Temporal propert(y|ies) .*(was|were) violated", text) or "Action property" in text:
        return "liveness"
    if "Deadlock reached." in text:
        return "deadlock"
    if re.search(r"Assumption .* is false", text):
        return "assumption"
    if "The first argument of Assert evaluated to FALSE" in text or "Assertion failed" in text:
        return "assert"
    if "TIMEOUT after" in text:
        return "timeout"
    if re.search(r"Parse Error|\*\*\* Errors: [1-9]|Semantic error", text):
        return "parse_error"
    if re.search(r"Error: (TLC found an error in the configuration|The configuration file)"
                 r"|specified in the configuration file|is not defined in the specification", text):
        return "config_error"
    if "Error:" in text or "Attempted to" in text:
        return "eval_error"
    return "error"


def violated(text: str) -> list[str]:
    names = re.findall(r"Invariant (\S+) is violated", text)
    names += re.findall(r"Temporal property (\S+) was violated", text)
    for grp in re.findall(r"Temporal properties (.+?) were violated", text):
        names += [n.strip() for n in re.split(r",|\band\b", grp) if n.strip()]
    names += re.findall(r"Action property (\S+)", text)
    return list(dict.fromkeys(names))


def last_int(pattern: str, text: str) -> int | None:
    m = re.findall(pattern, text)
    return int(m[-1].replace(",", "")) if m else None


SKIP_LINE = re.compile(
    r"This was probably caused|See the User Output|The behavior up to this point|"
    r"^Error: The following behavior|^\d[\d,]* states generated|depth of the complete|^Finished|"
    r"^RESULT:|^LOG:|^TRACE:|^\||^Starting|^Running|^Progress|^Computing|^Implied|"
    r"^Semantic processing|^Parsing file|^Picked up|^Checking|^Model checking|^The exception was a |"
    r"SANY2? Version|^Residual stack trace")


def error_lines(text: str, limit: int = 12) -> list[str]:
    """TLC's own error message, without stack traces, progress lines or the state dump."""
    out, grab, in_state = [], False, False
    for line in text.splitlines():
        s = line.rstrip()
        if re.match(r"\s*(at |java\.|tlc2\.|util\.|\.\.\. \d+ more)", s):
            continue
        if re.match(r"State \d+:", s):
            in_state = True
            continue
        if in_state:
            in_state = bool(s)
            continue
        if not grab and re.search(r"error|Attempted to|\*\*\*", s, re.I):
            grab = True
        if not grab or not s.strip() or SKIP_LINE.search(s.strip()):
            continue
        s = s.lstrip(": ").strip()
        if s not in out:
            out.append(s)
        if len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------------- diffing values
def split_top(s: str, sep: str) -> list[str]:
    """Split on `sep` where it isn't inside brackets or a string."""
    parts, depth, cur, i, in_str = [], 0, [], 0, False
    while i < len(s):
        c = s[i]
        if c == '"' and (i == 0 or s[i - 1] != "\\"):
            in_str = not in_str
        if not in_str:
            if c in "([{" or s.startswith("<<", i):
                depth += 1
            elif c in ")]}" or s.startswith(">>", i):
                depth -= 1
            if depth == 0 and s.startswith(sep, i):
                parts.append("".join(cur).strip())
                cur, i = [], i + len(sep)
                continue
        if s.startswith("<<", i) or s.startswith(">>", i):
            cur.append(s[i:i + 2])
            i += 2
            continue
        cur.append(c)
        i += 1
    parts.append("".join(cur).strip())
    return parts


def as_map(v: str) -> dict[str, str] | None:
    """Read a TLC function `(a :> 1 @@ b :> 2)` or record `[a |-> 1, b |-> 2]` into a dict."""
    v = v.strip()
    if v.startswith("(") and v.endswith(")") and ":>" in v:
        out = {}
        for part in split_top(v[1:-1], "@@"):
            kv = split_top(part, ":>")
            if len(kv) != 2:
                return None
            out[kv[0]] = kv[1]
        return out
    if v.startswith("[") and v.endswith("]") and "|->" in v and " EXCEPT " not in v:
        out = {}
        for part in split_top(v[1:-1], ","):
            kv = split_top(part, "|->")
            if len(kv) != 2:
                return None
            out[kv[0]] = kv[1]
        return out
    return None


def clip(v: str, n: int) -> str:
    v = " ".join(v.split())
    return v if len(v) <= n else v[: n - 1] + "…"


def diff(prev: dict | None, cur: dict, max_value: int) -> list[str]:
    out = []
    for k, v in cur.items():
        v = str(v)
        if prev is None:
            out.append(f"{k} = {clip(v, max_value)}")
            continue
        p = prev.get(k)
        if p is not None and str(p) == v:
            continue
        pm, cm = (as_map(str(p)) if p is not None else None), as_map(v)
        if pm is not None and cm is not None and pm.keys() == cm.keys():
            for key, val in cm.items():
                if pm[key] != val:
                    out.append(f"{k}[{key}] = {clip(val, max_value)}")
        else:
            out.append(f"{k} = {clip(v, max_value)}")
    return out


# --------------------------------------------------------------------------- summary
def summarize_log(text: str, max_steps: int, max_value: int, hide: set[str], title: str | None = None) -> str:
    result = classify(text)
    m = EXIT_RE.search(text)
    code = f" (exit {m.group(1)})" if m else ""
    names = violated(text)
    head = f"Result: {RESULT_TEXT.get(result, result)}{code}"
    if names:
        head += f": {', '.join(names)}"
    lines = [f"## {title}" if title else None, head]
    states = last_int(r"([\d,]+) distinct states found", text)
    depth = last_int(r"depth of the complete state graph search is (\d+)", text)
    if states is not None:
        lines.append(f"States: {states} distinct" + (f", depth {depth}" if depth else ""))

    if result in ("parse_error", "config_error", "eval_error", "error", "assumption"):
        errs = error_lines(text)
        if errs:
            lines.append("TLC said:")
            lines += [f"    {e}" for e in errs]
        if result == "eval_error":
            lines.append("An evaluation error isn't a property failure: fix the spec or cfg and run again.")

    steps, _ = from_text(text)
    if steps and result != "pass":
        loop = re.search(r"Back to state (\d+)", text)
        stutter = re.search(r"State \d+: Stuttering", text)
        rows, prev = [], None
        for s in steps:
            st = {k: v for k, v in s["state"].items() if k not in hide}
            action = s["action"] + (f"({s['params']})" if s.get("params") else "")
            ch = diff(prev, st, max_value) if prev is not None else diff(None, st, max_value)
            rows.append((s["step"], action, "; ".join(ch) or "(nothing changed)"))
            prev = st
        n = len(rows)
        if result == "eval_error":
            lines.append(f"Behavior before the error, {n} states:")
        else:
            lines.append(f"Counterexample, {n} states (the first one TLC found):")
        lines.append("| # | Action | Changed |")
        lines.append("|---|---|---|")
        if n > max_steps:
            keep_head = max(2, max_steps // 4)
            keep_tail = max_steps - keep_head
            shown = rows[:keep_head] + [None] + rows[-keep_tail:]
        else:
            shown = rows
        for r in shown:
            if r is None:
                lines.append(f"| … | {n - max_steps} steps left out | |")
                continue
            lines.append(f"| {r[0]} | `{r[1]}` | {r[2].replace('|', chr(92) + '|')} |")
        if loop:
            lines.append(f"Then the behavior loops back to state {loop.group(1)} forever.")
        elif stutter:
            lines.append("Then nothing happens forever (stuttering): no step is forced to run.")
        elif result == "deadlock":
            lines.append("No action is enabled in the last state.")
        elif result == "safety":
            lines.append(f"The last state breaks {', '.join(names) or 'the invariant'}.")
    elif result not in ("pass", "parse_error", "config_error", "eval_error", "error", "timeout", "assumption"):
        lines.append("No counterexample found in this log.")
    return "\n".join(x for x in lines if x is not None)


def summarize_results(doc: dict, max_steps: int, max_value: int, hide: set[str]) -> str:
    out = [f"Suite for {Path(doc.get('spec', '?')).name}: {'passed' if doc.get('ok') else 'FAILED'}"]
    for r in doc.get("results", []):
        if r.get("ok"):
            continue
        note = f" ({r['note']})" if r.get("note") else ""
        out.append("")
        out.append(f"## {r['name']}: expected {r['expect']}, got {r['result']}{note}")
        log = r.get("log_file")
        if log and Path(log).is_file():
            out.append(summarize_log(Path(log).read_text(encoding="utf-8", errors="replace"), max_steps, max_value, hide))
    probs = doc.get("audit_problems") or []
    if probs:
        out.append("")
        out.append("Audit problems:")
        out += [f"- {p}" for p in probs]
    if doc.get("ok"):
        out.append("Every check met its expectation.")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", type=Path, help="a TLC log, or a tlc_check.py --json results file")
    ap.add_argument("--max-steps", type=int, default=20, help="steps to show before cutting the middle")
    ap.add_argument("--max-value", type=int, default=100, help="characters per value before clipping")
    ap.add_argument("--hide", default="", help="comma-separated variables to leave out")
    a = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):  # a Windows code page may lack a character
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    if not a.input.is_file():
        print(f"error: no such file: {a.input}", file=sys.stderr)
        return 2
    text = a.input.read_text(encoding="utf-8", errors="replace")
    # tlc.py prints its own short summary with the path of the full log: read that log.
    m = re.search(r"^LOG:\s+(.+)$", text, re.M)
    if m and Path(m.group(1).strip()).is_file():
        full = Path(m.group(1).strip()).read_text(encoding="utf-8", errors="replace")
        code = EXIT_RE.search(text)
        text = full + (f"\n{code.group(0)}\n" if code else "")
    hide = {h for h in a.hide.split(",") if h}
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        doc = None
    if isinstance(doc, dict) and "results" in doc:
        print(summarize_results(doc, a.max_steps, a.max_value, hide))
        return 0 if doc.get("ok") else 1
    print(summarize_log(text, a.max_steps, a.max_value, hide))
    return 0 if classify(text) == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
