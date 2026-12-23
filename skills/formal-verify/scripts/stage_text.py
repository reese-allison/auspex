"""What stage.py says to a person: how a stage ended, what to approve, and what to do about a stale result."""
from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import TypedDict

from concern import FAILED, PARTIAL, STAGES, WAITING, Concern, Item, StageResult
from requirement_pages import ID_FORM

WHY_IN_LOG = 300  # characters of the reasons that go into log.md


class Change(TypedDict):
    """Something that moved since a stage finished."""

    input: str
    change: str  # new, changed or gone
    stages: list[str]  # the ones whose result no longer fits
    advice: str


def summary(r: StageResult) -> str:
    if r["state"] == FAILED:
        return "failed: " + "; ".join(r["why"])[:WHY_IN_LOG]
    said = "passed"
    if r["state"] == WAITING:
        said = (f"waiting for a person: {len(r['needs_approval'])} to approve, "
                f"{len(r['blocking_questions'])} to answer")
    if r["state"] == PARTIAL:
        missing = r["not_built"]["properties"] or r["not_built"]["code"]
        said = f"good so far; not built yet: {', '.join(missing)}"
    if r["assumed"]:
        said += f", but nobody approved {len(r['assumed'])} things it rests on: {', '.join(r['assumed'])}"
    return said


def print_result(c: Concern, r: StageResult) -> None:
    count = len(r["why"])
    failed = f"failed, {count} reason{'s' if count > 1 else ''}"
    print(f"{r['stage']}: {failed if r['state'] == FAILED else summary(r)}")
    for why in r["why"]:
        print(f"  - {why}")
    for note in r["notes"]:
        print(f"  note: {note}")
    for place in r["not_built"]["code"]:
        print(f"  not there yet: {place}")
    for x in r["needs_approval"]:
        changed = " (changed since it was approved)" if x["was"] else ""
        print(f"  approve {x['id']}: {x['what']}{changed}")
    for d in r["decisions"]:
        print(f"  on the word of {d['by']} ({d['source']}): {len(d['items'])} items")
    for q in c.open_questions():
        print(f"  answer {q['id']}: {q['question']}" + ("" if q["blocking"] else " (doesn't block)"))


def print_waiting(items: Sequence[Item]) -> None:
    for x in items:
        print(f"\napprove {x['id']}: {x['what']}")
        for word, value in (("was", x["was"]), ("now", x["now"])):
            if value is not None:
                text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                print(f"  {word}: " + text.replace("\n", "\n       "))


# --------------------------------------------------------------------------- what moved, and what to do
def explain(c: Concern, key: str, change: str) -> str:
    """How one input or piece of evidence moved."""
    page = next((p for p in c.page.pages.values() if c.key(p.path) == key), None)
    if page and change == "new":
        why = c.page.why_here(page)
        other = ("" if "every page" not in why else ". If it is another spec's page, give it "
                 "`concern: <name>` in its front matter, or name this spec's IDs on the Requirements line")
        return f"{key} is new, and {why}: cover it with a property or list it as left out{other}"
    if page:
        rows = c.page.properties().items()
        citing = [name for name, row in rows if page.id in map(str.upper, row["cites"])]
        look = f": see whether {', '.join(citing)} still fits it" if citing else ""
        return f"{key} says something else than it did{look}"
    if ID_FORM.match(Path(key).stem):
        return f"{key} is gone, or no longer belongs to this spec"
    return {"new": f"{key} is new", "gone": f"{key} is gone"}.get(change, f"{key} changed")


def list_changes(c: Concern) -> list[Change]:
    """Everything that moved, each with the stages it makes stale and the one to finish first."""
    out: dict[str, Change] = {}
    for stage in STAGES:
        for key, change in c.changes(stage).items():
            text = f"{explain(c, key, change)}. Then finish {stage} again, and the stages after it"
            row = out.setdefault(key, {"input": key, "change": change, "stages": [], "advice": text})
            row["stages"].append(stage)
    return list(out.values())
