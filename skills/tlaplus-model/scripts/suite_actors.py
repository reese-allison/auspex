"""Whose steps a model takes: the S of each `\\E x \\in S : Step(x)` in its behavior.

With one member in such a set nothing can interfere, so suite_strict.py asks for two. A constant that only
says how the system starts, or that a guard reads, isn't such a set. Neither is a role: `Old = {s1}` is fine
when steps are also taken for the members of `Servers = {s1, s2}`.
"""
from __future__ import annotations

import operator
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import reduce

from suite_approved import behaviors
from tla_cfg import cfg_constants
from tla_text import PRIMES, Spec, quantifier_end
from tla_tokens import BULLETS, Tok, matching, nesting, tokens

SET_OPERATORS = {"\\cup": operator.or_, "\\union": operator.or_, "\\": operator.sub,
                 "\\cap": operator.and_, "\\intersect": operator.and_}
DEEPEST = 20  # definitions that stand for one another, so that a circle ends
MOST = 1000  # members of a range
Members = frozenset[str]


@dataclass(frozen=True)
class Draw:
    """A step is taken for one member of `bound`."""

    action: str  # the definition it stands in
    bound: Sequence[Tok]


def scope(toks: Sequence[Tok], at: int, colon: int) -> Sequence[Tok]:
    """What the quantifier at `at` speaks about: up to the bracket that closes around it, or the next bullet
    of a list it stands in."""
    inside = toks[colon + 1:]
    edge = inside[0].col if inside and inside[0].text in BULLETS else toks[at].col
    depth, line = 0, toks[colon].line
    for j, t in enumerate(inside):
        depth += nesting(t)
        if depth < 0 or (not depth and t.text in BULLETS and t.line > line and t.col < edge):
            return inside[:j]
        line = t.line
    return inside


def bounds_of(toks: Sequence[Tok]) -> Iterator[Sequence[Tok]]:
    """The sets in `a, b \\in S, c \\in T`."""
    start, depth = None, 0
    for i, t in enumerate(toks):
        depth += nesting(t)
        if depth:
            continue
        if t.text == "\\in":
            start = i + 1
        elif t.text == "," and start is not None:
            yield toks[start:i]
            start = None
    if start is not None:
        yield toks[start:]


def draws(spec: Spec, behavior: str) -> Iterator[Draw]:
    for name in sorted(spec.closure(behavior)):
        for d in spec.defs.get(name, []):
            for i, t in enumerate(d.body):
                end = quantifier_end(d.body[i:]) if t.text == "\\E" else None
                if end and takes_step(spec, scope(d.body, i, i + end)):
                    yield from (Draw(name, s) for s in bounds_of(d.body[i + 1:i + end]))


def takes_step(spec: Spec, toks: Sequence[Tok]) -> bool:
    return any(t.text in PRIMES or (t.kind == "id" and spec.leads_to_action(t.text)) for t in toks)


class Actors:
    """The sets one cfg takes steps for."""

    def __init__(self, spec: Spec, cfg_text: str) -> None:
        self.spec = spec
        # `Workers={w1,w2}` or `Workers<-Two`, by name
        self.given = {re.split("=|<-", c)[0]: c for c in cfg_constants(cfg_text)}
        self.draws = [d for name in behaviors([cfg_text]) for d in draws(spec, name)]

    def variables(self) -> dict[str, list[str]]:
        """Each variable that steps are taken for the members of, and the actions that do."""
        out: dict[str, list[str]] = {}
        for d in self.draws:
            if len(d.bound) == 1 and d.bound[0].text in self.spec.variables:
                out.setdefault(d.bound[0].text, []).append(d.action)
        return out

    def alone(self) -> dict[str, str]:
        """The constants that leave one actor or none, as the cfg gives them."""
        under = {x for d in self.draws for t in d.bound if t.kind == "id" for x in self.spec.closure(t.text)}
        text = " ".join(t.text for d in self.draws for t in d.bound)
        text += " ; " + " ; ".join(" ".join(t.text for t in d.body)
                                   for x in sorted(under) for d in self.spec.defs.get(x, []))
        teams = [m for m in (self.members(d.bound) for d in self.draws) if m and len(m) > 1]
        out = {}
        for name in sorted(under & self.given.keys()):
            own = self.members(tokens(name))
            alone = (counts_to(name, text) if self.number(tokens(name)) in (0, 1)
                     else own is not None and len(own) <= 1 and not any(own <= team for team in teams))
            if alone:
                out[name] = self.given[name]
        return out

    # ----------------------------------------------------------------- reading a set
    def meaning(self, name: str) -> Sequence[Tok]:
        """What a constant or a definition without parameters stands for."""
        if name in self.given:
            return tokens(self.given[name][len(name):].lstrip("=<-"))
        found = self.spec.defs.get(name, [])
        return found[0].body if len(found) == 1 and not found[0].params else []

    def members(self, toks: Sequence[Tok], depth: int = 0) -> Members | None:
        """The members of a set, or None when it can't be read off the text."""
        parts, ops, start, i = [], [], 0, 0
        while i < len(toks):
            if toks[i].text in SET_OPERATORS:
                parts.append(toks[start:i])
                ops.append(SET_OPERATORS[toks[i].text])
                start = i + 1
            i = matching(toks, i) + 1 if nesting(toks[i]) > 0 else i + 1
        sets: list[Members] = []
        for part in (*parts, toks[start:]):
            one = self.plain(part, depth) if part and depth < DEEPEST else None
            if one is None:
                return None
            sets.append(one)
        return reduce(lambda have, x: x[0](have, x[1]), zip(ops, sets[1:]), sets[0])

    def plain(self, toks: Sequence[Tok], depth: int) -> Members | None:
        """The members of a set written without an operator between sets."""
        if len(toks) == 1:
            return self.members(self.meaning(toks[0].text), depth + 1)
        whole = matching(toks, 0) == len(toks) - 1 if nesting(toks[0]) > 0 else False
        if whole and toks[0].text == "(":
            return self.members(toks[1:-1], depth + 1)
        if whole and toks[0].text == "{" and all(t.kind != "sym" or t.text == "," for t in toks[1:-1]):
            return frozenset(self.given.get(t.text, f"={t.text}").split("=")[-1]
                             for t in toks[1:-1] if t.text != ",")
        to = next((i for i, t in enumerate(toks) if t.text == ".."), 0)
        first, last = self.number(toks[:to]), self.number(toks[to + 1:])
        if first is None or last is None or last - first > MOST:
            return None
        return frozenset(map(str, range(first, last + 1)))

    def number(self, toks: Sequence[Tok]) -> int | None:
        """`3`, `N` or `N - 1`."""
        if len(toks) == len(("N", "-", "1")) and toks[1].text == "-":
            n, less = self.number(toks[:1]), self.number(toks[2:])
            return None if n is None or less is None else n - less
        text = toks[0].text if len(toks) == 1 else ""
        text = self.given.get(text, f"={text}").split("=")[-1]
        return int(text) if text.isdecimal() else None


def counts_to(name: str, text: str) -> bool:
    """Do these definitions number the actors `1..name` or `0..name-1`?"""
    return re.search(rf"(?<!\S)(1 \.\.|0 \.\.(?= {name} - 1\b)) {name}(?!\w)", text) is not None
