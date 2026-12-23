#!/usr/bin/env python3
"""Check that model -> code pointers still resolve (the drift check).

Scans .tla/.qnt/.cfg/.md files under a formal/ directory for tags of the form
    src: path/to/file.ext#Type.function     (or :10-24, :10, or no lines)
and CORRESPONDENCE.md table cells like `path/to/file.ext#Type.function`. Prefer the function
name: it survives edits above it, and the check fails when the function is gone.

Usage:
    correspondence_check.py formal/ [--root .] [--since <git-ref>] [--json]
    correspondence_check.py formal/lease --handoff       # before the code exists
    correspondence_check.py formal/ --record code.json   # keep a digest of each mapped function
    correspondence_check.py formal/ --compare code.json  # fail when mapped code was rewritten
    correspondence_check.py formal/lease --partial --record code.json  # while the code is being built

--handoff asks a different question: does every action and variable of the spec have a row
that names where it will live? Code that isn't there yet is counted, not failed.

--partial is for a design that is built in steps: a file or function that isn't there yet is listed as
not built, and doesn't fail. One that --record's or --compare's file has did exist, so it still fails.

Exit codes: 0 all pointers resolve (with --partial, those of the code that is there); 1 broken
pointers, a CORRESPONDENCE.md row whose path has no lines yet (`app/x.py:`), code that changed since
--compare, or no code pointers at all; 2 usage error.
With --since, also lists mapped source files changed since <git-ref> (informational).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tlaplus-model" / "scripts"))
from code_functions import code_digest, code_text, find_function
from tla_env import SetupError, program_path, read_text, run_script, tolerant_output
from tla_text import Spec

RESULT_FORMAT = 1  # of --json and --record
# Paths may use / or \ (written on Windows); both are read as /.
TARGET = r"([\w./\\@+-]+\.[A-Za-z0-9]+)"
PLACE = r"(?::(\d+)(?:-(\d+))?|#([\w.$]+))"  # lines, or a function
TAG = re.compile(rf"src:\s*`?{TARGET}{PLACE}?`?")
CELL = re.compile(rf"`{TARGET}{PLACE}`")
# A comment that is a src tag and nothing else, so its path must be one TAG can read.
SRC_COMMENT = re.compile(r"^\s*(?:\\\*|\(\*|//)\s*src:\s*(.*?)\s*$")
# A CORRESPONDENCE.md cell left for later: `app/x.py:` with no lines after the colon.
UNFILLED = re.compile(rf"`{TARGET}:`")
SPEC_EXT = {".tla", ".qnt", ".cfg"}
MODEL_EXT = SPEC_EXT | {".md"}
MAP_CELLS = 3  # model element, code, kind


@dataclass(frozen=True)
class Pointer:
    """A place in the model that points at code. `start` and `function` are None for a whole file."""

    model_file: Path
    model_line: int
    target: str
    start: int | None = None
    end: int | None = None
    function: str | None = None

    @property
    def place(self) -> str:
        if self.function:
            return f"{self.target}#{self.function}"
        return self.target + (f":{self.start}-{self.end}" if self.start is not None else "")

    def __str__(self) -> str:
        return f"{self.model_file}:{self.model_line} -> {self.place}"

    def at(self) -> dict[str, object]:
        return {"model_file": str(self.model_file), "model_line": self.model_line, "target": self.target}


# --------------------------------------------------------------------------- reading the model files
def model_lines(formal: Path) -> Iterator[tuple[Path, int, str]]:
    for f in sorted(formal.rglob("*")):
        if f.suffix in MODEL_EXT and f.is_file():
            for number, line in enumerate(read_text(f).splitlines(), 1):
                yield f, number, line


def is_map(path: Path) -> bool:
    return path.name.upper().startswith("CORRESPONDENCE")


def pointers(formal: Path) -> list[Pointer]:
    """Every pointer to code, each once. Pointers to model files (`Spec.tla:12`) are included."""
    found: dict[Pointer, None] = {}
    for f, number, line in model_lines(formal):
        for m in [*TAG.finditer(line), *(CELL.finditer(line) if is_map(f) else ())]:
            path, start, end, function = m.group(1).replace("\\", "/"), m.group(2), m.group(3), m.group(4)
            found[Pointer(f, number, path, int(start) if start else None,
                          int(end or start) if start else None, function)] = None
    return list(found)


def unfilled(formal: Path) -> list[Pointer]:
    return [Pointer(f, number, m.group(1).replace("\\", "/"))
            for f, number, line in model_lines(formal) if is_map(f) for m in UNFILLED.finditer(line)]


def unreadable(formal: Path) -> list[Pointer]:
    """src: comments in a spec whose path this script can't read, which would go unchecked."""
    return [Pointer(f, number, m.group(1))
            for f, number, line in model_lines(formal)
            if f.suffix in SPEC_EXT and (m := SRC_COMMENT.match(line)) and not TAG.search(line)]


