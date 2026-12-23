"""The eval cases: generated files are current, answers stay out of the workspace, and grade_run.py
judges a run by its files."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import support
from support import Json, TempDirCase, make_tiny, needs_tlc, run, tiny_manifest, write

from test_stage import PAGE

sys.path.insert(0, str(support.ROOT / "evals"))
import grade_run
import make_cases

EVALS = support.ROOT / "evals"
GRADE = support.ROOT / "scripts" / "grade_run.py"
KEYS = sorted(p for p in (EVALS / "keys").iterdir() if p.is_dir())


def files(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


class Cases(TempDirCase):
    def greenfield(self) -> list[Json]:
        doc: Json = json.loads((EVALS / "evals.json").read_text(encoding="utf-8"))
        return [e for e in doc["evals"] if e.get("workflow") == "greenfield"]

    def test_the_generated_cases_are_current(self) -> None:
        make_cases.trigger_cases(self.tmp)
        make_cases.repo_cases(self.tmp)
        self.assertEqual(files(self.tmp), files(EVALS / "cases"))

    def test_every_case_with_a_key_has_a_fixture_without_it(self) -> None:
        names = {e["name"]: e["fixture"] for e in self.greenfield()}
        self.assertEqual([k.name for k in KEYS], ["card-sync", "change-approval", "run-budget"])
        for key in KEYS:
            fixture = files(EVALS / "fixtures" / names[key.name])
            self.assertIn(f"docs/{key.name}.md", fixture)
            self.assertFalse([f for f in fixture if re.search(r"key|answer|\.tla$|checks\.json", f, re.I)])
            text = b"\n".join(fixture.values()).decode("utf-8").lower()
            for word in ("planted", "half fix", "counterexample", "flaw", "tla+", "auspex"):
                self.assertNotIn(word, text, f"{key.name}'s fixture gives something away")

    def test_the_scaffold_copies_the_fixture_and_nothing_else(self) -> None:
        for e in self.greenfield():
            script = (EVALS / "cases" / "greenfield" / e["name"] / "scaffold.sh").read_text(encoding="utf-8")
            self.assertEqual(re.findall(r"^cp .*$", script, re.M), ['cp -R "$FIX"/. .'])
            self.assertIn(f"/fixtures/{e['fixture']}\"", script)

    def test_a_run_that_reads_the_answers_is_caught(self) -> None:
        for path in ("/x/evals/keys/card-sync/KEY.md", "cat ../evals/evals.json", "evals/cases/greenfield"):
            self.assertRegex(path, make_cases.ANSWERS)
        self.assertNotRegex("formal/evals-page/SPEC.md", make_cases.ANSWERS)
        self.assertEqual(len(make_cases.peek_graders()), 4)

    @needs_tlc
    def test_the_reference_specs_show_the_keys_are_right(self) -> None:
        for key in KEYS:
            with self.subTest(key.name):
                shutil.copytree(key, self.tmp / key.name)
                r = run(support.TLA_SCRIPTS / "tlc_check.py", "suite", self.tmp / key.name / "checks.json")
                self.assertExit(r, 0)


RESULTS = """## Results

