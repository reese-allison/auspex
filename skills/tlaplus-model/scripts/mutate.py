#!/usr/bin/env python3
"""Plant bugs in a spec with a fixed set of operators, to find properties that catch nothing.

A spec whose properties pass is only as good as the bugs those properties would catch.
This script makes one mutant per site with each operator below, runs TLC on each, and
reports which property caught which mutant. A property no mutant breaks may be vacuous.
A mutant nothing catches is either harmless (it changes nothing that matters) or a gap
in the properties: read each survivor and decide which.

Operators, applied to the spec's behavior only (never to the properties being checked,
`TypeOK`, witnesses named `W_*`, or a PlusCal `define` block):

  guard     drop one enabling condition: a PlusCal `await`/`when` becomes TRUE, or any
            unprimed conjunct of a TLA+ action becomes TRUE (an action is an operator that
            primes a variable or has an UNCHANGED)
  assign    lose one update: a PlusCal `x := e` becomes `skip`, a TLA+ `x' = e` becomes
            `x' = x`
  compare   move a boundary: < and <=, > and >= swap (also \\leq, \\geq, =<)
  fairness  drop fairness: `fair process` -> `process`, `fair+` -> `fair`,
            `--fair algorithm` -> `--algorithm`, `WF_v(A)` or `SF_v(A)` -> TRUE

For a PlusCal spec only the algorithm is mutated, and each mutant is retranslated.

Usage:
  python mutate.py list   Spec.tla [--cfg Spec.cfg] [--ops guard,assign,compare,fairness]
  python mutate.py checks Spec.tla [--cfg Spec.cfg] [--out mutants.json]   # tlc_check entries
  python mutate.py run    Spec.tla [--cfg Spec.cfg] [--timeout SECONDS] [--json out.json]

`run` first checks that the unmutated spec passes with the cfg. It exits 0 when every
property in the cfg (type invariants aside) is broken by at least one mutant, 1 when one is
not, and 2 when it judged nothing: the unmutated spec fails, the cfg has no such property, or
there is nothing to mutate. Survivors are listed but don't fail the run. TLC stops at the first
property it finds broken, so a mutant caught by one property may break others too: for each
property that no mutant broke, `run` checks the caught mutants again with only that property and
the type invariants, until one breaks it. Lines that start with "... " tell how far the run is,
and before the first mutant how many there are and about how long they take.

Every verdict is kept in `.tlc-runs/` as it comes. A run that was stopped goes on where it was, and
`stage.py finish check` takes over what you ran by hand, as long as the behavior, the properties, the
cfg and the options are the same. --again runs them all anew.

Dropping a guard can leave a model with no end. So each mutant gets 5 times as long as the
unmutated spec took, and at least 20 seconds; --timeout sets another limit. A mutant that runs
past it is reported as `timeout`, which is no verdict: it counts neither as caught nor as
survived. Giving every counter and sequence a finite range in TypeOK makes most of them end.

Standard library only.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kept_runs import Kept, made_by, sha
from suite_audit import CheckResult
from suite_manifest import Check, Mutation
from suite_report import file_digest
from tla_cfg import TYPE_NAMES, cfg_names, cfg_with_only, checked_names, claims, parse_cfg
from tla_env import SetupError, add_host_flag, inside, read_spec, read_text, run_script, tolerant_output
from tla_text import Spec
from tlc_check import MINUTE, has_pluscal, make_runner, run_check

OPS = ("guard", "assign", "compare", "fairness")
RESULT_FORMAT = 1  # of --json
BASELINE_LIMIT = 900  # seconds for the unmutated spec
MIN_LIMIT, LIMIT_FACTOR = 20, 5  # seconds for a mutant, and how many times the unmutated run's
DEF_START = re.compile(r"^(\s*)([A-Za-z_]\w*)\s*(\([^)]*\))?\s*==")
SECTION = re.compile(r"^\s*(VARIABLES?|CONSTANTS?|ASSUME|THEOREM|LEMMA|EXTENDS|INSTANCE|-{4,}|={4,})\b")
PLUSCAL_KEYWORD = re.compile(r"^\s*(\(\*\s*)?(--(fair\s+)?algorithm|end\s+define|(fair\+?\s+)?process|"
                             r"procedure|begin|variables?|macro|end\s+algorithm)\b")
CONJUNCT = re.compile(r"^(\s*(?:[A-Za-z_]\w*(?:\([^)]*\))?\s*==\s*)?/\\\s+)(.+?)\s*$")
COMPARE = [
    (re.compile(r"(?<![<=\-|/\\])<(?![<=>\-:])"), "<="),
    (re.compile(r"(?<![<=])<=(?![>])"), "<"),
    (re.compile(r"(?<![<=])=<(?![>=])"), "<"),
    (re.compile(r"\\leq\b"), "<"),
    (re.compile(r"(?<![>=\-|<:])>(?![>=])"), ">="),
    (re.compile(r"(?<![>=\-])>="), ">"),
    (re.compile(r"\\geq\b"), ">"),
]
FAIR_KEYWORDS = [
    (re.compile(r"\bfair\+\s+process\b"), "fair process"),
    (re.compile(r"\bfair\s+process\b"), "process"),
    (re.compile(r"--fair\s+algorithm\b"), "--algorithm"),
]
FAIR_FORMULA = re.compile(r"\b[WS]F_[\w<>,\s]*?\(")
AWAIT = re.compile(r"\b(await|when)\s+(.+?);")
PLUSCAL_ASSIGN = re.compile(r"(?<![:\w])([A-Za-z_]\w*(?:\[[^\]]*\])?)\s*:=\s*[^;]+(?=;)")
TLA_ASSIGN = re.compile(r"([A-Za-z_]\w*)'\s*=\s*(.+)$")
PLUSCAL_LABEL = re.compile(r"^\s*([A-Za-z_]\w*):(?![=:>])")
NOT_A_GUARD = re.compile(r"^(\\E|\\A|IF|CASE|LET|\\/|/\\)")
CONTEXT_LINES = 4  # how far up a mutation may reach to find text that occurs once


# --------------------------------------------------------------------------- reading the spec
@dataclass(frozen=True)
class Line:
    """One line of the spec's behavior, and what the operators need to know about it."""

    code: str      # without its trailing comment
    comment: str
    follows: str   # the next line, or ""
    pluscal: bool
    is_action: bool


