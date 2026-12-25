"""Read TLC .cfg files and split TLA+ value text."""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from tla_tokens import blank_comments

CFG_KEYWORDS = {
    "SPECIFICATION", "INIT", "NEXT", "INVARIANT", "INVARIANTS", "PROPERTY",
    "PROPERTIES", "CONSTANT", "CONSTANTS", "CONSTRAINT", "CONSTRAINTS",
    "ACTION_CONSTRAINT", "ACTION_CONSTRAINTS", "SYMMETRY", "VIEW", "ALIAS",
    "CHECK_DEADLOCK", "POSTCONDITION",
}
SINGULAR = {
    "INVARIANTS": "INVARIANT", "PROPERTIES": "PROPERTY", "CONSTANTS": "CONSTANT",
    "CONSTRAINTS": "CONSTRAINT", "ACTION_CONSTRAINTS": "ACTION_CONSTRAINT",
}
STRING = r'"(?:[^"\\]|\\.)*"'
WORD = re.compile(rf"{STRING}|[A-Za-z_][A-Za-z0-9_!]*|<-|=|\S")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
TYPE_NAMES = re.compile(r"^(TypeOK|TypeOk|TypeInvariant|TypeInv)\b")
CHECKING = ("INVARIANT", "PROPERTY")
BEHAVIOR = ("SPECIFICATION", "INIT", "NEXT")
NARROWING = ("CONSTRAINT", "ACTION_CONSTRAINT", "VIEW")  # each leaves states out of a run
ASSIGN = ("=", "<-")
CFG_VALUE = re.compile(rf"\d+|{STRING}|[A-Za-z_][A-Za-z0-9_]*")

Sections = dict[str, list[str]]


def parse_cfg(text: str) -> Sections:
    """Map each cfg keyword (normalized to singular) to the words after it."""
    sections: Sections = {}
    current = None
    for word in WORD.findall(blank_comments(text)):
        if word in CFG_KEYWORDS:
            current = SINGULAR.get(word, word)
            sections.setdefault(current, [])
        elif current:
            sections[current].append(word)
    return sections


def cfg_names(sections: Sections, key: str) -> list[str]:
    return [w for w in sections.get(key, []) if NAME.fullmatch(w)]


def checked_names(sections: Sections) -> list[str]:
    """Every invariant and property the cfg checks."""
    return cfg_names(sections, "INVARIANT") + cfg_names(sections, "PROPERTY")


def claims(cfg_text: str) -> list[str]:
    """What the cfg checks about behavior: each name once, type invariants left out."""
    return [n for n in dict.fromkeys(checked_names(parse_cfg(cfg_text))) if not TYPE_NAMES.match(n)]


def cfg_overrides(cfg_text: str) -> dict[str, str]:
    """The `A <- B` entries of a cfg: A, and the definition TLC uses for it."""
    return {name: words[-1] for name, operator, words in assignments(parse_cfg(cfg_text).get("CONSTANT", []))
            if operator == "<-" and words}


def without_sections(cfg_text: str, keywords: Sequence[str]) -> str:
    """The cfg text with those sections (given as singular keywords) left out.

    Works on lines, not words, so constant values (strings with spaces) stay as written.
    """
    out, skipping = [], False
    for line in blank_comments(cfg_text).splitlines():
        first = (line.split() or [""])[0]
        if first in CFG_KEYWORDS:
            skipping = SINGULAR.get(first, first) in keywords
        if line.strip() and not skipping:
            out.append(line)
    return "\n".join(out) + "\n"


def cfg_with_only(cfg_text: str, name: str) -> str:
    """The cfg text checking `name` and nothing else."""
    kind = "INVARIANT" if name in cfg_names(parse_cfg(cfg_text), "INVARIANT") else "PROPERTY"
    return f"{without_sections(cfg_text, CHECKING)}{kind} {name}\n"


def split_top(s: str, sep: str) -> list[str]:
    """Split on `sep` where it isn't inside brackets or a string: {<<1, 2>>, 3} has two items."""
    parts: list[str] = []
    cur: list[str] = []
    depth, i, in_str = 0, 0, False
    while i < len(s):
        piece = s[i:i + 2] if s[i:i + 2] in ("<<", ">>") and not in_str else s[i]
        if piece == '"' and (i == 0 or s[i - 1] != "\\"):
            in_str = not in_str
        if not in_str:
            depth += (piece in ("(", "[", "{", "<<")) - (piece in (")", "]", "}", ">>"))
            if depth == 0 and s.startswith(sep, i):
                parts.append("".join(cur).strip())
                cur = []
                i += len(sep)
                continue
        cur.append(piece)
        i += len(piece)
    parts.append("".join(cur).strip())
    return parts


def fits_cfg(value: str) -> bool:
    """Has TLC's config a form for this value? It takes a number, a string, a name (TRUE, FALSE, or else a
    model value) and a set of those. It has none for a record, a function, a sequence, `1..3` or -1."""
    text = value.strip()
    if text.startswith("{") and text.endswith("}"):
        return all(fits_cfg(x) for x in split_top(text[1:-1], ",") if x)
    return bool(CFG_VALUE.fullmatch(text))


def assignments(words: list[str]) -> list[tuple[str, str, list[str]]]:
    """Group the words of a CONSTANT section into (name, operator, value words)."""
    out: list[tuple[str, str, list[str]]] = []
    depth = 0
    for i, word in enumerate(words):
        depth += (word in "([{") - (word in ")]}")
        operator = words[i + 1] if i + 1 < len(words) else ""
        if depth == 0 and operator in ASSIGN and NAME.fullmatch(word):
            out.append((word, operator, []))
        elif out and not (word in ASSIGN and not out[-1][2]):
            out[-1][2].append(word)
    return out


def cfg_constants(text: str) -> frozenset[str]:
    """The CONSTANT assignments of a cfg as normalized "Name=value" strings.

    Two checks run at the same bounds when these sets are equal. Set values are
    compared without regard to element order, so {p1, p2} equals {p2, p1}.
    """
    out = []
    for name, operator, words in assignments(parse_cfg(text).get("CONSTANT", [])):
        value = "".join(words)
        if value.startswith("{") and value.endswith("}"):
            value = "{" + ",".join(sorted(x for x in split_top(value[1:-1], ",") if x)) + "}"
        out.append(f"{name}{operator}{value}")
    return frozenset(out)


@dataclass(frozen=True)
class Model:
    """What a check explores, whatever it looks for there."""

    constants: frozenset[str]
    behavior: tuple[str, ...]
    narrowing: frozenset[str]

    def speaks_for(self, main: Model) -> bool:
        """Is everything reached here also reached in `main`? The constants have to be the same,
        and whatever cuts states away in `main` has to cut them away here too."""
        return self.constants == main.constants and main.narrowing <= self.narrowing


def model_of(cfg_text: str) -> Model:
    s = parse_cfg(cfg_text)
    return Model(cfg_constants(cfg_text), tuple(w for key in BEHAVIOR for w in (key, *s.get(key, []))),
                 frozenset(f"{key} {word}" for key in NARROWING for word in s.get(key, [])))
