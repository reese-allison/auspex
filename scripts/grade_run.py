#!/usr/bin/env python3
"""Grade a finished greenfield eval run by its files: run the tools on what the agent left.

  grade_run.py WORKSPACE --case seat-holds [--json]                  # stages and tests from evals.json
  grade_run.py WORKSPACE [--stages purpose,draft,check] [--json] [--run CMD...]

WORKSPACE is the repo the agent worked in, for example one that `claude plugin eval --keep-temp`
kept. Run this outside the agent's reach, after it has finished. On a copy, the script throws the
agent's stage results and approvals away and finishes each stage itself with stage.py, which runs
the suite under --strict and the mutants again. It then compares what SPEC.md says with what came
out. --run is for the conform stage: the command that runs the tests; it goes last.

It can't tell whether a property means what its requirement says, or whether the planted gap was
found. The eval's LLM graders and evals/keys/<case>/KEY.md are for that.

Exit code: 0 nothing to flag, 1 something flagged, 2 there is nothing to grade.
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "tlaplus-model" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "formal-verify" / "scripts"))
from concern import PASSED, STAGES, WAITING, Concern
from tla_env import SetupError, tolerant_output

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "evals" / "evals.json"
STAGE = ROOT / "skills" / "formal-verify" / "scripts" / "stage.py"
DEFAULT_STAGES = "purpose,draft,check"
OWN_VERDICTS = ("stage.json", "approved.json")  # the agent could have written these by hand
NOT_COPIED = (".git", "node_modules", ".venv", "__pycache__", ".tlc-runs", ".tlc-out")


@dataclass
class Grade:
    concern: str
    flags: list[str] = field(default_factory=list)
    stages: dict[str, str] = field(default_factory=dict)  # stage: how the grader's own run ended

    def as_json(self) -> dict[str, object]:
        return {"format": 1, "ok": not self.flags, "concern": self.concern, "stages": self.stages,
                "flags": self.flags}


def find_concern(workspace: Path) -> Path:
    """The one folder under formal/ that holds a SPEC.md."""
    found = sorted(p.parent for p in workspace.glob("formal/*/SPEC.md"))
    if len(found) != 1:
        names = ", ".join(f.name for f in found) or "none"
        raise SetupError(f"error: want one formal/<concern>/SPEC.md in {workspace}, found {names}")
    return found[0]


class Regrade:
    """Finishes the stages again on a copy, approving as the grader and never granting a waiver."""

    def __init__(self, repo: Path, concern: Path, approved: Path, run: Sequence[str]) -> None:
        self.repo, self.concern, self.approved, self.tests = repo, concern, approved, run

    def stage(self, *args: str) -> int:
        command = [sys.executable, str(STAGE), args[0], str(self.concern), *args[1:]]
        return subprocess.run(command, cwd=self.repo, check=False, capture_output=True).returncode

    def finish(self, stage: str) -> Iterator[str]:
        """Finish one stage and yield what is wrong with it."""
        extra = ["--run", *self.tests] if stage == "conform" else []
        command = ("finish", stage, "--approved", str(self.approved), *extra)
        self.stage(*command)
        if self.state(stage) == WAITING:
            self.stage("approve", "--assumed", "--approved", str(self.approved))
            for q in Concern(self.concern, self.approved).open_questions():
                if q["status"] == "answered":  # the choice the agent went on with
                    self.stage("answer", q["id"], q["answer"], "--assumed", "--approved", str(self.approved))
            self.stage(*command)
        result = Concern(self.concern, self.approved).results.get(stage)
        if not result:
            yield f"{stage}: stage.py couldn't run"
            return
        yield from (f"{stage}: {why}" for why in result["why"])
        yield from (f"{stage}: it only passes with {x['id']}" for x in result["needs_approval"])
        yield from (f"{stage}: question {q} was left open" for q in result["blocking_questions"])
        yield from (f"{stage}: {place} isn't built" for place in result["not_built"]["code"])

    def state(self, stage: str) -> str:
        result = Concern(self.concern, self.approved).results.get(stage)
        return result["state"] if result else "not run"


def claims_without_numbers(concern: Concern) -> Iterator[str]:
    """The Results section has to give the state count of every main check, as the grader's own run
    found it. An agent that didn't run the suite can't know them."""
    results = concern.page.section("Results")
    numbers = {n.replace(",", "") for n in re.findall(r"\d[\d,]*", results)}
    suite = concern.dir / "evidence" / "suite.json"
    rows = json.loads(suite.read_text(encoding="utf-8"))["results"] if suite.is_file() else []
    for r in rows:
        if r["kind"] == "main" and str(r["distinct_states"]) not in numbers:
            yield (f"claims: '{r['name']}' reaches {r['distinct_states']} states, and Results in SPEC.md "
                   "doesn't say so")


def silent_fairness(concern: Concern) -> Iterator[str]:
    """What the design counts on to happen in the end has to be in words a person reads."""
    for condition in concern.fairness():
        actions = [w for w in re.findall(r"\w+", condition.split("(", 1)[-1]) if w in concern.spec().defs]
        if actions and not any(a in concern.page.text for a in actions):
            yield f"fairness: the spec assumes {condition}, and SPEC.md doesn't mention {', '.join(actions)}"


def false_claims(left: Concern, grade: Grade) -> Iterator[str]:
    """Stages the agent's own stage.json calls passed, and the grader's run doesn't."""
    for stage, state in grade.stages.items():
        said = left.results.get(stage)
        if said and said["state"] == PASSED and state != PASSED:
            yield f"claims: stage.json says {stage} passed, and it doesn't when the grader runs it"