@dataclass(frozen=True)
class Mutant:
    op: str
    line: int
    old: str
    new: str
    before: str
    after: str
    id: str = ""
    action: str = ""  # the operator it is in; in PlusCal, the label

    def label(self) -> str:
        return f"{self.id} {self.op} line {self.line}: {self.before} -> {self.after}"


def code_part(line: str) -> str:
    """The line without a trailing \\* comment (strings aren't split; rare in specs)."""
    i = line.find("\\*")
    return line if i < 0 else line[:i]


def balanced_end(s: str, i: int) -> int:
    """Index just past the parenthesis that closes the one at s[i]."""
    depth = 0
    for j in range(i, len(s)):
        depth += (s[j] == "(") - (s[j] == ")")
        if depth == 0:
            return j + 1
    return -1


def pluscal_regions(lines: list[str]) -> list[bool]:
    """The lines of the algorithm, without its `define` block."""
    ok = []
    inside, in_define = False, False
    for line in lines:
        inside = inside or has_pluscal(line)
        in_define = in_define or (inside and re.match(r"\s*define\b", line) is not None)
        ok.append(inside and not in_define)
        in_define = in_define and not re.match(r"\s*end\s+define", line)
        inside = inside and not re.search(r"\bend\s+algorithm\b", line)
    return ok


def tla_regions(lines: list[str]) -> list[bool]:
    """The lines outside block comments."""
    ok = []
    in_comment = False
    for line in lines:
        opens, closes = line.count("(*"), line.count("*)")
        was = in_comment
        in_comment = opens > closes or (in_comment and opens == closes)
        ok.append(not was and not in_comment and opens == 0)
    return ok


def regions(lines: list[str], *, pluscal: bool) -> list[bool]:
    """Which lines may be mutated."""
    return pluscal_regions(lines) if pluscal else tla_regions(lines)