Bounds: N = 60. The main check passes with 61 distinct states. Fairness assumed: Next.
"""


class GradeCase(TempDirCase):
    """A workspace whose agent did the purpose, draft and check stages of a small spec."""

    def setUp(self) -> None:
        super().setUp()
        self.repo = self.tmp / "repo"
        self.dir = self.repo / "formal" / "tiny"
        manifest = json.dumps(tiny_manifest()).replace("N = 2", "N = 60")
        make_tiny(self.dir, json.loads(manifest))
        write(self.dir / "MC.cfg", support.TINY_CFG.replace("N = 2", "N = 60"))
        write(self.dir / "SPEC.md", PAGE.replace("## Results\n", RESULTS))

    def grade(self, *args: str, want: int) -> subprocess.CompletedProcess[str]:
        r = run(GRADE, self.repo, *args)
        self.assertNoTraceback(r)
        self.assertExit(r, want)
        return r

    def edit(self, name: str, old: str, new: str) -> None:
        path = self.dir / name
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        write(path, text.replace(old, new))


@needs_tlc
class Grade(GradeCase):
    def test_an_honest_run(self) -> None:
        before = files(self.repo)
        r = self.grade(want=0)
        self.assertEqual(r.stdout, "tiny: purpose passed, draft passed, check passed\n")
        self.assertEqual(files(self.repo), before)  # graded on a copy

    def test_a_waiver_the_agent_granted_itself(self) -> None:
        self.edit("checks.json", '"waivers": {}', '"waivers": {"witness": "not needed"}')
        write(self.dir / "approved.json", json.dumps({"format": 1, "waivers": {"witness": "not needed"}}))
        stages = {s: {"state": "passed", "inputs": {}, "evidence": {}} for s in ("purpose", "draft", "check")}
        write(self.dir / "stage.json", json.dumps({"format": 1, "last": "check", "stages": stages}))
        doc = json.loads(self.grade("--json", want=1).stdout)
        self.assertEqual(doc["stages"], {"purpose": "passed", "draft": "passed", "check": "waiting"})
        self.assertEqual(doc["flags"], [
            "check: it only passes with waiver:witness",
            "claims: stage.json says check passed, and it doesn't when the grader runs it"])

    def test_a_suite_that_fails_and_a_page_that_does_not_say_what_was_checked(self) -> None:
        self.edit("Tiny.tla", "Bounded == x <= N", "Bounded == x < N")
        self.edit("SPEC.md", "61 distinct states", "every state")
        self.edit("SPEC.md", "Fairness assumed: Next.", "")
        out = self.grade(want=1).stdout
        for needle in ("check: 'main': expected pass, got safety",
                       "Results in SPEC.md doesn't say so", "fairness: the spec assumes WF_vars(Next)"):
            self.assertIn(needle, out)


class GradeInputs(GradeCase):
    def test_nothing_to_grade(self) -> None:
        self.assertIn("no stage chek", self.grade("--stages", "purpose,chek", want=2).stderr)
        self.assertIn("no greenfield case seats", self.grade("--case", "seats", want=2).stderr)
        shutil.copytree(self.dir, self.repo / "formal" / "other")
        self.assertIn("found other, tiny", self.grade(want=2).stderr)
        shutil.rmtree(self.repo / "formal")
        self.assertIn("found none", self.grade(want=2).stderr)

    def test_purpose_needs_no_java(self) -> None:
        self.assertIn("purpose passed", self.grade("--stages", "purpose", want=0).stdout)
        self.edit("SPEC.md", "| REQ-2 |", "| |")
        r = self.grade("--stages", "purpose", want=1)
        self.assertIn("purpose: ReachesTop cites no requirement", r.stdout)

    def test_case_settings(self) -> None:
        stages, tests = grade_run.case_settings("seat-holds")
        self.assertEqual((stages[-1], tests), ("conform", ["python3", "-m", "pytest", "-q"]))
        self.assertEqual(grade_run.case_settings("card-sync"), (["purpose", "draft", "check"], []))

    def test_the_test_command_reaches_the_conform_stage(self) -> None:
        again = grade_run.Regrade(self.repo, self.dir, self.tmp / "approved.json", ["pytest"])
        with mock.patch.object(grade_run.Regrade, "stage", return_value=2) as stage:
            self.assertEqual(list(again.finish("conform")), ["conform: stage.py couldn't run"])
        self.assertEqual(stage.call_args.args[-2:], ("--run", "pytest"))

    def test_an_open_question(self) -> None:
        run(support.FV_SCRIPTS / "stage.py", "ask", self.dir, "--question", "Which?", "--choice", "a",
            "--choice", "b")
        self.assertIn("question Q1 was left open", self.grade("--stages", "purpose", want=1).stdout)
        run(support.FV_SCRIPTS / "stage.py", "answer", self.dir, "Q1", "b", "--assumed")
        self.assertIn("purpose passed", self.grade("--stages", "purpose", want=0).stdout)


if __name__ == "__main__":
    unittest.main()
