"""Requirement pages: one Markdown file for each requirement, named by its ID (REQ-1.md).

What a page asks for is its level and its text. The rest of its front matter is bookkeeping, and
may change without making anything that rests on the page stale:

  level     must (when the page gives none), should or may. It counts.
  status    counts only as `retired`: the page asks for nothing any more. Any other word is
            bookkeeping (`built`, `agreed`).
  concern   the spec or specs the page belongs to, by folder name. It decides who takes the page
            in, not what it says.

Every other field (id, source, owner, a link) is bookkeeping too. All text below the front matter
counts, so keep notes about progress above it.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from tla_env import read_text

ID_FORM = re.compile(r"^[A-Za-z]+-\d+$")
FRONT = re.compile(r"\A\ufeff?---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.S)
FIELD = re.compile(r"^(\w[\w-]*):(.*(?:\n[ \t]*-[ \t].*)*)", re.M)  # `name: a`, or a list under `name:`
RETIRED = "retired"
LEVELS = ("must", "should", "may", RETIRED)


@dataclass(frozen=True)
class RequirementPage:
    path: Path
    id: str  # upper case
    level: str  # must, should, may, or retired
    concerns: Sequence[str]  # the specs its front matter says it belongs to, in lower case
    text: str

    @property
    def demand(self) -> str:
        """All a spec rests on: what is shown for approval, and what the digest is taken of."""
        return f"{self.level}: {self.text}"

    @property
    def digest(self) -> str:
        return "sha256:" + hashlib.sha256(self.demand.encode()).hexdigest()


def words(value: str) -> list[str]:
    return re.findall(r"\w[\w.-]*", re.sub(r"\s#.*", "", value).lower())


def read_page(path: Path) -> RequirementPage:
    source, page_id = read_text(path), path.stem.upper()
    front = FRONT.match(source)
    fields = {name.lower(): words(value) for name, value in FIELD.findall(front.group(1))} if front else {}
    level = RETIRED if fields.get("status", [])[:1] == [RETIRED] else " ".join(fields.get("level", ["must"]))
    body = source[front.end():] if front else source
    # A title that only repeats the ID says nothing; one with more to it does.
    body = re.sub(rf"(?mi)\A\s*# +{re.escape(page_id)}\b[ \t:.]*", "", body)
    return RequirementPage(path, page_id, level, fields.get("concern", []), " ".join(body.split()))


def requirement_pages(folder: Path) -> list[RequirementPage]:
    """Every page in the folder, and in the folders under it, that is named like REQ-1.md."""
    return [read_page(f) for f in markdown_files(folder) if ID_FORM.match(f.stem)]


def markdown_files(folder: Path) -> list[Path]:
    """The Markdown files under the folder, without links: a cloned repo can point one at any file."""
    return [f for f in sorted(folder.rglob("*.md")) if f.is_file() and not f.is_symlink()]
