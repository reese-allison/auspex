#!/usr/bin/env python3
"""Read TLA+ source well enough to say what a property depends on, without starting Java.

The check scripts and stage.py use it for five questions:

  - Which definitions does a property rest on, and have any changed? (closure, digest)
  - Which modules does a spec load, and can any of them touch the host? (host_modules)
  - What has to happen before a property says anything: the left side of its `=>` or `~>`, the A of
    `~A or B`, a member of the set in its "for all"? (left_sides)
  - Which actions make up the next-state relation? (next_actions)
  - Which actions can change what a property reads? (writers)

It works on tokens, not on a full parse. Where it can't tell, it errs on the side of
including too much: a digest may change when the meaning did not, never the other way round. A file
that TLC would read in another way than this reader does is refused.

  tla_text.py Spec.tla Name [Name ...]    # print each definition's closure and digest

Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tla_env import HOST_FLAG, SetupError, read_spec, run_script, tolerant_output
from tla_tokens import (
    OPEN,
    STRING,
    Tok,
    between_cases,
    blank,
    blank_comments,
    matching,
    nesting,
    normal,
    tokens,
)

READER = 1  # raise it when the digest of an unchanged text changes: approved.json says which one made it

# Library modules that only define pure operators (TLC's own and the CommunityModules).
# Anything else that isn't a .tla file beside the spec counts as able to touch the host.
PURE_MODULES = {
    "Naturals", "Integers", "Reals", "Sequences", "FiniteSets", "Bags", "TLC", "TLCExt",
    "Randomization", "RealTime", "Toolbox", "TLAPS", "SequencesExt", "FiniteSetsExt", "Functions",
    "Folds", "BagsExt", "Relation", "Graphs", "UndirectedGraphs", "Combinatorics", "Bitwise",
    "DyadicRationals", "VectorClocks", "Quorum", "Statistics", "HTML", "GraphViz",
    "DifferentialEquations", "NaturalsInduction", "WellFoundedInduction", "FiniteSetTheorems",
}
# These run commands (IOUtils) or read and write files. A file of the same name beside the
# spec doesn't make them safe: TLC still loads the Java version of their operators.
HOST_MODULES = {"IOUtils", "Json", "CSV", "CBOR", "SVG", "ShiViz"}

UNIT = {"VARIABLE", "VARIABLES", "CONSTANT", "CONSTANTS", "ASSUME", "ASSUMPTION", "AXIOM",
        "THEOREM", "LEMMA", "PROPOSITION", "COROLLARY", "RECURSIVE", "EXTENDS"}
# Everything to the right of one of these belongs to it, so no `=>` after it is the property's own.
RIGHT_GREEDY = {"\\A", "\\E", "\\AA", "\\EE", "CHOOSE", "LET", "IF", "CASE", "LAMBDA"}
PRIMES = ("'", "UNCHANGED")
LOOSER = ("=>", "<=>", "~>", "\\equiv", "-+->")  # what binds less tightly than `\/`
NOT = ("~", "\\neg", "\\lnot")
EQUALS = "=="  # also stands for a definition whose head this reader doesn't know


def host_note(modules: Sequence[str]) -> str:
    return (f"the spec loads {', '.join(modules)}, which can run commands or read and write files on this "
            f"machine (or isn't a module Auspex knows). Pass {HOST_FLAG} if you trust the spec")


# --------------------------------------------------------------------------- one module
@dataclass(frozen=True)
class Definition:
    module: str
    name: str
    params: Sequence[str]
    head: Sequence[Tok]
    body: Sequence[Tok]
    text: str  # source without comments

    @property
    def words(self) -> set[str]:
        return {t.text for t in self.body if t.kind == "id"}

    @property
    def primes(self) -> bool:
        return any(t.text in PRIMES for t in self.body)


@dataclass(frozen=True)
class Head:
    """Where a definition starts, the token after its `==`, its name and its parameters."""

    start: int
    body: int
    name: str
    params: Sequence[str] = ()


HEADER = re.compile(r"-{4,}\s*MODULE")


def refuse_other_reading(name: str, text: str, toks: Sequence[Tok]) -> None:
    """Stop at a file in which TLC would find another module than this reader does.

    TLC starts at the first `---- MODULE` of the file, also when that stands in a comment or a string.
    Between the dashes and the word it takes nothing but spaces.
    """
    first = HEADER.search(text)
    start = next((toks[i - 1].pos for i in module_headers(toks)), None)
    if first and (first.start() != start or re.search(r"[^\S ]", first.group())):
        line = text.count("\n", 0, first.start()) + 1
        raise SetupError(f"{name}, line {line}: this looks like a module header and isn't a plain one: it "
                         "stands in a comment or a string, or is split over lines. TLC and these scripts "
                         "could start reading in different places. Take it out")


def refuse_unicode(name: str, source: str, toks: Sequence[Tok]) -> None:
    """TLC takes `\u225c` for `==` and `\u21d2` for `=>`, which this reader doesn't know."""
    if not toks:
        return
    code = STRING.sub(lambda m: blank(m.group()), source[:toks[-1].end])
    odd = re.compile(r"[^\x00-\x7f]").search(code, toks[0].pos)
    if odd:
        line = code.count("\n", 0, odd.start()) + 1
        raise SetupError(f"{name}, line {line}: {odd.group()} outside a comment or a string. These scripts "
                         "read only the ASCII form of TLA+ (==, =>, \\in, <=)")