@dataclass(frozen=True)
class MapRow:
    """One row of a CORRESPONDENCE.md map: what the model calls it, and where its code is."""

    line: int
    names: list[str]
    code: str
    kind: str


def row_places(row: MapRow) -> list[str]:
    """Where a row says its code is, written the way Pointer.place writes it."""
    cells = [Pointer(Path(), 0, path.replace("\\", "/"), int(start) if start else None,
                     int(end or start) if start else None, function or None)
             for path, start, end, function in CELL.findall(row.code)]
    return [p.place for p in cells] + [path.replace("\\", "/") for path in UNFILLED.findall(row.code)]


def map_rows(page: Path) -> list[MapRow]:
    rows = []
    for number, line in enumerate(read_text(page).splitlines(), 1):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.strip().startswith("|") and len(cells) >= MAP_CELLS and "`" in cells[0]:
            rows.append(MapRow(number, re.findall(r"`(\w+)", cells[0]), cells[1], cells[2].lower()))
    return rows


# --------------------------------------------------------------------------- does a pointer lead there?
def resolve(p: Pointer, root: Path) -> tuple[Pointer, str | None]:
    """The pointer with its lines filled in, and why it leads nowhere, or None."""
    code = root / p.target
    if not code.is_file():
        return p, "file missing"
    if p.function:
        hits = find_function(code, p.function)
        if len(hits) != 1:
            return p, (f"{p.function} is defined {len(hits)} times there"
                       + (" (add the type: Type.name)" if hits else ""))
        return replace(p, start=hits[0][0], end=hits[0][1]), None
    if p.start is None or p.end is None:
        return p, None
    if p.start < 1 or p.end < p.start:
        return p, "bad line range (lines count from 1, start before end)"
    n = len(read_text(code).splitlines())
    return p, f"line {p.end} past end of file ({n} lines)" if p.end > n else None