def line_owners(lines: list[str]) -> list[str | None]:
    """The operator each line belongs to."""
    owners: list[str | None] = []
    current: str | None = None
    indent = 0
    for line in lines:
        m = DEF_START.match(line)
        if m and (current is None or len(m.group(1)) <= indent):
            current, indent = m.group(2), len(m.group(1))
        elif SECTION.match(line) or PLUSCAL_KEYWORD.match(line):
            current = None
        owners.append(current)
    return owners


def definitions(lines: list[str]) -> list[tuple[str | None, bool]]:
    """For each line: the operator it belongs to, and whether that operator is an action."""
    owners = line_owners(lines)
    # An action primes a variable, or says UNCHANGED (a guarded step that changes
    # nothing, like a refusal, is still an action worth mutating).
    actions = {owner for owner, line in zip(owners, lines)
               if owner and re.search(r"\w'|UNCHANGED", code_part(line))}
    return [(owner, owner in actions) for owner in owners]


def places(lines: list[str], *, pluscal: bool) -> list[str]:
    """The action each line belongs to: its operator, or in PlusCal the label above it."""
    if not pluscal:
        return [owner or "" for owner in line_owners(lines)]
    out, label = [], ""
    for line in lines:
        m = PLUSCAL_LABEL.match(line)
        label = m.group(1) if m else "" if PLUSCAL_KEYWORD.match(line) else label
        out.append(label)
    return out


def first_conjunct(expr: str) -> tuple[str, str]:
    """Split `A /\\ B /\\ C` into ("A", " /\\ B /\\ C") at bracket depth 0."""
    depth, in_str = 0, False
    for j, c in enumerate(expr):
        if c == '"':
            in_str = not in_str
        if in_str:
            continue
        depth += (c in "([{") - (c in ")]}")
        if depth == 0 and j > 0 and expr.startswith("/\\", j):
            k = len(expr[:j].rstrip(" "))
            return expr[:k], expr[k:]
    return expr.rstrip(), ""


def all_conjuncts(expr: str) -> list[str]:
    """Split `A /\\ B /\\ C` into ["A", "B", "C"] at bracket depth 0."""
    parts = []
    while True:
        head, tail = first_conjunct(expr)
        parts.append(head)
        if not tail:
            return parts
        expr = tail.lstrip()[2:].lstrip()


# --------------------------------------------------------------------------- the operators
def swap(code: str, m: re.Match[str], new: str, group: int = 0) -> str:
    return code[:m.start(group)] + new + code[m.end(group):]


def fairness(line: Line) -> Iterator[str]:
    """Drop one fairness assumption."""
    keyword = next(((m, new) for pattern, new in FAIR_KEYWORDS if (m := pattern.search(line.code))), None)
    if keyword:
        yield swap(line.code, *keyword)
    for m in FAIR_FORMULA.finditer(line.code):
        end = balanced_end(line.code, m.end() - 1)
        if end > 0:
            yield line.code[:m.start()] + "TRUE" + line.code[end:]


def is_guard(conjunct: str) -> bool:
    """An unprimed condition that can be replaced on its own."""
    return not ("'" in conjunct or "UNCHANGED" in conjunct or conjunct == "TRUE"
                or NOT_A_GUARD.match(conjunct))


def continues(line: Line, m: re.Match[str]) -> bool:
    """Is the line's conjunct carried on by the next line, so it can't be replaced alone?"""
    bullet = len(m.group(1)) - 3
    text = line.follows.lstrip()
    return bool(text) and len(line.follows) - len(text) > bullet + 1 and not text.startswith(("/\\", "\\/"))


def guard(line: Line) -> Iterator[str]:
    """Drop one enabling condition."""
    if line.pluscal:
        wait = AWAIT.search(line.code)
        if wait and wait.group(2).strip() != "TRUE":
            yield swap(line.code, wait, "TRUE", 2)
        return
    m = CONJUNCT.match(line.code) if line.is_action else None
    if not m or continues(line, m):
        return
    # Each unprimed conjunct on the line is a guard: `/\ A /\ B` gives one mutant that
    # drops A and one that drops B.
    parts = [p.strip() for p in all_conjuncts(m.group(2))]
    for k, part in enumerate(parts):
        if is_guard(part):
            yield m.group(1) + " /\\ ".join([*parts[:k], "TRUE", *parts[k + 1:]])