def module_headers(toks: Sequence[Tok]) -> list[int]:
    """Where the word MODULE of each module header stands. A line of ==== doesn't start a module."""
    return [i for i in range(1, len(toks))
            if toks[i].text == "MODULE" and toks[i - 1].kind == "rule" and toks[i - 1].text[0] == "-"]


def module_body(toks: list[Tok]) -> list[Tok]:
    """What sits between a module's header and the matching ====. TLC ignores the rest."""
    headers = set(module_headers(toks))
    if not headers:
        ends = (i for i, t in enumerate(toks) if t.kind == "rule" and t.text[0] == "=")
        return toks[:next(ends, len(toks))]
    start, depth = min(headers), 0
    for i in range(start, len(toks)):
        if i in headers:
            depth += 1
        elif toks[i].kind == "rule" and toks[i].text[0] == "=":
            depth -= 1
            if depth <= 0:
                return toks[start + 3:i]
    return toks[start + 3:]


def loaded_modules(toks: Sequence[Tok]) -> Iterator[str]:
    """The names after each EXTENDS (a list) and INSTANCE (one)."""
    for i, k in enumerate(toks):
        if k.kind != "id" or k.text not in ("EXTENDS", "INSTANCE"):
            continue
        j = i + 1
        while j < len(toks) and toks[j].kind == "id":
            yield toks[j].text
            if k.text == "INSTANCE" or j + 1 >= len(toks) or toks[j + 1].text != ",":
                break
            j += 2


def declared(toks: Sequence[Tok], i: int) -> Iterator[str]:
    """The names a VARIABLES or CONSTANTS at token `i` declares: `N, Op(_, _), M`."""
    depth, before = 0, ","
    for t in toks[i + 1:]:
        if t.text in ("(", ")"):
            depth += nesting(t)
        elif not depth and t.kind == "id":
            if before != ",":
                return
            yield t.text
        elif not depth and t.text != ",":
            return
        before = t.text


