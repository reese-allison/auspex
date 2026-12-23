"""Read what TLC printed: how the run ended, which property broke, how many states it saw.

A spec can print too (PrintT), and its text must never pass for TLC's. TLC writes a printed string in
quotes, on one line. So every pattern here starts at the start of a line and doesn't cross a quote.
"""
from __future__ import annotations

import re

# Exit codes from tlc2/output/EC.java (ExitStatus)
EXIT_CLASS = {
    0: "pass",
    10: "assumption",
    11: "deadlock",
    12: "safety",
    13: "liveness",
    14: "assert",
    75: "eval_error",
    76: "eval_error",
    77: "eval_error",
    150: "parse_error",
    151: "config_error",
}
# TLC ends with 13 for a broken action property ([][A]_v) and for a temporal one. Its message differs.
OVER_STEPS = ("liveness", "action")
VIOLATIONS = {"assumption", "deadlock", "safety", *OVER_STEPS, "assert"}
TIMEOUT = -1  # the exit code tlc_check.py records for a run it stopped

# What each kind of ending looks like in the log. The first one that matches wins.
MESSAGES = [
    ("pass", r"^Model checking completed\. No error has been found\."),
    ("safety", r"^Error: Invariant \S+ is violated"),
    ("action", r"^Error: Action property \S+"),
    ("liveness", r"^Error: (?:Temporal propert(?:y|ies) .*violated|Property \S+ is violated)"),
    ("deadlock", r"^Error: Deadlock reached\."),
    ("assumption", r"^Error: Assumption .* is false"),
    ("assert", r"^[^\"\n]*(?:The first argument of Assert evaluated to FALSE|Assertion failed)"),
    ("timeout", r"^\[tlc_check\] (?:TIMEOUT|STOPPED)"),
    ("parse_error", r"^[^\"\n]*(?:(?i:parse error)|\*\*\* Errors: [1-9]|Semantic error)"),
    ("config_error", (r"^Error: (?:TLC found an error in the configuration|The configuration file)"
                      r"|^[^\"\n]*(?:specified in the configuration file"
                      r"|is not defined in the specification)")),
    ("eval_error", r"^Error:|^[^\"\n]*Attempted to"),
]


def classify_log(text: str) -> str:
    """How a run ended, from its messages (the exit code isn't always in the log)."""
    return next((kind for kind, pattern in MESSAGES if re.search(pattern, text, re.M)), "error")


def classify(code: int, text: str) -> str:
    """How a run ended, from its exit code, or its messages when the code is unknown."""
    if code == TIMEOUT:
        return "timeout"
    kind = EXIT_CLASS.get(code)
    if not kind or kind == "liveness":
        said = classify_log(text)
        return said if not kind or said in OVER_STEPS else kind
    return kind


def violated_names(text: str) -> list[str]:
    """The invariants and properties TLC says were broken, each once."""
    names = re.findall(r"^Error: (?:Invariant|Property) (\S+) is violated", text, re.M)
    names += re.findall(r"^Error: Temporal property (\S+) was violated", text, re.M)
    for group in re.findall(r"^Error: Temporal properties (.+?) were violated", text, re.M):
        names += [n.strip() for n in re.split(r",|\band\b", group) if n.strip()]
    names += re.findall(r"^Error: Action property (\S+)", text, re.M)
    return list(dict.fromkeys(names))


def last_count(pattern: str, text: str) -> int | None:
    """The number in the last of TLC's own lines that match."""
    found: list[str] = re.findall(r"^[^\"\n]*?" + pattern, text, re.M)
    return int(found[-1].replace(",", "")) if found else None


def distinct_states(text: str) -> int | None:
    return last_count(r"\b([\d,]+) distinct states found", text)


def states_left(text: str) -> int:
    """States TLC found but never explored. Above 0, a run that ended without an error stopped early."""
    return last_count(r"\b([\d,]+) states left on queue", text) or 0


def broken_at_start(text: str) -> bool:
    """Did the error come before any step was taken?"""
    return re.search(r"^Error: .*violated by the initial state", text, re.M) is not None


# <Name line 1, col 2 to line 3, col 4 of module M (5 6 7 8)>: distinct:generated
ACTION_COUNT = re.compile(
    r"^(<(\w+) line (\d+), col \d+ to line \d+, col \d+ of module \w+[^>]*>): \d+:(\d+)", re.M)


def action_counts(text: str) -> dict[str, int]:
    """How often each action was taken, from the last `-coverage` table in the log.

    A disjunct without a name of its own is counted under the operator it stands in, so an
    operator that shows up at several lines gets its lines in the names.
    """
    last = {place: (name, line, int(taken)) for place, name, line, taken in ACTION_COUNT.findall(text)}
    lines: dict[str, set[str]] = {}
    for name, line, _ in last.values():
        lines.setdefault(name, set()).add(line)
    counts: dict[str, int] = {}
    for name, line, taken in last.values():
        if name != "Init":
            label = name if len(lines[name]) == 1 else f"{name} (line {line})"
            counts[label] = counts.get(label, 0) + taken
    return counts


def tlc_version(text: str) -> str | None:
    m = re.search(r"^TLC2 (Version .*)$", text, re.M)
    return m.group(1) if m else None


def search_depth(text: str) -> int | None:
    return last_count(r"depth of the complete state graph search is (\d+)", text)