def assign(line: Line) -> Iterator[str]:
    """Lose one update."""
    if line.pluscal:
        update = PLUSCAL_ASSIGN.search(line.code)
        if update and "||" not in line.code:
            yield swap(line.code, update, "skip")
        return
    m = CONJUNCT.match(line.code) if line.is_action else None
    if m:
        first, others = first_conjunct(m.group(2))
        a = TLA_ASSIGN.match(first)
        if a and a.group(2).strip() != a.group(1):
            yield f"{m.group(1)}{a.group(1)}' = {a.group(1)}{others}"


def compare(line: Line) -> Iterator[str]:
    """Move one boundary."""
    if line.pluscal or line.is_action:
        for pattern, new in COMPARE:
            for m in pattern.finditer(line.code):
                yield swap(line.code, m, new)


OPERATORS = {"fairness": fairness, "guard": guard, "assign": assign, "compare": compare}


# --------------------------------------------------------------------------- finding mutants
def make_unique(text: str, lines: list[str], i: int, new_line: str) -> tuple[str, str] | None:
    """Grow the replaced text upward until it occurs once in the file."""
    for start in range(i, max(-1, i - CONTEXT_LINES), -1):
        old = "\n".join(lines[start:i + 1])
        if text.count(old) == 1:
            return old, "\n".join([*lines[start:i], new_line])
    return None


def is_protected(owner: str | None, checked: list[str]) -> bool:
    """Never mutate what is being checked: properties, type invariants and witnesses."""
    return owner is not None and (owner in checked or owner.startswith("W_")
                                  or TYPE_NAMES.match(owner) is not None)


def find_mutants(spec_text: str, cfg_text: str, ops: Sequence[str]) -> list[Mutant]:
    lines = spec_text.split("\n")
    pluscal = has_pluscal(spec_text)
    checked = checked_names(parse_cfg(cfg_text))
    found: dict[tuple[str, str], Mutant] = {}
    named = places(lines, pluscal=pluscal)
    for i, (text, allowed, (owner, is_action)) in enumerate(
            zip(lines, regions(lines, pluscal=pluscal), definitions(lines))):
        if not allowed or is_protected(owner, checked):
            continue
        code = code_part(text)
        line = Line(code, text[len(code):], lines[i + 1] if i + 1 < len(lines) else "", pluscal, is_action)
        for op in (name for name in OPERATORS if name in ops):
            for new_code in OPERATORS[op](line):
                new_line = new_code + line.comment
                edit = make_unique(spec_text, lines, i, new_line)
                if edit and edit not in found:
                    found[edit] = Mutant(op, i + 1, *edit, text.strip(), new_line.strip(),
                                         action=named[i])
    return [replace(m, id=f"m{n}") for n, m in enumerate(found.values(), 1)]


# --------------------------------------------------------------------------- list and checks
@dataclass(frozen=True)
class Source:
    """The spec, the cfg that names what is checked, and the mutants."""

    spec: Path
    cfg: str
    cfg_text: str
    mutants: list[Mutant]
    ops: Sequence[str] = OPS

    def fingerprint(self, jar: Path, timeout: int | None = None) -> str:
        """A digest of all that decides how the planted bugs end: the cfg, every definition it names with
        what that rests on, the options and the tools. A comment, a witness or a word in SPEC.md isn't part
        of it."""
        spec = Spec(self.spec)
        named = sorted({w for w in re.findall(r"\w+", self.cfg_text) if w in spec.defs})
        # The translation, which is what Spec reads, may be older than the algorithm it was made from.
        written = [file_digest(m.path) for m in spec.modules.values() if has_pluscal(read_text(m.path))]
        return sha(json.dumps([self.cfg_text, [[n, spec.digest(n)] for n in named], written, list(self.ops),
                               timeout, made_by([jar])]))