def shapes(toks: Sequence[Tok], end: int) -> Iterator[tuple[int, str, list[str]]]:
    """How the head that ends at token `end` can be read: its first token, name and parameters."""
    last = toks[end]
    before = toks[end - 1] if end else None
    if last.text in (")", "]"):  # Op(a, b) == or f[x \in S] ==
        start = opening(toks, end)
        if start >= 1 and toks[start - 1].kind == "id":
            inner = [x.text for x in toks[start + 1:end] if x.kind == "id" and x.text != "_"]
            yield start - 1, toks[start - 1].text, inner if last.text == ")" else []
        return
    if last.text in ("^+", "^*", "^#") and before and before.kind == "id":  # a^+ ==
        yield end - 1, last.text, [before.text]
    if last.kind != "id":
        return
    if before and before.text == "-.":  # -. a ==
        yield end - 1, "-.", [last.text]
    elif before and end > 1 and before.kind == "sym" and toks[end - 2].kind == "id" \
            and before.text not in (")", "]", "}", ">>", "_"):  # a \op b ==
        yield end - 2, before.text, [toks[end - 2].text, last.text]
    else:
        yield end, last.text, []


def opening(toks: Sequence[Tok], end: int) -> int:
    """Where the bracket that closes at `end` opened, or -1."""
    close = toks[end].text
    want = {")": "(", "]": "["}[close]
    depth = 0
    for j in range(end, -1, -1):
        depth += (toks[j].text == close) - (toks[j].text == want)
        if not depth:
            return j
    return -1


def read_head(toks: Sequence[Tok], equals: int) -> Head | None:
    """The head of the definition whose `==` is token `equals`, or None when it isn't one we know."""
    if equals == 0:
        return None
    for start, name, params in shapes(toks, equals - 1):
        local = start > 0 and toks[start - 1].text == "LOCAL"
        return Head(start - local, equals + 1, name, params)
    return None


class Module:
    """One .tla file: what it loads, declares and defines."""

    def __init__(self, path: Path, text: str) -> None:
        self.path, self.name = path, path.stem
        self.source = blank_comments(text)
        toks = tokens(text)
        refuse_other_reading(path.name, text, toks)
        self.toks = module_body(toks)
        refuse_unicode(path.name, self.source, self.toks)
        self.uses = list(loaded_modules(self.toks))
        self.constants: list[str] = []
        self.variables: list[str] = []
        self.loose: list[Sequence[Tok]] = []  # INSTANCE ... WITH outside a definition: it bends every name
        self.defs: list[Definition] = []
        self._read()

    def _top_level(self) -> Iterator[tuple[int, Tok, int]]:
        """Each token outside a LET, with how many brackets are open around it."""
        lets = depth = 0
        for i, t in enumerate(self.toks):
            depth += nesting(t)
            lets += (t.text == "LET") - (t.text == "IN")
            if lets <= 0:
                yield i, t, depth

    def _read(self) -> None:
        toks = self.toks
        heads: list[Head] = []
        units: list[int] = []
        instances: list[int] = []
        for i, t, depth in self._top_level():
            if t.kind == "rule" or (t.kind == "id" and t.text in UNIT):
                units.append(i)
                if t.text.startswith("VARIABLE"):
                    self.variables += declared(toks, i)
                elif t.text.startswith("CONSTANT"):
                    self.constants += declared(toks, i)
            elif t.text == "INSTANCE" and (i == 0 or toks[i - 1].text != EQUALS):
                units.append(i)
                instances.append(i)
            elif t.text == EQUALS and depth == 0:
                heads.append(self._head(i))
        cuts = sorted([*(h.start for h in heads), *units, len(toks)])
        for i in instances:
            unit = toks[i:next(c for c in cuts if c > i)]
            if any(x.text == "WITH" for x in unit):
                self.loose.append(unit)
        self.defs = [self._definition(h, next(c for c in cuts if c > h.start)) for h in heads]

    def _head(self, equals: int) -> Head:
        head = read_head(self.toks, equals)
        if head:
            return head
        # A head this reader doesn't know: count it in with everything.
        self.loose.append(self.toks[max(equals - 6, 0):equals + 1])
        return Head(equals, equals + 1, EQUALS)

    def _definition(self, head: Head, end: int) -> Definition:
        toks = self.toks
        while end > head.body and toks[end - 1].text == "LOCAL":
            end -= 1
        stop = toks[max(end, head.body) - 1].end
        text = "\n".join(line.rstrip() for line in self.source[toks[head.start].pos:stop].splitlines()
                         if line.strip())
        return Definition(self.name, head.name, head.params, toks[head.start:head.body],
                          toks[head.body:end], text)