def trace_config(page: Path) -> dict[str, object] | None:
    """The trace.json beside a map, or None when there is none to read."""
    try:
        doc = json.loads((page.parent / "trace.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def owners(row: MapRow, page: Path, root: Path) -> list[Pointer]:
    """The functions a row of kind `action` says log it."""
    if not row.kind.startswith("action"):
        return []
    return [Pointer(page, row.line, path, function=function)
            for path, _, _, function in CELL.findall(row.code) if function and (root / path).is_file()]


def silent_actions(formal: Path, root: Path) -> Iterator[tuple[Pointer, str]]:
    """Logged actions whose mapped function never mentions the action's name in quotes.

    A trace can only stand for the code when the code itself logs it. Where a trace.json sits
    beside the map, each action (free and environment ones aside) must be logged by its owner.
    """
    for page in filter(is_map, formal.rglob("*.md")):
        cfg = trace_config(page)
        if cfg is None:
            continue
        free = set(re.findall(r"\w+", str(cfg.get("free_actions", []))))
        for row in map_rows(page):
            code = [(p, code_text(root / p.target, where)) for p in owners(row, page, root)
                    for where in find_function(root / p.target, str(p.function))]
            for name in row.names if code else []:
                if name not in free and not any(re.search(rf"[\"'`]{name}[\"'`]", text) for _, text in code):
                    yield code[0][0], f"never logs the action {name}, so no trace of it comes from this code"


def changed_since(ref: str, root: Path, targets: set[str]) -> list[str] | None:
    """The mapped files git says changed after `ref`, or None when git can't tell."""
    if not targets:
        return []
    git = program_path("git")
    if not git:
        print("warning: git diff failed: git not found", file=sys.stderr)
        return None
    r = subprocess.run([git, "-C", str(root), "diff", "--name-only", "--relative", f"{ref}..HEAD", "--",
                        *sorted(targets)],
                       capture_output=True, encoding="utf-8", errors="replace", check=False)
    if r.returncode != 0:
        print(f"warning: git diff failed: {r.stderr.strip()}", file=sys.stderr)
        return None
    return [line for line in r.stdout.splitlines() if line]


# --------------------------------------------------------------------------- the report
@dataclass(frozen=True)
class Report:
    pointers: list[Pointer]
    broken: list[tuple[Pointer, str]]
    unfilled: list[Pointer]
    targets: set[str]
    code: dict[str, dict[str, object]]  # a digest for each piece of mapped code
    rewritten: list[str] = field(default_factory=list)  # differs from --compare's file
    not_built: list[str] = field(default_factory=list)  # places with no code yet, with --partial
    waiting: list[str] = field(default_factory=list)  # actions none of whose code is there yet

    @property
    def ok(self) -> bool:
        return bool(self.targets) and not (self.broken or self.unfilled or self.rewritten)

    def as_json(self, changed: list[str] | None) -> dict[str, object]:
        return {"format": RESULT_FORMAT, "ok": self.ok, "pointers": len(self.pointers),
                "broken": [{**p.at(), "start": p.start, "end": p.end, "function": p.function, "problem": why}
                           for p, why in self.broken],
                "unfilled": [p.at() for p in self.unfilled], "rewritten": self.rewritten,
                "not_built": self.not_built, "actions_not_built": self.waiting, "changed_since": changed}

    def print(self) -> None:
        print(f"{len(self.pointers)} pointers, {len(self.targets)} source files, {len(self.broken)} broken")
        for p, why in self.broken:
            print(f"  BROKEN {p} ({why})")
        for place in self.rewritten:
            print(f"  REWRITTEN {place} (its code changed since the digest was kept; read it again, then "
                  "--record)")
        for place in self.not_built:
            print(f"  NOT BUILT YET {place}")
        for p in self.unfilled:
            print(f"  NO LINES {p} (fill in the function or the line range)")
        if not self.targets:
            print("  no pointers to code found: nothing was checked")


def check(formal: Path, root: Path) -> Report:
    found = pointers(formal)
    # Skip pointers to model files themselves (e.g. `Spec.tla:12`).
    resolved = [resolve(p, root) for p in found if Path(p.target).suffix not in SPEC_EXT]
    broken = [(p, why) for p, why in resolved if why]
    broken += [(p, "this src: path can't be read: write path/to/file.ext#function or :10-24, without spaces")
               for p in unreadable(formal)]
    broken += silent_actions(formal, root)
    code: dict[str, dict[str, object]] = {
        p.place: {"digest": code_digest(root / p.target, (p.start, p.end)), "lines": [p.start, p.end]}
        for p, why in resolved if not why and p.start and p.end}
    return Report(found, broken, unfilled(formal), {p.target for p, _ in resolved},
                  dict(sorted(code.items())))


def kept_digests(kept: Path) -> dict[str, str]:
    """What --record kept: a digest for each place."""
    try:
        then = json.loads(kept.read_text(encoding="utf-8"))["code"]
        return {place: entry["digest"] for place, entry in then.items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise SetupError(f"can't read {kept}: {e}") from e


def rewritten(kept: Path, code: Mapping[str, Mapping[str, object]]) -> list[str]:
    """Mapped code whose text differs from what --record kept."""
    digests = kept_digests(kept)
    return sorted(place for place in digests.keys() | code.keys()
                  if digests.get(place) != code.get(place, {}).get("digest"))


# --------------------------------------------------------------------------- while the code is being built
def is_absent(p: Pointer, root: Path) -> bool:
    """There is no such file, or nothing in it by that name."""
    code = root / p.target
    return not code.is_file() or bool(p.function and not find_function(code, p.function))


def partial(report: Report, formal: Path, root: Path, before: Collection[str]) -> Report:
    """The report with code that was never there set apart. `before` has the places that once were."""
    absent = {p for p in (*(p for p, _ in report.broken), *report.unfilled) if is_absent(p, root)}
    gone = {p for p in absent if p.place in before}
    absent -= gone
    broken = [(p, f"it was there when its code was last recorded: {why}" if p in gone else why)
              for p, why in report.broken if p not in absent]
    places = {p.place for p in absent}
    code: dict[str, set[str]] = {}
    for row in (r for page in formal.rglob("*.md") if is_map(page) for r in map_rows(page)):
        for name in row.names if row.kind.startswith("action") else []:
            code.setdefault(name, set()).update(row_places(row))
    return replace(report, broken=broken, unfilled=[p for p in report.unfilled if p not in absent],
                   not_built=sorted(places), waiting=[n for n, at in code.items() if at and at <= places])


# --------------------------------------------------------------------------- before the code exists
def specs_of(page: Path) -> list[Path]:
    """The specs a map is about: the one checks.json names, else every one with a Next."""
    try:
        checks = json.loads((page.parent / "checks.json").read_text(encoding="utf-8"))
        return [page.parent / str(checks["spec"])]
    except (OSError, ValueError, KeyError, TypeError):
        return [f for f in page.parent.rglob("*.tla") if "Next" in Spec(f).defs]


def unmapped(page: Path, rows: Sequence[MapRow]) -> Iterator[str]:
    named = {n for r in rows for n in r.names}
    for f in specs_of(page):
        if not f.is_file():
            yield f"{page.name}: the spec {f.name} isn't there"
            continue
        spec = Spec(f)
        for kind, names in (("action", spec.next_actions()), ("variable", sorted(spec.variables))):
            yield from (f"{page.name}: no row for the {kind} {n} of {f.name}"
                        for n in names if n not in named)


def has_pointer(row: MapRow) -> bool:
    return bool(CELL.search(row.code) or UNFILLED.search(row.code))


def bad_row(row: MapRow) -> str | None:
    names = ", ".join(row.names)
    if not row.code or "path/to/file" in row.code:
        return f"{names} has no code cell"
    if row.kind.startswith("action") and not has_pointer(row):
        return (f"{names} needs the function that will own it, like `app/lease.py#LeaseServer.request` (or "
                "the kind `environment` if no code does)")
    return None


def handoff(formal: Path) -> tuple[list[str], int]:
    """Problems with a map written before the code, and how many rows name their code."""
    pages = sorted(formal.rglob("CORRESPONDENCE.md"))
    if not pages:
        return ["no CORRESPONDENCE.md"], 0
    problems: list[str] = []
    named = 0
    for page in pages:
        rows = map_rows(page)
        problems += unmapped(page, rows)
        problems += [f"{page.name}:{r.line}: {why}" for r in rows if (why := bad_row(r))]
        named += sum(map(has_pointer, rows))
    return problems, named


# --------------------------------------------------------------------------- the commands
def print_changes(ref: str, changed: list[str] | None) -> None:
    if changed is None:
        print(f"can't tell which mapped files changed since {ref}")
        return
    print(f"{len(changed)} mapped files changed since {ref}")
    for name in changed:
        print(f"  CHANGED {name}")


def cmd_handoff(a: argparse.Namespace) -> int:
    problems, named = handoff(a.formal)
    if a.json:
        print(json.dumps({"format": RESULT_FORMAT, "ok": not problems, "problems": problems,
                          "rows_with_code_cells": named}, indent=2))
    else:
        print(f"handoff map: {named} rows name their code, {len(problems)} problems")
        for p in problems:
            print(f"  {p}")
    return 1 if problems else 0


def cmd_check(a: argparse.Namespace) -> int:
    report = check(a.formal, a.root)
    if a.partial:
        kept = [f for f in (a.record, a.compare) if f and f.is_file()]
        report = partial(report, a.formal, a.root, {place for f in kept for place in kept_digests(f)})
    if a.compare:
        report = replace(report, rewritten=rewritten(a.compare, report.code))
    changed = changed_since(a.since, a.root, report.targets) if a.since else []
    if a.record and report.ok:
        a.record.parent.mkdir(parents=True, exist_ok=True)
        a.record.write_text(json.dumps({"format": RESULT_FORMAT, "code": report.code}, indent=2) + "\n",
                            encoding="utf-8")
    if a.json:
        print(json.dumps(report.as_json(changed), indent=2))
    else:
        report.print()
        if a.since:
            print_changes(a.since, changed)
    return 0 if report.ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("formal", type=Path)
    ap.add_argument("--root", type=Path, default=Path(), help="repo root that src: paths are relative to")
    ap.add_argument("--since", help="git ref; list mapped files changed since then")
    ap.add_argument("--handoff", action="store_true",
                    help="check that the map is complete before the code exists")
    ap.add_argument("--record", type=Path, metavar="FILE", help="write a digest of each mapped piece of code")
    ap.add_argument("--compare", type=Path, metavar="FILE", help="fail when mapped code differs from FILE")
    ap.add_argument("--partial", action="store_true",
                    help="the code is being built in steps: list what isn't there yet, and check the rest")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    tolerant_output()
    if not args.formal.is_dir():
        raise SetupError(f"not a directory: {args.formal}")
    return cmd_handoff(args) if args.handoff else cmd_check(args)


if __name__ == "__main__":
    sys.exit(run_script(main))
