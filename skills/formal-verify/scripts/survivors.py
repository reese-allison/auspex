"""The planted bugs that nothing caught, and what SPEC.md says about them. Used by stage_checks.py.

A bullet under `## Survivors` names the bugs it speaks for in backticks, then a colon and the reason:

  - `Release`: no requirement is about releasing         every bug in that action (PlusCal: label)
  - `fairness`: ...                                      every bug of one kind
  - `guard Grant`, `m14`: ...                            the guards of Grant, and m14
  - `/pending'/`: ...                                    every bug with the pattern in its line, old or new
"""
from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import TypedDict

SURVIVED = "survived"
SHOWN = 12  # IDs in one note before it stops
BULLET = re.compile(r"^[-*] (.*(?:\n[ \t]+\S.*)*)", re.M)
HEAD = re.compile(r"((?:`[^`]+`(?:, | and )?)+):\s*(\S.*)", re.S)


class MutantRow(TypedDict):
    """A planted bug in mutate.json. A file from an older version has no `action`."""

    id: str
    status: str
    op: str
    action: str
    before: str
    after: str


@dataclass(frozen=True)
class Group:
    """One bullet: the bugs it names, as written, and why they are harmless."""

    names: Sequence[str]
    reason: str

    def covers(self, m: MutantRow) -> bool:
        return any(matches(name, m) for name in self.names)

    def written(self) -> str:
        return ", ".join(f"`{n}`" for n in self.names)


def matches(name: str, m: MutantRow) -> bool:
    """A pattern in slashes, or words that all have to fit: an ID, a kind or an action."""
    if len(name) > 1 and name[0] == name[-1] == "/":
        try:
            return any(re.search(name[1:-1], m[side]) for side in ("before", "after"))
        except re.error:
            return False
    return all(word in (m["id"], m["op"], m.get("action")) for word in name.split())


def groups(section: str) -> list[Group]:
    found = (HEAD.fullmatch(b.strip()) for b in BULLET.findall(section))
    return [Group(re.findall(r"`([^`]+)`", m[1]), " ".join(m[2].split())) for m in found if m]


def short(ids: Sequence[str]) -> str:
    return ", ".join(ids[:SHOWN]) + (f" and {len(ids) - SHOWN} more" if len(ids) > SHOWN else "")


def unexplained(rows: Sequence[MutantRow], section: str) -> Iterator[str]:
    """What a person has to be told as long as a survivor has no reason."""
    all_groups, survivors = groups(section), [m for m in rows if m["status"] == SURVIVED]
    left: dict[str, list[str]] = {}
    for m in survivors:
        if not any(g.covers(m) for g in all_groups):
            left.setdefault(m.get("action") or "elsewhere", []).append(f"{m['id']} ({m['op']})")
    if left:
        count = sum(map(len, left.values()))
        where = "; ".join(f"{place}: {short(ids)}" for place, ids in left.items())
        yield (f"NO REASON for {count} of the {len(survivors)} planted bugs nothing caught. {where}. Say "
               "under '## Survivors' in SPEC.md why each is harmless, or add the property it shows is "
               "missing. One bullet can cover an action, a kind or a pattern")


def explained(rows: Sequence[MutantRow], section: str) -> Iterator[str]:
    """Each reason with the survivors it covers, so that a person sees how much hangs on it."""
    survivors = [m for m in rows if m["status"] == SURVIVED]
    for g in groups(section):
        ids = [m["id"] for m in survivors if g.covers(m)]
        yield (f"planted bugs nothing caught, {g.written()}: {len(ids)} ({short(ids)}). SPEC.md says: "
               f"{g.reason}" if ids else
               f"{g.written()} under '## Survivors' in SPEC.md fits no surviving bug")