# --------------------------------------------------------------------------- a spec and all it loads
@dataclass(frozen=True)
class LeftSide:
    """Something that has to happen before a part of a property says anything."""

    text: str
    formula: str  # "this never happens", in TLA+
    action: bool  # it reads a step, not a state


class Spec:
    """A root module and every module beside it that it loads."""

    def __init__(self, path: Path, folder: Path | None = None) -> None:
        self.root = path.stem
        self.modules: dict[str, Module] = {}
        self.external: set[str] = set()
        self._load(folder or path.parent)
        self.defs: dict[str, list[Definition]] = {}
        for m in self.modules.values():
            for d in m.defs:
                self.defs.setdefault(d.name, []).append(d)
        self.variables = {v for m in self.modules.values() for v in m.variables}
        self.constants = {c for m in self.modules.values() for c in m.constants}

    def _load(self, folder: Path) -> None:
        todo = [self.root]
        while todo:
            name = todo.pop()
            if name in self.modules or name in self.external:
                continue
            f = folder / f"{name}.tla"
            if not f.is_file():
                self.external.add(name)
                continue
            self.modules[name] = Module(f, read_spec(f))
            if name in HOST_MODULES:
                self.external.add(name)
            todo += self.modules[name].uses

    def own_variables(self) -> list[str]:
        """The variables of the root module, or of the modules it loads when it declares none."""
        return self.modules[self.root].variables or sorted(self.variables)

    def host_modules(self) -> list[str]:
        """Modules this spec loads that can run commands or touch files, or that are unknown."""
        inner = {t.text for m in self.modules.values() for i, t in enumerate(m.toks)
                 if i > 1 and m.toks[i - 1].text == "MODULE"}
        return sorted((self.external - PURE_MODULES - inner) | (self.external & HOST_MODULES))

    def _rests_on(self, x: str) -> set[str] | None:
        """The names right under `x`, or None when `x` isn't one of the spec's own."""
        if x in self.defs:
            symbols = {t.text for d in self.defs[x] for t in d.body if t.kind == "sym"}
            return {x} | symbols | {w for d in self.defs[x] for w in d.words}
        if x in self.modules and x != self.root:
            return {d.name for d in self.modules[x].defs}
        return set() if x in self.variables or x in self.constants else None

    def closure(self, name: str) -> set[str]:
        """Every definition, constant, variable and local module `name` rests on, itself included."""
        seen: set[str] = set()
        todo = [name, EQUALS, *(t.text for m in self.modules.values() for unit in m.loose for t in unit)]
        while todo:
            x = todo.pop()
            under = None if x in seen else self._rests_on(x)
            if under is not None:
                seen.add(x)
                todo += under - seen
        return seen

    def mentions_state(self, name: str) -> bool:
        """Does it read a variable, itself or through what it rests on?"""
        return bool(self.closure(name) & self.variables)

    def is_temporal(self, name: str) -> bool:
        """Does it say that something happens in the end: `<>`, `~>` or fairness?"""
        return any(t.text in ("<>", "~>", "WF_", "SF_")
                   for x in self.closure(name) for d in self.defs.get(x, []) for t in d.body)

    def canonical(self, name: str) -> str:
        lines = [f"INSTANCE: {normal(unit)}" for m in sorted(self.modules) for unit in self.modules[m].loose]
        for x in sorted(self.closure(name)):
            lines += [f"{x}: {normal([*d.head, *d.body])}" for d in self.defs.get(x, [])]
            if x in self.variables:
                lines.append(f"VARIABLE {x}")
            if x in self.constants:
                lines.append(f"CONSTANT {x}")
        return "\n".join(lines)

    def digest(self, name: str) -> str:
        return "sha256:" + hashlib.sha256(self.canonical(name).encode()).hexdigest()

    def text(self, name: str) -> str:
        """The source of a definition and of every operator it rests on, for a person to read."""
        names = [name, *sorted(self.closure(name) - {name})]
        return "\n\n".join(d.text for x in names for d in self.defs.get(x, []))

    def leads_to_action(self, name: str) -> bool:
        """Is it an action, or does it rest on one?"""
        return any(self.defs[y][0].primes for y in self.closure(name) if y in self.defs)

    def next_actions(self, name: str = "Next") -> list[str]:
        """The named actions that make up the next-state relation, in order of first use."""
        out: dict[str, None] = {}

        def visit(x: str, seen: tuple[str, ...]) -> None:
            for d in self.defs.get(x, []):
                if d.primes and x != name:
                    out[x] = None
                    return
                for t in d.body:
                    known = t.kind == "id" and t.text in self.defs and t.text not in seen
                    if known and self.leads_to_action(t.text):
                        visit(t.text, (*seen, t.text))

        visit(name, (name,))
        return list(out)

    def reads(self, name: str) -> set[str]:
        """The variables a property looks at. The `vars` of `[A]_vars` isn't counted: it only says that a
        step happened. All of them when this reader finds none."""
        seen: set[str] = set()
        todo = [name]
        while todo:
            x = todo.pop()
            if x not in seen:
                seen.add(x)
                todo += [t.text for d in self.defs.get(x, []) for t in without_subscripts(d.body)]
        return (seen & self.variables) or self.variables

    def changes(self, action: str) -> set[str]:
        """The variables an action gives a next value: `x' = ...`."""
        primed: set[str] = set()
        for d in (d for x in self.closure(action) for d in self.defs.get(x, [])):
            for before, t in zip(d.body, d.body[1:]):
                if t.text == "'":  # after a bracket it can be any variable the action names
                    primed.add(before.text if before.kind == "id" else action)
        return {v for x in primed for v in self.closure(x)} & self.variables

    def writers(self, name: str) -> list[str]:
        """The actions of Next that can change what the property `name` reads. Something that has to
        happen in the end can hang on any of them, so for such a property it is every action."""
        actions = self.next_actions()
        if self.is_temporal(name):
            return actions
        return [a for a in actions if self.changes(a) & self.reads(name)]

    def _source(self, d: Definition) -> str:
        return self.modules[d.module].source

    def steps(self, name: str) -> set[str]:
        """The X of each `[][X]_v` a behavior rests on: its next-state relation."""
        found = set()
        for d in (d for x in self.closure(name) for d in self.defs.get(x, [])):
            for box, bracket, x, close in zip(d.body, d.body[1:], d.body[2:], d.body[3:]):
                if box.text == "[]" and bracket.text == "[" and x.kind == "id" and close.text == "]_":
                    found.add(x.text)
        return found

    def assumptions(self, name: str) -> list[str]:
        """What a behavior takes for granted about whole runs besides WF_ and SF_: each conjunct with a
        `<>`, a `~>`, or a `[]` that isn't the `[][A]_v` of its next-state relation. A liveness property
        that follows from one of these was assumed, not shown."""
        out = []
        for x in sorted(self.closure(name)):
            for d in self.defs.get(x, []):
                parts = (part for part in conjuncts(d.body) if about_runs(part))
                texts = [" ".join(self._source(d)[p[0].pos:p[-1].end].split()) for p in parts]
                out += texts if x == name else [f"{x} == {text}" for text in texts]
        return out

    def fairness(self, name: str) -> list[str]:
        """Every WF_ and SF_ condition a behavior rests on, as written, and what else it assumes about
        whole runs: a person who approves the fairness has to see both."""
        out = self.assumptions(name)
        for d in (d for x in sorted(self.closure(name)) for d in self.defs.get(x, [])):
            for i, t in enumerate(d.body):
                if t.text in ("WF_", "SF_"):
                    j = matching(d.body, i + 1) if d.body[i + 1].text == "<<" else i + 1
                    end = d.body[matching(d.body, j + 1)] if j + 1 < len(d.body) else d.body[j]
                    out.append(" ".join(self._source(d)[t.pos:end.end].split()))
        return out

    def left_sides(self, name: str) -> list[LeftSide]:
        """What has to happen before each part of a property says anything. Only shapes it can cut
        out safely; the rest are left out."""
        return [side for d in self.defs.get(name, []) if not d.params
                for side in Sides(self, self._source(d)).of(d.body, [])]

    def sides_of(self, name: str, binders: list[str]) -> Iterator[LeftSide]:
        """The same for a part of a property that is only the name of another definition."""
        for d in self.defs[name]:
            if not d.params:
                yield from Sides(self, self._source(d)).of(d.body, binders)


