"""survivors.py: which planted bugs a reason in SPEC.md covers."""
from __future__ import annotations

import unittest

from support import TempDirCase

from survivors import MutantRow, explained, groups, unexplained

SECTION = """Read on their own.

- `Release`, `fairness`: no requirement is about
  releasing.
- `guard Grant` and `m9`: it never happens twice.
- `/log' = Append/`: a history variable.
- `Gone`: an action that isn't there.
- `/(/`: not a pattern.
- `m1`:
- m2: a name outside backticks.
"""


def row(id_: str, op: str, action: str, before: str = "/\\ x = 1",
        status: str = "survived") -> MutantRow:
    return {"id": id_, "status": status, "op": op, "action": action, "before": before, "after": "TRUE"}


ROWS = [row("m1", "guard", "Release"), row("m2", "guard", "Grant"), row("m3", "assign", "Grant"),
        row("m4", "fairness", "Fairness"), row("m5", "assign", "Write", "/\\ log' = Append(log, 1)"),
        row("m6", "guard", "Write"), row("m7", "guard", "Write", status="caught"),
        row("m9", "assign", "Write")]


class Reasons(TempDirCase):
    def test_what_a_bullet_names(self) -> None:
        found = groups(SECTION)
        self.assertEqual([", ".join(g.names) for g in found],
                         ["Release, fairness", "guard Grant, m9", "/log' = Append/", "Gone", "/(/"])
        self.assertEqual(found[0].reason, "no requirement is about releasing.")

    def test_each_group_with_what_it_covers(self) -> None:
        said = list(explained(ROWS, SECTION))
        self.assertEqual([s.split(". ")[0] for s in said], [
            "planted bugs nothing caught, `Release`, `fairness`: 2 (m1, m4)",
            "planted bugs nothing caught, `guard Grant`, `m9`: 2 (m2, m9)",
            "planted bugs nothing caught, `/log' = Append/`: 1 (m5)",
            "`Gone` under '## Survivors' in SPEC.md fits no surviving bug",
            "`/(/` under '## Survivors' in SPEC.md fits no surviving bug"])

    def test_how_many_have_no_reason(self) -> None:
        said = list(unexplained(ROWS, SECTION))
        self.assertEqual(len(said), 1)
        self.assertIn("NO REASON for 2 of the 7 planted bugs nothing caught. Grant: m3 (assign); "
                      "Write: m6 (guard). ", said[0])
        everything = SECTION + "- `Grant`, `Write`: read, and harmless.\n"
        self.assertEqual(list(unexplained(ROWS, everything)), [])
        self.assertEqual(list(unexplained(ROWS[6:7], "")), [])

    def test_a_long_list_is_cut(self) -> None:
        many = [row(f"m{n}", "guard", "") for n in range(1, 16)]
        self.assertIn("elsewhere: m1 (guard), ", next(unexplained(many, "")))
        self.assertIn("m12 (guard) and 3 more. ", next(unexplained(many, "")))


if __name__ == "__main__":
    unittest.main()
