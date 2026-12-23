"""One concern of a greenfield spec: its files, its stage results, and what a person has approved.

Used by stage.py. The folder holds SPEC.md, the spec with checks.json, stage.json (results),
questions.json and approved.json.
"""
from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import TypedDict, TypeVar, cast

from correspondence_check import map_rows
from spec_page import IN_PART, SECTIONS, SpecPage
from suite_approved import (
    FORMAT,
    Approved,
    behaviors,
    bounds,
    held,
    load_approved,
    newest,
    undecided,
    without,
)
from suite_audit import is_claim
from suite_manifest import Manifest, effective_cfg, load_manifest
from suite_report import file_digest, input_digests, relative
from tla_env import SetupError, inside
from tla_text import READER, Spec

STAGES = ("purpose", "draft", "check", "handoff", "conform")
PASSED, FAILED, WAITING, PARTIAL = "passed", "failed", "waiting", "partial"
# The format of each document, raised by itself (docs/reference/for-programs.md). The one of approved.json
# is in suite_approved.py.
STAGE_FORMAT = 1  # stage.json, and assets/stage.schema.json
QUESTIONS_FORMAT = 1
STATUS_FORMAT = 1  # `stage.py status --json`


class Item(TypedDict):
    """Something for a person to approve."""

    id: str
    what: str
    was: object  # what was approved before, or None
    now: object


class CommandRun(TypedDict):
    command: list[str]
    exit: int
    seconds: float


class Decision(TypedDict):
    """Who approved or answered something, and where to look that up."""

    by: str
    source: str
    at: str
    items: list[str]


class NotBuilt(TypedDict):
    """What conform couldn't judge, because the code isn't there yet."""

    code: list[str]
    actions: list[str]
    properties: list[str]


class StageResult(TypedDict):
    stage: str
    state: str
    auspex: str  # the version that ran it
    strict: bool
    at: str
    why: list[str]
    notes: list[str]
    not_built: NotBuilt
    needs_approval: list[Item]
    open_questions: list[str]
    blocking_questions: list[str]
    decisions: list[Decision]
    assumed: list[str]
    commands: list[CommandRun]
    inputs: dict[str, str]
    evidence: dict[str, str]


class StageDoc(TypedDict, total=False):
    """stage.json."""

    format: int
    concern: str
    last: str
    stages: dict[str, StageResult]


class Choice(TypedDict):
    id: str
    text: str


class Question(TypedDict, total=False):
    id: str
    stage: str
    question: str
    story: str
    blocking: bool
    choices: list[Choice]
    recommended: str | None
    status: str
    counterexample: str
    answer: str  # this and what follows is a copy for people to read; approved.json has what counts
    note: str
    at: str
    by: str
    source: str
    assumed: bool


class QuestionsDoc(TypedDict):
    """questions.json."""

    format: int
    questions: list[Question]


Doc = TypeVar("Doc")


def read_json(path: Path, default: Doc, form: int = 1) -> Doc:
    """A JSON document of this format, or `default` when there is no such file."""
    if not path.is_file():
        return default
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))  # older PowerShell writes a byte order mark
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise SetupError(f"{path} is not valid JSON: {e}") from e
    if not isinstance(doc, dict) or doc.get("format", form) != form:
        raise SetupError(f"{path} isn't format {form}, the one this version reads")
    return cast("Doc", doc)


def sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def differs(key: str, what: str, was: object, now: object) -> Iterator[Item]:
    if was != now:
        yield {"id": key, "what": what, "was": was, "now": now}


def question_digest(q: Question) -> str:
    """An answer holds for this question and these choices only."""
    return sha(json.dumps([q["question"], [(x["id"], x["text"]) for x in q["choices"]]]))