class Sides:
    """Takes a formula apart, down to what each part of it needs before it says anything."""

    def __init__(self, spec: Spec, source: str) -> None:
        self.spec, self.source = spec, source

    def of(self, toks: Sequence[Tok], binders: list[str]) -> Iterator[LeftSide]:
        """`binders` has the bounds of each "for all" around these tokens."""
        if not toks:
            return
        inner = unwrap(toks)
        if inner is not None:
            yield from self.of(inner, binders)
        elif toks[0].text == "\\A":
            yield from self.for_all(toks, binders)
        elif toks[0].text == "/\\":  # a bulleted list: look at each item by itself
            for part in items(toks):
                yield from self.of(part, binders)
        elif len(toks) == 1 and toks[0].text in self.spec.defs:
            yield from self.spec.sides_of(toks[0].text, binders)
        else:
            left = left_of_arrow(toks)
            lefts = [left] if left else negated(toks)
            if lefts:
                yield self.side(lefts, binders)

    def for_all(self, toks: Sequence[Tok], binders: list[str]) -> Iterator[LeftSide]:
        """"For all x in S, P" says nothing while S is empty. A left side inside P is asked for some x in S,
        so S is only looked at by itself when P has none."""
        colon = quantifier_end(toks)
        if not colon:
            return
        bounds = [*binders, self.source[toks[1].pos:toks[colon - 1].end]]
        inside = list(self.of(toks[colon + 1:], bounds))
        yield from inside or [LeftSide("some " + ", some ".join(bounds), f"~({some(bounds)}TRUE)",
                                       any(t.text in PRIMES for x in bounds for t in tokens(x)))]

    def side(self, lefts: Sequence[Sequence[Tok]], binders: list[str]) -> LeftSide:
        cuts = [self.source[left[0].pos:left[-1].end] for left in lefts]
        # Keep the columns: bulleted lists in the left side depend on them.
        whole = "\n) /\\ (\n".join(" " * left[0].col + cut for left, cut in zip(lefts, cuts))
        return LeftSide(" /\\ ".join(" ".join(cut.split()) for cut in cuts),
                        f"~({some(binders)}((\n{whole}\n)))",
                        any(t.text in (*PRIMES, "ENABLED") for left in lefts for t in left))


