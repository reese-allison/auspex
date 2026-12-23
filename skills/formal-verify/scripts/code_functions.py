"""Find a function or type by name in a source file, so a pointer survives edits above it.

Python is parsed. Other languages are matched by the shape of a definition, which covers the
common ones (Go, TypeScript, JavaScript, Rust, Java, C#, Kotlin, Ruby). Used by
correspondence_check.py.
"""
from __future__ import annotations

import ast
import hashlib
import re
from collections.abc import Iterator, Sequence
from pathlib import Path

from tla_env import read_text

STRINGS_AND_COMMENTS = re.compile(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])'|'[^'\\]{2,}'|//.*|`[^`]*`")
LONGEST_HEAD = 20  # lines a definition's head may take before its opening brace
NOT_A_DEFINITION = re.compile(r"^\s*(return|await|if|for|while|switch|else|throw|new|//|\*)\b")
KEYWORDS = (r"func|fn|function\*?|def|fun|sub|class|struct|enum|trait|interface|object|module|type|const"
            r"|let|var|impl(?:<[^>]*>)?(?:\s+[\w:<>]+\s+for)?")

Lines = tuple[int, int]  # first and last, counted from 1


def closing_brace(lines: Sequence[str], start: int) -> int | None:
    """The line where the first block opened from `start` on closes, or None when none opens."""
    depth, opened = 0, False
    for i in range(start, len(lines)):
        code = STRINGS_AND_COMMENTS.sub("", lines[i])
        opened = opened or "{" in code
        depth += code.count("{") - code.count("}")
        if opened and depth <= 0:
            return i
        if not opened and (code.rstrip().endswith(";") or i - start > LONGEST_HEAD):
            return None
    return None


def indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def last_indented(lines: Sequence[str], start: int) -> int:
    """The last line that stays indented under `start`, and an `end` that closes it."""
    last = start
    for i in range(start + 1, len(lines)):
        if lines[i].strip():
            if indent(lines[i]) <= indent(lines[start]):
                return i if re.match(r"\s*(end|\})\b", lines[i]) else last
            last = i
    return last


def block_end(lines: Sequence[str], start: int) -> int:
    """The last line (from 0) of the definition that starts at `start`."""
    brace = closing_brace(lines, start)
    return last_indented(lines, start) if brace is None else brace


def python_functions(text: str, parts: Sequence[str]) -> list[Lines]:
    found: list[Lines] = []

    def visit(node: ast.AST, names: list[str]) -> None:
        for child in ast.iter_child_nodes(node):
            here = names
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                here = [*names, child.name]
                if here[-len(parts):] == parts:
                    first = min([child.lineno, *(d.lineno for d in child.decorator_list)])
                    found.append((first, child.end_lineno or child.lineno))
            visit(child, here)

    try:
        visit(ast.parse(text), [])
    except SyntaxError:
        return []
    return found


def definition_lines(lines: Sequence[str], within: Sequence[Lines], name: str) -> Iterator[int]:
    """Lines (from 0) inside the ranges that look like a definition of `name`."""
    n = re.escape(name)
    word = re.compile(rf"^\s*(?:[\w()\s,]*\s)?(?:{KEYWORDS})\s+{n}\b")
    method = re.compile(rf"^\s*(?:[\w<>\[\],.?*&]+\s+)*[#]?{n}\s*(?:<[^>]*>)?\([^;]*(?:\{{|\)|,|\()\s*$")
    for first, last in within:
        for i in range(first, last + 1):
            if (word.match(lines[i]) or method.match(lines[i])) and not NOT_A_DEFINITION.match(lines[i]):
                yield i


def go_methods(lines: Sequence[str], owner: str, name: str) -> Iterator[int]:
    """Go puts a method's type in its head, not around it."""
    head = re.compile(rf"^func\s+\(\s*\w*\s*\*?{re.escape(owner)}(?:\[[^\]]*\])?\s*\)\s*{re.escape(name)}\b")
    return (i for i, line in enumerate(lines) if head.match(line))


def find_function(path: Path, dotted: str) -> list[Lines]:
    """Line ranges where `Type.name` or `name` is defined."""
    text, parts = read_text(path), dotted.split(".")
    if path.suffix == ".py":
        return python_functions(text, parts)
    lines = text.splitlines()
    ranges = [(0, len(lines) - 1)]
    for depth, name in enumerate(parts):
        method = path.suffix == ".go" and depth > 0 and depth == len(parts) - 1
        hits = go_methods(lines, parts[depth - 1], name) if method else definition_lines(lines, ranges, name)
        ranges = [(i, block_end(lines, i)) for i in dict.fromkeys(hits)]
    return [(a + 1, b + 1) for a, b in ranges]


def code_text(path: Path, where: Lines) -> str:
    first, last = where
    return "\n".join(line.rstrip() for line in read_text(path).splitlines()[first - 1:last])


def code_digest(path: Path, where: Lines) -> str:
    return "sha256:" + hashlib.sha256(code_text(path, where).encode()).hexdigest()
