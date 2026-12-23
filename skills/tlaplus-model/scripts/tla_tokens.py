"""Split TLA+ source into tokens the way TLC reads it: nested comments, strings, bulleted lists.

Used by tla_text.py. Nothing here knows what a definition is.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

TOKEN = re.compile(r"""
    (?P<str>"(?:\\.|[^"\\\n])*")
  | (?P<rule>-{4,}|={4,})
  | (?P<sym>\]_|>>_|/\\|\\/|=>|~>|-\+->|==|<<|>>|\[\]|<>|\|->|->|<-|<=>|<=|>=|\.\.\.|\.\.
        |\\[A-Za-z]+|\\|::=|:=|:>|<:|@@|/=
        |\+\+|--|\*\*|//|\^\^|\^[+*\#]|%%|\#\#|\$\$|\?\?|!!|&&|\|\||\|-|\|=|-\||=\||-\.|\(\+\)|\(-\)|\(\.\)|\(/\)|\(\\X\)
        |'|[^\sA-Za-z0-9_])
  | (?P<id>[A-Za-z0-9_]+)
""", re.X)
# What ends a stretch of plain text, outside a comment and inside one.
OUTSIDE = re.compile(r'\(\*|\\\*[^\n]*|"(?:\\.|[^"\\\n])*"')
INSIDE = re.compile(r"\(\*|\*\)")
STRING = re.compile(r'"(?:\\.|[^"\\\n])*"')
FAIRNESS = ("WF_", "SF_")
BULLETS = ("/\\", "\\/")
OPEN = {"(": (")",), "[": ("]", "]_"), "{": ("}",), "<<": (">>", ">>_")}
# Words that an expression comes after, and symbols that end one.
NOT_A_VALUE = {"IF", "THEN", "ELSE", "LET", "IN", "CASE", "OTHER", "CHOOSE", "LAMBDA", "DOMAIN", "SUBSET",
               "UNION", "ENABLED", "UNCHANGED", "EXCEPT", "ASSUME", "PROVE"}
AFTER_VALUE = (")", "]", "}", ">>", "'", "@", "^+", "^*", "^#")
CLOSE = tuple(c for closers in OPEN.values() for c in closers)


@dataclass(frozen=True)
class Tok:
    kind: str  # "str", "rule", "sym" or "id"
    text: str
    line: int  # from 1
    col: int  # from 0
    pos: int

    @property
    def end(self) -> int:
        return self.pos + len(self.text)


def blank(text: str) -> str:
    """The text with every character but the line ends replaced by a space."""
    return re.sub(r"[^\n]", " ", text)


def blank_comments(text: str) -> str:
    """The text with comments replaced by spaces, so every other character keeps its place.

    TLA+ comments nest and a string can hold a comment marker; a regular expression gets
    both wrong, which would let a definition hide from the checks but not from TLC.
    """
    out: list[str] = []
    depth = pos = 0
    while m := (INSIDE if depth else OUTSIDE).search(text, pos):
        before, mark = text[pos:m.start()], m.group()
        out.append(blank(before) if depth else before)
        out.append(mark if mark.startswith('"') else blank(mark))
        depth += (mark == "(*") - (mark == "*)")
        pos = m.end()
    out.append(blank(text[pos:]) if depth else text[pos:])
    return "".join(out)


def tokens(text: str) -> list[Tok]:
    """The tokens of `text`, comments left out. `WF_vars` counts as two: `WF_` and `vars`."""
    clean = blank_comments(text)
    starts = [0, *(m.end() for m in re.finditer("\n", clean))]
    out: list[Tok] = []
    line = 0
    for m in TOKEN.finditer(clean):
        while line + 1 < len(starts) and starts[line + 1] <= m.start():
            line += 1
        kind, word, col, at = str(m.lastgroup), m.group(), m.start() - starts[line], m.start()
        if kind == "id" and word.startswith(FAIRNESS) and word not in FAIRNESS:
            out += [Tok("sym", word[:3], line + 1, col, at), Tok("id", word[3:], line + 1, col + 3, at + 3)]
        else:
            out.append(Tok(kind, word, line + 1, col, at))
    return out


def matching(toks: Sequence[Tok], i: int) -> int:
    """Where the bracket at `i` closes, or the last token when it never does."""
    waiting = [OPEN[toks[i].text]]
    for j in range(i + 1, len(toks)):
        if toks[j].text in OPEN:
            waiting.append(OPEN[toks[j].text])
        elif toks[j].text in waiting[-1]:
            waiting.pop()
            if not waiting:
                return j
    return len(toks) - 1


def between_cases(toks: Sequence[Tok], i: int) -> bool:
    """Does the `[]` at `i` stand between two arms of a CASE? Then it follows a whole expression, and the
    `[]` that means "always" never does."""
    before = toks[i - 1] if i else None
    if before is None or before.text in NOT_A_VALUE:
        return False
    return before.kind in ("id", "str") or before.text in AFTER_VALUE


def nesting(tok: Tok) -> int:
    """1 for an opening bracket, -1 for a closing one, else 0."""
    return (tok.text in OPEN) - (tok.text in CLOSE)


def normal(toks: Sequence[Tok]) -> str:
    """Tokens joined by spaces, with the layout that changes meaning kept.

    The column of a bulleted /\\ or \\/ decides which list it belongs to, so each one carries
    the rank of its column among the definition's line starts and bullets.
    """
    lines = [0, *(t.line for t in toks)]
    starts_line = [a != b for a, b in zip(lines, lines[1:])]
    cols = sorted({t.col for t, first in zip(toks, starts_line) if first or t.text in BULLETS})
    rank = {c: i for i, c in enumerate(cols)}

    def written(t: Tok, *, first: bool) -> str:
        if t.text in BULLETS:
            return f"{t.text}@{rank[t.col]}"
        return f"|{rank[t.col]}|{t.text}" if first else t.text

    return " ".join(written(t, first=first) for t, first in zip(toks, starts_line))