def some(binders: Sequence[str]) -> str:
    return "".join(f"\\E {b} : " for b in binders)


def items(toks: Sequence[Tok]) -> list[Sequence[Tok]]:
    """The items of the bulleted list that starts at token 0."""
    at = [i for i, t in enumerate(toks) if t.text == toks[0].text and t.col == toks[0].col]
    return [toks[a + 1:b] for a, b in zip(at, [*at[1:], len(toks)])]


def conjuncts(toks: Sequence[Tok]) -> Iterator[Sequence[Tok]]:
    """The parts between the "and"s that stand outside every bracket."""
    start = depth = 0
    for i, t in enumerate(toks):
        depth += nesting(t)
        if t.text == "/\\" and not depth:
            if i > start:
                yield toks[start:i]
            start = i + 1
    if start < len(toks):
        yield toks[start:]


def about_runs(toks: Sequence[Tok]) -> bool:
    """Does it say something about whole runs, fairness and `[][A]_v` aside?"""
    for i, t in enumerate(toks):
        if t.text in ("<>", "~>"):
            return True
        if t.text == "[]" and not between_cases(toks, i):
            after = i + 1
            if after >= len(toks) or toks[after].text != "[" or toks[matching(toks, after)].text != "]_":
                return True
    return False


def disjuncts(toks: Sequence[Tok]) -> list[Sequence[Tok]]:
    """The parts of "A or B", or [] when something that binds less tightly holds them together."""
    if toks[0].text == "\\/":
        return items(toks)
    parts, start, i = [], 0, 0
    while i < len(toks) and toks[i].text not in RIGHT_GREEDY:
        if toks[i].text in LOOSER:
            return []
        if toks[i].text == "\\/":
            parts.append(toks[start:i])
            start = i + 1
        i = matching(toks, i) + 1 if toks[i].text in OPEN else i + 1
    return [*parts, toks[start:]]