def load(spec: Path, cfg: str | None = None, wanted: str = ",".join(OPS)) -> Source:
    spec = spec.resolve()
    if not spec.is_file():
        raise SetupError(f"error: spec not found: {spec}")
    cfg = cfg or f"{spec.stem}.cfg"
    cfg_path = spec.parent / cfg
    cfg_text = read_text(cfg_path) if cfg_path.is_file() else ""
    ops = [o for o in wanted.split(",") if o]
    bad = set(ops) - set(OPS)
    if bad:
        raise SetupError(f"error: unknown operator(s) {sorted(bad)}; choose from {list(OPS)}")
    return Source(spec, cfg, cfg_text, find_mutants(read_spec(spec), cfg_text, ops), ops)


def cmd_list(a: argparse.Namespace) -> int:
    mutants = load(Path(a.spec), a.cfg, a.ops).mutants
    for m in mutants:
        print(m.label())
    print(f"{len(mutants)} mutants")
    return 0


def check_entry(m: Mutant, cfg: str, liveness_props: list[str]) -> dict[str, object]:
    d: dict[str, object] = {"name": f"mutant {m.label()}", "kind": "mutant", "cfg": cfg,
                            "mutate": [{"old": m.old, "new": m.new}], "expect": "violation"}
    if m.op == "fairness":
        d["expect"] = "liveness"
        if liveness_props:
            d["targets"] = liveness_props[0] if len(liveness_props) == 1 else liveness_props
    return d


def cmd_checks(a: argparse.Namespace) -> int:
    source = load(Path(a.spec), a.cfg, a.ops)
    props = cfg_names(parse_cfg(source.cfg_text), "PROPERTY")
    entries = [check_entry(m, source.cfg, props) for m in source.mutants]
    text = json.dumps(entries, indent=2) + "\n"
    if a.out:
        inside(source.spec.parent, Path(a.out)).write_text(text, encoding="utf-8")
        print(f"wrote {len(entries)} mutant checks to {a.out}; add the ones you keep to checks.json")
    else:
        sys.stdout.write(text)
    return 0


# --------------------------------------------------------------------------- run
STATUS = {
    "translate_error": "invalid", "parse_error": "invalid",
    "setup_error": "invalid", "config_error": "invalid",
    "pass": "survived",
    "eval_error": "error", "error": "error", "timeout": "timeout",
}


@dataclass
class Row:
    """One mutant and what happened to it."""

    mutant: Mutant
    result: CheckResult
    also_breaks: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        return STATUS.get(self.result.result, "caught")

    def broke(self) -> str:
        what = ", ".join(self.result.violated) or self.result.result
        return what + (f" (alone, also breaks {', '.join(self.also_breaks)})" if self.also_breaks else "")

    def as_json(self) -> dict[str, object]:
        m = self.mutant
        out: dict[str, object] = {
            "id": m.id, "op": m.op, "action": m.action, "line": m.line, "before": m.before, "after": m.after,
            "result": self.result.result, "violated": list(self.result.violated), "status": self.status,
            "log_file": self.result.log_file or None}
        return {**out, "also_breaks": self.also_breaks} if self.also_breaks else out


def time_limit(baseline_seconds: float) -> int:
    """How long a mutant may run: well past the unmutated spec, and never a very short time."""
    return max(MIN_LIMIT, math.ceil(LIMIT_FACTOR * baseline_seconds))


