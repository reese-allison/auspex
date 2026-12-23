"""Read SPEC.md, the page of one spec: its purpose, assumptions, properties and requirements.

Used by stage.py. The shape it expects is the one in assets/SPEC.md. A requirement page belongs to
a spec in one of these ways, and no other page can make the spec's results stale:

  - SPEC.md names it: on the Requirements line, in the property table, or as left out,
  - its front matter names the spec's folder: `concern: lease`,
  - the Requirements line names only a folder. Then every page in it belongs, except one whose
    front matter names another spec, or that is retired.
"""
from __future__ import annotations

import re
from collections import Counter
from functools import cached_property
from pathlib import Path
from typing import TypedDict

from requirement_pages import LEVELS, RETIRED, RequirementPage, requirement_pages
from tla_env import read_text

ID = re.compile(r"\b[A-Za-z]+-\d+\b")
PLACEHOLDER = re.compile(r"(?<!<)<[A-Za-z][^<>\n]{3,}>(?!>)")
IDS_FIRST = re.compile(r"^[-*] ((?:`?[A-Za-z]+-\d+`?(?:, | and )?)+)")  # "- REQ-3, REQ-4: the reason"
IN_PART = re.compile(r"^[^:]*\b(?:in part|partly)\b")  # "REQ-5 in part: the reason"
PROPERTY_CELLS = 4  # name, kind, meaning, cites
SECTIONS = ("Purpose", "Assumptions", "Properties")


class PropertyRow(TypedDict):
    kind: str
    meaning: str
    cites: list[str]


class SpecPage:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        path = folder / "SPEC.md"
        self.text = read_text(path) if path.is_file() else ""

    def section(self, title: str) -> str:
        m = re.search(rf"^## {title}[ \t]*\n(.*?)(?=^## |\Z)", self.text, re.M | re.S)
        return m.group(1).strip() if m else ""

    def properties(self) -> dict[str, PropertyRow]:
        """The rows of the property table: | `Name` | kind | meaning | REQ-n |"""
        out: dict[str, PropertyRow] = {}
        for line in self.section("Properties").splitlines():
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            name = re.fullmatch(r"`(\w+)`", cells[0])
            if line.strip().startswith("|") and name and len(cells) >= PROPERTY_CELLS:
                out[name.group(1)] = {"kind": cells[1], "meaning": " ".join(cells[2].split()),
                                      "cites": ID.findall(cells[3])}
        return out

    def left_out(self) -> dict[str, str]:
        """Requirement IDs the page says it leaves out, each with its reason."""
        out: dict[str, str] = {}
        current: list[str] = []
        for line in self.section("Properties").splitlines():
            if re.match(r"^[-*] ", line):
                ids = IDS_FIRST.match(line)
                current = ID.findall(ids.group(1)) if ids else []
                out.update(dict.fromkeys(current, line[2:].strip()))
            elif line.startswith(" ") and current:
                out.update({i: f"{out[i]} {line.strip()}" for i in current})
            else:
                current = []
        return out

    # ----------------------------------------------------------------- the requirement pages
    @cached_property
    def source(self) -> tuple[Path | None, str, frozenset[str]]:
        """What the Requirements line names: the folder, as found and as written, and the IDs."""
        m = re.search(r"^Requirements:(.*(?:\n(?![#\n]).*)*)", self.text, re.M)
        line = m.group(1) if m else ""
        path = re.search(r"`([^`]+)`", line)
        if not path or not (self.folder / path.group(1)).is_dir():
            return None, "", frozenset()
        named = frozenset(i.upper() for i in ID.findall(line.replace(path.group(0), "")))
        return (self.folder / path.group(1)).resolve(), path.group(1), named

    @cached_property
    def all_pages(self) -> list[RequirementPage]:
        folder, _, _ = self.source
        return requirement_pages(folder) if folder else []

    @cached_property
    def pages(self) -> dict[str, RequirementPage]:
        """The requirement pages that belong to this spec, by ID."""
        return {p.id: p for p in self.all_pages if self.why_here(p)}

    def cited(self) -> set[str]:
        return {i.upper() for row in self.properties().values() for i in row["cites"]}

    def why_here(self, page: RequirementPage) -> str:
        """Why the page belongs to this spec, or "" when it doesn't."""
        _, folder, named = self.source
        if page.id in named | self.cited() | {i.upper() for i in self.left_out()}:
            return "SPEC.md names it"
        if page.level == RETIRED:
            return ""
        if page.concerns:
            return "its front matter names this spec" if self.folder.name.lower() in page.concerns else ""
        return "" if named else f"SPEC.md takes in every page of {folder}"

    def wording(self) -> dict[str, str]:
        """What each requirement of this spec asks for, its level first."""
        return {i: p.demand for i, p in self.pages.items()}

    # ----------------------------------------------------------------- is the page finished?
    def gaps(self) -> list[str]:
        """What the page still lacks before anyone can approve it."""
        if not self.text:
            return ["SPEC.md is missing (start from assets/SPEC.md)"]
        out = []
        for title in SECTIONS:
            text = self.section(title)
            if not text:
                out.append(f"SPEC.md has no text under '## {title}'")
            out += [f"SPEC.md still has the template text {m} under '## {title}'"
                    for m in PLACEHOLDER.findall(text)]
        if not self.properties():
            out.append("the property table has no rows of the form | `Name` | kind | meaning | REQ-n |")
        folder, written, _ = self.source
        if folder is None:
            out.append("SPEC.md needs a line \"Requirements: `<folder>`\" naming a folder that exists, "
                       f"as seen from {self.folder.name}/ (`../../req` for req/ at the repo root)")
            return out
        return [*out, *self.bad_pages(written), *self.uncovered(written)]

    def bad_pages(self, folder: str) -> list[str]:
        """Pages that can't be read as one requirement each."""
        _, _, named = self.source
        there = Counter(p.id for p in self.all_pages)
        out = [f"the Requirements line names {i}, which has no page in {folder}"
               for i in sorted(named - there.keys())]
        out += [f"{i} has {there[i]} pages in {folder}" for i in self.pages if there[i] > 1]
        return out + [f"{p.id} has the level '{p.level}', which isn't one of {', '.join(LEVELS)}"
                      for p in self.pages.values() if p.level not in LEVELS]

    def uncovered(self, folder: str) -> list[str]:
        """Properties and requirements that don't meet."""
        out: list[str] = []
        for name, row in self.properties().items():
            if not row["cites"]:
                out.append(f"{name} cites no requirement")
            for i in sorted({i.upper() for i in row["cites"]}):
                page = self.pages.get(i)
                if page is None:
                    out.append(f"{name} cites {i}, which has no page in {folder}")
                elif page.level == RETIRED:
                    out.append(f"{name} cites {i}, which is retired")
        covered = self.cited() | {i.upper() for i in self.left_out()}
        return out + [f"{i} is a must, and no property cites it and SPEC.md doesn't list it as left out"
                      for i, page in self.pages.items() if page.level == "must" and i not in covered]

    def pages_outside(self) -> list[str]:
        """IDs in the folder that aren't this spec's, retired ones aside."""
        return [p.id for p in self.all_pages if p.id not in self.pages and p.level != RETIRED]