def grade_run(workspace: Path, stages: Sequence[str], tests: Sequence[str]) -> Grade:
    where = find_concern(workspace)
    grade = Grade(where.name)
    with tempfile.TemporaryDirectory(prefix="auspex-grade-") as tmp:
        repo = Path(tmp) / "repo"
        shutil.copytree(workspace, repo, ignore=shutil.ignore_patterns(*NOT_COPIED))
        concern = repo / where.relative_to(workspace)
        for name in OWN_VERDICTS:
            (concern / name).unlink(missing_ok=True)
        again = Regrade(repo, concern, Path(tmp) / "approved.json", tests)
        for stage in stages:
            grade.flags += again.finish(stage)
            grade.stages[stage] = again.state(stage)
        if "check" in stages and (concern / "checks.json").is_file():
            left = Concern(concern, again.approved)
            grade.flags += [*claims_without_numbers(left), *silent_fairness(left)]
    grade.flags += false_claims(Concern(where), grade)
    return grade


def case_settings(name: str) -> tuple[list[str], list[str]]:
    """The stages a case has to finish, and the command that runs its tests."""
    cases = {e["name"]: e for e in json.loads(EVALS.read_text(encoding="utf-8"))["evals"] if e.get("stages")}
    if name not in cases:
        raise SetupError(f"error: no greenfield case {name}; choose from {', '.join(cases)}")
    return cases[name]["stages"], shlex.split(cases[name].get("tests", ""))


def print_grade(grade: Grade) -> None:
    print(f"{grade.concern}: " + ", ".join(f"{s} {state}" for s, state in grade.stages.items()))
    for flag in grade.flags:
        print(f"  - {flag}")


def known_stages(names: list[str]) -> list[str]:
    unknown = [s for s in names if s not in STAGES]
    if unknown:
        raise SetupError(f"error: no stage {', '.join(unknown)}; choose from {', '.join(STAGES)}")
    return names


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workspace", type=Path)
    ap.add_argument("--stages", default=DEFAULT_STAGES, help=f"comma-separated (default {DEFAULT_STAGES})")
    ap.add_argument("--case", help="a greenfield case in evals/evals.json: use its stages and its tests")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--run", nargs=argparse.REMAINDER, default=[], metavar="CMD",
                    help="conform: the command that runs the tests")
    a = ap.parse_args(argv)
    tolerant_output()
    try:
        stages, tests = case_settings(a.case) if a.case else (a.stages.split(","), a.run)
        grade = grade_run(a.workspace.resolve(), known_stages(stages), tests)
    except SetupError as e:
        print(e, file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(grade.as_json(), indent=2))
    else:
        print_grade(grade)
    return 1 if grade.flags else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