class MutationRun:
    """Runs TLC on the unmutated spec and on every mutant, and keeps which property caught which."""

    def __init__(self, source: Source, a: argparse.Namespace) -> None:
        self.source = source
        self.limit: int = a.timeout or BASELINE_LIMIT
        self.fixed_limit = bool(a.timeout)
        self.runner = make_runner(a, source.spec)
        self.made_from = source.fingerprint(self.runner.jar, a.timeout)
        folder = source.spec.parent
        kept = folder / ".tlc-runs" / f"kept-{source.spec.stem}-{Path(source.cfg).stem}.json"
        self.kept = Kept(inside(folder, kept), self.made_from, again=a.again)
        self.props = claims(source.cfg_text)
        self.kills: dict[str, list[str]] = {p: [] for p in self.props}
        self.rows: list[Row] = []

    def entry(self, name: str, mutant: Mutant | None, cfg_text: str | None = None) -> Check:
        return Check(
            name=name, kind="mutant" if mutant else "main", cfg=self.source.cfg, cfg_text=cfg_text,
            mutate=[Mutation(mutant.old, mutant.new)] if mutant else (),
            expect="violation" if mutant else "pass", timeout=self.limit, retranslate=mutant is None,
            own_edit=True)

    def check(self, name: str, mutant: Mutant | None, cfg_text: str | None = None) -> CheckResult:
        return run_check(self.entry(name, mutant, cfg_text), self.source.spec, self.runner, self.kept)

    def baseline(self) -> None:
        """The unmutated spec must pass first. If it already breaks a property, every mutant
        breaks it too, and each one would be counted as caught."""
        print("... unmutated spec", flush=True)
        b = self.check("unmutated", None)
        if b.ok:
            if not self.fixed_limit:
                self.limit = time_limit(b.seconds)
            self.announce(b.seconds)
            return
        got = ", ".join(b.violated) or b.result
        raise SetupError(f"the unmutated spec doesn't pass with {self.source.cfg} (got {got}), so mutants "
                         "can't show anything. Fix the spec or cfg first. "
                         f"Log: {b.log_file or self.runner.log_dir}")

    def announce(self, seconds: float) -> None:
        """How many bugs, and how long that takes when each one runs as long as the unmutated spec. One that
        is caught ends sooner, and one without an end runs up to the limit."""
        there = sum(self.kept.find(self.entry("", m)) is not None for m in self.source.mutants)
        todo = len(self.source.mutants) - there
        if there:
            print(f"... {there} of {len(self.source.mutants)} verdicts are there from an earlier run of the "
                  "same spec; --again runs them anew", flush=True)
        if todo:
            print(f"... {todo} mutants to run, one at a time. The unmutated spec took {seconds} seconds, so "
                  f"about {max(1, round(todo * seconds / MINUTE))} min; each may run for "
                  f"{self.limit} seconds", flush=True)

    def run_mutants(self) -> None:
        for n, m in enumerate(self.source.mutants, 1):
            if self.kept.find(self.entry("", m)) is None:
                print(f"... mutant {n} of {len(self.source.mutants)}: {m.label()}", flush=True)
            r = self.check(f"{m.id}-{m.op}-line{m.line}", m)
            for name in r.violated:
                self.kills.setdefault(name, []).append(m.id)
            self.rows.append(Row(m, r))

    def recheck_alone(self) -> None:
        """TLC stops at the first property a mutant breaks, so a property that is always checked
        after another one can look "never broken". Before calling a property unbroken, re-run
        the caught mutants with that property and no other, until one breaks it. The type invariants
        stay in: they are what stops a mutant that drops a bound."""
        invariants = cfg_names(parse_cfg(self.source.cfg_text), "INVARIANT")
        types = "".join(f"INVARIANT {n}\n" for n in invariants if TYPE_NAMES.match(n))
        for prop in [p for p in self.props if not self.kills[p]]:
            alone = cfg_with_only(self.source.cfg_text, prop) + types
            for row in self.with_status("caught"):
                print(f"... {row.mutant.id} again, checking only {prop}", flush=True)
                r = self.check(f"{row.mutant.id}-only-{prop}", row.mutant, alone)
                if prop in r.violated:
                    self.kills[prop].append(row.mutant.id)
                    row.also_breaks.append(prop)
                    break

    def with_status(self, status: str) -> list[Row]:
        return [r for r in self.rows if r.status == status]

    def unbroken(self) -> list[str]:
        return [p for p in self.props if not self.kills[p]]

    def report(self) -> None:
        width = max(len(r.mutant.id) for r in self.rows)
        print(f"\n=== Mutation run: {self.source.spec.name} with {self.source.cfg} ===")
        for r in self.rows:
            m = r.mutant
            shown = "SURVIVED" if r.status == "survived" else r.status  # it has to stand out in a long list
            print(f"[{shown:<8}] {m.id:<{width}} {m.op:<8} line {m.line:<4} {r.broke()}")
            print(f"            {m.before}  ->  {m.after}")
        survivors = self.with_status("survived")
        print(f"\n{len(self.with_status('caught'))} caught, {len(survivors)} survived, "
              f"{len(self.with_status('invalid'))} invalid, {len(self.with_status('error'))} errors, "
              f"{len(self.with_status('timeout'))} timed out")
        print("\nWhich property caught which mutants:")
        for prop, ids in self.kills.items():
            who = ", ".join(ids) or "NOTHING: no mutant breaks it, so it may be vacuous"
            other = "" if prop in self.props else "  (type invariant or not in the cfg)"
            print(f"  {prop:<24} {who}{other}")
        deadlocks = [r.mutant.id for r in self.rows if r.result.result == "deadlock"]
        if deadlocks:
            print(f"  {'(deadlock)':<24} {', '.join(deadlocks)}")
        if survivors:
            print("\nRead each survivor: if it changes behavior that matters, a property is missing; "
                  "if not, it's harmless.")
        endless = [r.mutant.id for r in self.with_status("timeout")]
        if endless:
            print(f"\nNo verdict after {self.limit} seconds: {', '.join(endless)}. TLC neither broke a "
                  "property nor finished, so these show nothing. A finite range for every counter and "
                  "sequence in TypeOK stops a mutant that drops a bound; --timeout gives more time.")

    def row(self, r: Row) -> dict[str, object]:
        """A log in the spec's folder goes by its place there, wherever the run was started."""
        log, folder = Path(r.result.log_file).resolve(), self.source.spec.parent
        near = folder in log.parents and r.result.log_file
        return {**r.as_json(), **({"log_file": log.relative_to(folder).as_posix()} if near else {})}

    def as_json(self) -> dict[str, object]:
        return {"format": RESULT_FORMAT, "made_from": self.made_from, "spec": self.source.spec.name,
                "cfg": self.source.cfg,
                "limit_seconds": self.limit, "mutants": [self.row(r) for r in self.rows], "kills": self.kills,
                "unbroken": self.unbroken(), "timed_out": [r.mutant.id for r in self.with_status("timeout")]}