def negated(toks: Sequence[Tok]) -> list[Sequence[Tok]]:
    """The A of "~A or B", which says the same as `A => B`. "~A or ~B" has no such side: that the two
    never come together is what it claims."""
    parts = disjuncts(toks)
    found = [p[1:] for p in parts if len(p) > 1 and p[0].text in NOT]
    return found if len(found) < len(parts) else []


def without_subscripts(toks: Sequence[Tok]) -> Iterator[Tok]:
    """The tokens, less the state function after `]_` and `>>_`."""
    i = 0
    while i < len(toks):
        yield toks[i]
        i += 1
        if toks[i - 1].text in ("]_", ">>_") and i < len(toks):
            i = matching(toks, i) + 1 if toks[i].text in OPEN else i + 1


def unwrap(toks: Sequence[Tok]) -> Sequence[Tok] | None:
    """The formula inside `[]F`, `(F)` or `[F]_v`, or None when it is none of these."""
    if toks[0].text == "[]":
        return toks[1:]
    if toks[0].text not in ("(", "["):
        return None
    close = matching(toks, 0)
    if toks[0].text == "(":
        return toks[1:-1] if close == len(toks) - 1 else None
    return toks[1:close] if close < len(toks) - 1 and toks[close].text == "]_" else None


def quantifier_end(toks: Sequence[Tok]) -> int | None:
    """The `:` that ends the bounds of the quantifier at token 0."""
    depth = 0
    for j, t in enumerate(toks):
        depth += (t.text in OPEN) - (t.text in (")", "]", "}", ">>"))
        if t.text == ":" and not depth:
            return j
    return None


def left_of_arrow(toks: Sequence[Tok]) -> Sequence[Tok] | None:
    """What stands before the first `=>` or `~>` that isn't inside a bracket or a quantifier."""
    i = 0
    while i < len(toks) and toks[i].text not in RIGHT_GREEDY:
        if toks[i].text in ("=>", "~>"):
            return toks[:i] or None
        i = matching(toks, i) + 1 if toks[i].text in OPEN else i + 1
    return None


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("spec", type=Path)
    ap.add_argument("name", nargs="+")
    a = ap.parse_args(argv)
    tolerant_output()
    if not a.spec.is_file():
        raise SetupError(f"spec not found: {a.spec}")
    spec = Spec(a.spec)
    for name in a.name:
        if name not in spec.defs:
            raise SetupError(f"{name} is not defined in {a.spec}")
        print(f"{name} {spec.digest(name)}\n{spec.text(name)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(run_script(lambda: main(sys.argv[1:])))