class Concern:
    """`strict` is for a caller that takes nobody's assumption for an answer."""

    def __init__(self, folder: Path, approved: Path | None = None, *, strict: bool = False,
                 must_exist: bool = True) -> None:
        self.dir, self.strict = folder.resolve(), strict
        if must_exist and not self.dir.is_dir():
            raise SetupError(f"no such folder: {folder}. For a new concern, make it and write SPEC.md "
                             "from assets/SPEC.md")
        # Not resolved when it is the one in the folder, so that write_json sees a link.
        self.approved_path = approved.resolve() if approved else self.dir / "approved.json"
        self.approved: Approved = (load_approved(self.approved_path) if self.approved_path.is_file()
                                   else {"format": FORMAT, "reader": READER})
        empty: StageDoc = {"format": STAGE_FORMAT, "concern": self.dir.name, "stages": {}}
        self.doc = read_json(self.dir / "stage.json", empty, STAGE_FORMAT)
        self.doc.setdefault("stages", {})
        self.waited = {i for r in self.results.values() for i in r.get("blocking_questions", [])}
        nothing: QuestionsDoc = {"format": QUESTIONS_FORMAT, "questions": []}
        self.questions = read_json(self.dir / "questions.json", nothing, QUESTIONS_FORMAT)
        self.questions.setdefault("questions", [])
        self.page = SpecPage(self.dir)

    def write_json(self, path: Path, doc: object) -> None:
        """Write one of the concern's files. A link in the folder is refused: a cloned repo can hold one."""
        inside(self.dir, path).parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    @property
    def results(self) -> dict[str, StageResult]:
        return self.doc["stages"]

    def last(self) -> StageResult | None:
        return self.results.get(self.doc.get("last", ""))

    # ----------------------------------------------------------------- who decided what
    @property
    def granted(self) -> Approved:
        """What counts as approved. A waiver that nobody decided never does; the rest, not under strict."""
        nobody = undecided(self.approved)
        return without(self.approved, [i for i in nobody if self.strict or i.startswith("waiver:")])

    def assumed(self, stage: str) -> list[str]:
        """What this stage counts as approved or answered with no person on record: what --strict would
        still ask for."""
        twin = copy.copy(self)
        twin.strict = True
        asked = {x["id"] for x in self.pending(stage)}
        return sorted([*(x["id"] for x in twin.pending(stage) if x["id"] not in asked),
                       *(q["id"] for q in twin.open_questions() if self.is_answered(q))])

    def is_answered(self, q: Question) -> bool:
        """approved.json holds the answer. What questions.json says about itself counts for nothing."""
        answer = self.granted.get("answers", {}).get(q["id"])
        return answer is not None and answer["question"] == question_digest(q)

    def open_questions(self) -> list[Question]:
        return [q for q in self.questions["questions"] if not self.is_answered(q)]

    def blocking(self) -> list[str]:
        return [q["id"] for q in self.open_questions() if q["blocking"]]

    def withdrawn(self) -> list[str]:
        """Questions an earlier result waited for that are gone now, or no longer block, unanswered."""
        answered = set(self.granted.get("answers", {}))
        return sorted(self.waited - set(self.blocking()) - answered)

    def decisions(self) -> list[Decision]:
        """The records that what counts as approved rests on."""
        records, counts = newest(self.approved), set(held(self.approved)) - set(undecided(self.approved))
        out: list[Decision] = []
        for x in self.approved.get("approvals", []):
            items = [i for i in x.get("items", []) if records[i] is x and i in counts]
            if items:
                out.append({"by": x["by"], "source": x["source"], "at": x.get("at", ""), "items": items})
        return out

    # ----------------------------------------------------------------- the spec and its suite
    def manifest(self) -> Manifest:
        path = self.dir / "checks.json"
        if not path.is_file():
            raise SetupError(f"{path} not found; the draft stage writes it")
        return load_manifest(path)

    def spec(self) -> Spec:
        return Spec(self.manifest().spec)

    def main_cfgs(self) -> list[str]:
        """The cfg text of each main check that makes a claim, without running anything."""
        manifest = self.manifest()
        return [effective_cfg(c, manifest.spec.parent) for c in manifest.checks if is_claim(c)]

    def behaviors(self) -> list[str]:
        return behaviors(self.main_cfgs())

    def bounds(self) -> list[list[str]]:
        spec = self.spec()
        return [bounds(text, spec) for text in self.main_cfgs()]

    def fairness(self) -> list[str]:
        spec = self.spec()
        return sorted({f for b in self.behaviors() for f in spec.fairness(b)})

    def unbroken(self) -> list[str]:
        """Properties that mutate.py's own mutants never broke, from the last check stage."""
        none: dict[str, list[str]] = {}
        return read_json(self.dir / "evidence" / "mutate.json", none).get("unbroken", [])

    def not_traced(self) -> list[str]:
        page = self.dir / "CORRESPONDENCE.md"
        rows = map_rows(page) if page.is_file() else []
        none: dict[str, list[str]] = {}
        free = read_json(self.dir / "trace.json", none).get("free_actions", [])
        return sorted({*free, *(n for r in rows if r.kind.startswith("environment") for n in r.names)})

    # ----------------------------------------------------------------- is a result still current?
    def key(self, path: Path) -> str:
        """The name a file goes by in stage.json."""
        return relative(path, self.dir)

    def inputs(self, stage: str) -> dict[str, str]:
        """What a stage's result rests on. When one changes, the result is stale."""
        out = {f"SPEC.md#{s}": sha(self.page.section(s)) for s in SECTIONS}
        out.update({self.key(p.path): p.digest for p in self.page.pages.values()})
        if stage not in ("purpose", "draft"):  # check reads everything draft wrote, and may change it
            out.update(input_digests(self.manifest()))
        if stage == "conform":
            files = (self.dir / "trace.json", self.dir / "CORRESPONDENCE.md")
            out.update({f.name: file_digest(f) for f in files if f.is_file()})
        return out

    def changes(self, stage: str) -> dict[str, str]:
        """Inputs and evidence that differ from when the stage last finished: new, changed or gone."""
        result = self.results.get(stage)
        if not result:
            return {}
        then = result["inputs"]
        try:
            now = self.inputs(stage)
        except SetupError:
            return {"checks.json": "changed"}
        moved = {k: "new" if k not in then else "gone" if k not in now else "changed"
                 for k in then.keys() | now.keys() if then.get(k) != now.get(k)}
        for k, digest in result["evidence"].items():
            f = self.dir / k
            if not f.is_file():
                moved[k] = "gone"
            elif file_digest(f) != digest:
                moved[k] = "changed"
        return dict(sorted(moved.items()))

    def changed(self, stage: str) -> list[str]:
        return list(self.changes(stage))

    # ----------------------------------------------------------------- what a person has to approve
    def pending(self, stage: str) -> list[Item]:
        """Everything that differs from what was approved, or was never approved. `granted` is what counts
        now; `approved` also tells what was ever put to a person, which is asked about at every stage."""
        items = [*self._page_items(stage), *self._requirement_items(stage)]
        if stage not in ("purpose", "draft"):
            items += [*self._waiver_items(), *self._definition_items(stage), *self._behavior_items(stage),
                      *self._design_items(stage)]
        return items

    def _page_items(self, stage: str) -> Iterator[Item]:
        rows = self.page.properties()
        have = {name: {k: v for k, v in old.items() if k in ("kind", "meaning", "cites")}
                for name, old in self.granted.get("properties", {}).items() if "meaning" in old}
        for name, row in rows.items():
            if name not in self.approved.get("properties", {}) and stage in ("draft", "check"):
                continue  # adding a property is always allowed; it is approved with the handoff
            yield from differs(f"property:{name}", f"{name}: {row['meaning']}", have.get(name), row)
        for name in sorted(have.keys() - rows.keys()):
            yield from differs(f"property:{name}", f"{name} was approved and is gone from SPEC.md",
                               have[name], None)
        yield from differs("purpose", "the purpose statement", self.granted.get("purpose"),
                           self.page.section("Purpose"))
        yield from differs("assumptions", "what the design relies on", self.granted.get("assumptions"),
                           self.page.section("Assumptions"))

    def _requirement_items(self, stage: str) -> Iterator[Item]:
        old, new = self.granted.get("requirements", {}), self.page.wording()
        ever = self.approved.get("requirements", {})
        moved = [i for i in sorted(old.keys() | new.keys()) if old.get(i) != new.get(i)
                 and (i in ever or stage not in ("draft", "check"))]
        if moved:
            yield from differs("requirements", f"the wording of {', '.join(moved)}",
                               {i: old[i] for i in moved if i in old} or None, {i: new.get(i) for i in moved})
        for i, why in self.page.left_out().items():
            page = self.page.pages.get(i.upper())
            if page:
                out = "in part; the rest is in the spec" if IN_PART.match(why) else "of the spec"
                yield from differs(f"left_out:{i}", f"{i} ({page.level}) is left out {out}",
                                   self.granted.get("left_out", {}).get(i), why)

    def _waiver_items(self) -> Iterator[Item]:
        granted = self.granted.get("waivers", {})
        for key, why in self.manifest().waivers.items():
            yield from differs(f"waiver:{key}", f"let the suite pass without: {key}", granted.get(key), why)

    def _definition_items(self, stage: str) -> Iterator[Item]:
        spec, have, weak = self.spec(), self.granted.get("properties", {}), self.unbroken()
        for name, row in self.page.properties().items():
            digest = have.get(name, {}).get("digest")
            ever = stage == "handoff" or "digest" in self.approved.get("properties", {}).get(name, {})
            if name not in spec.defs or digest == spec.digest(name) or not ever:
                continue
            only = " (only a hand-written mutant breaks it)" if name in weak else ""
            yield {"id": f"definition:{name}",
                   "what": f"how the spec states {name}, which should mean: {row['meaning']}{only}",
                   "was": have.get(name, {}).get("definition"), "now": spec.text(name)}

    def _behavior_items(self, stage: str) -> Iterator[Item]:
        known, used, spec = self.granted.get("behavior", {}), self.behaviors(), self.spec()
        if not self.approved.get("behavior") and stage != "handoff":
            return
        for name in dict.fromkeys([*used, *known]):
            there = name in used and name in spec.defs
            old = known.get(name)
            if (old["digest"] if old else None) != (spec.digest(name) if there else None):
                yield {"id": f"behavior:{name}", "what": "what the modeled system can do",
                       "was": old["definition"] if old else None, "now": spec.text(name) if there else None}

    def _design_items(self, stage: str) -> Iterator[Item]:
        if stage in ("handoff", "conform"):
            yield from differs("not_traced", "actions no trace will test", self.granted.get("not_traced"),
                               self.not_traced())
        if stage == "handoff" or self.approved.get("behavior"):
            yield from differs("fairness", "steps the design counts on to happen in the end; none may be a "
                               "fault", self.granted.get("fairness"), self.fairness())
            yield from differs("spec", "the spec file", self.granted.get("spec"), self.manifest().spec.name)
            yield from differs("bounds", "the sizes checked", self.granted.get("bounds"), self.bounds())