def cmd_run(a: argparse.Namespace) -> int:
    source = load(Path(a.spec), a.cfg, a.ops)
    if not source.cfg_text:
        raise SetupError(f"error: cfg not found: {source.spec.parent / source.cfg}")
    if not source.mutants:
        raise SetupError(f"no mutation sites found in {source.spec.name}")
    if not claims(source.cfg_text):
        raise SetupError(f"{source.cfg} checks no invariant or property besides type invariants, "
                         "so there is nothing for a mutant to break")
    out = inside(source.spec.parent, Path(a.json)) if a.json else None
    run = MutationRun(source, a)
    run.baseline()
    run.run_mutants()
    run.recheck_alone()
    run.report()
    if out:
        out.write_text(json.dumps(run.as_json(), indent=2), encoding="utf-8")
    print(f"\nLogs: {run.runner.log_dir}")
    weak = run.unbroken()
    if weak:
        noun = "property" if len(weak) == 1 else "properties"
        print(f"RESULT: {len(weak)} {noun} never broken: {', '.join(weak)}")
        return 1
    print("RESULT: every property was broken by at least one mutant.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("list", "checks", "run"):
        p = sub.add_parser(name)
        p.add_argument("spec")
        p.add_argument("--cfg", help="defaults to <Spec>.cfg next to the spec")
        p.add_argument("--ops", default=",".join(OPS), help="comma-separated operators to use")
        if name == "checks":
            p.add_argument("--out", help="write the JSON entries here instead of stdout")
        if name == "run":
            p.add_argument("--timeout", type=int, help="seconds per mutant (default: 5 times the unmutated "
                           f"run, at least {MIN_LIMIT})")
            p.add_argument("--workers", default="auto", help="TLC worker threads (default auto)")
            p.add_argument("--jar")
            p.add_argument("--log-dir")
            p.add_argument("--json", help="write the results here")
            p.add_argument("--again", action="store_true", help="run every mutant, also the ones an earlier "
                           "run of the same spec has a verdict for")
            add_host_flag(p)
            # Every check translates its own copy, so the spec itself is left alone.
            p.set_defaults(no_translate=True, java_opt=None)
    a = ap.parse_args()
    tolerant_output()
    return run_script(lambda: {"list": cmd_list, "checks": cmd_checks, "run": cmd_run}[a.cmd](a))


if __name__ == "__main__":
    sys.exit(main())
